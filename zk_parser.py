# -*- coding: utf-8 -*-
"""解析 zkCli.sh 的文本输出 -> 结构化数据。

这是整个工具最容易随 ZooKeeper 版本变化而出错的部分,
所以全部写成纯函数,用 test_zk_parser.py 拿真实输出做样例覆盖。
zkCli 的 banner / 日志噪声混在输出里,这里负责剥离。
"""
import re

# zkCli 启动时混进输出的 banner / 日志行前缀,解析时丢弃
BANNER_PREFIXES = (
    "Connecting to",
    "Welcome to ZooKeeper",
    "JLine support",
    "WATCHER::",
    "WatchedEvent",
    "[zk:",
    "log4j:",
    "SLF4J:",
    "Picked up",            # JAVA_TOOL_OPTIONS 提示
    "ZooKeeper -server",    # usage 残留
)

# stat 字段行,形如 "cZxid = 0x0"
_STAT_LINE = re.compile(r"^\s*([a-zA-Z][a-zA-Z]+)\s*=\s*(.*)$")

# 常见错误标志
_ERROR_MARKERS = (
    "Node does not exist",
    "KeeperErrorCode",
    "Authentication is not valid",
    "Connection refused",
    "Unable to connect",
    "command not found",
    "No such file or directory",
    "JAVA_HOME is not set",
    "Exception in thread",
    "Node already exists",
    "Node not empty",
)


def detect_error(body):
    """返回错误文本(若有),否则 None。"""
    for line in body.splitlines():
        s = line.strip()
        for mark in _ERROR_MARKERS:
            if mark in s:
                return s
    return None


def _strip_banner(body):
    """去掉空行和已知 banner/日志行,返回剩余行(保留原始内容,仅去尾部 \\r)。"""
    out = []
    for line in body.splitlines():
        s = line.strip()
        if not s:
            continue
        if any(s.startswith(p) for p in BANNER_PREFIXES):
            continue
        out.append(line.rstrip("\r"))
    return out


def parse_ls(body):
    """解析 `ls /path` 输出 -> 子节点名列表。

    zkCli 结果是一行形如 `[a, b, c]`。取最后一个匹配的方括号行,
    避免 banner 里可能出现的方括号干扰。空目录返回 []。
    """
    for line in reversed(body.splitlines()):
        s = line.strip()
        if s.startswith("[") and s.endswith("]"):
            inner = s[1:-1].strip()
            if not inner:
                return []
            return [c.strip() for c in inner.split(",") if c.strip()]
    return []


def parse_get(body):
    """解析 `get /path` 输出 -> 节点数据(字符串)。

    新版 zkCli 只打印数据;老版数据后面跟 stat 块(cZxid = ... 等)。
    策略:剥 banner 后,从头收集行,遇到第一处 stat 字段行就停。
    """
    lines = _strip_banner(body)
    data_lines = []
    for line in lines:
        if _STAT_LINE.match(line):
            break
        data_lines.append(line)
    return "\n".join(data_lines).strip()


def parse_stat(body):
    """解析 stat 块 -> {字段: 值} 字典。`get -s` / `stat` 都适用。"""
    result = {}
    for line in _strip_banner(body):
        m = _STAT_LINE.match(line)
        if m:
            result[m.group(1)] = m.group(2).strip()
    return result
