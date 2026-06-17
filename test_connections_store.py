# -*- coding: utf-8 -*-
"""connections_store CRUD + 首启迁移测试(全用 tmp 路径,不碰真文件)。"""
import os

from connections_store import ConnectionsStore, migrate_from_config


def _store(tmp_path):
    return ConnectionsStore(path=os.path.join(str(tmp_path), "connections.json"))


def test_list_empty_when_missing(tmp_path):
    assert _store(tmp_path).list() == []


def test_upsert_add_then_overwrite(tmp_path):
    s = _store(tmp_path)
    s.upsert({"name": "a", "mode": "direct", "host": "h", "port": 2181, "read_only": False})
    assert len(s.list()) == 1
    s.upsert({"name": "a", "mode": "direct", "host": "h2", "port": 2182, "read_only": True})
    conns = s.list()
    assert len(conns) == 1                     # 覆盖,不是新增
    assert conns[0]["host"] == "h2"
    assert conns[0]["read_only"] is True


def test_upsert_requires_name(tmp_path):
    s = _store(tmp_path)
    try:
        s.upsert({"mode": "direct"})
        assert False, "应抛 ValueError"
    except ValueError:
        pass


def test_delete(tmp_path):
    s = _store(tmp_path)
    s.upsert({"name": "a", "mode": "direct"})
    s.upsert({"name": "b", "mode": "direct"})
    s.delete("a")
    names = [c["name"] for c in s.list()]
    assert names == ["b"]


def test_get(tmp_path):
    s = _store(tmp_path)
    s.upsert({"name": "x", "mode": "direct", "host": "h"})
    assert s.get("x")["host"] == "h"
    assert s.get("nope") is None


def test_migrate_from_config(tmp_path):
    s = _store(tmp_path)
    cfg = {
        "bastion": {"host": "bastion.example.com", "port": 2222, "user": "u",
                    "host_key_algorithms": ["ssh-rsa"]},
        "defaults": {"zk_addr": "localhost:2181", "zkcli": "/app/zkCli.sh"},
        "servers": {"QA": {"select": "10.0.0.5"},
                    "dev": {"select": "10.0.0.1", "zk_addr": "localhost:2182"}},
    }
    conns = migrate_from_config(cfg, s)
    assert len(conns) == 2
    qa = s.get("QA")
    assert qa["mode"] == "bastion"
    assert qa["bastion_host"] == "bastion.example.com"
    assert qa["bastion_port"] == 2222
    assert qa["target_ip"] == "10.0.0.5"
    assert qa["zk_addr"] == "localhost:2181"
    assert qa["zkcli"] == "/app/zkCli.sh"
    assert qa["host_key_algorithms"] == ["ssh-rsa"]
    assert qa["read_only"] is False
    assert s.get("dev")["zk_addr"] == "localhost:2182"   # server 覆盖 default


def test_migrate_idempotent(tmp_path):
    s = _store(tmp_path)
    s.upsert({"name": "existing", "mode": "direct"})
    cfg = {"servers": {"QA": {"select": "1.2.3.4"}}}
    conns = migrate_from_config(cfg, s)    # 文件已存在 → 不迁移
    assert [c["name"] for c in conns] == ["existing"]
