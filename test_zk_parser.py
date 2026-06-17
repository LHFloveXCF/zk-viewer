# -*- coding: utf-8 -*-
"""zk_parser 单测。用抓到的真实 zkCli 输出补样例,这里是常见版本的代表样本。

跑: python -m unittest test_zk_parser
"""
import unittest

import zk_parser as P

LS_CLEAN = "[zookeeper, config, brokers]"

LS_NOISY = """Connecting to localhost:2181
Welcome to ZooKeeper!
JLine support is disabled
WATCHER::
WatchedEvent state:SyncConnected type:None path:null
[zookeeper, brokers, admin]
"""

LS_EMPTY = """WatchedEvent state:SyncConnected type:None path:null
[]
"""

GET_NEW = """WatchedEvent state:SyncConnected type:None path:null
my-data-value
"""

GET_OLD_WITH_STAT = """WatchedEvent state:SyncConnected type:None path:null
my-data-value
cZxid = 0x100000002
ctime = Mon Jun 01 12:00:00 CST 2026
mZxid = 0x100000002
mtime = Mon Jun 01 12:00:00 CST 2026
dataVersion = 1
numChildren = 3
"""

STAT_OUT = """WatchedEvent state:SyncConnected type:None path:null
cZxid = 0x2
ctime = Thu Jan 01 08:00:00 CST 1970
numChildren = 0
"""

ERR_NO_NODE = """WatchedEvent state:SyncConnected type:None path:null
Node does not exist: /nope
"""


class TestLs(unittest.TestCase):
    def test_clean(self):
        self.assertEqual(P.parse_ls(LS_CLEAN), ["zookeeper", "config", "brokers"])

    def test_noisy(self):
        self.assertEqual(P.parse_ls(LS_NOISY), ["zookeeper", "brokers", "admin"])

    def test_empty(self):
        self.assertEqual(P.parse_ls(LS_EMPTY), [])


class TestGet(unittest.TestCase):
    def test_new(self):
        self.assertEqual(P.parse_get(GET_NEW), "my-data-value")

    def test_old_with_stat(self):
        self.assertEqual(P.parse_get(GET_OLD_WITH_STAT), "my-data-value")


class TestStat(unittest.TestCase):
    def test_fields(self):
        s = P.parse_stat(STAT_OUT)
        self.assertEqual(s["cZxid"], "0x2")
        self.assertEqual(s["numChildren"], "0")


class TestError(unittest.TestCase):
    def test_no_node(self):
        self.assertEqual(P.detect_error(ERR_NO_NODE), "Node does not exist: /nope")

    def test_no_error(self):
        self.assertIsNone(P.detect_error(LS_CLEAN))

    def test_already_exists(self):
        body = "Node already exists: /foo"
        self.assertEqual(P.detect_error(body), "Node already exists: /foo")

    def test_not_empty(self):
        body = "Node not empty: /foo"
        self.assertEqual(P.detect_error(body), "Node not empty: /foo")


if __name__ == "__main__":
    unittest.main()
