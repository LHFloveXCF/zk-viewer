# -*- coding: utf-8 -*-
"""KazooBackend._map_stat 的纯函数测试(不需真连 ZK,用假 ZnodeStat)。"""
from types import SimpleNamespace

import zk_backend


def _fake_stat():
    # 字段名对齐 kazoo.protocol.states.ZnodeStat
    return SimpleNamespace(
        czxid=4294967298,        # 0x100000002
        mzxid=4294967299,        # 0x100000003
        pzxid=4294967300,        # 0x100000004
        ctime=1717209600000,
        mtime=1717209660000,
        version=7,
        cversion=3,
        aversion=1,
        ephemeralOwner=0,
        dataLength=12,
        numChildren=2,
    )


def test_map_stat_keys_match_zkcli():
    out = zk_backend._map_stat(_fake_stat())
    assert set(out) == {
        "cZxid", "ctime", "mZxid", "mtime", "pZxid",
        "cversion", "dataVersion", "aclVersion",
        "ephemeralOwner", "dataLength", "numChildren",
    }


def test_map_stat_zxids_are_hex():
    out = zk_backend._map_stat(_fake_stat())
    assert out["cZxid"] == "0x100000002"
    assert out["mZxid"] == "0x100000003"
    assert out["pZxid"] == "0x100000004"
    assert out["ephemeralOwner"] == "0x0"


def test_map_stat_times_are_epoch_ms_int():
    out = zk_backend._map_stat(_fake_stat())
    assert out["ctime"] == 1717209600000
    assert out["mtime"] == 1717209660000
    assert isinstance(out["ctime"], int)


def test_map_stat_version_renames():
    out = zk_backend._map_stat(_fake_stat())
    assert out["dataVersion"] == 7      # kazoo .version
    assert out["aclVersion"] == 1       # kazoo .aversion
    assert out["cversion"] == 3
    assert out["dataLength"] == 12
    assert out["numChildren"] == 2
