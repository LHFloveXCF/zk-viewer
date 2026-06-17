# -*- coding: utf-8 -*-
"""server.py 的真实 HTTP 端到端冒烟: 连接管理 / read_only 门禁 / 连接流状态机。

用 fake backend 注入活动连接,避免依赖真 ZooKeeper;另有一条用真 KazooBackend
连不存在端口的用例,验证错误经状态机 ERROR 透传(不需 ZK 在跑)。
"""
import http.client
import json
import os
import threading
import time

import connection_session as cs
import server as web
from connections_store import ConnectionsStore


class FakeBackend:
    def __init__(self):
        self.calls = []

    def ls(self, p):
        return ["a", "b"]

    def get(self, p):
        return "data-" + p

    def stat(self, p):
        return {"dataLength": "5"}

    def create(self, p, d):
        self.calls.append(("create", p, d))
        return "Created " + p

    def set_data(self, p, d):
        self.calls.append(("set", p, d))
        return "OK"

    def delete(self, p, r=False):
        self.calls.append(("delete", p, r))
        return "OK"

    def close(self):
        pass


def _serve(mgr, store, autoconnect=None):
    httpd = web.serve(mgr, store, autoconnect=autoconnect, port=0)
    port = httpd.server_address[1]
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd, port


def _req(port, method, path, body=None):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    data = json.dumps(body) if body is not None else None
    headers = {"Content-Type": "application/json"} if body is not None else {}
    c.request(method, path, data, headers)
    r = c.getresponse()
    out = json.loads(r.read().decode("utf-8"))
    c.close()
    return out


def _store(tmp_path):
    return ConnectionsStore(path=os.path.join(str(tmp_path), "connections.json"))


def test_connections_crud_over_http(tmp_path):
    mgr = cs.SessionManager()
    httpd, port = _serve(mgr, _store(tmp_path))
    try:
        assert _req(port, "GET", "/api/connections")["connections"] == []
        r = _req(port, "POST", "/api/connections",
                 {"name": "本地", "mode": "direct", "host": "127.0.0.1", "port": 2181})
        assert r["ok"] and len(r["connections"]) == 1
        assert _req(port, "GET", "/api/connections")["connections"][0]["name"] == "本地"
        r = _req(port, "POST", "/api/connections/delete", {"name": "本地"})
        assert r["connections"] == []
    finally:
        httpd.shutdown()


def test_meta_disconnected_and_bootstrap(tmp_path):
    mgr = cs.SessionManager()
    httpd, port = _serve(mgr, _store(tmp_path), autoconnect="QA")
    try:
        assert _req(port, "GET", "/meta") == {"connected": False}
        assert _req(port, "GET", "/api/bootstrap") == {"autoconnect": "QA"}
    finally:
        httpd.shutdown()


def test_readonly_gate_blocks_writes(tmp_path):
    mgr = cs.SessionManager()
    be = FakeBackend()
    mgr.active = {"backend": be, "name": "ro", "mode": "direct", "zk": "z", "read_only": True}
    mgr.state = "CONNECTED"
    httpd, port = _serve(mgr, _store(tmp_path))
    try:
        m = _req(port, "GET", "/meta")
        assert m["connected"] and m["read_only"] is True
        # 读: 放行
        assert _req(port, "GET", "/api/ls?path=/")["children"] == ["a", "b"]
        # 写: 拒绝,且 backend 未被调用
        assert "只读" in _req(port, "POST", "/api/create", {"path": "/x"})["error"]
        assert "只读" in _req(port, "POST", "/api/set", {"path": "/x", "data": "1"})["error"]
        assert "只读" in _req(port, "POST", "/api/delete", {"path": "/x"})["error"]
        assert be.calls == []
    finally:
        httpd.shutdown()


def test_writable_routes_reach_backend(tmp_path):
    mgr = cs.SessionManager()
    be = FakeBackend()
    mgr.active = {"backend": be, "name": "rw", "mode": "direct", "zk": "z", "read_only": False}
    mgr.state = "CONNECTED"
    httpd, port = _serve(mgr, _store(tmp_path))
    try:
        assert _req(port, "POST", "/api/create", {"path": "/x", "data": "d"})["ok"]
        assert _req(port, "POST", "/api/set", {"path": "/x", "data": "e"})["ok"]
        assert _req(port, "POST", "/api/delete", {"path": "/x", "recursive": True})["ok"]
        assert ("create", "/x", "d") in be.calls
        assert ("delete", "/x", True) in be.calls
    finally:
        httpd.shutdown()


def test_ls_when_not_connected(tmp_path):
    mgr = cs.SessionManager()
    httpd, port = _serve(mgr, _store(tmp_path))
    try:
        assert _req(port, "GET", "/api/ls?path=/")["error"] == "未连接"
    finally:
        httpd.shutdown()


def test_connect_direct_to_dead_port_errors(tmp_path):
    """真 KazooBackend 连一个没人监听的端口 -> 状态机走到 ERROR(不需 ZK 在跑)。"""
    mgr = cs.SessionManager()
    httpd, port = _serve(mgr, _store(tmp_path))
    try:
        r = _req(port, "POST", "/api/connect",
                 {"name": "dead", "mode": "direct", "host": "127.0.0.1", "port": 1})
        assert r["state"] == "CONNECTING"
        end = time.time() + 20
        state = None
        while time.time() < end:
            state = _req(port, "GET", "/api/connect/status")["state"]
            if state in ("ERROR", "CONNECTED"):
                break
            time.sleep(0.2)
        assert state == "ERROR"
    finally:
        httpd.shutdown()
