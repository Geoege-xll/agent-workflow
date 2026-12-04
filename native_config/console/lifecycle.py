"""本机控制台的启动、复用和连接记录生命周期。"""

from __future__ import annotations

from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import selectors
import signal
import socket
import stat
import subprocess
import sys
import time
from urllib.parse import urlencode, urlsplit
import webbrowser

from ..transport import PROTOCOL_VERSION, ROOT, VERSION_PATTERN, parse_json, service_version, validate_location


def configuration_identity(service) -> str:
    """服务复用同时绑定配置根；同一状态目录不能串用不同测试 home 或宿主根。"""
    home = str(getattr(service, "home", Path.home()))
    roots = {key: str(value) for key, value in getattr(service, "host_roots", {}).items()}
    # 显式插件来源及其初始化修订也是服务身份；相同 data_dir 中的旧服务不能
    # 静默替另一版本/另一物理插件根提供候选，即使宿主配置根完全相同。
    identity = {"home": home, "roots": roots}
    source = getattr(service, "preparation_identity", [None, None])
    if source[0] is not None:
        identity["preparation"] = source
    material = json.dumps(identity, sort_keys=True).encode("utf-8")
    return hashlib.sha256(material).hexdigest()


def private_runtime_dir(data_dir: Path) -> Path:
    """连接令牌只保存于独立私有目录，拒绝软链及其他用户拥有的目录。"""
    target = Path(data_dir) / "console"
    if target.is_symlink():
        raise ValueError("连接目录不能是符号链接")
    target.mkdir(parents=True, exist_ok=True, mode=0o700)
    info = target.stat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
        raise ValueError("连接目录所有者不匹配")
    if stat.S_IMODE(info.st_mode) != 0o700:
        target.chmod(0o700)
    return target


@contextmanager
def _runtime_directory(directory):
    """打开已存在的私有目录，固定后续锁和记录操作的同一父目录。"""
    descriptor = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        info = os.fstat(descriptor)
        if info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ValueError("控制台连接目录不私有")
        yield descriptor
    finally:
        os.close(descriptor)


@contextmanager
def process_lock(path: str | Path, *, blocking=True, timeout=None, dir_fd=None, existing=False):
    """文件锁随进程退出自动释放；不使用 PID 猜测，也不代管任何 Agent。"""
    flags = os.O_RDWR | os.O_NOFOLLOW
    try:
        descriptor = os.open(path, flags, dir_fd=dir_fd)
    except FileNotFoundError:
        if existing:
            raise
        # macOS 上并发 openat(O_CREAT|O_NOFOLLOW) 可能返回 ENOENT。
        # 仅在不存在时尝试独占创建，另一个客户端抢先创建后打开同一文件。
        try:
            descriptor = os.open(path, flags | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=dir_fd)
        except FileExistsError:
            descriptor = os.open(path, flags, dir_fd=dir_fd)
    try:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1:
            raise ValueError("连接锁无效")
        if existing:
            # 恢复只能打开现有锁，不能用新建的锁判断旧记录已无主。
            # 锁可在打开之前被替换，调用方还必须独立核对记录中的服务实例。
            if stat.S_IMODE(info.st_mode) != 0o600:
                raise ValueError("现有连接锁权限无效")
        elif stat.S_IMODE(info.st_mode) != 0o600:
            os.fchmod(descriptor, 0o600)
        # serve 保留非阻塞唯一锁；open 显式传总预算的剩余秒数，避免另一个
        # 启动进程持锁或失去响应时让当前客户端永久挂起。锁超时不代管持锁进程。
        deadline = time.monotonic() + timeout if timeout is not None else None
        while True:
            try:
                fcntl.flock(descriptor, fcntl.LOCK_EX | (0 if blocking and deadline is None else fcntl.LOCK_NB))
                break
            except BlockingIOError as exc:
                if not blocking:
                    raise ConsoleLifecycleError("service_busy", "同一数据目录的控制台服务已运行") from exc
                if deadline is not None and time.monotonic() >= deadline:
                    raise ConsoleLifecycleError("launch_timeout", "等待控制台启动锁超时") from exc
                time.sleep(min(0.05, max(0, deadline - time.monotonic())) if deadline is not None else 0.05)
        if existing:
            current = os.stat(path, dir_fd=dir_fd, follow_symlinks=False)
            if not os.path.samestat(info, current):
                raise ValueError("现有连接锁已被替换")
        yield info
    finally:
        os.close(descriptor)


def write_connection(directory: Path, connection: dict):
    """在同目录原子替换记录，避免其他会话读到半个令牌或端口。"""
    temporary = directory / ("connection-" + secrets.token_hex(8) + ".tmp")
    try:
        with temporary.open("x", encoding="utf-8") as stream:
            os.chmod(temporary, 0o600)
            json.dump(connection, stream, separators=(",", ":"))
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, directory / "connection.json")
    finally:
        temporary.unlink(missing_ok=True)


def _file_identity(info):
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def _connection_snapshot(directory_fd):
    try:
        descriptor = os.open("connection.json", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory_fd)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise ValueError("控制台连接记录无效") from exc
    try:
        info = os.fstat(descriptor)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1
                or info.st_mode & 0o077 or info.st_size > 8192):
            raise ValueError("控制台连接记录权限或大小无效")
        with os.fdopen(descriptor, "rb", closefd=False) as stream:
            body = stream.read(8193)
        identity = _file_identity(info)
        if len(body) > 8192 or _file_identity(os.fstat(descriptor)) != identity:
            raise ValueError("控制台连接记录读取时发生变化")
        result = parse_json(body)
    finally:
        os.close(descriptor)
    if (not isinstance(result, dict) or type(result.get("port")) is not int
            or not 1 <= result["port"] <= 65535
            or not isinstance(result.get("token"), str)
            or not re.fullmatch(r"[A-Za-z0-9_-]{43}", result["token"])
            or not isinstance(result.get("instance_id"), str)):
        raise ValueError("控制台连接记录无效")
    return result, body, identity


def read_connection(directory: Path):
    """只读取已存在的私有目录及连接记录，不创建目录或锁。"""
    try:
        with _runtime_directory(directory) as directory_fd:
            snapshot = _connection_snapshot(directory_fd)
    except FileNotFoundError:
        return None
    return snapshot[0] if snapshot is not None else None


class ConsoleLifecycleError(ValueError):
    """只使用固定错误码的生命周期拒绝，安全命令不转发异常正文。"""
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def _incompatible_service():
    return ConsoleLifecycleError("incompatible_service", "已记录的控制台版本不兼容，请先关闭旧服务")


def _configuration_conflict():
    return ConsoleLifecycleError("configuration_conflict", "同一数据目录已经关联其他配置根，请使用独立 --data-dir")


def _record_state(record, version, identity):
    if record.get("protocol_version") != PROTOCOL_VERSION or record.get("service_version") != version:
        return "incompatible_service"
    if record.get("configuration_identity") != identity:
        return "configuration_conflict"
    return "recorded"


def _recoverable_older_record(record, version):
    """只信任已知记录合同和明确较早的组件版本。"""
    previous = record.get("service_version")
    if (type(record.get("protocol_version")) is not int or record["protocol_version"] != PROTOCOL_VERSION
            or not isinstance(previous, str) or not VERSION_PATTERN.fullmatch(previous)
            or not re.fullmatch(r"[0-9a-f]{32}", record["instance_id"])
            or type(record.get("pid")) is not int or not 1 <= record["pid"] < 2**31):
        return False
    # 同一数字发行版只有预发行到正式版的顺序可确认。不同预发行标签保守保留。
    previous_release, previous_separator, _ = previous.partition("-")
    current_release, current_separator, _ = version.partition("-")
    try:
        return (tuple(map(int, previous_release.split("."))), not previous_separator) < (
            tuple(map(int, current_release.split("."))), not current_separator)
    except ValueError:
        return False


def _older_instance_departed(record, timeout):
    """只接受记录进程不存在且其本地端口明确拒绝连接的结果。"""
    try:
        os.getpgid(record["pid"])
    except ProcessLookupError:
        pass
    else:
        # 旧版记录没有进程启动时间。原进程仍在或 PID 已被复用时，都保留记录。
        return False
    if timeout <= 0:
        return False
    # 端口可能被另一个进程接管；这一步只尝试建立 TCP 连接，不发送旧鉴权令牌。
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as connection:
        connection.settimeout(timeout)
        try:
            connection.connect(("127.0.0.1", record["port"]))
        except ConnectionRefusedError:
            return True
    return False


def _recover_older_connection(directory_fd, version, identity, before_open, *, deadline=None):
    """启动锁已持有；获得现有服务锁并验证旧实例已退出后才清理记录。"""
    snapshot = _connection_snapshot(directory_fd)
    if snapshot is None or not _recoverable_older_record(snapshot[0], version):
        return False
    if snapshot[0].get("configuration_identity") != identity:
        raise _configuration_conflict()
    try:
        with process_lock("service.lock", blocking=False, dir_fd=directory_fd, existing=True) as lock_info:
            # 旧服务可能在首次读取和获得服务锁之间正常退出。记录消失时
            # 无需清理；任何不同的字节或文件身份都不能由这次检查授权删除。
            current = _connection_snapshot(directory_fd)
            if current is None:
                return False
            if current != snapshot:
                raise ValueError("控制台连接记录已变化")
            # 持有同名文件的锁不能证明旧实例未持有已被移走的原 inode。
            # 查询内核进程表不发送信号，缺少明确的退出证据时保留原记录。
            probe_timeout = 0.25 if deadline is None else min(0.25, deadline - time.monotonic())
            if not _older_instance_departed(current[0], probe_timeout):
                raise ValueError("无法确认旧控制台实例已退出")
            if before_open is not None:
                before_open()
            lock_path = os.stat("service.lock", dir_fd=directory_fd, follow_symlinks=False)
            record_path = os.stat("connection.json", dir_fd=directory_fd, follow_symlinks=False)
            if not os.path.samestat(lock_info, lock_path) or _file_identity(record_path) != snapshot[2]:
                raise ValueError("控制台连接记录或服务锁已变化")
            os.unlink("connection.json", dir_fd=directory_fd)
    except (OSError, ValueError) as exc:
        # 活动锁、缺失或异常的锁、再次校验失败都无法证明记录是孤留文件。
        raise _incompatible_service() from exc
    return True


def _health(record, timeout):
    """认证健康探测共用一个单调时钟预算，滴入头部或正文不能重置预算。"""
    deadline = time.monotonic() + max(0, timeout)
    payload = bytearray()
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as connection:
        connection.settimeout(max(0.001, deadline - time.monotonic()))
        connection.connect(("127.0.0.1", record["port"]))
        request = (f"GET /api/health HTTP/1.0\r\nHost: 127.0.0.1:{record['port']}\r\n"
                   f"Authorization: Bearer {record['token']}\r\nConnection: close\r\n\r\n")
        connection.settimeout(max(0.001, deadline - time.monotonic()))
        connection.sendall(request.encode("ascii"))
        # 本组件固定返回 HTTP/1.0 + Content-Length，不接受重定向、分块或任意地址。
        # 每次 recv 都只做一次 socket 读取，重新扣减预算，避免 readline/read(n)
        # 内部多次读取使持续滴入的数据绕过超时。健康内容和头部各限制 8 KiB。
        while len(payload) <= 16384:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("健康探测超时")
            connection.settimeout(remaining)
            chunk = connection.recv(min(4096, 16385 - len(payload)))
            if not chunk:
                break
            payload.extend(chunk)
            if b"\r\n\r\n" not in payload:
                if len(payload) > 8192:
                    raise ValueError("健康响应头超限")
                continue
            headers, body = payload.split(b"\r\n\r\n", 1)
            lines = headers.split(b"\r\n")
            if len(headers) > 8192 or not re.fullmatch(rb"HTTP/1\.[01] 200(?: [^\r\n]*)?", lines[0]):
                raise ValueError("健康响应无效")
            lengths = [line.split(b":", 1)[1].strip() for line in lines[1:]
                       if line.lower().startswith(b"content-length:")]
            if (len(lengths) != 1 or not lengths[0].isdigit() or int(lengths[0]) > 8192
                    or any(line.lower().startswith(b"transfer-encoding:") for line in lines[1:])):
                raise ValueError("健康响应长度无效")
            if len(body) >= int(lengths[0]):
                if len(body) != int(lengths[0]):
                    raise ValueError("健康响应长度不匹配")
                return parse_json(body)
    raise ValueError("健康响应未完成")


def reusable_connection(directory: Path, version: str, identity: str, *, timeout=1):
    record = read_connection(directory)
    if record is None:
        return None
    # 禁止把新版本页面接到旧版本服务；安装更新后由旧服务正常空闲退出。
    state = _record_state(record, version, identity)
    if state == "incompatible_service":
        raise _incompatible_service()
    if state == "configuration_conflict":
        raise _configuration_conflict()
    try:
        health = _health(record, timeout)
    except (OSError, ValueError):
        return None
    if not isinstance(health, dict) or any(health.get(key) != record.get(key)
               for key in ("protocol_version", "service_version", "instance_id", "configuration_identity")):
        raise ConsoleLifecycleError("handshake_failed", "控制台版本握手失败")
    return record


def runtime_state(data_dir, version, identity, *, probe=True):
    """只读诊断；open 预检仅筛除已知冲突，旧记录交给启动锁内核验。"""
    directory = data_dir / "console"
    try:
        record = read_connection(directory)
        if record is None:
            return "stopped", None
        if not probe:
            state = _record_state(record, version, identity)
            if state == "incompatible_service" and _recoverable_older_record(record, version):
                if record.get("configuration_identity") != identity:
                    return "configuration_conflict", None
                return "older_record", None
            return state, None
        connection = reusable_connection(directory, version, identity)
        return ("ready", connection) if connection is not None else ("unreachable", None)
    except ConsoleLifecycleError as exc:
        return exc.code, None
    except (OSError, ValueError):
        return "invalid_record", None


def console_result(connection, host, project=None, *, reused=False):
    validate_location(host, project)
    fragment = {"token": connection["token"], "host": host}
    if project is not None:
        fragment["project"] = project
    return {"url": f"http://127.0.0.1:{connection['port']}/#" + urlencode(fragment),
            "reused": reused, "protocol_version": connection["protocol_version"],
            "service_version": connection["service_version"]}


OPEN_TIMEOUT = 10.0


def public_console_result(opened):
    """从私有启动回执中提取可交给 CLI 或 MCP 的公开状态。"""
    url = urlsplit(opened["url"])
    if url.scheme != "http" or url.hostname != "127.0.0.1" or not url.port:
        raise ValueError("控制台地址无效")
    # 用固定回环地址重建 URL，并逐字段复制状态；私有片段、查询参数及新增字段都不能外传。
    result = {"url": f"http://127.0.0.1:{url.port}/", "reused": opened["reused"],
              "protocol_version": opened["protocol_version"], "service_version": opened["service_version"]}
    if "browser_opened" in opened:
        result["browser_opened"] = opened["browser_opened"]
    return result


def open_local_browser(authenticated_url):
    """仅将私有启动地址交给本机浏览器；浏览器失败时保留已经就绪的服务。"""
    try:
        return bool(webbrowser.open(authenticated_url))
    except Exception:
        return False


def _startup_line(child, deadline):
    """只读取启动收据的第一行；部分行、持续滴入和无换行输出共享同一预算。"""
    raw = bytearray()
    with selectors.DefaultSelector() as selector:
        selector.register(child.stdout, selectors.EVENT_READ)
        while len(raw) <= 8192:
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not selector.select(timeout=remaining):
                raise ConsoleLifecycleError("launch_timeout", "控制台服务启动超时")
            chunk = os.read(child.stdout.fileno(), min(4096, 8193 - len(raw)))
            if not chunk:
                raise ConsoleLifecycleError("startup_failed", "控制台服务未能启动")
            raw.extend(chunk)
            if b"\n" in raw:
                if raw.index(b"\n") >= 8192:
                    raise ConsoleLifecycleError("startup_failed", "控制台服务启动输出超限")
                return
    raise ConsoleLifecycleError("startup_failed", "控制台服务启动输出超限")


def _reap_starting_child(child, deadline):
    """只回收本次拉起且尚未通过握手的子进程，不触碰连接记录中的旧服务。"""
    if child.poll() is not None:
        return
    child.terminate()
    try:
        child.wait(timeout=max(0.001, min(0.5, deadline - time.monotonic())))
    except subprocess.TimeoutExpired:
        child.kill()
        try:
            child.wait(timeout=max(0.001, deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            # kill 已发给本次 owned 子进程；不能为了等待 OS 回收越过客户端总预算。
            pass


def open_console(data_dir, host="codex", project=None, *, home=None, preparation_source=None,
                 open_browser=False, timeout=OPEN_TIMEOUT, before_open=None):
    """只有控制台请求才启动 HTTP；锁、输出、健康握手和失败回收共用总预算。"""
    validate_location(host, project)
    deadline = time.monotonic() + timeout
    # 预留最多一秒给失败时的 terminate/kill；不能把每个阶段各自的超时相加。
    work_deadline = deadline - min(1.0, timeout / 4)
    data_dir = Path(data_dir).expanduser().resolve()
    from ..service import ModelService
    identity = configuration_identity(ModelService(data_dir, home=home, preparation_source=preparation_source))
    version = service_version()
    directory = private_runtime_dir(data_dir)
    with _runtime_directory(directory) as directory_fd, process_lock(
            "launch.lock", timeout=max(0, work_deadline - time.monotonic()), dir_fd=directory_fd):
        recovered = _recover_older_connection(directory_fd, version, identity, before_open, deadline=work_deadline)
        connection = reusable_connection(directory, version, identity,
                                         timeout=min(1, max(0, work_deadline - time.monotonic())))
        if before_open is not None and not recovered:
            before_open()
        reused = connection is not None
        if connection is None:
            if time.monotonic() >= work_deadline:
                raise ConsoleLifecycleError("launch_timeout", "控制台服务启动超时")
            command = [sys.executable, "-B", str(ROOT / "scripts" / "agent_config.py"),
                       "serve", "--data-dir", str(data_dir), "--host", host]
            if home is not None:
                command.extend(("--home", str(home)))
            # 唯一来源由调用方显式绑定并透传，子进程不扫描插件缓存或环境猜测来源。
            if preparation_source is not None:
                command.extend(("--preparation-source", str(preparation_source)))
            if project is not None:
                command.extend(("--project", project))
            # 只拉起独立配置工具的固定入口，不接受外部命令或启动 Agent。
            child = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                     stderr=subprocess.DEVNULL, close_fds=True, start_new_session=True)
            try:
                _startup_line(child, work_deadline)
                connection = reusable_connection(directory, version, identity,
                                                 timeout=min(1, max(0, work_deadline - time.monotonic())))
                if connection is None:
                    raise ConsoleLifecycleError("handshake_failed", "控制台服务启动握手失败")
            except BaseException:
                _reap_starting_child(child, deadline)
                raise
            finally:
                child.stdout.close()
    result = console_result(connection, host, project, reused=reused)
    if open_browser:
        result["browser_opened"] = open_local_browser(result["url"])
    return result


def run_console(data_dir, host, project, *, create_server, idle_timeout):
    """持有唯一服务锁后构造监听器，发布连接记录并处理请求直到退出。"""
    validate_location(host, project)
    directory = private_runtime_dir(data_dir)
    with process_lock(directory / "service.lock", blocking=False):
        server = create_server()
        connection = server.connection()
        previous_handlers = {}
        stopping = False

        def stop(_signum, _frame):
            nonlocal stopping
            stopping = True

        try:
            write_connection(directory, connection)
            for signum in (signal.SIGTERM, signal.SIGINT):
                previous_handlers[signum] = signal.signal(signum, stop)
            server.timeout = 0.25
            print(json.dumps(console_result(connection, host, project), ensure_ascii=False), flush=True)
            while not stopping:
                server.handle_request()
                if idle_timeout and time.monotonic() - server.last_activity >= idle_timeout:
                    break
        finally:
            # 关闭监听并等待活跃请求的业务 finally；其目录查询组回收或原生保存结算
            # 完成后才能清理连接身份、释放当前 data_dir 的唯一服务锁。
            server.server_close()
            # 仅删除自己的记录，其他服务的数据或后继实例记录不受影响。
            try:
                current = read_connection(directory)
            except (ValueError, OSError):
                # 记录被外部编辑或替换时保持原样；退出不承担修复其他记录的职责。
                current = None
            if current is not None and current.get("instance_id") == connection["instance_id"]:
                (directory / "connection.json").unlink(missing_ok=True)
            for signum, handler in previous_handlers.items():
                signal.signal(signum, handler)
    return 0
