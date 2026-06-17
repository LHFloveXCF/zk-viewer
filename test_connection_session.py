# -*- coding: utf-8 -*-
"""SessionManager 状态机测试。

用一个会触发认证 prompt 的假 backend 工厂(monkeypatch build_backend),
验证 CONNECTING -> AWAITING_PROMPT -> submit -> CONNECTED 全链路 + 超时 + read_only。
"""
import time

import connection_session as cs


def _wait_state(mgr, state, timeout=3.0):
    end = time.time() + timeout
    while time.time() < end:
        if mgr.status()["state"] == state:
            return True
        time.sleep(0.02)
    return False


class _FakeBackend:
    def __init__(self):
        self.closed = False

    def close(self):
        self.closed = True


def test_connect_with_prompt_relay(monkeypatch):
    captured = {}

    def fake_build(params, provider):
        # 模拟 SSH 认证: 向 provider 要密码 + 令牌
        ans = provider.ask("登录", "请输入", [("Password: ", False), ("Token: ", False)])
        captured["answers"] = ans
        return _FakeBackend(), {"name": params["name"], "mode": "bastion",
                                "zk": "z", "read_only": params.get("read_only", False)}

    monkeypatch.setattr(cs, "build_backend", fake_build)
    mgr = cs.SessionManager()

    mgr.start_connect({"name": "QA", "mode": "bastion", "read_only": True})
    assert _wait_state(mgr, "AWAITING_PROMPT"), "应进入等待输入"

    st = mgr.status()
    assert st["title"] == "登录"
    assert [p["prompt"] for p in st["prompts"]] == ["Password: ", "Token: "]
    assert st["prompts"][0]["echo"] is False

    mgr.submit_response(["pw", "123456"])
    assert _wait_state(mgr, "CONNECTED"), "提交后应连上"
    assert captured["answers"] == ["pw", "123456"]

    m = mgr.meta()
    assert m["connected"] is True and m["read_only"] is True
    assert mgr.is_read_only() is True
    assert mgr.backend() is not None


def test_connect_error(monkeypatch):
    def fake_build(params, provider):
        raise cs.ZkBackendError("连接 ZK 失败")

    monkeypatch.setattr(cs, "build_backend", fake_build)
    mgr = cs.SessionManager()
    mgr.start_connect({"name": "x", "mode": "direct"})
    assert _wait_state(mgr, "ERROR")
    assert mgr.status()["error"] == "连接 ZK 失败"
    assert mgr.meta()["connected"] is False


def test_prompt_timeout(monkeypatch):
    monkeypatch.setattr(cs.SessionManager, "PROMPT_TIMEOUT", 0.2)

    def fake_build(params, provider):
        provider.ask(None, None, [("Password: ", False)])  # 无人 submit -> 超时
        return _FakeBackend(), {"name": "x", "mode": "direct", "zk": "z", "read_only": False}

    monkeypatch.setattr(cs, "build_backend", fake_build)
    mgr = cs.SessionManager()
    mgr.start_connect({"name": "x", "mode": "direct"})
    assert _wait_state(mgr, "ERROR", timeout=3.0)
    assert "超时" in mgr.status()["error"]


def test_disconnect_closes_backend(monkeypatch):
    be = _FakeBackend()

    def fake_build(params, provider):
        return be, {"name": "x", "mode": "direct", "zk": "z", "read_only": False}

    monkeypatch.setattr(cs, "build_backend", fake_build)
    mgr = cs.SessionManager()
    mgr.start_connect({"name": "x", "mode": "direct"})
    assert _wait_state(mgr, "CONNECTED")
    mgr.disconnect()
    assert be.closed is True
    assert mgr.status()["state"] == "IDLE"
    assert mgr.backend() is None


def test_disconnect_during_prompt_not_clobbered(monkeypatch):
    """AWAITING_PROMPT 时 disconnect: 唤醒后台线程,状态稳定停在 IDLE,不被翻回 ERROR。"""
    be = _FakeBackend()

    def fake_build(params, provider):
        provider.ask(None, None, [("Password: ", False)])  # 阻塞等输入
        return be, {"name": "x", "mode": "direct", "zk": "z", "read_only": False}

    monkeypatch.setattr(cs, "build_backend", fake_build)
    mgr = cs.SessionManager()
    mgr.start_connect({"name": "x", "mode": "direct"})
    assert _wait_state(mgr, "AWAITING_PROMPT")
    mgr.disconnect()
    time.sleep(0.3)                       # 给后台线程醒来 + 走 except 的时间
    assert mgr.status()["state"] == "IDLE"   # 没被旧线程翻成 ERROR
    assert mgr.backend() is None


def test_reject_concurrent_connect(monkeypatch):
    def fake_build(params, provider):
        provider.ask(None, None, [("Password: ", False)])
        return _FakeBackend(), {"name": "x", "mode": "direct", "zk": "z", "read_only": False}

    monkeypatch.setattr(cs, "build_backend", fake_build)
    mgr = cs.SessionManager()
    mgr.start_connect({"name": "x", "mode": "direct"})
    assert _wait_state(mgr, "AWAITING_PROMPT")
    r = mgr.start_connect({"name": "y", "mode": "direct"})   # 已在进行中
    assert "进行中" in r.get("error", "")
