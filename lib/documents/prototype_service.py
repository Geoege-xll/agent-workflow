"""可信CLI拥有的本机服务生命周期；网页只能使用已登记实例的受限浏览器权限。"""
from __future__ import annotations

from contextlib import contextmanager
import http.client
import os
from pathlib import Path
import re
import secrets
import select
import signal
import stat
import subprocess
import sys
import time

sys.dont_write_bytecode = True
if not __package__: sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from lib.documents import prototype_review as review
from lib.documents.prototype_live import (LiveSource, LiveError, capture_live, register_live,
    replace_json, read_json, resolve_live, require_current, _read_live_metadata, inherit_unchanged_draft)
from lib.documents.prototype_server import PrototypeServer
from lib.documents.prototype_targets import _object, json_bytes

START_TIMEOUT = 12
STOP_TIMEOUT = 8


@contextmanager
def service_directory(identity, data_dir, *, create=False):
    with review._request_directory(identity, data_dir, create=create) as (path, fd):
        live_fd = review._child(fd, "live", create=create)
        try: yield path / "live", live_fd
        finally: os.close(live_fd)


def _read_connection(fd, identity=None):
    value = read_json(fd, "connection.json", 32768)
    _object(value, {"schema_version", "pid", "instance", "port", "token", "management", "context"}, "私有服务连接")
    if type(value["schema_version"]) is not int or value["schema_version"] != 5: raise ValueError("私有连接版本无效")
    if type(value["pid"]) is not int or value["pid"] <= 1 or type(value["port"]) is not int or not 1 <= value["port"] <= 65535:
        raise ValueError("私有连接进程或端口无效")
    for field in ("instance", "token", "management"):
        if not isinstance(value[field], str) or not re.fullmatch(r"[a-f0-9]{48,128}", value[field]): raise ValueError("私有连接身份无效")
    review.check_context(value["context"], compact_source="live")
    if identity and any(value["context"][key] != identity[key] for key in ("project_id", "request_id")):
        raise ValueError("私有连接不属于当前项目请求")
    return value


def _management(connection, operation):
    """独立随机管理cap证明当前socket实例；不根据PID单独发信号，避免PID复用误伤。"""
    client = http.client.HTTPConnection("127.0.0.1", connection["port"], timeout=2)
    try:
        stop = operation == "stop"
        client.request("POST" if stop else "GET", "/_service/" + connection["management"] + "/" + operation,
            body=b"{}" if stop else None, headers={"Content-Type": "application/json"} if stop else {})
        response = client.getresponse()
        raw = response.read(32769)
        if response.status != 200 or len(raw) > 32768: raise ValueError("管理实例未响应")
        value = review._closed_json(raw)
        if value.get("instance") != connection["instance"]: raise ValueError("管理实例身份不一致")
        if not stop and (value.get("pid") != connection["pid"] or value.get("review_id") != connection["context"]["review_id"]):
            raise ValueError("管理进程或修订身份不一致")
        return value
    finally: client.close()


def _active(connection):
    try:
        os.kill(connection["pid"], 0)
    except ProcessLookupError: return False
    except PermissionError:
        # A confined PM may not signal even its own service. Still require the
        # private endpoint to prove the instance, PID and review revision.
        pass
    except OSError as exc: raise ValueError("无法安全确认已有进程身份；未启动重复服务或终止其他进程") from exc
    try:
        if _management(connection, "status").get("status") != "ready":
            raise ValueError("管理实例未就绪")
        return True
    except (OSError, ValueError, http.client.HTTPException) as exc:
        # 活PID与不可验证socket不能当作“已停”：否则一次暂时无响应就会产生
        # 两个活动实例，或在PID复用后误终止无关进程。保留记录并准确报告不可用。
        raise ValueError("已有服务进程暂时无法验证；请稍后检查状态，未启动重复服务或终止其他进程") from exc


def _stop(connection):
    if not _active(connection): return
    _management(connection, "stop")
    deadline = time.monotonic() + STOP_TIMEOUT
    while time.monotonic() < deadline:
        try:
            # 只检测同一随机cap是否仍可访问；身份不符的其他进程永不获得停止信号。
            _management(connection, "status")
        except (OSError, ValueError, http.client.HTTPException): return
        time.sleep(.05)
    raise ValueError("已请求优雅停止但实例仍未退出，请稍后重新检查；未终止其他进程")


def _identity(root, request_id):
    review._identifier(request_id, "请求ID")
    project = Path(root)
    if not project.is_absolute() or ".." in project.parts or "\\" in str(project): raise ValueError("项目根必须是明确的实际绝对目录")
    return {"project_id": review.project_id(project), "request_id": request_id}


def service_status(root, request_id, *, data_dir=None):
    review.require_external_data_dir(root, data_dir)
    identity = _identity(root, request_id)
    data_dir = review.request_data_dir(root, request_id, data_dir)
    try:
        with review._optional_saved_directory(service_directory(identity, data_dir)) as directory:
            if directory is None:
                return {"status": "stopped", "request_id": request_id}
            _, fd = directory
            with review._lock(fd):
                connection = _read_connection(fd, identity)
                if not _active(connection): return {"status": "stopped", "request_id": request_id}
                return {"status": "ready", "request_id": request_id, "review_id": connection["context"]["review_id"], "pid": connection["pid"]}
    except FileNotFoundError: return {"status": "stopped", "request_id": request_id}


def _retire(root, data_dir, fd, connection):
    from lib.documents.prototype_file_entry import withdraw_binding
    if _read_connection(fd) == connection:
        withdraw_binding(root, connection, data_dir)
        os.unlink("connection.json", dir_fd=fd)
        os.fsync(fd)


def stop_service(root, request_id, *, data_dir=None):
    review.require_external_data_dir(root, data_dir)
    identity = _identity(root, request_id)
    data_dir = review.request_data_dir(root, request_id, data_dir)
    try:
        with review._optional_saved_directory(service_directory(identity, data_dir)) as directory:
            if directory is None:
                return {"status": "stopped", "request_id": request_id}
            _, fd = directory
            with review._lock(fd):
                connection = _read_connection(fd, identity)
                _stop(connection)
                # 只删除刚刚验证的本实例连接文件，元数据、旧意见和历史包始终保留。
                _retire(root, data_dir, fd, connection)
    except FileNotFoundError: pass
    return {"status": "stopped", "request_id": request_id}


def _launch(configuration, fd):
    read_fd, write_fd = os.pipe()
    process = None
    try:
        # 认证信息只通过继承管道传递；argv不包含token、机器业务路径或任意shell片段。
        process = subprocess.Popen([sys.executable, "-I", "-B", str(Path(__file__).resolve()), "--bootstrap-fd", str(read_fd)],
            cwd=str(review.TOOL_ROOT), pass_fds=(read_fd,), stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True)
        os.close(read_fd); read_fd = -1
        body = json_bytes(configuration)
        if len(body) > 32768: raise ValueError("可信启动配置超限")
        view = memoryview(body)
        while view:
            count = os.write(write_fd, view)
            if count <= 0: raise OSError("启动管道写入无进展")
            view = view[count:]
        os.close(write_fd); write_fd = -1
        if not select.select([process.stdout], [], [], START_TIMEOUT)[0]: raise ValueError("服务启动超时")
        ready = process.stdout.readline(1024)
        if ready != b'{"status":"ready"}\n': raise ValueError("服务启动失败；未更改现有原稿或草稿")
        connection = _read_connection(fd)
        if connection["pid"] != process.pid or connection["instance"] != configuration["instance"] or not _active(connection):
            raise ValueError("服务启动身份复核失败")
        return connection
    except BaseException:
        # 只有本次Popen对象可在超时/失败中被终止，不按持久化PID猜测进程。
        if process is not None:
            process.terminate()
            try: process.wait(timeout=STOP_TIMEOUT)
            except subprocess.TimeoutExpired:
                process.kill(); process.wait(timeout=2)
        raise
    finally:
        for descriptor in (read_fd, write_fd):
            if descriptor >= 0: os.close(descriptor)
        if process is not None:
            process.stdout.close(); process.stderr.close()


def _selected_revision(root, adapter, plan, request_id, pages, current, navigation, fd, data_dir, saved_review):
    """同一明确请求下优先恢复与原稿完全一致的旧版本，禁止猜最新修订。"""
    from lib.documents.prototype_file_entry import read_tool_snapshot

    def load(review_id):
        identity = {"project_id": current["project_id"], "request_id": request_id, "review_id": review_id}
        old = _read_live_metadata(identity, data_dir)
        if old is None:
            return None
        if (old["adapter"] != adapter or old["plan_source"] != plan
                or {page["path"] for page in old["pages"]} != set(pages)):
            return None
        try:
            _, _, previous_navigation = require_current(root, old, data_dir=data_dir)
        except LiveError:
            return None
        # 旧来源证明与工具快照证明独立。任何工具缺失或篡改均不能悄悄变成新审。
        read_tool_snapshot(data_dir, old["tool"])
        return old, previous_navigation

    if saved_review is not None:
        if not isinstance(saved_review, str) or not re.fullmatch(r"[a-f0-9]{64}", saved_review):
            raise ValueError("评审修订摘要无效")
        selected = load(saved_review)
        if selected is None:
            raise ValueError("指定旧评审来源已改变或不属于所选页；保留旧意见，请以当前来源准备新评审")
        return selected
    names = [name for name in os.listdir(fd) if re.fullmatch(r"[a-f0-9]{64}", name)]
    if current["review_id"] in names:
        exact = load(current["review_id"])
        if exact is None:
            raise ValueError("当前评审来源在打开期间变化；请重新核对")
        return exact
    if len(names) > 256:
        raise ValueError("历史修订过多；请用 --review-id 明确打开旧审")
    matches = [old for name in sorted(names) if (old := load(name)) is not None]
    if len(matches) > 1:
        raise ValueError("存在多份同源历史评审；请用 --review-id 明确选择，原意见均保留")
    return matches[0] if matches else (current, navigation)


def open_service(root, adapter, plan, request_id, pages=None, *, data_dir=None, saved_review=None):
    review.require_external_data_dir(root, data_dir)
    if not isinstance(pages, list) or not pages: raise ValueError("open必须显式登记具体页面数组")
    from lib.documents.prototype_file_entry import prepared_delivery, publish_binding, read_tool_snapshot
    # 交付目录身份、实际工具快照及活动修订分别校验。版本号变化本身不重绑原稿。
    catalog, data_dir = prepared_delivery(root, adapter, pages, data_dir=data_dir)
    tool = catalog["tool"]
    read_tool_snapshot(data_dir, tool)
    current, _, _, navigation = capture_live(root, adapter, plan, request_id, pages, tool=tool, data_dir=data_dir)
    with service_directory(current, data_dir, create=True) as (_, fd), review._lock(fd):
        context, navigation = _selected_revision(root, adapter, plan, request_id, pages, current,
                                                 navigation, fd, data_dir, saved_review)
        register_live(root, context, data_dir=data_dir)
        try: connection = _read_connection(fd, context)
        except FileNotFoundError: connection = None
        if connection and connection["context"] != context:
            inherit_unchanged_draft(root, context, connection["context"], data_dir=data_dir)
        elif not connection:
            # 停止服务后仍按明确请求中的实际修订选择前序草稿。歧义须由操作者保留
            # 并明确处理，不能猜测最新文件时间或把不同来源的意见混成一个草稿。
            from lib.documents.prototype_live import LiveSource
            if not LiveSource(root, context, data_dir=data_dir).read_draft()["revision"]:
                candidates = []
                for name in os.listdir(fd):
                    if not re.fullmatch(r"[a-f0-9]{64}", name) or name == context["review_id"]:
                        continue
                    original = _read_live_metadata({"project_id": context["project_id"], "request_id": request_id,
                                                    "review_id": name}, data_dir)
                    if original and original["plan_source"] == plan and original["adapter"] == adapter:
                        if LiveSource(root, original, data_dir=data_dir).read_draft()["draft"] is not None:
                            candidates.append(original)
                if len(candidates) == 1:
                    inherit_unchanged_draft(root, context, candidates[0], data_dir=data_dir)
                elif len(candidates) > 1:
                    # 已继承的旧记录通过实际前序摘要排除祖先，保留分叉歧义。
                    from lib.documents.prototype_live import live_directory
                    ancestors = set()
                    for candidate in candidates:
                        with live_directory(candidate, data_dir) as (_, previous_fd):
                            try: record = read_json(previous_fd, "draft-lineage.json", review.MAX_MANIFEST_BYTES)
                            except FileNotFoundError: continue
                            ancestors.add(record["review_id"])
                    candidates = [candidate for candidate in candidates if candidate["review_id"] not in ancestors]
                    if len(candidates) != 1:
                        raise ValueError("存在多份历史草稿，保留原意见；请明确处理历史修订")
                    inherit_unchanged_draft(root, context, candidates[0], data_dir=data_dir)
        reused = bool(connection and connection["context"] == context and _active(connection))
        if not reused:
            if connection: _stop(connection)
            configuration = {"root": str(root), "adapter": adapter, "plan": plan, "request_id": request_id,
                "pages": [page["path"] for page in context["pages"]], "data_dir": str(data_dir),
                "review_id": context["review_id"], "instance": secrets.token_hex(24)}
            connection = _launch(configuration, fd)
        publish_binding(root, adapter, [page["path"] for page in context["pages"]], context, connection, data_dir=data_dir)
        return {"status": "ready", "reused": reused, **_public_delivery(root, connection, navigation)}


def _public_delivery(root, connection, navigation):
    context = connection["context"]
    base = "http://127.0.0.1:" + str(connection["port"])
    name = navigation[0]["name"]
    deliveries = [(Path(root) / page["path"]).as_uri() for page in context["pages"]]
    return {"request_id": context["request_id"], "review_id": context["review_id"],
            "delivery_url": deliveries[0], "delivery_urls": deliveries,
            "http_delivery_url": base + "/delivery/" + name,
            "review_url": base + "/_entry-review/" + connection["instance"] + "/" + context["review_id"] + "/" + name}


def verified_delivery(root, adapter, pages, *, data_dir=None):
    """只读复核本轮全部原稿及当前评审实例，不启动服务或扫描其他请求。"""
    from lib.documents.prototype_file_entry import prepared_delivery, presentation

    if not isinstance(pages, list) or not pages or not all(isinstance(page, str) for page in pages):
        raise ValueError("评审需要明确的项目相对 HTML 路径数组")
    try:
        catalog, data_dir = prepared_delivery(root, adapter, pages, data_dir=data_dir)
        selected = {page["path"]: page for page in catalog["pages"] if page["path"] in pages}
        binding = selected[pages[0]]["binding"]
        if not binding or any(page["binding"] != binding for page in selected.values()):
            raise ValueError("所选原稿未绑定同一评审实例，请按本次明确页清单执行 open")
        identity = _identity(root, binding["request_id"])
        with service_directory(identity, data_dir) as (_, fd), review._lock(fd):
            connection = _read_connection(fd, identity)
            registered = connection["context"]
            if (registered["adapter"] != adapter or registered["review_id"] != binding["review_id"]
                    or binding["origin"] != "http://127.0.0.1:" + str(connection["port"])
                    or binding["instance"] != connection["instance"]
                    or {page["path"] for page in registered["pages"]} != set(pages)):
                raise ValueError("评审实例或登记页与本次交付不一致，请重新执行 open")
            reference = {key: binding[key] for key in ("request_id", "review_id")}
            if resolve_live(root, reference, data_dir=data_dir) != registered or not _active(connection):
                raise ValueError("评审未就绪，请重新执行 open")
            _, files, navigation = require_current(root, registered, data_dir=data_dir)
            context = registered
            for item in navigation:
                page = selected[item["path"]]
                display = presentation(files[item["path"]])
                # 旧稿允许使用准备阶段明确登记的分组；有声明时以原稿为准。
                if display["groups"] is None:
                    display.pop("groups")
                if (item["label"] != page["label"]
                        or any(page[key] != value for key, value in display.items())):
                    raise ValueError("画布展示声明已改变，请重新执行 prepare-delivery 和 open")
            # 其他请求可在同一项目登记不同页面，只复核当前页是否被替换。
            current, _ = prepared_delivery(root, adapter, pages, data_dir=data_dir)
            if selected != {page["path"]: page for page in current["pages"] if page["path"] in pages}:
                raise ValueError("检查期间交付登记已改变，请重新核对当前原稿")
            urls = _public_delivery(root, connection, navigation)
            return {**reference, "plan_source": context["plan_source"],
                    "delivery_urls": urls["delivery_urls"], "review_url": urls["review_url"]}
    except OSError as exc:
        raise ValueError("评审连接不可用，请核对交付入口并重新执行 open") from exc


def serve_from_pipe(fd):
    """内部启动只接受当前用户继承的FIFO；不暴露网页root/argv/文件控制接口。"""
    info = os.fstat(fd)
    if not stat.S_ISFIFO(info.st_mode) or info.st_uid != os.getuid(): raise ValueError("可信启动管道无效")
    chunks, size = [], 0
    deadline = time.monotonic() + 5
    try:
        while size <= 32768:
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not select.select([fd], [], [], remaining)[0]: raise ValueError("可信启动管道超时")
            chunk = os.read(fd, min(8192, 32769 - size))
            if not chunk: break
            chunks.append(chunk); size += len(chunk)
    finally: os.close(fd)
    raw = b"".join(chunks)
    if len(raw) > 32768: raise ValueError("可信启动配置超限")
    value = review._closed_json(raw)
    _object(value, {"root", "adapter", "plan", "request_id", "pages", "data_dir", "review_id", "instance"}, "可信启动")
    if not isinstance(value["instance"], str) or not re.fullmatch(r"[a-f0-9]{48}", value["instance"]): raise ValueError("可信启动实例无效")
    context = resolve_live(value["root"], {"request_id": value["request_id"], "review_id": value["review_id"]}, data_dir=value["data_dir"])
    if (context["adapter"] != value["adapter"] or context["plan_source"] != value["plan"]
            or {page["path"] for page in context["pages"]} != set(value["pages"])):
        raise ValueError("来源在启动期间变化")
    _, _, navigation = require_current(value["root"], context, data_dir=value["data_dir"])
    from lib.documents.prototype_file_entry import require_prepared, read_tool_snapshot
    tools, _ = read_tool_snapshot(value["data_dir"], context["tool"])

    def delivery_catalog():
        # 直接读取该项目最新受管登记，使已复用的服务也看到重新归组的旧页。
        return require_prepared(value["root"], value["adapter"], value["pages"], data_dir=value["data_dir"])

    server = PrototypeServer(LiveSource(value["root"], context, data_dir=value["data_dir"]), tools,
                             navigation, delivery_catalog=delivery_catalog, instance=value["instance"])
    connection = {"schema_version": 5, "pid": os.getpid(), "instance": server.instance, "port": server.server_port,
        "token": server.token, "management": server.management, "context": context}
    # 外层open持有live目录锁直到握手结束；子进程仅发布当前连接，不反向等待同一锁。
    with service_directory(context, value["data_dir"]) as (_, directory): replace_json(directory, "connection.json", connection)
    def terminate(_signum, _frame): server.stopping.set()
    signal.signal(signal.SIGTERM, terminate); signal.signal(signal.SIGINT, terminate)
    print('{"status":"ready"}', flush=True)
    try: server.run()
    finally:
        # open/stop可能正持有锁等待退出；非阻塞锁失败时交给它回收，不产生停服死锁。
        try:
            with service_directory(context, value["data_dir"]) as (_, directory), review._lock(directory):
                _retire(value["root"], value["data_dir"], directory, connection)
        except (FileNotFoundError, ValueError): pass


if __name__ == "__main__":
    try:
        if len(sys.argv) != 3 or sys.argv[1] != "--bootstrap-fd": raise ValueError("仅支持可信内部启动")
        serve_from_pipe(int(sys.argv[2]))
    except (ValueError, OSError, TypeError, RecursionError):
        print('{"status":"error"}', flush=True)
        raise SystemExit(1)
