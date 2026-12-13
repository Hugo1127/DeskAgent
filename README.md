# DeskAgent

DeskAgent 是一个**本地 AI Agent 运行时**（mini 版 Claude Code）：以常驻守护进程 + 多客户端架构运行，把「用户目标 → 任务拆解 → Agent Loop → 工具调用 → 权限审批 → 事件流 → 会话记忆 → 上下文压缩」整条链路落地，可接入 Claude 等大模型，支持 Skills、子 Agent 与 MCP 扩展。

## 特性

- **守护进程 + 多客户端**：`desk-core` 常驻后台，CLI / TUI 多客户端接入，断开不中断执行、重连可恢复订阅
- **ReAct AgentLoop**：plan → act → observe 迭代闭环，支持思考、多步执行、max_steps 兜底
- **类型化事件流**：Pydantic v2 定义命令与事件，EventBus 驱动，每次 run 落盘 `events.jsonl` 支持回放
- **分级权限审批（单次 / 会话 / 全局）+ dry-run 预览**：`allow_once / deny_once`、`session_allow / session_deny`（会话内）、`always_allow_global / always_deny_global`（全局），deny_patterns 黑名单与 bash 越界路径强制 ASK 且不可被缓存绕过，全局决策持久化到 `policy.toml`；审批前可一键预览决策链轨迹与只读工具副作用（bash 语法检查 / write_file diff），不执行、不落盘
- **会话记忆 + 上下文治理**：Session / notes 分层延续上下文，水位检测、tool_result 截断、自动/手动压缩（`/compact`）
- **Skills**：固定流程 `skill_catalog`（判断）→ `use_skill`（一次只加载一个）；工具任何阶段可用，Skill 必须先判断后加载
- **子 Agent + MCP**：`spawn_agent` 前台/后台编排、事件桥接；MCP 客户端支持 stdio / TCP 接入外部工具
- **系统查询 Skills**：`port-inspector` / `installed-software` / `system-health` 按场景加载，通过 `bash` 执行只读系统命令（需审批），不再常驻 `system_query` 工具
- **三层 Trace + Textual TUI**：IPC / Event / LLM 全链路落盘可回放；TUI 流式渲染、内联审批、Skill 补全
- **Web 界面（desk-web）**：本地优先的 Web UI（FastAPI 桥接 + vanilla JS 零构建 SPA），聊天 / 分级审批（6 种决策） / 会话管理 / 运行回放 / 仪表盘，与 CLI / TUI 同级

## 架构

```
┌──────────────┐   ┌──────────────┐   ┌──────────────┐
│   desk CLI   │   │   desk-tui   │   │   desk-web   │
│   (client)   │   │   (client)   │   │   (web UI)   │
└───────┬──────┘   └───────┬──────┘   └───────┬──────┘
        │                  │                  │
        │                  │                  │
        │  JSON-RPC 2.0 over NDJSON TCP       │  HTTP/REST + WebSocket
        │  (default 127.0.0.1:9986)           │  (default 127.0.0.1:9987)
        ▼                  ▼                  ▼
┌──────────────────────────────────────────────────────────────────┐
│                        desk-core (daemon)                        │
│   ┌──────────────────────────────────────────────────────────┐   │
│   │  AgentRunner → AgentLoop                                 │   │
│   │  (ReAct: plan → act → observe)                           │   │
│   │                                                          │   │
│   │  ToolRegistry · PermissionMgr · EventBus · Session       │   │
│   │  Compactor · Skills · Subagent · MCP                     │   │
│   │                                                          │   │
│   └──────────────────────────────────────────────────────────┘   │
└──────────────────────────────────────────────────────────────────┘
```

## 快速开始

环境要求：Python 3.12（`>=3.12,<3.13`）+ [uv](https://docs.astral.sh/uv/)。

```bash
uv sync                                   # 1. 安装依赖
cp .env.example .env                      # 2. 配置 .env（填入 ANTHROPIC_API_KEY）
uv run desk core start                    # 3. 后台启动守护进程（静默，desk core stop 停止）
uv run desk ping                          # 4. 验证连通
uv run desk run --goal "总结 README.md 的主要章节"  # 5. 单次任务
uv run desk chat                          # 6. 多轮对话
uv run desk-tui                           # 7. 终端 UI
uv run desk-web --open                    # 8. Web 界面（自动开浏览器 → http://127.0.0.1:9987）
```

> **前台运行（推荐开发/调试）**：`uv run desk-core` 直接在前台启动守护进程，日志实时打到
> 终端、Ctrl+C 停止。与 `desk core start`（后台静默）二选一，两者互斥勿同时启动。

## 命令行

| 命令 | 说明 |
|------|------|
| `desk --version` | 打印版本号 |
| `desk ping` | 连通性检查（需 daemon 运行） |
| `desk core start / stop / status` | 守护进程管理（后台运行） |
| `desk-core` | 前台运行守护进程（日志进终端，Ctrl+C 停止） |
| `desk run --goal "<目标>"` | 单次运行 Agent 任务（事件流实时打印） |
| `desk chat` | 多轮会话，权限审批用 `y/a/A/n/d/D` 响应（`p` 查看 dry-run 预览） |
| `desk trace [run_id]` | 查看 trace（`--layer` / `--direction` / `--raw` / `--follow`） |
| `desk-tui [--replay <run_id>]` | Textual 终端 UI（可回放历史 run） |
| `desk-web [--host --port --open]` | Web 界面（`--open` 自动开浏览器） |

## 配置

优先级（低 → 高）：**内建默认值 → `~/.desk/config.toml` → `.desk/config.toml` → `.env` → 系统环境变量**。

### 环境变量

| 变量 | 默认值 | 说明 |
|------|--------|------|
| `DESK_CONFIG` | `~/.desk/config.toml` | 覆盖配置文件路径 |
| `DESK_HOST` / `DESK_PORT` | `127.0.0.1` / `9986` | TCP 监听地址 / 端口 |
| `DESK_IPC_AUTH` / `DESK_IPC_TLS` | `true` / `true` | IPC 令牌握手认证 / TLS 传输加密（安全默认开启，`0` 关闭仅调试用） |
| `DESK_LOG_LEVEL` / `DESK_LOG_FORMAT` | `INFO` / `text` | 日志级别 / 格式（`text` / `json`） |
| `DESK_LOG_FILE` | `~/.desk/logs/core.log` | 日志文件路径 |
| `DESK_MAX_STEPS` | `20` | Agent 单次 run 最大步数 |
| `DESK_LLM_DEFAULT_MODEL` | `claude-sonnet-4-6` | 默认 LLM 模型 |
| `DESK_TRACE_ENABLED` / `DESK_TRACE_FILE` | `true` / `~/.desk/traces/daemon.jsonl` | trace 开关 / 文件路径 |
| `DESK_PERMISSION_TIMEOUT_S` | `60` | 权限审批超时秒数（0 不超时） |
| `DESK_COMPACT_THRESHOLD` | `0.0` | 自动压缩水位（0 禁用，推荐手动 `/compact`） |
| `DESK_COMPACT_TOOL_LIMIT` / `DESK_COMPACT_TOOL_KEEP` | `8000` / `4000` | tool_result 截断阈值 / 保留前缀 |
| `DESK_WEB_HOST` / `DESK_WEB_PORT` | `127.0.0.1` / `9987` | Web 界面监听地址 / 端口（远程访问设 `0.0.0.0`） |
| `DESK_WEB_TOKEN` | 空 | Web 登录令牌（配置后启用登录认证，远程访问必设） |
| `DESK_WEB_LOG_FILE` | `~/.desk/logs/web.log` | desk-web 日志文件路径 |

### 配置文件示例（`~/.desk/config.toml`）

```toml
[core]
host = "127.0.0.1"
port = 9986
# IPC 通信安全（默认开启；auth=false/tls=false 仅调试用）
auth = true
tls = true

[llm]
default_model = "claude-sonnet-4-6"

[permission]
timeout_s = 60

[compaction]
auto_threshold = 0.0
tool_result_limit = 8000
tool_result_keep = 4000

[[mcp.servers]]
name = "example"
transport = "stdio"
command = "/path/to/mcp-server"

[web]
host = "127.0.0.1"
port = 9987            # desk-web 端口（默认 9987，可用 DESK_WEB_PORT 或此处覆盖）
# token = ""           # 非空则启用登录认证（远程访问必设）
# log_file = "~/.desk/logs/web.log"
```

## 内置工具与权限

| 工具 | 说明 | 默认权限 |
|------|------|----------|
| `read_file` / `list_dir` | 读取文件 / 列出目录 | 允许 |
| `read_image` | 读取图片（png/jpg/jpeg/gif/webp，≤5MB），以视觉内容块返回，支持多模态识别（截图 / 图表 / 图片文字） | 允许 |
| `write_file` | 写入文件 | 询问 |
| `bash` | 执行 shell 命令（访问 cwd 之外路径**强制询问**） | 询问 |
| `task` | 子任务管理：`action=create/update/list/get`（项目 → 任务拆解、依赖、进度） | 询问 |
| `note_save` | 保存会话笔记 | 允许 |
| `spawn_agent` / `agent_result` | 派生子 Agent / 获取后台结果 | 询问 |

权限评估分两步：先做**静态策略分层**（deny_patterns 黑名单 → bash 越界路径启发式 → allow_patterns → 工具默认策略），再查**动态缓存**（当前 session 缓存 `cache.session` → 全局 `policy.toml` 缓存 `cache.global`）。黑名单与越界路径命中后强制 ASK，且 `bypassable_by_cache=False`：缓存与 policy.toml 放行不生效，审批弹窗只提供「单次允许 / 单次拒绝」；即使客户端强行提交 `session_*` / `always_*_global`，服务端也会降级为单次决策且不写缓存。黑名单与越界路径规则见 `src/desk_agent/core/permissions/policy.py`（跨平台：Unix / Windows 盘符 / UNC / 两侧环境变量）。

6 种审批决策：

| 决策 | 生效范围 |
|------|----------|
| `allow_once` / `deny_once` | 仅本次工具调用 |
| `session_allow` / `session_deny` | 当前 session（内存 `cache.session`，session 关闭即回收） |
| `always_allow_global` / `always_deny_global` | 跨会话（`~/.desk/policy.toml` 的 `[always]`，`cache.global`；按**工具名**记忆） |

CLI 输入 `y/a/A/n/d/D`；TUI 用 ↑↓ + Enter 或数字 `1–6`，也可直接用鼠标点击选项；Web 审批弹窗点击 6 个按钮。命中强制屏障时三端都只显示「允许一次 / 拒绝一次」。审批 60s 超时（`DESK_PERMISSION_TIMEOUT_S`，0 不超时）后按拒绝处理；Web 端 Esc = 拒绝本次，点击遮罩不会静默关闭弹窗。

审批前支持 **dry-run 预览**（CLI chat 按 `p`，TUI 按 `p`，Web 审批弹窗点 Dry-run preview）：返回真实决策链轨迹（命中层级 / 规则 / 原因）与只读副作用预览——bash 仅做 `bash -n` 语法检查与静态危险标注（绝不执行命令）、write_file 展示新旧内容 diff、文件类工具展示 stat 元数据；预览不执行、不写入、不注册审批、不落盘。

## Skills 与子 Agent

- **Skills**：Markdown front-matter 定义名称、描述、指令正文与工具白名单。内置 Skill 采用主流目录式布局 `name/SKILL.md`（与 Claude Skills / Agent Skills 的目录约定一致），用户旧的扁平 `name.md` 仍兼容。**用户全局 Skill** 放在 `~/.desk/skills/<name>/SKILL.md`（Windows：`C:\Users\<你>\.desk\skills\<name>\SKILL.md`），daemon 启动时会自动创建该目录；缺省 `name` 用目录名，UTF-8 / UTF-16 BOM 也能解析。模型收到用户请求后先调用 `skill_catalog` 拿到全部 Skill 的 name + description，判断是否需要一个、哪一个是唯一选择；确定后调用 `use_skill` 加载，一次判断最多加载一个。任务进入下一阶段时再次 `skill_catalog` 判断，因此多 Skill 任务也走同一条闸门。常规工具在任何阶段都可直接使用，只有 Skill 加载受此约束；`/skill名 参数` 显式触发仍然保留（用户已完成选择，跳过 catalog）。查找优先级：项目本地 `.desk/skills/` > 用户全局 `~/.desk/skills/` > 内建 `src/desk_agent/core/skills/builtin/`
- **内置系统查询 Skills**：`port-inspector`（端口占用与释放建议）、`installed-software`（已安装软件）、`system-health`（CPU / 内存 / 磁盘 / 进程 / 网络 / 电池 / GPU / OS）。原 `system_query` 工具已移除，系统查询改由 Skill 通过 `bash` 执行只读命令，因此会触发 shell 审批。
- **子 Agent**：`spawn_agent` 在隔离冷启动上下文中派生子 Agent（前台阻塞 / 后台并行），事件桥接透传，TUI 嵌套展示；角色档案用 TOML 定义，优先级：项目本地 `.desk/agents/` > 用户全局 `~/.desk/agents/` > 内建
- **MCP**：通过 `[[mcp.servers]]` 配置 stdio / TCP 外部工具服务器，工具以 `{server}__{tool}` 前缀注册，失败记录日志不影响 Core 启动

## 数据目录

```
~/.desk/
├── config.toml / policy.toml / context.md   # 配置 / 权限决策 / 全局上下文
├── run/daemon.json + desk.crt + desk.key     # 运行信息（令牌 / 端口 / 证书指纹）
├── logs/  traces/daemon.jsonl               # 日志 / 三层 trace
└── sessions/<id>/  agents/  skills/         # 会话与 run 事件 / 用户级角色 / 用户级 Skill
```

## 项目结构

```
src/desk_agent/
├── cli/                    # desk 命令行客户端（ping / run / chat / core / trace）
├── core/
│   ├── app.py              # 守护进程入口（协议分发、订阅、生命周期）
│   ├── loop.py / runner.py # AgentLoop（ReAct 循环） / AgentRunner（组装运行链路）
│   ├── bus/ · events/      # 类型化命令/事件模型 + EventBus / events.jsonl
│   ├── transport/          # TCP server / client + IPC 事件广播
│   ├── tools/              # BaseTool + 内置工具 + 注册中心
│   ├── permissions/        # 分级权限审批（6 种决策 / policy / manager / storage）
│   ├── session/ · compact/ # 会话存储 / 上下文压缩
│   ├── skills/ · subagent/ · agents/   # Skill 加载 / 子 Agent / 角色档案（TOML）
│   ├── mcp/ · trace/ · task/ · memory/ # MCP 客户端 / trace / 子任务 / 上下文加载
│   └── config.py           # 分层配置（TOML / .env / 环境变量）
├── tui/                    # Textual 终端 UI
└── web/                    # Web 界面（FastAPI 桥接 + vanilla JS SPA）
    ├── bridge.py / server.py / __main__.py   # 桥接客户端 / REST+WS 应用 / 入口
    └── static/             # 无构建前端（index.html + ES Modules + 深色主题）
```

## 开发

```bash
uv sync
uv run ruff check src tests scripts   # lint
uv run mypy src                       # 类型检查（strict）
uv run pytest tests/ -v               # 全量测试（当前均为单元测试）
uv run python scripts/gen_protocol_doc.py          # 重新生成 docs/WIRE_PROTOCOL.md
uv run python scripts/gen_protocol_doc.py --check  # 校验协议文档与代码同源
```

## 相关文档

- [docs/WIRE_PROTOCOL.md](docs/WIRE_PROTOCOL.md) — 通信协议（由脚本自动生成，勿手动编辑）
- [docs/RUNBOOK.md](docs/RUNBOOK.md) — 运维手册（启动 / 停止 / 配置 / 常见错误）
- [docs/COMMUNICATION_SECURITY.md](docs/COMMUNICATION_SECURITY.md) — IPC 通信安全（令牌认证 + TLS + 防重放）
- [docs/IMAGE_SUPPORT.md](docs/IMAGE_SUPPORT.md) — 图片多模态识别（read_image 工具）
- [docs/SKILL_LOADING.md](docs/SKILL_LOADING.md) — Skill 固定加载流程（已实现：`skill_catalog` 判断闸门 + `use_skill`）
- [docs/SKILLS.md](docs/SKILLS.md) — Skill 多路径发现与资源访问（长期设计稿，本期未做）
- [docs/PERFORMANCE.md](docs/PERFORMANCE.md) — 性能优化方案（结论 + A/B/C/D 清单，规划中未落地）
- [docs/NETWORK_SANDBOX.md](docs/NETWORK_SANDBOX.md) — 网络沙箱（L1 强制网络审批层，规划未实现）
- [docs/WINDOWS_PERMISSIONS.md](docs/WINDOWS_PERMISSIONS.md) — Windows 权限与完整性级别排查（`~/.desk` 写不进去 / `Activate.ps1` 被拒）

