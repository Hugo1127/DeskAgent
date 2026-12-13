# 运维手册（RUNBOOK）

## 日常操作

### 启动守护进程

```bash
uv run desk-core            # 前台运行（推荐开发/调试）
uv run desk core start      # 后台静默运行，desk core stop 停止
```

默认监听 `127.0.0.1:9986`，按 `Ctrl+C` 优雅退出（前台模式）。
启动后连接信息（令牌 / 端口 / 证书指纹）写入 `~/.desk/run/daemon.json`，
客户端据此自动认证连接；令牌认证与 TLS 默认开启（见 [FEATURES.md](FEATURES.md) 第 6 节）。

### 验证连通

```bash
uv run desk ping
# → pong server=0.0.1 uptime=12ms latency=2ms
```

### 停止守护进程

```bash
uv run desk core stop        # 推荐：读 run 文件取 PID，优雅停止并清理 run 文件
```

兜底（手动杀进程）：

```bash
kill $(pgrep -f desk-core)          # POSIX
Get-Process desk-core,python -EA 0 | Stop-Process -Force   # Windows PowerShell
```

---

## 配置

优先级（低 → 高）：**内建默认值 → `~/.desk/config.toml` → `.desk/config.toml` → `.env` → 系统环境变量**。
设置 `DESK_CONFIG` 后**只读该文件**，不再叠加项目本地 `.desk/config.toml`。
`.env` 在读取 `DESK_CONFIG` **之前**加载，因此 `.env` 里的 `DESK_CONFIG` 也会生效。

### `~/.desk/config.toml` 全部小节

```toml
[core]
host = "127.0.0.1"
port = 9986
auth = true                # IPC 令牌认证（false 仅调试）
tls  = true                # IPC TLS（false 仅调试）

[logging]
level  = "INFO"
file   = "~/.desk/logs/core.log"
format = "text"            # text | json

[agent]
max_steps = 20

[llm]
default_model = "claude-sonnet-4-6"
# router = "static"        # 预留：static / rule_based / cost_budget

[trace]
enabled = true
file = "~/.desk/traces/daemon.jsonl"
include_llm_payload = true

[permission]
timeout_s = 60

[compaction]
auto_threshold = 0.0       # 0 = 关闭自动压缩，推荐手动 /compact
tool_result_limit = 8000
tool_result_keep = 4000

[[mcp.servers]]            # transport = "tcp" 时改用 host / port
name = "example"
transport = "stdio"
command = "/path/to/mcp-server"
args = []
env = {}

[web]
host = "127.0.0.1"
port = 9987
# token = ""               # 非空则启用登录认证（远程访问必设）
# log_file = "~/.desk/logs/web.log"
```

### `.env`

从 `.env.example` 复制后修改，存放本机配置与密钥（不提交 git）：

```bash
cp .env.example .env
```

### 环境变量

| 变量 | 默认值 | 说明 |
|------|--------|------|
| `DESK_CONFIG` | 空 | 设置后**只读**该文件，不再叠加项目本地 `.desk/config.toml`；未设置时先读 `~/.desk/config.toml` 再叠加 `.desk/config.toml` |
| `DESK_HOST` / `DESK_PORT` | `127.0.0.1` / `9986` | IPC 监听地址 / 端口 |
| `DESK_IPC_AUTH` / `DESK_IPC_TLS` | `true` / `true` | IPC 令牌握手 / TLS 加密（`0`/`false`/`no` 关闭，仅调试用；其他非空值都算开启） |
| `DESK_LOG_LEVEL` / `DESK_LOG_FORMAT` | `INFO` / `text` | 日志级别 / 格式（`text` / `json`） |
| `DESK_LOG_FILE` | `~/.desk/logs/core.log` | 日志文件路径（留空则仅输出 stderr） |
| `DESK_MAX_STEPS` | `20` | Agent 单次 run 最大步数 |
| `DESK_LLM_DEFAULT_MODEL` | `claude-sonnet-4-6` | 默认 LLM 模型 |
| `DESK_TRACE_ENABLED` / `DESK_TRACE_FILE` | `true` / `~/.desk/traces/daemon.jsonl` | trace 开关 / 路径 |
| `DESK_TRACE_INCLUDE_LLM_PAYLOAD` | `true` | `0` 时 LLM trace 只保留摘要（避免落盘敏感提示词） |
| `DESK_PERMISSION_TIMEOUT_S` | `60` | 审批超时秒数（`0` 不超时，超时按拒绝处理） |
| `DESK_COMPACT_THRESHOLD` | `0.0` | 自动压缩水位（`0` 禁用） |
| `DESK_COMPACT_TOOL_LIMIT` / `DESK_COMPACT_TOOL_KEEP` | `8000` / `4000` | tool_result 截断阈值 / 保留前缀（字符） |
| `DESK_WEB_HOST` / `DESK_WEB_PORT` | `127.0.0.1` / `9987` | Web 监听地址 / 端口（远程访问设 `0.0.0.0`） |
| `DESK_WEB_TOKEN` | 空 | Web 登录令牌（配置后启用认证，远程访问必设） |
| `DESK_WEB_LOG_FILE` / `DESK_TUI_LOG_FILE` | `~/.desk/logs/web.log` / `tui.log` | Web / TUI 日志路径 |
| `DESK_BASH_PATH` | 空 | 显式指定 bash.exe 路径（dry-run 语法检查用，优先级最高） |

---

## 开发

```bash
uv run ruff check src tests scripts   # lint
uv run mypy src                       # 类型检查
uv run pytest tests/ -v               # 全量测试
uv run pytest tests/unit/ -v         # 仅单元测试（无需启动 daemon）
uv run python scripts/gen_protocol_doc.py          # 重新生成 WIRE_PROTOCOL.md
uv run python scripts/gen_protocol_doc.py --check  # 校验协议文档与代码同源
```

---

## 日志

```bash
tail -f ~/.desk/logs/core.log        # daemon（DESK_LOG_FILE）
tail -f ~/.desk/logs/web.log         # desk-web（DESK_WEB_LOG_FILE）
tail -f ~/.desk/logs/tui.log         # desk-tui（DESK_TUI_LOG_FILE）
```

Windows PowerShell：`Get-Content "$env:USERPROFILE\.desk\logs\core.log" -Wait -Tail 20`。

`DESK_LOG_FILE` 置空即「只输出 stderr、不写文件」；日志文件不可写时自动降级为仅 stderr
并打一条 WARNING，进程继续运行。trace 落盘在 `~/.desk/traces/daemon.jsonl`，
用 `desk trace [run_id] --layer ipc|event|llm --follow` 查看。

---

## 权限 dry-run 预览的 bash 依赖

审批预览的 bash 语法检查（`bash -n`，只解析不执行）需要可执行的 bash。daemon 按以下顺序探测：

1. `DESK_BASH_PATH` 环境变量（显式指定 bash.exe 路径）
2. `PATH` 中的 `bash`
3. Git for Windows 常见安装位置（`C:\Program Files\Git\bin\bash.exe` 等）
4. 从 `PATH` 中的 `git` 可执行文件位置向上推导 Git 安装根目录（无需启动子进程）
5. `git --exec-path` 输出推导安装根目录（最后兜底，覆盖 git 经 shim 调用的场景）

Windows 上通常随 Git for Windows 自带 Git Bash。即使 **Git 安装在非默认位置（如 `D:\Programs\Git`）**，只要 `git` 在 daemon 的 PATH 中，第 4/5 步会自动推导出安装根目录并找到其 `bin/bash.exe` 或 `usr/bin/bash.exe`，语法检查照常可用。

**手动指定**（优先级最高）：启动 daemon 时带上环境变量：

```bash
DESK_BASH_PATH="D:\Programs\Git\usr\bin\bash.exe" uv run desk-core          # bash
$env:DESK_BASH_PATH="D:\Programs\Git\usr\bin\bash.exe"; uv run desk-core    # PowerShell
```

或将 Git 的 `usr/bin` 加入系统 PATH 后重启 daemon。

---

## 常见错误

| 报错 | 原因 | 处理 |
|------|------|------|
| `already running  (127.0.0.1:9986)` | 已有守护进程在运行 | `uv run desk core stop`（推荐）；兜底 `kill $(pgrep -f desk-core)` / `Get-Process desk-core,python -EA 0 \| Stop-Process -Force` |
| `error: core not running (127.0.0.1:9986)` | 未启动守护进程 | `uv run desk core start`（后台）或 `uv run desk-core`（前台） |
| `Address already in use` | 端口被其他进程占用 | `DESK_PORT=9987 uv run desk-core`（PowerShell：先 `$env:DESK_PORT=9987`） |
| `Config error: DESK_PORT must be an integer` | `.env` 或环境变量中端口值非整数 | 检查 `DESK_PORT` 的值 |
| 预览提示「未找到 bash，跳过语法检查」 | daemon 环境 PATH 无 bash，且 git 不在 PATH（自动推导失效） | 见上文「权限 dry-run 预览的 bash 依赖」：确认 `git` 在 daemon 的 PATH 中（可自动推导非默认安装位置），或设置 `DESK_BASH_PATH` / 加入系统 PATH 后重启 daemon |
| `PermissionError: [Errno 13] ...\.desk\logs\core.log`（ACL 正常、无进程占用、无杀软） | 进程完整性级别被降为 **Low**：工作区被沙箱工具打了 Low 标签，`.venv` 里的 `python.exe` 继承后无法写 Medium 的 `~/.desk` | 见 [WINDOWS_PERMISSIONS.md](WINDOWS_PERMISSIONS.md)：`icacls "<项目路径>" /setintegritylevel "(OI)(CI)M" /t /c /q` |
| `file logging disabled: cannot open ...`（WARNING） | 日志文件不可写（被占用 / 只读 / 权限 / 完整性级别），已自动降级为仅输出 stderr，进程继续启动 | 先按上一条排查；修复后重启 daemon 即恢复文件日志 |
