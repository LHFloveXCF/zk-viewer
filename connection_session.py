# -*- coding: utf-8 -*-
"""连接会话状态机 + 认证 prompt 中继。

UI 驱动连接的核心: 点"连接"后 connect 在后台线程跑(可能要多轮 2FA 输入),
HTTP handler 永不阻塞(只读写会话状态秒回),所以单线程 HTTPServer 仍安全。

  浏览器 POST /api/connect ──> start_connect() 开后台线程 _do_connect()
        _do_connect 里 SSH 认证回调 ──> provider.ask(prompts) ──阻塞──┐
  浏览器轮询 GET /api/connect/status 看到 AWAITING_PROMPT + prompts    │
  浏览器 POST /api/connect/respond ──> submit_response() set Event ────┘ 解阻塞
  认证完成 ──> CONNECTED(装载 backend) 或 ERROR

prompt_provider 抽象把"认证逻辑"与"输入从浏览器还是终端来"解耦:
  BrowserPromptProvider  —— 默认,经状态机阻塞等浏览器回传
  TerminalPromptProvider —— 仅 zkview --probe 诊断用(input/getpass)
"""
import abc
import getpass
import threading

from zk_backend import KazooBackend, ZkBackendError


# ---- prompt provider ----

class PromptProvider(abc.ABC):
    @abc.abstractmethod
    def ask(self, title, instructions, prompts):
        """prompts: [(prompt_text, echo_bool)] -> [answer_str]。echo=False 为密码。"""


class TerminalPromptProvider(PromptProvider):
    def ask(self, title, instructions, prompts):
        if title:
            print(title.strip())
        if instructions:
            print(instructions.strip())
        out = []
        for prompt, echo in prompts:
            out.append(input(prompt) if echo else getpass.getpass(prompt))
        return out


class BrowserPromptProvider(PromptProvider):
    def __init__(self, manager, gen):
        self._mgr = manager
        self._gen = gen          # 绑定本次连接尝试的代际,过期则放弃

    def ask(self, title, instructions, prompts):
        return self._mgr._ask(self._gen, title, instructions, prompts)


# ---- backend 工厂 ----

def build_backend(params, provider):
    """按 mode 建 backend,返回 (backend, meta)。meta: {name, mode, zk, read_only}。"""
    mode = params.get("mode")
    name = params.get("name") or "(临时)"
    read_only = bool(params.get("read_only"))

    if mode == "direct":
        host = params["host"]
        port = int(params["port"])
        hosts = "%s:%s" % (host, port)
        be = KazooBackend(hosts)
        return be, {"name": name, "mode": mode, "zk": hosts, "read_only": read_only}

    if mode == "tunnel":
        from ssh_tunnel import SshTunnel
        tunnel = SshTunnel(
            params["ssh_host"], int(params.get("ssh_port", 22)), params["ssh_user"],
            params.get("key_file") or None,
            params["zk_host"], int(params["zk_port"]), provider,
        )
        try:
            be = KazooBackend("127.0.0.1:%d" % tunnel.local_port, tunnel=tunnel)
        except Exception:
            tunnel.close()
            raise
        zk = "%s:%s (隧道 via %s)" % (params["zk_host"], params["zk_port"], params["ssh_host"])
        return be, {"name": name, "mode": mode, "zk": zk, "read_only": read_only}

    if mode == "bastion":
        from ssh_runner import BastionBackend
        bastion = {
            "host": params["bastion_host"],
            "port": int(params.get("bastion_port", 22)),
            "user": params["bastion_user"],
            "host_key_algorithms": params.get("host_key_algorithms") or [],
        }
        be = BastionBackend(bastion, params["target_ip"],
                            params.get("zk_addr", "localhost:2181"),
                            params.get("zkcli", "zkCli.sh"), provider)
        be.connect()
        zk = "%s (跳板 %s)" % (be.zk_addr, params["target_ip"])
        return be, {"name": name, "mode": mode, "zk": zk, "read_only": read_only}

    raise ZkBackendError("未知连接模式: %r" % mode)


# ---- 会话状态机 ----

class SessionManager:
    PROMPT_TIMEOUT = 180

    def __init__(self):
        self._lock = threading.Lock()
        self.state = "IDLE"            # IDLE/CONNECTING/AWAITING_PROMPT/CONNECTED/ERROR
        self.error = None
        self.prompt_req = None         # {title, instructions, prompts:[{prompt,echo}]}
        self._resp_event = None
        self._resp = None
        self.active = None             # {backend, name, mode, zk, read_only}
        self._thread = None
        self._gen = 0                  # 连接尝试代际: disconnect/重连递增使旧线程作废

    # ---- 对外: 连接生命周期 ----

    def start_connect(self, params):
        with self._lock:
            if self.state in ("CONNECTING", "AWAITING_PROMPT"):
                return {"state": self.state, "error": "已有连接进行中"}
            self._close_active_locked()
            self._gen += 1
            gen = self._gen
            self.state = "CONNECTING"
            self.error = None
            self.prompt_req = None
            self._resp_event = None
            self._resp = None
        try:
            t = threading.Thread(
                target=self._do_connect, args=(params, gen), daemon=True)
            t.start()
        except Exception as e:  # noqa: BLE001 —— 线程起不来要回滚,否则永卡 CONNECTING
            with self._lock:
                if self._gen == gen:
                    self.state = "ERROR"
                    self.error = "无法启动连接线程: %r" % e
            return {"state": "ERROR", "error": "无法启动连接线程"}
        self._thread = t
        return {"state": "CONNECTING"}

    def _do_connect(self, params, gen):
        provider = BrowserPromptProvider(self, gen)
        try:
            backend, meta = build_backend(params, provider)
        except Exception as e:  # noqa: BLE001
            with self._lock:
                if self._gen != gen:
                    return  # 本次尝试已被 disconnect / 新连接取代,丢弃结果
                self.active = None
                self.state = "ERROR"
                self.error = str(e) if isinstance(e, ZkBackendError) else ("连接异常: %r" % e)
                self.prompt_req = None
                self._resp_event = None
            return
        with self._lock:
            if self._gen != gen:
                stale = backend            # 已被取代: 锁外 close,避免泄漏
            else:
                self.active = {"backend": backend, **meta}
                self.state = "CONNECTED"
                self.prompt_req = None
                self._resp_event = None
                stale = None
        if stale is not None:
            try:
                stale.close()
            except Exception:  # noqa: BLE001
                pass

    def disconnect(self):
        with self._lock:
            self._gen += 1                 # 使进行中的尝试作废
            ev = self._resp_event
            self._close_active_locked()
            self.state = "IDLE"
            self.error = None
            self.prompt_req = None
            self._resp_event = None
            self._resp = None
        if ev is not None:
            ev.set()                       # 唤醒阻塞的 _ask(它会因代际变更而放弃)
        return {"ok": True}

    # ---- 认证中继(后台线程调 _ask;HTTP 线程调 submit_response)----

    def _ask(self, gen, title, instructions, prompts):
        ev = threading.Event()
        with self._lock:
            if self._gen != gen:
                raise ZkBackendError("连接已取消")
            self.prompt_req = {
                "title": title or "",
                "instructions": instructions or "",
                "prompts": [{"prompt": p, "echo": bool(e)} for p, e in prompts],
            }
            self._resp_event = ev
            self._resp = None
            self.state = "AWAITING_PROMPT"
        got = ev.wait(timeout=self.PROMPT_TIMEOUT)
        with self._lock:
            if self._gen != gen:           # 期间被 disconnect / 新连接取代
                self.prompt_req = None
                self._resp_event = None
                raise ZkBackendError("连接已取消")
            answers = self._resp
            self._resp = None
            self.prompt_req = None
            self._resp_event = None
            # got=False 但 answers 已填 = 与 submit 的窄竞态,仍采用答案
            if not got and answers is None:
                raise ZkBackendError("等待认证输入超时")
            self.state = "CONNECTING"
        return list(answers or [])

    def submit_response(self, answers):
        with self._lock:
            if self.state != "AWAITING_PROMPT" or not self._resp_event:
                return {"state": self.state, "error": "当前不在等待输入"}
            self._resp = list(answers)
            ev = self._resp_event
        ev.set()
        return {"state": "CONNECTING"}

    # ---- 查询 ----

    def status(self):
        with self._lock:
            out = {"state": self.state}
            if self.state == "AWAITING_PROMPT" and self.prompt_req:
                out.update(self.prompt_req)
            if self.state == "ERROR":
                out["error"] = self.error
            return out

    def meta(self):
        with self._lock:
            if self.active and self.state == "CONNECTED":
                return {"connected": True, "name": self.active["name"],
                        "mode": self.active["mode"], "zk": self.active["zk"],
                        "read_only": bool(self.active["read_only"])}
            return {"connected": False}

    def backend(self):
        with self._lock:
            if self.active and self.state == "CONNECTED":
                return self.active["backend"]
            return None

    def is_read_only(self):
        with self._lock:
            return bool(self.active and self.active.get("read_only"))

    # ---- 内部 ----

    def _close_active_locked(self):
        if self.active and self.active.get("backend"):
            try:
                self.active["backend"].close()
            except Exception:  # noqa: BLE001
                pass
        self.active = None
