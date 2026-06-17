# -*- coding: utf-8 -*-
"""SSH 连接 + 认证的共享逻辑,跳板机(ssh_runner)与普通隧道(ssh_tunnel)复用。

认证统一经 prompt_provider 取输入(密码 / 宁盾令牌):
  - keyboard-interactive: 服务端每个 prompt 原样转 provider.ask(支持多轮 2FA)
  - password:             包成单 prompt 走同一个 provider
这样认证逻辑与"输入从终端还是浏览器来"解耦 —— provider 的两个实现见
connection_session.py(BrowserPromptProvider / TerminalPromptProvider)。
"""
import socket

import paramiko


class SshAuthError(Exception):
    pass


def _prefer_algos(t, algos):
    """把老 host key 算法(如 ssh-rsa)前置,兼容老跳板机。失败无碍。"""
    if not algos:
        return
    try:
        opts = t.get_security_options()
        keys = list(opts.key_types)
        for a in reversed(algos):
            if a in keys:
                keys.remove(a)
            keys.insert(0, a)
        opts.key_types = tuple(keys)
    except Exception:  # noqa: BLE001
        pass


def connect_transport(host, port, host_key_algorithms=None, timeout=20):
    """建 socket + Transport + start_client,返回已启动的 Transport(未认证)。

    内网环境,不校验 host key(沿用工具原有约定)。
    """
    sock = socket.create_connection((host, int(port)), timeout=timeout)
    t = paramiko.Transport(sock)
    _prefer_algos(t, host_key_algorithms)
    t.start_client(timeout=timeout)
    t.set_keepalive(30)
    return t


def _load_key(key_file):
    """尽量识别私钥类型(Ed25519 / RSA / ECDSA / DSS)。"""
    last = None
    for cls in (paramiko.Ed25519Key, paramiko.RSAKey,
                paramiko.ECDSAKey, paramiko.DSSKey):
        try:
            return cls.from_private_key_file(key_file)
        except Exception as e:  # noqa: BLE001
            last = e
    raise SshAuthError("无法加载私钥 %s: %r" % (key_file, last))


def authenticate(t, user, provider, key_file=None, max_rounds=6):
    """对已 start_client 的 Transport 完成认证。

    顺序: 有 key_file 先试 publickey;否则 auth_none 探测可用方式,
    再 keyboard-interactive(经 provider) / password(经 provider),
    支持 PartialAuthentication 多轮(宁盾两段式)。
    """
    if key_file:
        try:
            t.auth_publickey(user, _load_key(key_file))
            return
        except paramiko.SSHException:
            pass  # key 不被接受 → 退到交互认证

    try:
        t.auth_none(user)
        return
    except paramiko.BadAuthenticationType as e:
        allowed = list(e.allowed_types)
    except paramiko.SSHException:
        allowed = ["keyboard-interactive", "password"]

    def kbd(title, instructions, prompt_list):
        return provider.ask(title, instructions, list(prompt_list))

    for _ in range(max_rounds):
        if "keyboard-interactive" in allowed:
            try:
                t.auth_interactive(user, kbd)
                return
            except paramiko.PartialAuthentication as e:
                allowed = list(e.allowed_types)
                continue
        elif "password" in allowed:
            try:
                pw = provider.ask(None, None, [("Password: ", False)])[0]
                t.auth_password(user, pw)
                return
            except paramiko.PartialAuthentication as e:
                allowed = list(e.allowed_types)
                continue
        else:
            raise SshAuthError("不支持的认证方式: %s" % allowed)
    raise SshAuthError("认证未完成(超过最大轮数)")
