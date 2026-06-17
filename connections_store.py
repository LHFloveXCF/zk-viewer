# -*- coding: utf-8 -*-
"""连接书签持久化: connections.json 的增删改查 + 首启从 config.yaml 迁移。

每个 bookmark 是个 dict,按 mode 带不同字段:
  direct : {name, mode, host, port, read_only}
  tunnel : {name, mode, ssh_host, ssh_port, ssh_user, key_file?, zk_host, zk_port, read_only}
  bastion: {name, mode, bastion_host, bastion_port, bastion_user, host_key_algorithms?,
            target_ip, zk_addr, zkcli, read_only}

🔒 绝不存密码 / 宁盾令牌 —— 那些每次连接由浏览器输入。
"""
import json
import os
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_PATH = os.path.join(HERE, "connections.json")


class ConnectionsStore:
    def __init__(self, path=DEFAULT_PATH):
        self.path = path

    def list(self):
        """返回 bookmark 列表(文件不存在 / 损坏 → 空列表)。"""
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError):
            return []
        return data if isinstance(data, list) else []

    def _write(self, conns):
        # 原子写: 同目录临时文件 + os.replace,避免半截文件
        fd, tmp = tempfile.mkstemp(dir=os.path.dirname(self.path), suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(conns, f, ensure_ascii=False, indent=2)
            os.replace(tmp, self.path)
        except Exception:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise

    def upsert(self, conn):
        """按 name 新增或覆盖(= 编辑),返回最新列表。"""
        name = conn.get("name")
        if not name:
            raise ValueError("连接缺少 name")
        conns = self.list()
        for i, c in enumerate(conns):
            if c.get("name") == name:
                conns[i] = conn
                break
        else:
            conns.append(conn)
        self._write(conns)
        return conns

    def delete(self, name):
        """按 name 删除,返回最新列表。"""
        conns = [c for c in self.list() if c.get("name") != name]
        self._write(conns)
        return conns

    def get(self, name):
        for c in self.list():
            if c.get("name") == name:
                return c
        return None


def migrate_from_config(cfg, store):
    """connections.json 不存在时,把 config.yaml 的 servers 转成 bastion 书签。

    一次性: 已存在则不动。合并 bastion + defaults + servers.<name>。
    """
    if os.path.exists(store.path):
        return store.list()

    bastion = cfg.get("bastion", {}) or {}
    defaults = cfg.get("defaults", {}) or {}
    servers = cfg.get("servers", {}) or {}

    conns = []
    for name, srv in servers.items():
        srv = srv or {}
        select = srv.get("select")
        if not select:
            continue
        conns.append({
            "name": name,
            "mode": "bastion",
            "bastion_host": bastion.get("host", ""),
            "bastion_port": int(bastion.get("port", 22)),
            "bastion_user": bastion.get("user", ""),
            "host_key_algorithms": bastion.get("host_key_algorithms") or [],
            "target_ip": select,
            "zk_addr": srv.get("zk_addr") or defaults.get("zk_addr", "localhost:2181"),
            "zkcli": srv.get("zkcli") or defaults.get("zkcli", "zkCli.sh"),
            "read_only": False,
        })
    store._write(conns)
    return conns
