# -*- coding: utf-8 -*-
"""入口: 起本地 Web(不预先连接) -> 开浏览器 -> UI 里建/选连接。

用法:
  python zkview.py                       # 打开连接管理界面,UI 里选/建连接
  python zkview.py --server QA           # 自动连书签 QA(认证仍在浏览器输)
  python zkview.py --select 10.0.0.5 --zk localhost:2181        # 临时跳板连接,自动连
  python zkview.py --server QA --probe   # 终端同步连一次跑环境发现命令(定位 zkCli),不起 Web

连接模式由 UI 表单选择:
  直连(direct) / SSH 普通隧道(tunnel) / 跳板机(bastion)
书签存在 connections.json;首次启动从 config.yaml 的 servers 迁移为 bastion 书签。
"""
import argparse
import os
import sys
import threading
import webbrowser

import server as web
from connection_session import SessionManager, TerminalPromptProvider
from connections_store import ConnectionsStore, migrate_from_config

HERE = os.path.dirname(os.path.abspath(__file__))


def load_config(path):
    try:
        import yaml
    except ImportError:
        sys.exit("缺少 pyyaml,请先 pip install -r requirements.txt")
    try:
        with open(path, "r", encoding="utf-8") as f:
            return yaml.safe_load(f) or {}
    except OSError:
        return {}


def _inline_bastion_params(cfg, args):
    """--select 临时连接: 拼成内联 bastion 参数(不落盘)。"""
    bastion = cfg.get("bastion", {}) or {}
    defaults = cfg.get("defaults", {}) or {}
    return {
        "name": "临时-%s" % args.select,
        "mode": "bastion",
        "bastion_host": bastion.get("host", ""),
        "bastion_port": int(bastion.get("port", 22)),
        "bastion_user": bastion.get("user", ""),
        "host_key_algorithms": bastion.get("host_key_algorithms") or [],
        "target_ip": args.select,
        "zk_addr": args.zk or defaults.get("zk_addr", "localhost:2181"),
        "zkcli": args.zkcli or defaults.get("zkcli", "zkCli.sh"),
        "read_only": False,
    }


def _run_probe(params, debug):
    """终端同步连一次跑环境发现命令(CLI-only,认证走终端)。"""
    from connection_session import build_backend
    backend, _meta = build_backend(params, TerminalPromptProvider())
    backend.debug = debug
    probes = [
        "command -v zkCli.sh",
        "ls -l /app/bin/zkCli.sh",
        "readlink -f /app/bin/zkCli.sh",
        "find /app /opt /usr /data /home -maxdepth 6 -name zkEnv.sh 2>/dev/null",
    ]
    for c in probes:
        print("\n$ %s" % c)
        try:
            print(backend.run_shell(c).strip() or "(无输出)")
        except Exception as e:  # noqa: BLE001
            print("(失败: %r)" % e)
    backend.close()


def main():
    ap = argparse.ArgumentParser(description="ZooKeeper Web 可视化(直连 / SSH 隧道 / 跳板机)")
    ap.add_argument("--server", default=None, help="自动连接的书签名,如 QA")
    ap.add_argument("--config", default=os.path.join(HERE, "config.yaml"))
    ap.add_argument("--port", type=int, default=8770)
    ap.add_argument("--select", default=None, help="临时跳板:Opt> 菜单输入串(目标机 IP/ID)")
    ap.add_argument("--zk", default=None, help="临时跳板:zkCli 连的地址")
    ap.add_argument("--zkcli", default=None, help="临时跳板:zkCli.sh 路径")
    ap.add_argument("--debug", action="store_true", help="跳板机模式打印原始菜单/zkCli 输出")
    ap.add_argument("--no-browser", action="store_true")
    ap.add_argument("--probe", action="store_true",
                    help="终端同步连一次跑发现命令(定位 zkCli/zkEnv.sh),不起 Web(仅跳板机)")
    args = ap.parse_args()

    cfg = load_config(args.config)
    store = ConnectionsStore()
    migrate_from_config(cfg, store)

    # --probe: 终端同步连接做诊断,不起 Web
    if args.probe:
        if args.select:
            params = _inline_bastion_params(cfg, args)
        elif args.server:
            params = store.get(args.server)
            if not params:
                sys.exit("书签里没有 '%s'。可选: %s"
                         % (args.server, ", ".join(c["name"] for c in store.list()) or "(空)"))
        else:
            sys.exit("--probe 需配合 --server <书签> 或 --select <目标机IP>")
        _run_probe(params, args.debug)
        return

    # autoconnect: --select 给内联参数(dict),--server 给书签名(str)
    autoconnect = None
    if args.select:
        autoconnect = _inline_bastion_params(cfg, args)
    elif args.server:
        autoconnect = args.server

    mgr = SessionManager()
    httpd = web.serve(mgr, store, autoconnect=autoconnect, port=args.port)
    url = "http://127.0.0.1:%d/" % args.port
    print("\nZK 视图已就绪: %s   (Ctrl+C 退出)" % url)
    if not args.no_browser:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n关闭中...")
    finally:
        httpd.server_close()
        mgr.disconnect()


if __name__ == "__main__":
    main()
