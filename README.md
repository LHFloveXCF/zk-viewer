# zk-viewer

> 跳板机后面的 ZooKeeper Web 可视化。直连 / SSH 隧道 / 跳板机三种连接模式,UI 里点开就用。
>
> *A web ZooKeeper viewer that reaches ZK behind a jump host — direct, SSH tunnel, or interactive-bastion modes, all driven from the browser.*

普通 ZK 可视化工具（ZooInspector / ZooNavigator 之类）都假设「本机能直连 ZK 端口」。
但很多公司的自研菜单跳板机**禁用 TCP 端口转发**,且登录要**动态令牌(2FA)**——这类工具直接连不上。
zk-viewer 为这种环境而生:交互式 SSH 会话总是放行,令牌在浏览器里输一次,工具自动在跳板机菜单选目标机、远程调 `zkCli.sh`、把输出渲染成可点开的 znode 树。同时也支持能直连 / 能端口转发的常规环境。

## 三种连接模式

| 模式 | 适用 | 底层 |
|---|---|---|
| **直连** | ZK 端口本机可达(本地 / 同网段 / VPN) | kazoo 原生协议直连 `host:port` |
| **SSH 普通隧道** | 普通 SSH 机,允许 TCP 端口转发 | paramiko 本地端口转发 + kazoo |
| **跳板机** | 菜单跳板机,禁端口转发 + 动态令牌 | 交互式 SSH + 远程 `zkCli.sh`,输出解析成树 |

三种模式统一暴露 `ls/get/stat/create/set/delete`,前端体验一致。

## 特性

- **UI 驱动连接**:Web 界面填 名字/host/port → 点连接;连接书签存 `connections.json`,增删改都在界面里。
- **浏览器内认证**:密码 / 动态令牌(2FA)在浏览器输入,支持多轮 keyboard-interactive;**绝不持久化任何密码或令牌**。
- **只读开关**:每个连接可标记只读,连生产时后端拒写 + 前端隐藏写按钮(双层防误删 `deleteall`)。
- **增删改查**:点节点看数据 + stat;编辑保存(`set`)、新建子节点(`create`)、删除(空节点 `delete`,有子树强确认后 `deleteall`/回退 `rmr`)。
- **零前端框架**:单文件原生 JS 折叠树,暗色主题;后端纯 Python 标准库 `http.server`。

## 截图

<!-- 把连接管理 / 树视图截图放到 docs/ 下并在此引用,例如: -->
<!-- ![连接管理](docs/screenshot-connmgr.png) -->

## 安装

```bash
pip install -r requirements.txt   # paramiko + pyyaml + kazoo
```

要求 Python 3.8+。

## 用法

```bash
python zkview.py                 # 打开连接管理界面,UI 里选/建连接
python zkview.py --server qa     # 自动连书签 qa(SSH 模式的认证仍在浏览器里输)
```

启动后自动打开 `http://127.0.0.1:8770/`:

1. **新建连接**:右侧选模式 → 填字段 →「保存书签」或直接「连接」。
2. **认证**(SSH 隧道 / 跳板机):浏览器弹出密码 / 令牌输入框,填完提交;多轮 2FA 会依次提示。
3. **浏览**:左侧 znode 折叠树,点节点看数据 + stat;顶栏「切换连接」可断开换库。

临时跳板连接(不存书签):

```bash
python zkview.py --select 10.0.0.5 --zk localhost:2181
```

跳板机模式排错(打印原始菜单 / zkCli 输出):

```bash
python zkview.py --select 10.0.0.5 --debug
```

定位目标机上的 zkCli / zkEnv.sh(终端同步连一次跑发现命令,不起 Web):

```bash
python zkview.py --server qa --probe
```

## 配置

连接书签由 Web UI 管理,存到 `connections.json`(已被 `.gitignore`)。

可选:把 `config.yaml.example` 复制为 `config.yaml` 并改成你的值,首次启动时其中的
`servers` 会被迁移成「跳板机」书签。纯用 UI 添加连接的话不需要这个文件。字段说明见
`config.yaml.example` 内注释。

## 结构

| 文件 | 职责 |
|---|---|
| `zkview.py` | 入口:起本地 Web(不预连) → 开浏览器 → UI 驱动连接 |
| `zk_backend.py` | `ZkBackend` 统一接口 + `KazooBackend`(原生协议,ZnodeStat→stat 映射) |
| `ssh_auth.py` | SSH 连接 + 认证(经 prompt provider),跳板机/隧道共享 |
| `ssh_tunnel.py` | paramiko 本地端口转发(普通隧道模式) |
| `ssh_runner.py` | `BastionBackend`:交互式 SSH + 菜单导航 + 哨兵法执行 zkCli |
| `connection_session.py` | 连接状态机 + 浏览器/终端 prompt provider + backend 工厂 |
| `connections_store.py` | 连接书签 `connections.json` 的增删改查 + 首启迁移 |
| `zk_parser.py` | 纯函数:zkCli 文本 → 结构化(ls/get/stat) |
| `server.py` | 本地 `http.server`:连接管理 + 连接流 + read_only 门禁 + ls/get/... |
| `static/index.html` | 折叠树 + 连接管理前端(原生 JS,无框架) |
| `test_*.py` | parser / store / 状态机 / HTTP 端到端单测 |

## 安全说明

- **不持久化密码 / 令牌**:书签只存 host/port/user 等非敏感参数,凭据每次连接时在浏览器输入。
- **只读连接**:后端写路由 + 前端按钮双层拦截,防生产误删。
- **不校验 host key**:面向内网跳板机场景默认不校验 SSH host key。若用于不可信网络,请自行加固。
- **本地服务**:Web 只监听 `127.0.0.1`。

## 已知约束

1. **跳板机模式每条 zkCli 启一次 JVM**,约 1~3s 延迟,属正常(直连 / 隧道走原生协议无此问题)。
2. **zkCli 输出格式随 ZK 版本变化**。`zk_parser.py` 覆盖常见 3.4/3.5/3.6 样本;若树为空 / 数据错乱,用 `--debug` 看原始输出,往 `test_zk_parser.py` 补样例再调 parser。
3. **菜单就绪检测**靠「就绪探针」。若卡在「未能确认已登入目标机 shell」,多半是目标 IP 在菜单里不唯一,改填主机 ID,或 `--debug` 看菜单交互。

## 测试

```bash
python -m pytest
```

## 这工具怎么来的

整个工具(尤其后来加的三种连接模式 + 浏览器认证状态机)是用 [Claude Code](https://claude.com/claude-code) 协作写出来的。完整的设计取舍、踩坑复盘见配套文章:

📝 **掘金博客**:`<掘金文章链接,发布后填>`

## License

[MIT](LICENSE)
