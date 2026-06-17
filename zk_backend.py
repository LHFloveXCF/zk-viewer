# -*- coding: utf-8 -*-
"""ZooKeeper 数据访问的统一抽象 + kazoo 原生实现。

三种连接模式(直连 / SSH 隧道 / 跳板机)都实现同一个 ZkBackend 接口,
server.py 只面向接口,不关心底层是 kazoo 原生协议还是 zkCli-over-SSH。

  - 直连 / 隧道: KazooBackend(本文件) —— 走原生 ZK 协议,快、无文本解析脆弱性
  - 跳板机:     BastionBackend(ssh_runner.py) —— 跳板机禁端口转发,只能远程跑 zkCli

kazoo 用惰性 import: 这样仅跳板机的用户即使没装 kazoo,import zk_backend
(为拿 ZkBackendError) 也不报错;只有真正 new KazooBackend 时才需要 kazoo。
"""
import abc


class ZkBackendError(Exception):
    """所有 backend 对外抛的统一错误类型,server 统一捕获转 {"error": str}。"""
    pass


class ZkBackend(abc.ABC):
    @abc.abstractmethod
    def ls(self, path):
        """返回子节点名列表 list[str]。"""

    @abc.abstractmethod
    def get(self, path):
        """返回节点数据字符串。"""

    @abc.abstractmethod
    def stat(self, path):
        """返回 stat 字典(key 对齐 zkCli: cZxid/ctime/mZxid/... 见 _map_stat)。"""

    @abc.abstractmethod
    def create(self, path, data):
        """创建持久节点,返回提示文本。"""

    @abc.abstractmethod
    def set_data(self, path, data):
        """写节点数据,返回提示文本。"""

    @abc.abstractmethod
    def delete(self, path, recursive=False):
        """删节点(可递归),返回提示文本。"""

    @abc.abstractmethod
    def close(self):
        """释放连接资源。"""


def _map_stat(st):
    """kazoo ZnodeStat -> 与 zkCli stat 同名 key 的字典。

    前端 showDetail 对 ctime/mtime 调 fmtMs(parseInt+Date),其余原样显示,
    所以这里 key 必须与 zkCli 一致;zxid / ephemeralOwner 用 zkCli 的十六进制写法,
    ctime/mtime 给 epoch ms 整数让前端格式化成本地时间。
    """
    return {
        "cZxid": "0x%x" % st.czxid,
        "ctime": st.ctime,
        "mZxid": "0x%x" % st.mzxid,
        "mtime": st.mtime,
        "pZxid": "0x%x" % st.pzxid,
        "cversion": st.cversion,
        "dataVersion": st.version,
        "aclVersion": st.aversion,
        "ephemeralOwner": "0x%x" % st.ephemeralOwner,
        "dataLength": st.dataLength,
        "numChildren": st.numChildren,
    }


class KazooBackend(ZkBackend):
    """原生 ZK 协议(直连 / 隧道经本地转发后连 127.0.0.1:本地端口)。"""

    def __init__(self, hosts, timeout=10, tunnel=None):
        from kazoo.client import KazooClient  # 惰性: 仅本类需要 kazoo
        self._tunnel = tunnel                  # 隧道模式: close() 时一并拆掉
        self._client = KazooClient(hosts=hosts, timeout=timeout, read_only=False)
        try:
            self._client.start(timeout=timeout)
        except Exception as e:  # noqa: BLE001
            self._safe_tunnel_close()
            raise ZkBackendError("连接 ZK 失败(%s): %r" % (hosts, e))

    # ---- 错误归一 ----

    @staticmethod
    def _wrap(e):
        from kazoo.exceptions import (
            NoNodeError, NodeExistsError, NotEmptyError, NoAuthError,
        )
        if isinstance(e, NoNodeError):
            return ZkBackendError("Node does not exist")
        if isinstance(e, NodeExistsError):
            return ZkBackendError("Node already exists")
        if isinstance(e, NotEmptyError):
            return ZkBackendError("Node not empty")
        if isinstance(e, NoAuthError):
            return ZkBackendError("Authentication is not valid")
        return ZkBackendError("%s: %r" % (type(e).__name__, e))

    # ---- 读 ----

    def ls(self, path):
        try:
            return list(self._client.get_children(path))
        except Exception as e:  # noqa: BLE001
            raise self._wrap(e)

    def get(self, path):
        try:
            data, _stat = self._client.get(path)
        except Exception as e:  # noqa: BLE001
            raise self._wrap(e)
        if data is None:
            return ""
        return data.decode("utf-8", "replace")

    def stat(self, path):
        try:
            st = self._client.exists(path)
        except Exception as e:  # noqa: BLE001
            raise self._wrap(e)
        if st is None:
            raise ZkBackendError("Node does not exist")
        return _map_stat(st)

    # ---- 增 / 改 / 删 ----

    def create(self, path, data):
        try:
            self._client.create(path, (data or "").encode("utf-8"), makepath=False)
        except Exception as e:  # noqa: BLE001
            raise self._wrap(e)
        return "Created %s" % path

    def set_data(self, path, data):
        try:
            self._client.set(path, (data or "").encode("utf-8"))
        except Exception as e:  # noqa: BLE001
            raise self._wrap(e)
        return "OK"

    def delete(self, path, recursive=False):
        try:
            self._client.delete(path, recursive=bool(recursive))
        except Exception as e:  # noqa: BLE001
            raise self._wrap(e)
        return "OK"

    # ---- 资源 ----

    def _safe_tunnel_close(self):
        if self._tunnel is not None:
            try:
                self._tunnel.close()
            except Exception:  # noqa: BLE001
                pass

    def close(self):
        try:
            self._client.stop()
            self._client.close()
        except Exception:  # noqa: BLE001
            pass
        self._safe_tunnel_close()
