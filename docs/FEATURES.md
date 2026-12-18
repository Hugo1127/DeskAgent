# 已实现功能（FEATURES）

> 本文件只记录**已落地**的能力及其实现位置。Skill 机制见 [SKILLS.md](SKILLS.md)，
> 运维 / 配置见 [RUNBOOK.md](RUNBOOK.md)，规划中项见 [PLAN.md](PLAN.md)，
> 协议细节见自动生成的 [WIRE_PROTOCOL.md](WIRE_PROTOCOL.md)。

## 0. 能力总览

| 能力 | 用户入口 | 主要实现 |
|---|---|---|
| ReAct Agent Loop | 所有 run | `core/engine/loop.py` |
| 类型化事件流 / trace / 回放 | `desk trace`、`desk-tui --replay`、Web 运行视图 | `core/bus`、`core/events`、`core/trace` |
| 分级权限审批 + dry-run 预览 | CLI / TUI / Web 审批弹窗 | `core/permissions/` |
| 会话记忆与上下文治理 | session、`note_save`、`/compact` | `core/session/`、`core/compact/` |
| 图片多模态识别 | `read_image` 工具 | `core/llm/image_blocks.py`、`core/tools/builtin/read_image.py` |
| IPC 通信安全 | 令牌 + TLS + 防重放 | `core/transport/` |
| 多客户端 | `desk` / `desk-tui` / `desk-web` | `cli/`、`tui/`、`web/` |
| 扩展：子 Agent / MCP / Task | `spawn_agent`、`[[mcp.servers]]`、`task` | `core/subagent/`、`core/mcp/`、`core/task/` |

## 1. ReAct Agent Loop

每步固定为 `plan → act → observe`：

```
step += 1
  → LLM（system prompt = 基础提示 + Skill 协议 + 记忆层）
  → 追加 assistant 内容块（thinking 块在前、原样保留）
  → stop_reason=tool_use：逐个执行工具，权限与错误都转成 tool_result
  → 终止判定：end_turn=成功；step >= max_steps=exceeded_max_steps；LLM 异常=llm_error
```

| 细节 | 行为 |
|---|---|
| 步数上限 | `max_steps`（默认 20，`DESK_MAX_STEPS` / `[agent] max_steps`） |
| 工具执行 | 同一步内多个 tool_use 串行执行，单个工具失败不终止 run |
| 输出被 `max_tokens` 截断 | 为未完成的 tool_use 补一条 error tool_result，保持消息配对合法 |
| 取消 | `session.cancel` 结束当前活跃 run（Web 停止按钮 / TUI `Ctrl+C`）；`CancelledError` → run 标记 `cancelled`，补写被中断工具的 `tool_result` 后照常落盘，后续对话可继续 |
| 上下文压缩 | 工具结果追加后、且 `context_pct >= auto_threshold` 时触发（见 §4） |

## 2. 事件流、trace 与回放

- **类型化模型**：命令（`core/bus/commands.py`）与事件（`core/bus/events.py`）均由 Pydantic v2 定义，
  经 `EventBus` 扇出到订阅者。
- **事件集**：`run.*` / `step.*` / `tool.call_started|finished|failed` / `llm.token|usage|model_selected` /
  `session.*` / `permission.requested|granted|denied` / `subagent.started|finished` / `skill.invoked` /
  `context.compacted` / `log.line` / `core.started`。
- **落盘**：每次 run 写 `~/.desk/sessions/<id>/runs/<run_id>/events.jsonl`，可逐条回放。
- **并发隔离**：每个 `EventWriter` 只归档本 run 及其子 Agent 的事件；多个 session 可同时运行，
  `events.jsonl` 互不串流（否则切回会话回放时会混入其他会话的步骤）。
- **三层 trace**：`ipc`（请求 / 推送原文）、`event`（事件）、`llm`（请求与响应，可用
  `DESK_TRACE_INCLUDE_LLM_PAYLOAD=0` / `[trace] include_llm_payload=false` 只留摘要），
  `desk trace [run_id] --layer --direction --raw --follow` 过滤查看。
- **回放**：`event.subscribe` 支持 `replay_from_run`，先回放 events.jsonl 再续实时流；
  TUI 用 `desk-tui --replay <run_id>`，Web 用「运行」视图。
- **断连不影响执行**：run 由 daemon 的任务持有，客户端断开只丢订阅；重连后重新订阅 + 回放即可恢复。

## 3. 权限审批（含 dry-run 预览）

### 3.1 决策链

```
静态 4 层（policy.py::trace_evaluate）
  tier1 deny_pattern    bash 黑名单（rm -rf / rmdir /s / format / mkfs / shutdown / reg delete …）
  tier2 outside_cwd     bash 越界路径启发式（/ 与 C:\ 绝对路径、UNC、~、..、$HOME、%VAR%、cd）
  tier3 allow_pattern   ToolPolicy.allow_patterns
  tier4 tool default    ALLOW / ASK / DENY
        ↓ 仅当可被缓存覆盖（bypassable_by_cache=True）
动态 2 层（manager.py::_trace）
  cache.session         本会话内存缓存 (session_id, tool_name)
  cache.global          ~/.desk/policy.toml 的 [always]，按工具名
```

tier1 / tier2 命中即**强制 ASK**（`forced=True`、`bypassable_by_cache=False`）：缓存与
`policy.toml` 放行都不生效，审批项只剩「单次允许 / 单次拒绝」（dry-run 预览仍可用）；客户端即使强行提交
`session_*` / `always_*_global`，服务端也降级为单次决策且**不写缓存**（防止一次屏障审批把
`bash` 整体预授权）。

### 3.2 六种决策

| 决策 | 生效范围 | 记忆位置 |
|---|---|---|
| `allow_once` / `deny_once` | 仅本次调用 | 不写缓存 |
| `session_allow` / `session_deny` | 当前 session | 内存 `cache.session`（session 关闭即回收） |
| `always_allow_global` / `always_deny_global` | 跨会话 | `~/.desk/policy.toml`（`cache.global`，按工具名） |

全局决策按**工具名**记忆：给 `bash` 点「全局允许」等于放行所有 bash（屏障命中的除外）。
要撤销就删掉 `policy.toml` 里对应条目。

### 3.3 各工具默认策略

| 工具 | 默认 | 说明 |
|---|---|---|
| `read_file` / `list_dir` / `read_image` / `note_save` / `skill_catalog` / `use_skill` | ALLOW | 只读或纯文本加载 |
| `agent_result` | ALLOW | 按 `run_id` 读取内存中后台子 Agent 的状态 / 最终结果，无外部副作用 |
| `write_file` / `task` | ASK | 改文件 / 改任务状态 |
| `bash` | ASK | 另有 deny 黑名单与越界启发式 |
| `spawn_agent` / MCP 工具 `{server}__{tool}` | ASK | 未在策略表登记 → 走兜底 ASK（原因显示「工具未登记策略，按默认 ask 处理」） |

内置工具的硬限制：文件类只接受 cwd 相对路径（拒绝绝对路径 / `..` / `~`）；`read_file` 超 512 KB 截断；
`write_file` 上限 1 MB；`bash` 输出超 64 KB 截断，`timeout` 取值 1–120s（默认 60）。

### 3.4 三端交互

| 端 | 操作 |
|---|---|
| CLI `desk chat` | `y`/`a`/`A`/`n`/`d`/`D` 六个字母，`p` 查看预览；屏障命中只接受 `y`/`n`（`p` 预览仍可用） |
| TUI | ↑↓ + Enter、数字 `1`–`6`、字母 `y/a/A/n/d/D`、鼠标点击选项、`p` 预览；界面显示审批超时倒计时 |
| Web | 弹窗 6 个决策按钮 + 1 个「Dry-run preview」；屏障命中只剩 2 个决策按钮（预览按钮保留）；`Esc` = 拒绝本次，点遮罩不关闭；弹窗显示审批超时倒计时与进度条 |

审批挂起期间：CLI 把后续输入当决策处理，TUI 禁用输入框并把边框标题改为 `permission required`；
服务端判定后（超时 / 另一客户端已处理）Web 自动关闭弹窗、TUI 自动移除审批控件。

审批超时（`DESK_PERMISSION_TIMEOUT_S`，默认 60s，`0` 不超时）按**拒绝**处理，决策值记为 `timeout`；
倒计时由服务端下发的绝对截止时间 `permission.requested.expires_at` 计算（`0` / 空值不显示）。
客户端断连或 session 关闭会让该 session 的全部待审批请求按 `deny_once` 收尾，不会永久挂起。

运行中的请求可以提前结束：

- **Web**：输入框旁发送按钮运行态显示旋转进度环与停止方块，点击即调用 `POST /api/sessions/<id>/cancel`；
  停止后本次 run 以 `cancelled` 收尾、按钮回到发送态，仍可继续发送下一条消息。
- **TUI**：运行中（含等待审批时）按 `Ctrl+C` 发送 `session.cancel` 结束当前请求；空闲时 `Ctrl+C` 退出。
- 取消时正在执行的工具会被终止（bash 会终止子进程树），事件流补 `tool.call_failed(error_class="cancelled")`；
  正在等待的审批自动回收，不会被误记为拒绝；被中断步骤会补错误 `tool_result`，保持 thread 消息序列合法。

### 3.5 dry-run 预览

返回**决策链**（命中层级 tier、原因、是否 forced）+ **只读副作用预览**：

| 工具 | 预览内容 |
|---|---|
| `bash` | `bash -n` 语法检查（只解析不执行）+ 静态危险特征标注（rm -rf、重定向覆盖、下载、包管理器等） |
| `write_file` | 目标已存在时给新旧内容 diff；新文件给「新增 N 字节 / 父目录是否存在」 |
| 文件类工具 | stat 元数据（存在性、大小、mtime） |

预览**不执行命令、不写入文件、不注册审批、不落盘**。若环境里找不到 bash，
预览会提示「跳过语法检查」而不是给一个假的「通过」（bash 探测顺序见 [RUNBOOK.md](RUNBOOK.md)）。

两点注意：决策链里的 `matched_rule`（正则原文）只随 IPC 返回，三端 UI 只展示 tier 与原因；
`read_file` / `list_dir` 等默认 ALLOW 的工具不会进入审批，因此也没有预览入口。

## 4. 会话记忆与上下文治理

```
~/.desk/sessions/<session_id>/
├── meta.json                 # 模式 / 状态 / run_ids / 时间戳
├── thread.jsonl              # Anthropic messages（逐行追加）
├── notes.md                  # 会话笔记（note_save 追加）
├── summary_<ts>.md           # 每次压缩落一份摘要
└── runs/<run_id>/events.jsonl
```

| 机制 | 行为 |
|---|---|
| 上下文分层 | 基础 system prompt → Skill 协议 / 显式 Skill → Global `~/.desk/context.md` → Project `.desk/context.md` → Session `notes.md` |
| tool_result 截断 | 超 `tool_result_limit`（默认 8000 字符）截断，保留前 `tool_result_keep`（4000）并标注省略字符数 |
| 自动压缩 | run 继续且 `context_pct >= auto_threshold` 时用 LLM 生成六段式交接摘要，替换消息列表；默认阈值 `0`（关闭，推荐手动压缩） |
| 手动压缩 | TUI `/compact`、Web 会话操作、`session.compact` RPC（可带 focus）；压缩前把原 thread 备份为 `thread_<ts>.jsonl.bak` |
| 会话恢复 | `session.list` 读磁盘 `meta.json`，daemon 重启后历史会话仍可读（单条损坏只跳过该会话） |

自动压缩默认关闭是刻意取舍：压缩会丢细节，宁可在上下文快满时手动 `/compact`。

## 5. 图片多模态（`read_image`）

内核工具化路线：**不引入 OCR / Pillow**，图片以 Anthropic image content block 进入 LLM 上下文，
由模型视觉能力识别。

```
用户消息（纯文本，含图片路径）
  → 模型调用 read_image{path}
  → 校验（存在 / png jpg jpeg gif webp / ≤5MB）→ base64 → image block
  → tool_result.content = [text, image]
  → 下一轮 LLM 请求做多模态识别
```

| 关注点 | 处理 |
|---|---|
| 权限 | 默认 ALLOW（与 `read_file` 同级），可被策略 / Skill 白名单收紧 |
| 超限 | 非图片格式、路径不存在、超 5MB → 返回中文错误结果，模型可换路径重试 |
| token 估算 | 图片按固定占位值估算，不把 base64 当文本算 token |
| 脱敏 | 事件流显示 `[image: media_type, size]` 占位符；trace 写盘前递归脱敏 image 块 |
| 引导 | `read_file` 遇到图片扩展名时提示改用 `read_image` |

## 6. IPC 通信安全（默认全部开启）

| 机制 | 实现 |
|---|---|
| 令牌认证 | daemon 每次启动生成 256-bit 随机令牌（**每次启动轮换**），写 `~/.desk/run/daemon.json`（POSIX 0600）；客户端先发 `core.hello {token, client}`，服务端 `hmac.compare_digest` 常数时间校验；未认证连接只允许 hello，其余返回 `-32001` 并断开；令牌绝不进日志 / trace |
| TLS 传输加密 | 每次启动生成一次性自签证书（ECDSA P-256，SAN 含 host / 127.0.0.1 / localhost），私钥与证书落 `~/.desk/run/desk.key|crt`；客户端以 run 文件中的证书 PEM 为**唯一信任锚**，其他证书在握手阶段即被拒 |
| 应用层防重放 | 每请求带 `seq`（每连接从 1 递增）与 `ts`（epoch 秒）；服务端拒绝 `seq <= last_seq` 或 `\|now-ts\| > 60s`，返回 `-32005`；`permission.respond` 依赖一次性 `tool_use_id`，响应后即出队 |

连接流程：

```
客户端 → 读 ~/.desk/run/daemon.json（token / port / 证书）
       → TLS 握手（证书固定校验服务端）
       → core.hello {token, client} → AUTHENTICATED
       → 正常命令 / 事件订阅
```

| 错误码 | 含义 | 状态 |
|---|---|---|
| `-32001` | 未认证 / 令牌错误 | 已启用 |
| `-32005` | 报文序号重复 / 时间戳过期 | 已启用 |
| `-32002` / `-32003` / `-32004` | 会话归属 / 限速 / 令牌过期 | 协议预留，未启用 |

关闭机制（仅本机调试）：`DESK_IPC_AUTH=0` / `[core] auth=false`、`DESK_IPC_TLS=0` / `[core] tls=false`，
启动时会打印 WARNING。验证：`tests/unit/core/transport/test_ipc_security.py`、红队脚本 `scripts/security_smoke.py`
（无令牌 / 错令牌 / 明文连接 / 伪造审批 / 重放 seq / 过期时间戳）。

## 7. 多客户端

| 能力 | CLI `desk chat` | TUI `desk-tui` | Web `desk-web` |
|---|---|---|---|
| 流式输出 | ✅ | ✅ 内联渲染 | ✅ WS 推送 |
| 分级审批 / dry-run | 字母 + `p` | 键盘 + 鼠标 + `p` | 按钮 + 弹窗预览 |
| 提前结束当前请求 | — | `Ctrl+C`（运行中取消，空闲退出） | 运行态发送按钮变停止按钮 |
| 审批超时倒计时 | — | ✅ 弹窗内实时倒计时 | ✅ 弹窗内倒计时 + 进度条 |
| 历史事件查看 / 回放 | `desk trace`（只查看） | `--replay <run_id>` | 运行视图（列表 + 回放） |
| 手动压缩 | — | `/compact` | 会话操作 |
| Skill 补全 | — | `/` 补全（命令 + Skill） | `/` 补全（命令 + Skill，方向键 + 鼠标选择） |
| 会话列表 | — | — | 仪表盘 + 侧栏 |

Web 走 HTTP/REST + WebSocket，不是直连 IPC：`desk-web` 是桥接客户端（daemon 未就绪时持续重连，
UI 显示离线）。安全上除 `web.token`（Bearer）外还有 CSRF cookie/header 双提交与 Origin 校验。

断线重连：TUI 每 2 秒重试连接、Web 桥接指数退避，重连后重新订阅（可带 `replay_from_run` 补历史）；
TUI 重连会新建一个 session，原会话历史仍可通过回放查看。`desk chat` / `desk run` 没有自动重连，断线即退出。

Web 聊天切换会话或从 Dashboard / Runs 返回时，会通过 `/api/sessions/<id>/timeline` 回放该会话的 run 事件流，
补全已发生的步骤、工具卡片、输出和审批记录（没有事件日志的旧会话退回 thread 历史）；同时按
`active_run_id` 恢复运行态与停止按钮。发送/停止按钮按**当前会话**判定运行态，多会话并行时互不干扰。

主要 REST 接口：`/api/bootstrap`、`/api/login`、`/api/status`、`/api/sessions`（增删查 / 关闭 / cancel / compact / timeline）、
`/api/skills`、`/api/permission/respond`、`/api/permission/preview`、`/api/runs`，实时流在 `/ws`（可带 `?replay=<run_id>`）。

## 8. 扩展能力

| 能力 | 说明 |
|---|---|
| 子 Agent | `spawn_agent` 冷启动隔离子 Agent（前台阻塞 / 后台并行），`agent_result` 取后台结果；事件桥接透传，TUI 内联展示 |
| 角色档案 | TOML 定义 `system_prompt` / `allowed_tools` / `model`；优先级 `.desk/agents/` > `~/.desk/agents/` > 内建（`executor` / `planner` / `reviewer`） |
| MCP | `[[mcp.servers]]` 配置 stdio / TCP，工具以 `{server}__{tool}` 前缀注册；单个 server 失败只记日志，不影响 Core 启动 |
| Task | `task(action=create/update/list/get)` 管理项目任务拆解、依赖与进度（原 4 个 `task_*` 工具已合并） |

## 9. 代码位置与测试

| 主题 | 文件 |
|---|---|
| Loop / 运行链路 | `core/engine/loop.py`、`core/engine/runner.py`、`core/engine/context.py` |
| 事件 / 落盘 / 回放 | `core/events/bus.py`、`core/events/writer.py`、`core/host/app.py` |
| 取消 / 活跃 run 跟踪 | `core/session/manager.py`、`core/tools/invocation.py`、`core/tools/builtin/bash.py` |
| 权限 | `core/permissions/policy.py`、`manager.py`、`preview.py`、`storage.py` |
| 会话 / 压缩 | `core/session/`、`core/compact/compactor.py`、`compact/budget.py` |
| 图片 | `core/llm/image_blocks.py`、`core/tools/builtin/read_image.py` |
| IPC 安全 | `core/transport/runfile.py`、`tls.py`、`socket_server.py`、`socket_client.py`、`bus/envelope.py` |
| 多端 | `cli/`、`tui/app.py`、`web/server.py`、`web/bridge.py`、`web/static/` |

测试位于 `tests/unit/`，按子系统组织：`core/permissions/`（policy / manager / preview / storage）、
`core/skills/`（loader / runtime / tools / workflow / builtin）、`core/session/`（历史 / 时间线 / 取消）、
`core/tools/`（路径安全 / read_image）、`core/transport/`（IPC 安全 / SocketServer）、
`core/events/`、`core/tasks/`、`core/llm/`、`core/compact/`、`core/engine/`（ExecutionContext）、
`core/host/`（运行环境与接线）、`tui/`、`web/`
（均为单元测试，无需启动 daemon）。测试目录与编写约定见 `tests/unit/README.md`。
