# -*- coding: utf-8 -*-
"""跳板机模式: 通过菜单跳板机的交互式 SSH 会话驱动远端 zkCli.sh。

为什么走交互式会话而不是端口转发:
  自研菜单跳板机常禁用 TCP 转发,但交互式 SSH 会话总是放行;
  宁盾令牌是动态码,只能人工输一次 —— 认证经 prompt_provider 把服务端
  每个提示原样转给用户(浏览器 / 终端),"密码->令牌"两段式天然兼容。

(普通 SSH 机允许转发,走 ssh_tunnel + KazooBackend;真正直连走 KazooBackend。)

命令取输出用"哨兵法":
  用 shell 变量拼接 marker(A=ZKV; echo ${A}START),命令行回显里出现的是
  字面 ${A}START,只有 shell 求值后的输出才是 ZKVSTART,扫描时不误命中回显。
"""
import re
import socket
import time

import ssh_auth
import zk_parser
from zk_backend import ZkBackend, ZkBackendError


class SSHRunnerError(ZkBackendError):
    pass


_END_RE = re.compile(r"ZKVEND:(-?\d+)")


class BastionBackend(ZkBackend):
    def __init__(self, bastion, target_ip, zk_addr, zkcli, provider, debug=False):
        self.bastion = bastion
        self.select = target_ip         # Opt> 菜单里输入的选择串(目标机 IP)
        self.zk_addr = zk_addr          # zkCli 连的地址,如 localhost:2181
        self.zkcli = zkcli              # zkCli.sh 路径或命令名
        self.provider = provider        # 认证输入来源(浏览器 / 终端)
        self.debug = debug
        self.transport = None
        self.chan = None

    # ---- 连接 / 认证 ----

    def connect(self):
        host = self.bastion["host"]
        port = int(self.bastion.get("port", 22))
        user = self.bastion["user"]
        t = ssh_auth.connect_transport(host, port, self.bastion.get("host_key_algorithms"))
        try:
            ssh_auth.authenticate(t, user, self.provider)
        except Exception:
            t.close()
            raise
        self.transport = t
        self._open_shell()
        self._navigate_menu()

    # ---- 菜单导航 ----

    def _open_shell(self):
        chan = self.transport.open_session(timeout=20)
        chan.get_pty()
        chan.invoke_shell()
        chan.settimeout(0.5)
        self.chan = chan

    def _drain(self, idle=0.8, max_wait=15.0):
        """读到连续 idle 秒无新数据、或超过 max_wait 为止,返回累计文本。"""
        buf = []
        start = time.time()
        last = time.time()
        while True:
            try:
                data = self.chan.recv(65536)
                if data:
                    buf.append(data.decode("utf-8", "replace"))
                    last = time.time()
            except socket.timeout:
                pass
            now = time.time()
            if now - last >= idle or now - start >= max_wait:
                break
        text = "".join(buf)
        if self.debug and text:
            print("[debug drain]\n%s\n[/debug]" % text[-1500:])
        return text

    def _navigate_menu(self):
        self._drain(idle=1.0, max_wait=15)          # 等 Opt> 菜单
        self.chan.send(self.select + "\n")          # 选目标机
        time.sleep(1.0)
        self._drain(idle=1.2, max_wait=25)          # 等登入目标机
        if not self._probe_ready():
            raise SSHRunnerError(
                "未能确认已登入目标机 shell。常见原因:菜单里 '%s' 不唯一,"
                "改用主机 ID;或用 --debug 看原始菜单输出。" % self.select)

    def _probe_ready(self, tries=3):
        # 用算术求值让输出 marker 与命令回显不同:命令显示 echo RDY_$((3+4)),
        # 只有 shell 求值后才出现 RDY_7,据此确认已在普通 shell。
        for _ in range(tries):
            self.chan.send("echo RDY_$((3+4))\n")
            out = self._drain(idle=0.6, max_wait=8)
            if "RDY_7" in out:
                return True
            time.sleep(0.5)
        return False

    # ---- 执行 zkCli ----

    def _run_cmd(self, shell_cmd, label, timeout=40):
        """哨兵包裹任意 shell 命令,返回 (exit_code, 两哨兵间的原始输出)。"""
        full = "A=ZKV; echo ${A}START; %s; echo ${A}END:$?\n" % shell_cmd
        self.chan.send(full)
        buf = ""
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                data = self.chan.recv(65536)
                if data:
                    buf += data.decode("utf-8", "replace")
            except socket.timeout:
                pass
            m = _END_RE.search(buf)
            if m and "ZKVSTART" in buf:
                si = buf.index("ZKVSTART") + len("ZKVSTART")
                ei = buf.index(m.group(0))
                body = buf[si:ei]
                if self.debug:
                    print("[debug %s]\n%s\n[/debug]" % (label, body))
                return int(m.group(1)), body
        raise SSHRunnerError(
            "命令输出超时(%s)。末尾原始内容:\n%s" % (label, buf[-1500:]))

    def _run_zk_raw(self, zk_cmd, timeout=40):
        # 2>&1 一并捕获 stderr:zkCli 的结果/报错可能走 stderr,丢了就看不见;
        # banner 噪声交给 zk_parser 过滤。
        shell_cmd = "%s -server %s %s 2>&1" % (self.zkcli, self.zk_addr, zk_cmd)
        return self._run_cmd(shell_cmd, "zk %r" % zk_cmd, timeout)

    def run_shell(self, shell_cmd, timeout=40):
        """跑任意 shell 命令(用于 --probe 发现环境),返回输出文本。"""
        _code, body = self._run_cmd("%s 2>&1" % shell_cmd, "sh %r" % shell_cmd, timeout)
        return body

    def ls(self, path):
        _code, body = self._run_zk_raw("ls %s" % _q(path))
        err = zk_parser.detect_error(body)
        if err:
            raise SSHRunnerError(err)
        return zk_parser.parse_ls(body)

    def get(self, path):
        _code, body = self._run_zk_raw("get %s" % _q(path))
        err = zk_parser.detect_error(body)
        if err:
            raise SSHRunnerError(err)
        return zk_parser.parse_get(body)

    def stat(self, path):
        # `get -s` 同时给数据 + stat;老版用 stat。这里只取 stat 块。
        _code, body = self._run_zk_raw("stat %s" % _q(path))
        err = zk_parser.detect_error(body)
        if err:
            raise SSHRunnerError(err)
        return zk_parser.parse_stat(body)

    # ---- 增 / 改 / 删 ----

    def create(self, path, data):
        # 持久节点;数据单引号转义,任意文本(含空格/换行/引号)都安全
        _code, body = self._run_zk_raw("create %s %s" % (_q(path), _q(data or "")))
        err = zk_parser.detect_error(body)
        if err:
            raise SSHRunnerError(err)
        return body.strip() or ("Created %s" % path)

    def set_data(self, path, data):
        _code, body = self._run_zk_raw("set %s %s" % (_q(path), _q(data or "")))
        err = zk_parser.detect_error(body)
        if err:
            raise SSHRunnerError(err)
        return body.strip() or "OK"

    def delete(self, path, recursive=False):
        if not recursive:
            _code, body = self._run_zk_raw("delete %s" % _q(path))
        else:
            # deleteall 是 ZK 3.5.3+;老版打印 usage 帮助 -> 回退 rmr
            _code, body = self._run_zk_raw("deleteall %s" % _q(path))
            if "ZooKeeper -server" in body or "rmr path" in body:
                _code, body = self._run_zk_raw("rmr %s" % _q(path))
        err = zk_parser.detect_error(body)
        if err:
            raise SSHRunnerError(err)
        return body.strip() or "OK"

    def close(self):
        try:
            if self.chan:
                self.chan.close()
            if self.transport:
                self.transport.close()
        except Exception:  # noqa: BLE001
            pass


def _q(path):
    """znode 路径基本只含安全字符,这里仍做最小转义防 shell 注入。"""
    return "'" + path.replace("'", "'\\''") + "'"
