"""仅限回环的配置控制台 HTTP 适配器。"""

from __future__ import annotations

from contextlib import contextmanager
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import secrets
import socket
from socketserver import TCPServer
import threading
import time
from urllib.parse import parse_qs, unquote, urlsplit

from .console.browser_sessions import BrowserSessionLimitError, BrowserSessions
from .console.lifecycle import configuration_identity, read_connection
from .transport import PROTOCOL_VERSION, ROOT, parse_json, service_error, service_version, validate_location

MAX_BODY = 65536
MAX_RESPONSE = 8 * 1048576
WEB_ROOT = Path(__file__).resolve().parent / "web"
CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
       "img-src 'self' data:; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")


class RequestError(Exception):
    def __init__(self, status, code, message):
        self.status, self.code, self.message = status, code, message


class ConsoleServer(ThreadingHTTPServer):
    """限制并发连接，并串行进入同一个业务对象，避免预览缓存的并发竞态。"""
    # 业务请求可能拥有目录查询进程组或正在写原生定义；退出必须等待其 finally。
    # 不能依赖 daemon 线程随主进程消失，否则查询组回收和保存收尾会被截断。
    daemon_threads = False
    block_on_close = True
    allow_reuse_address = False

    def __init__(self, service, *, port=0, token=None, version=None, web_root=None):
        self.service = service
        self.configuration_identity = configuration_identity(service)
        self.token = token or secrets.token_urlsafe(32)
        self.version = version or service_version()
        self.instance_id = secrets.token_hex(16)
        # 派生浏览器凭据只属于此实例，不能写入原 CLI 的连接记录。
        self.browser_sessions = BrowserSessions()
        self.web_root = Path(web_root) if web_root else WEB_ROOT
        self.service_lock = threading.Lock()
        self.request_lock = threading.Lock()
        self.request_states = {}
        self.closing = False
        self.slots = threading.BoundedSemaphore(16)
        self.last_activity = time.monotonic()
        super().__init__(("127.0.0.1", port), ConsoleHandler)
        self.origin = f"http://127.0.0.1:{self.server_port}"

    def server_bind(self):
        """绑定固定数字回环地址，不为未使用的主机名依赖系统反向 DNS。"""
        # HTTPServer.server_bind 在真实 bind 后额外调用 socket.getfqdn，后者
        # 会进入 gethostbyaddr；系统解析器的等待不受 CLI 启动/健康握手预算约束。
        # 本服务的监听、Origin 校验、连接记录和健康请求都只使用 127.0.0.1，
        # 因此直接复用 TCPServer 的真实绑定与端口分配，再记录实际数字地址。
        # 不修改全局解析器，不提前宣布就绪；CLI 仍在写连接记录后输出启动收据。
        TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]

    def process_request(self, request, client_address):
        if not self.slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            request.settimeout(5)
            with self.request_lock:
                self.request_states[request] = "reading"
            super().process_request(request, client_address)
        except BaseException:
            with self.request_lock:
                self.request_states.pop(request, None)
            self.slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            with self.request_lock:
                self.request_states.pop(request, None)
            self.slots.release()

    @contextmanager
    def business_request(self, connection):
        """只让已进入业务的请求在关闭时结算，排队请求不能在关闭后再启动查询或写入。"""
        with self.service_lock:
            with self.request_lock:
                if self.closing:
                    raise ConnectionAbortedError("本地服务正在关闭")
                self.request_states[connection] = "business"
            try:
                yield
            finally:
                with self.request_lock:
                    self.request_states[connection] = "responding"

    def begin_response(self, connection):
        """响应开始后保留连接到有界发送结束；被关闭取消的慢请求无需再写错误响应。"""
        with self.request_lock:
            if self.closing and self.request_states.get(connection) == "reading":
                return False
            self.request_states[connection] = "responding"
            return True

    def server_close(self):
        """先停止接收，再打断未进入业务的慢 socket，最后等待活跃业务及其 owned 查询收尾。"""
        self.socket.close()
        with self.request_lock:
            self.closing = True
            pending = [connection for connection, phase in self.request_states.items() if phase == "reading"]
        for connection in pending:
            try:
                # 单次 socket timeout 不能防止持续滴入字节；shutdown 会唤醒头部/正文读取。
                connection.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
        # ThreadingMixIn 在非 daemon 模式 join 所有工作线程。业务 finally 已执行、
        # 响应发送/读取已结束后才返回，CLI 随后方可删连接记录并释放 service.lock。
        try:
            super().server_close()
        finally:
            # 工作线程收尾后统一撤销；关闭期间的签发同样受 business_request 保护。
            self.browser_sessions.clear()

    def connection(self):
        return {"port": self.server_port, "token": self.token, "pid": os.getpid(),
                "instance_id": self.instance_id, "protocol_version": PROTOCOL_VERSION,
                "service_version": self.version, "configuration_identity": self.configuration_identity}


class ConsoleHandler(BaseHTTPRequestHandler):
    # HTTP/1.0 逐请求关闭连接：拒绝请求时无需继续吞咽不可信请求体。
    protocol_version = "HTTP/1.0"
    server_version = "NativeAgentConfig"
    sys_version = ""

    def log_message(self, _format, *_args):
        # URL 可包含用户项目路径；常规访问日志不记录路径、鉴权头或配置值。
        pass

    def _send(self, status, payload, content_type="application/json; charset=utf-8"):
        if not self.server.begin_response(self.connection):
            return
        body = (json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8")
                if content_type.startswith("application/json") else payload)
        if len(body) > MAX_RESPONSE and isinstance(payload, dict) and payload.get("partial_failure"):
            # 恢复资料优先于庞大的清单回读；不能因清单容量而抹掉已经发布的逐项结果。
            payload = {key: value for key, value in payload.items() if key != "context"}
            payload["context_unavailable"] = True
            body = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8")
        if len(body) > MAX_RESPONSE:
            status, body = 500, b'{"error":{"code":"response_limit","message":"response too large"}}'
            content_type = "application/json; charset=utf-8"
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Security-Policy", CSP)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.end_headers()
        self.wfile.write(body)

    def _error(self, status, code, message):
        self._send(status, {"error": {"code": code, "message": message}})

    def _route(self, method):
        try:
            self._dispatch(method)
        except RequestError as exc:
            self._error(exc.status, exc.code, exc.message)
        except ValueError as exc:
            # 业务异常可能含文件路径或原始输入，只暴露稳定错误码和通用中文提示。
            status, payload = service_error(exc)
            self._send(status, payload)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, TimeoutError):
            pass
        except Exception:
            self._error(500, "internal_error", "本地服务暂时无法完成请求")

    def _dispatch(self, method):
        if self.headers.get_all("Host", []) != [f"127.0.0.1:{self.server.server_port}"]:
            raise RequestError(403, "invalid_host", "仅允许当前回环地址")
        origins = self.headers.get_all("Origin", [])
        if origins and origins != [self.server.origin]:
            raise RequestError(403, "invalid_origin", "请求来源不匹配")
        if len(self.path) > 8192:
            raise RequestError(414, "request_limit", "请求地址过长")
        split = urlsplit(self.path)
        path = unquote(split.path)
        if (split.scheme or split.netloc or split.fragment or "\\" in path or "\x00" in path
                or any(part in {".", ".."} for part in path.split("/"))):
            raise RequestError(400, "invalid_path", "请求路径无效")
        if method not in {"GET", "POST"}:
            raise RequestError(405, "method_not_allowed", "不支持该请求方法")
        self.server.last_activity = time.monotonic()
        if not path.startswith("/api/"):
            if method != "GET":
                raise RequestError(405, "method_not_allowed", "静态页面仅支持读取")
            assets = {"/": ("index.html", "text/html; charset=utf-8"),
                      "/index.html": ("index.html", "text/html; charset=utf-8"),
                      "/console.js": ("console.js", "text/javascript; charset=utf-8"),
                      "/connection.js": ("connection.js", "text/javascript; charset=utf-8"),
                      "/native-definitions.js": ("native-definitions.js", "text/javascript; charset=utf-8"),
                      "/console.css": ("console.css", "text/css; charset=utf-8")}
            # 共享主题只映射组件根中的同一物理路径；源码和独立解压包一致，
            # 不扫描其他安装、不使用软链，也不把 templates 整目录开放成静态目录。
            shared_assets = {"/tool-theme.css": ("tool-theme.css", "text/css; charset=utf-8"),
                             "/solid-glass-LICENSE.txt": ("solid-glass-LICENSE.txt", "text/plain; charset=utf-8")}
            if path in shared_assets:
                name, content_type = shared_assets[path]
                asset_root = ROOT / "templates" / "prototype"
                if (ROOT / "templates").is_symlink() or asset_root.is_symlink():
                    raise RequestError(404, "not_found", "页面资源尚未就绪")
                target = asset_root / name
            elif path in assets:
                name, content_type = assets[path]
                target = self.server.web_root / name
            else:
                raise RequestError(404, "not_found", "页面不存在")
            if target.is_symlink() or not target.is_file():
                raise RequestError(404, "not_found", "页面资源尚未就绪")
            if target.stat().st_size > MAX_RESPONSE:
                raise RequestError(500, "response_limit", "页面资源过大")
            self._send(200, target.read_bytes(), content_type)
            return
        headers = self.headers.get_all("Authorization", [])
        expected = "Bearer " + self.server.token
        # 一个请求只能携带一个明确 Bearer。原令牌仍供 CLI 和私有入口使用，
        # 派生凭据只增加同权限的短期调用能力，不能改变 Host/Origin 等原保护。
        original_auth = (len(headers) == 1 and
                         hmac.compare_digest(headers[0].encode("utf-8"), expected.encode("utf-8")))
        derived_auth = (not original_auth and len(headers) == 1 and headers[0].startswith("Bearer ")
                        and self.server.browser_sessions.valid(headers[0][7:]))
        if not original_auth and not derived_auth:
            raise RequestError(401, "unauthorized", "需要本地控制台令牌")
        if method == "POST" and origins != [self.server.origin]:
            raise RequestError(403, "invalid_origin", "写入请求必须来自当前控制台")
        try:
            query = parse_qs(split.query, keep_blank_values=True, max_num_fields=8)
        except ValueError:
            raise RequestError(400, "invalid_query", "查询参数过多") from None
        if any(len(values) != 1 for values in query.values()):
            raise RequestError(400, "invalid_query", "查询参数不可重复")
        if method == "GET":
            if path == "/api/health":
                if query:
                    raise ValueError("健康检查不接受参数")
                self._send(200, {key: value for key, value in self.server.connection().items()
                                 if key not in {"token", "pid", "port"}})
                return
            allowed = {"host", "project", "scope"} if path != "/api/catalog" else {"host", "project"}
            if path not in {"/api/context", "/api/catalog", "/api/task-view", "/api/version-view"}:
                raise RequestError(404, "not_found", "接口不存在")
            if set(query) - allowed:
                raise ValueError("未知查询参数")
            host, project = validate_location(query.get("host", [None])[0], query.get("project", [None])[0])
            with self.server.business_request(self.connection):
                if path == "/api/context":
                    scope = query.get("scope", ["global"])[0]
                    if scope not in {"global", "project"} or (scope == "project" and project is None):
                        raise ValueError("无效配置范围")
                    result = self.server.service.context(host, scope=scope, project=project)
                elif path in {"/api/task-view", "/api/version-view"}:
                    scope = query.get("scope", ["project" if project else "global"])[0]
                    action = "task_view" if path == "/api/task-view" else "version_view"
                    result = self.server.service.management(action, host, scope, project)
                else:
                    result = self.server.service.catalog(host, project=project)
            self._send(200, result)
            return
        if path == "/api/session":
            # 会话交换仅由入口原令牌发起；派生凭据不能递归签发或延长自己的权限。
            # 空查询同样禁止，避免把携带 '?' 的变体误认为精确签发入口。
            if not original_auth:
                raise RequestError(401, "unauthorized", "签发会话需要原入口令牌")
            if query or "?" in self.path:
                raise RequestError(400, "invalid_query", "签发会话不接受查询参数")
            data = self._json_body()
            if data:
                raise ValueError("签发会话只接受空对象")
            with self.server.business_request(self.connection):
                try:
                    token, expires_at = self.server.browser_sessions.issue()
                except BrowserSessionLimitError:
                    raise RequestError(429, "session_limit", "活跃浏览器会话已达上限，请等待会话过期") from None
            self._send(200, {"schema_version": 1, "session_token": token,
                             "instance_id": self.server.instance_id, "origin": self.server.origin,
                             "expires_at": expires_at})
            return
        if query or path not in {"/api/preview", "/api/apply", "/api/version-rollback"}:
            raise RequestError(404, "not_found", "接口不存在")
        data = self._json_body()
        with self.server.business_request(self.connection):
            if path == "/api/version-rollback":
                if (set(data) - {"host", "project", "scope", "confirm"} or
                        ("confirm" in data and not isinstance(data["confirm"], str))):
                    raise ValueError("回滚参数无效")
                host, project = validate_location(data.get("host"), data.get("project"))
                result = self.server.service.management("version_rollback", host, data.get("scope"), project,
                                                        confirm=data.get("confirm"))
            elif path == "/api/preview":
                if set(data) - {"host", "scope", "project", "revision", "edits", "reset", "workflow_activation", "dispatch_preferences"}:
                    raise ValueError("未知预览字段")
                validate_location(data.get("host"), data.get("project"))
                result = self.server.service.preview(data)
            else:
                if set(data) != {"preview_id"} or not isinstance(data["preview_id"], str) or len(data["preview_id"]) > 200:
                    raise ValueError("无效预览标识")
                result = self.server.service.apply(data["preview_id"])
        self._send(200, result)

    def _json_body(self):
        lengths = self.headers.get_all("Content-Length", [])
        if self.headers.get("Transfer-Encoding") or len(lengths) != 1 or not re.fullmatch(r"[0-9]{1,8}", lengths[0]):
            raise RequestError(400, "invalid_length", "需要明确请求长度")
        size = int(lengths[0])
        if size > MAX_BODY:
            raise RequestError(413, "request_limit", "请求体过大")
        if self.headers.get_content_type() != "application/json":
            raise RequestError(415, "invalid_content_type", "仅接受 JSON 请求")
        raw = self.rfile.read(size)
        if len(raw) != size:
            raise ValueError("请求体不完整")
        result = parse_json(raw)
        if not isinstance(result, dict):
            raise ValueError("请求必须为对象")
        return result

    def do_GET(self):
        self._route("GET")

    def do_POST(self):
        self._route("POST")

    def do_OPTIONS(self):
        self._route("OPTIONS")

    def do_PUT(self):
        self._route("PUT")

    def do_DELETE(self):
        self._route("DELETE")

    def do_PATCH(self):
        self._route("PATCH")
