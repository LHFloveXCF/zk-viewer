# -*- coding: utf-8 -*-
"""本地 Web 后端: 连接管理 + 连接流 + 把前端点击转成活动 backend 的 ls/get/... 调用。

http.server 默认单线程、逐个处理请求。连接动作(可能多轮 2FA)跑在 SessionManager
的后台线程,HTTP handler 只读写会话状态秒回,所以单线程仍安全,也天然串行化
对唯一活动 backend 的访问,不必加锁。
"""
import json
import os
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import urlparse, parse_qs

from zk_backend import ZkBackendError

STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass  # 静音默认访问日志

    # ---- 工具 ----

    def _send_json(self, obj, code=200):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _send_file(self, name, ctype):
        path = os.path.join(STATIC_DIR, name)
        try:
            with open(path, "rb") as f:
                body = f.read()
        except OSError:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _read_payload(self):
        length = int(self.headers.get("Content-Length", 0))
        raw = self.rfile.read(length) if length else b""
        return json.loads(raw.decode("utf-8")) if raw else {}

    @property
    def mgr(self):
        return self.server.mgr

    @property
    def store(self):
        return self.server.store

    # ---- GET ----

    def do_GET(self):
        parsed = urlparse(self.path)
        route = parsed.path

        if route in ("/", "/index.html"):
            return self._send_file("index.html", "text/html; charset=utf-8")
        if route == "/meta":
            return self._send_json(self.mgr.meta())
        if route == "/api/bootstrap":
            return self._send_json({"autoconnect": self.server.autoconnect})
        if route == "/api/connections":
            return self._send_json({"connections": self.store.list()})
        if route == "/api/connect/status":
            return self._send_json(self.mgr.status())

        if route in ("/api/ls", "/api/get"):
            backend = self.mgr.backend()
            if backend is None:
                return self._send_json({"error": "未连接"})
            qs = parse_qs(parsed.query)
            path = (qs.get("path") or ["/"])[0] or "/"
            try:
                if route == "/api/ls":
                    return self._send_json({"path": path, "children": backend.ls(path)})
                data = backend.get(path)
                try:
                    stat = backend.stat(path)
                except ZkBackendError:
                    stat = {}
                return self._send_json({"path": path, "data": data, "stat": stat})
            except ZkBackendError as e:
                return self._send_json({"error": str(e)})
            except Exception as e:  # noqa: BLE001
                return self._send_json({"error": "内部错误: %r" % e})

        self.send_error(404)

    # ---- POST ----

    def do_POST(self):
        route = urlparse(self.path).path
        try:
            payload = self._read_payload()
        except (ValueError, TypeError):
            return self._send_json({"error": "请求体不是合法 JSON"})

        # 连接管理 / 连接流
        try:
            if route == "/api/connections":
                conns = self.store.upsert(payload)
                return self._send_json({"ok": True, "connections": conns})
            if route == "/api/connections/delete":
                conns = self.store.delete(payload["name"])
                return self._send_json({"ok": True, "connections": conns})
            if route == "/api/connect":
                params = self._resolve_connect_params(payload)
                if params is None:
                    return self._send_json({"error": "找不到连接配置"})
                return self._send_json(self.mgr.start_connect(params))
            if route == "/api/connect/respond":
                return self._send_json(self.mgr.submit_response(payload.get("answers", [])))
            if route == "/api/disconnect":
                return self._send_json(self.mgr.disconnect())
        except KeyError as e:
            return self._send_json({"error": "缺少字段: %s" % e})
        except ValueError as e:
            return self._send_json({"error": str(e)})

        # 写操作: read_only 门禁(后端侧,防误删) + 路由到活动 backend
        if route in ("/api/create", "/api/set", "/api/delete"):
            if self.mgr.is_read_only():
                return self._send_json({"error": "只读连接,禁止写操作"})
            backend = self.mgr.backend()
            if backend is None:
                return self._send_json({"error": "未连接"})
            try:
                if route == "/api/create":
                    msg = backend.create(payload["path"], payload.get("data", ""))
                elif route == "/api/set":
                    msg = backend.set_data(payload["path"], payload.get("data", ""))
                else:
                    msg = backend.delete(payload["path"], bool(payload.get("recursive")))
                return self._send_json({"ok": True, "msg": msg})
            except KeyError as e:
                return self._send_json({"error": "缺少字段: %s" % e})
            except ZkBackendError as e:
                return self._send_json({"error": str(e)})
            except Exception as e:  # noqa: BLE001
                return self._send_json({"error": "内部错误: %r" % e})

        self.send_error(404)

    def _resolve_connect_params(self, payload):
        """连接参数: 带 mode 视为内联完整参数;只给 name 则查书签。"""
        if payload.get("mode"):
            return payload
        name = payload.get("name")
        if name:
            return self.store.get(name)
        return None


def serve(mgr, store, autoconnect=None, host="127.0.0.1", port=8770):
    httpd = HTTPServer((host, port), Handler)
    httpd.mgr = mgr
    httpd.store = store
    httpd.autoconnect = autoconnect
    return httpd
