# DeskAgent

DeskAgent 是一个**本地 AI Agent 运行时**（mini 版 Claude Code）：常驻守护进程 + 多客户端架构，
把「用户目标 → 任务拆解 → Agent Loop → 工具调用 → 权限审批 → 事件流 → 会话记忆 → 上下文压缩」
整条链路落地，可接入 Claude 等大模型，支持 Skills、子 Agent 与 MCP 扩展。

- 已实现能力详解：[docs/FEATURES.md](docs/FEATURES.md)　·　Skill 机制：[docs/SKILLS.md](docs/SKILLS.md)
- 运维与排障：[docs/RUNBOOK.md](docs/RUNBOOK.md)　·　未落地规划：[docs/PLAN.md](docs/PLAN.md)

## 特性

| 能力 | 说明 |
|---|---|
| 守护进程 + 多客户端 | `desk-core` 常驻后台；CLI / TUI / Web 接入，客户端断开不影响已开始的 run，多会话可并行且事件日志互不串流，TUI / Web 会自动重连并重新订阅 |
| ReAct AgentLoop | plan → act → observe 迭代，工具结果回灌上下文，`max_steps` 兜底 |
| 类型化事件流 + 三层 Trace | Pydantic v2 命令/事件经 EventBus 扇出，每次 run 落盘 `events.jsonl` 可回放；IPC / Event / LLM 全链路 trace 供 `desk trace` 过滤查看 |
| 分级权限审批 + dry-run | 单次 / 会话 / 全局三级记忆；黑名单与越界路径强制单次审批；审批前可预览决策链与只读副作用 |
| 会话记忆与上下文治理 | Session / notes / 全局与项目上下文分层；tool_result 截断、手动或自动压缩 |
| Skills | 固定流程 `skill_catalog`（判断闸门）→ `use_skill`（一次只加载一个），含 7 个内置 Skill |
| 子 Agent + MCP | `spawn_agent` 前台 / 后台编排、事件桥接；MCP 支持 stdio / TCP 外部工具 |
| 图片多模态 | `read_image` 把图片转成视觉内容块交给模型识别，不引入 OCR 依赖 |
| 提前结束 + 审批倒计时 | Web 发送按钮运行态转圈、点击停止；TUI `Ctrl+C` 结束当前请求；Web / TUI 审批界面显示超时倒计时 |
| 多端 UI | Textual TUI（流式渲染、内联审批、`/` 补全、`--replay`）；Web（FastAPI 桥接 + 零构建 SPA：聊天、6 种决策审批、会话管理、运行回放、仪表盘、`/` 补全） |

## 架构

```
┌──────────────┐   ┌──────────────┐              ┌──────────────────┐
│   desk CLI   │   │   desk-tui   │              │     browser      │
└───────┬──────┘   └───────┬──────┘              └────────┬─────────┘
        │                  │                              │ HTTP/REST + WS :9987
        │  JSON-RPC 2.0 over NDJSON + TLS :9986           ▼
        │                  │                      ┌──────────────────┐
        │                  │                      │     desk-web     │
        │                  │                      │     (Client)     │
        │                  │                      └────────┬─────────┘
        ▼                  ▼                               │ JSON-RPC 2.0 over NDJSON + TLS :9986
┌──────────────────────────────────────────────────────────▼────────┐
│                         desk-core (daemon)                        │
│  AgentRunner → AgentLoop(ReAct: plan → act → observe)             │
│  ToolRegistry · PermissionMgr · EventBus · Session · Compactor    │
│  Skills · Subagent · MCP · Trace                                  │
└───────────────────────────────────────────────────────────────────┘
```

> `desk-web` 不是直连 IPC 的替代品，它和 CLI / TUI 一样是 core 的客户端；浏览器只与 `desk-web` 通信。

## 快速开始

环境要求：Python 3.12（`>=3.12,<3.13`）+ [uv](https://docs.astral.sh/uv/)。

```bash
uv sync                                   # 1. 安装依赖
cp .env.example .env                      # 2. 配置 .env（填入 ANTHROPIC_API_KEY）
uv run desk core start                    # 3. 后台启动守护进程（desk core stop 停止）
uv run desk ping                          # 4. 验证连通
uv run desk run --goal "总结 README.md 的主要章节"  # 5. 单次任务
uv run desk chat                          # 6. 多轮对话
uv run desk-tui                           # 7. 终端 UI
uv run desk-web --open                    # 8. Web UI（自动开浏览器 → http://127.0.0.1:9987）
```

> **前台运行（推荐开发/调试）**：`uv run desk-core` 直接在前台启动 daemon，日志实时打到终端、
> Ctrl+C 停止。与 `desk core start`（后台静默）二选一，勿同时启动。
> Windows 上 `cp` 换成 `Copy-Item .env.example .env`；若 `~/.desk` 写不进去，
> 见 [docs/WINDOWS_PERMISSIONS.md](docs/WINDOWS_PERMISSIONS.md)。

## 命令行

| 命令 | 说明 |
|---|---|
| `desk --version` | 打印版本号 |
| `desk ping` | 连通性检查（需 daemon 运行） |
| `desk core start / stop / status` | 守护进程管理（后台运行） |
| `desk-core` | 前台运行守护进程（日志进终端，Ctrl+C 停止） |
| `desk run --goal "<目标>"` | 单次运行 Agent 任务（事件流实时打印） |
| `desk chat` | 多轮会话；审批用 `y/a/A/n/d/D`，`p` 预览 |
| `desk trace [run_id]` | 查看 trace（`--layer ipc\|event\|llm` / `--direction` / `--raw` / `--follow`） |
| `desk-tui [--replay <run_id>]` | Textual 终端 UI（可回放历史 run；运行中 `Ctrl+C` 结束当前请求，空闲时退出） |
| `desk-web [--host --port --open --log-level]` | Web UI（`--open` 自动开浏览器） |

## 配置

优先级（低 → 高）：**内建默认值 → `~/.desk/config.toml` → `.desk/config.toml` → `.env` → 系统环境变量**。
设置 `DESK_CONFIG` 后**只读该文件**，不再叠加项目本地 `.desk/config.toml`。

| 变量 / 配置 | 默认值 | 说明 |
|------|--------|------|
| `DESK_HOST` / `DESK_PORT` | `127.0.0.1` / `9986` | IPC 监听地址 / 端口 |
| `DESK_WEB_HOST` / `DESK_WEB_PORT` | `127.0.0.1` / `9987` | Web 监听地址 / 端口 |
| `DESK_WEB_TOKEN` | 空 | Web 登录令牌（配置后启用认证，远程访问必设） |
| `DESK_MAX_STEPS` | `20` | 单次 run 最大步数 |
| `DESK_LLM_DEFAULT_MODEL` | `claude-sonnet-4-6` | 默认 LLM 模型 |
| `DESK_PERMISSION_TIMEOUT_S` | `60` | 审批超时秒数（`0` 不超时；Web / TUI 审批界面显示倒计时） |
| `[mcp.servers]` | 空 | MCP 服务器：`transport = "stdio"` 配 `command`/`args`/`env`，`"tcp"` 配 `host`/`port` |

完整环境变量表、`~/.desk/config.toml` 全部小节与示例，见 [docs/RUNBOOK.md](docs/RUNBOOK.md) 的「配置」一节。

## 内置工具与权限

| 工具 | 说明 | 默认权限 |
|------|------|----------|
| `skill_catalog` / `use_skill` | Skill 判断闸门 / 加载一个 Skill | 允许 |
| `read_file` / `list_dir` | 读取文件 / 列目录（仅 cwd 相对路径；超 512 KB 截断） | 允许 |
| `read_image` | 读取图片（png/jpg/jpeg/gif/webp，≤5MB），以视觉内容块返回 | 允许 |
| `write_file` | 写入文件（≤1MB） | 询问 |
| `bash` | 执行 shell（输出超 64 KB 截断，`timeout` 1–120s；访问 cwd 之外路径**强制询问**） | 询问 |
| `task` | 子任务管理：`action=create/update/list/get` | 询问 |
| `note_save` | 保存会话笔记 | 允许 |
| `spawn_agent` | 派生子 Agent（会启动新的模型执行循环） | 询问 |
| `agent_result` | 按 `run_id` 读取本次 run 后台子 Agent 的状态 / 最终结果（只读内存查询） | 允许 |
| MCP 工具 `{server}__{tool}` | 外部 MCP 工具（未登记策略，走兜底 ASK） | 询问 |

权限评估分两步：先做**静态策略分层**（deny_patterns 黑名单 → bash 越界路径启发式 → allow_patterns →
工具默认策略），再查**动态缓存**（session 内存缓存 → 全局 `policy.toml`）。黑名单与越界路径命中即强制 ASK
（`bypassable_by_cache=False`）：缓存放行不生效，客户端强行提交 `session_*` / `always_*_global` 也会被降级为
单次决策且不写缓存。规则见 `src/desk_agent/core/permissions/policy.py`（跨平台：Unix / Windows 盘符 / UNC / 两侧环境变量）。

6 种审批决策：

| 决策 | 生效范围 |
|------|----------|
| `allow_once` / `deny_once` | 仅本次工具调用 |
| `session_allow` / `session_deny` | 当前 session（内存缓存，session 关闭即回收） |
| `always_allow_global` / `always_deny_global` | 跨会话（`~/.desk/policy.toml`，按**工具名**记忆） |

CLI 输入 `y/a/A/n/d/D`；TUI 用 ↑↓ + Enter、数字 `1–6` 或鼠标点击；Web 点 6 个决策按钮。
命中强制屏障时决策项只剩「允许一次 / 拒绝一次」（dry-run 预览仍可用）；Web 端 `Esc` = 拒绝本次，
点遮罩不会关闭弹窗。审批 60s 超时（`DESK_PERMISSION_TIMEOUT_S`，`0` 不超时）按拒绝处理，
Web / TUI 弹窗会显示剩余倒计时。运行中的请求可提前结束：Web 点击发送按钮（运行态转圈）即可停止，
TUI 按 `Ctrl+C`；正在等待的审批会随请求一起取消。

审批前支持 **dry-run 预览**（CLI / TUI 按 `p`，Web 点「Dry-run preview」）：返回决策层级与原因 +
只读副作用预览——`bash` 仅做 `bash -n` 语法检查与静态危险标注（绝不执行）、`write_file` 对已有文件给 diff、
文件类工具给 stat；预览不执行、不写入、不注册审批、不落盘。细节见
[docs/FEATURES.md](docs/FEATURES.md)。

## Skills 与子 Agent

- **加载流程**：模型先调 `skill_catalog`（最多返回 50 个 Skill 的 name + 一行描述）判断是否需要，
  确定后调 `use_skill` 加载**一个**；每次 catalog 只能加载一个，单 run 最多 5 个，进入新阶段需重新 catalog。
  常规工具在任何阶段都可用；Skill 正文中的 `$ARGUMENTS` 会被替换成调用参数。
- **显式触发**：`/skill名 参数` 跳过 catalog 闸门（用户已完成选择），但会把该 Skill 的 `allowed_tools`
  当作本次 run 的工具白名单——**显式路径会收窄工具集**，隐式加载则不影响工具可用性。
- **内置 Skills**（7 个，目录式 `name/SKILL.md`）：`init`（生成 `.desk/context.md`）、`review`（代码审查）、
  `summarize`（会话摘要）、`orchestrate`（planner→executor→reviewer 编排）、`port-inspector`（端口占用）、
  `installed-software`（已安装软件与版本）、`system-health`（CPU/内存/磁盘/进程/网络/电池/GPU/OS）。

- **用户 Skill**：放进 `~/.desk/skills/<name>/SKILL.md`（Windows：`C:\Users\<你>\.desk\skills\<name>\SKILL.md`），
  daemon 启动时自动创建该目录；旧的扁平 `name.md` 仍兼容。查找优先级：项目 `.desk/skills/` >
  `~/.desk/skills/` > 内建。`skill_catalog` 每次重新扫描，保存后无需重启。
  解析规则（front-matter、BOM、`name` 缺省）见 [docs/SKILLS.md](docs/SKILLS.md)。
- **子 Agent**：`spawn_agent` 在隔离冷启动上下文中派生子 Agent（`run_in_background` 控制前台阻塞 / 后台并行，
  `subagent_type` 选角色），`agent_result` 取后台结果；事件桥接透传，TUI 内联展示。
  最多一层嵌套（子 Agent 内不再提供 `spawn_agent`）。角色档案 TOML 优先级：
  项目 `.desk/agents/` > 用户 `~/.desk/agents/` > 内建（`executor` / `planner` / `reviewer`）。
- **MCP**：`[[mcp.servers]]` 配置 stdio / TCP 外部工具服务器，工具以 `{server}__{tool}` 前缀注册；
  单个 server 失败只记日志，不影响 Core 启动。

## 数据目录

```
~/.desk/
├── config.toml / policy.toml / context.md      # 配置 / 权限记忆 / 全局上下文
├── run/daemon.json + desk.crt + desk.key       # 令牌 / 端口 / PID / 证书指纹
├── logs/core.log · web.log · tui.log
├── traces/daemon.jsonl                         # 三层 trace
├── sessions/<id>/
│   ├── meta.json · thread.jsonl · notes.md
│   ├── summary_<ts>.md                         # 压缩摘要（原 thread 备份为 thread_<ts>.jsonl.bak）
│   └── runs/<run_id>/events.jsonl              # 每次 run 的事件流
├── agents/<name>.toml                          # 用户级角色
└── skills/<name>/SKILL.md                      # 用户级 Skill
```

> 旧版本遗留的 `~/.desk/desk-core.pid` 仍会被读取并清理，可忽略。

## 项目结构

```
src/desk_agent/
├── cli/                    # desk 客户端（main.py + commands/{chat,core,ping,run,trace,version}.py）
├── core/
│   ├── host/               # 进程级宿主
│   │   ├── app.py          # 守护进程入口（命令分发、订阅、生命周期）
│   │   ├── config.py       # 配置模型与分层加载
│   │   ├── logging_setup.py
│   │   └── runtime_env.py  # 运行环境探测与 system prompt 环境段
│   ├── engine/             # 单次 run 执行链
│   │   ├── loop.py         # ReAct 循环
│   │   ├── runner.py       # 运行链路组装
│   │   ├── context.py      # ExecutionContext
│   │   └── runs.py         # run ID 与目录
│   ├── utils/
│   │   └── timestamps.py   # UTC 时间戳（ISO 8601 / 紧凑文件名）
│   ├── bus/ · events/      # 类型化命令与事件 + EventBus / events.jsonl
│   ├── transport/          # TCP server/client + TLS + run 文件 + IPC 广播
│   ├── tools/              # BaseTool、registry、path_guard、invocation、builtin/
│   ├── permissions/        # 分级审批（policy / manager / preview / storage）
│   ├── session/ · compact/ # 会话存储 / 上下文压缩
│   ├── skills/ · subagent/ · agents/       # Skill（loader/runtime/tools/builtin）/ 子 Agent / 角色 TOML
│   └── mcp/ · trace/ · task/ · memory/ · llm/  # MCP 客户端 / trace / 子任务 / 上下文加载 / LLM Provider
├── tui/                    # Textual 终端 UI
└── web/                    # Web UI
    ├── bridge.py / server.py / __main__.py  # 桥接客户端 / REST+WS 应用 / 入口
    └── static/             # 无构建前端（index.html + ES Modules + views/）
```

## 开发

```bash
uv sync
uv run ruff check src tests scripts   # lint
uv run mypy src                       # 类型检查（strict）
uv run pytest tests/ -v               # 全量测试（当前均为单元测试，无需启动 daemon；约定见 tests/unit/README.md）
uv run python scripts/gen_protocol_doc.py          # 重新生成 docs/WIRE_PROTOCOL.md
uv run python scripts/gen_protocol_doc.py --check  # 校验协议文档与代码同源
uv run python scripts/security_smoke.py            # 通信安全红队冒烟
```

## 文档

| 文档 | 内容 |
|---|---|
| [docs/FEATURES.md](docs/FEATURES.md) | 已实现功能：Agent Loop、事件流与回放、权限审批与 dry-run、会话与压缩、图片识别、IPC 安全、多客户端、扩展 |
| [docs/SKILLS.md](docs/SKILLS.md) | Skill 机制：目录规范、front-matter、catalog / use_skill 闸门、内置 Skills、未落地部分 |
| [docs/RUNBOOK.md](docs/RUNBOOK.md) | 运维手册：启停、配置、日志、bash 依赖、常见错误 |
| [docs/WINDOWS_PERMISSIONS.md](docs/WINDOWS_PERMISSIONS.md) | Windows 完整性级别排障（`~/.desk` 写不进去、`Activate.ps1` 被拒） |
| [docs/PLAN.md](docs/PLAN.md) | 规划：跨平台适配、网络沙箱、性能优化、桌面管家工具集 |
| [docs/WIRE_PROTOCOL.md](docs/WIRE_PROTOCOL.md) | 通信协议（由脚本自动生成，勿手改） |
