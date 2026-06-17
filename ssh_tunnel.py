# -*- coding: utf-8 -*-
"""SSH 本地端口转发(普通隧道模式用)。

普通 SSH 机允许 TCP 转发(区别于禁转发的菜单跳板机),所以可以:
  本地 127.0.0.1:随机端口  --SSH 加密--> 远端 zk_host:zk_port
然后让 kazoo 连本地端口,等价于直连远端 ZK。

标准 paramiko 转发(参考其 demos/forward.py): 本地 socketserver 收连接,
每个连接经 transport 开一条 direct-tcpip 通道到远端,双向 pump 字节。
"""
import select
import socket
import socketserver
import threading

import ssh_auth


class _Handler(socketserver.BaseRequestHandler):
    # 由 SshTunnel 注入: transport / remote_host / remote_port
    def handle(self):
        try:
            chan = self.server.transport.open_channel(
                "direct-tcpip",
                (self.server.remote_host, self.server.remote_port),
                self.request.getpeername(),
            )
        except Exception:  # noqa: BLE001
            return
        if chan is None:
            return
        sock = self.request
        try:
            while True:
                r, _, _ = select.select([sock, chan], [], [])
                if sock in r:
                    data = sock.recv(16384)
                    if not data:
                        break
                    chan.sendall(data)
                if chan in r:
                    data = chan.recv(16384)
                    if not data:
                        break
                    sock.sendall(data)
        except (OSError, EOFError):
            pass
        finally:
            try:
                chan.close()
            except Exception:  # noqa: BLE001
                pass


class _ForwardServer(socketserver.ThreadingTCPServer):
    daemon_threads = True
    allow_reuse_address = True


class SshTunnel:
    def __init__(self, ssh_host, ssh_port, ssh_user, key_file,
                 remote_host, remote_port, provider, timeout=20):
        self.transport = ssh_auth.connect_transport(ssh_host, ssh_port, timeout=timeout)
        try:
            ssh_auth.authenticate(self.transport, ssh_user, provider, key_file=key_file)
        except Exception:
            self.transport.close()
            raise

        self._server = _ForwardServer(("127.0.0.1", 0), _Handler)
        self._server.transport = self.transport
        self._server.remote_host = remote_host
        self._server.remote_port = int(remote_port)
        self.local_port = self._server.server_address[1]

        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()

    def close(self):
        try:
            self._server.shutdown()
            self._server.server_close()
        except Exception:  # noqa: BLE001
            pass
        try:
            self.transport.close()
        except Exception:  # noqa: BLE001
            pass
