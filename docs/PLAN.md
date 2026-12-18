# 规划与设计（PLAN）

> **本文件内容均未实施**，仅记录方向、方案与验收标准。已实现能力见 [FEATURES.md](FEATURES.md)，
> Skill 机制见 [SKILLS.md](SKILLS.md)。实施任何一项后，应把结论迁到对应文档并从本文移出。

## 1. 总览

| 方向 | 现状 | 目标 | 预估 |
|---|---|---|---|
| 跨平台（§2） | Windows 可用；Linux 未验证 | Linux 一等公民，Windows 稳定化 | 6~9 人日 |
| 网络沙箱 L1（§3） | `bash` 用统一 ASK | 网络行为独立成强制审批层 | 0.5~1 人日 |
| 性能（§4） | 无基线数据 | A/B 级热点优化，降 CPU / 内存 | 2~3 人日 |
| Skill 后续（§5） | 加载流程已实现 | 资源目录、多 root、管理面 | 2~3 人日 |

优先级建议：网络沙箱 > 跨平台 M0/M1 > Skill 资源访问 > 性能（先做基线测量）。

## 2. 跨平台适配（Windows / Linux）

### 2.1 支持矩阵（目标态）

| 维度 | Windows | Linux |
|---|---|---|
| 版本 | Win10 22H2 / Win11 x64（ARM64 尽力而为） | Ubuntu 22.04 / 24.04、Debian 12、RHEL 9（glibc ≥ 2.35） |
| 架构 | x64 | x86_64、aarch64 |
| Python | 3.12.x（uv 托管） | 3.12.x |
| 终端 | Windows Terminal（推荐）、PowerShell 7 / 5.1、cmd | 任意 xterm-256color；legacy console 不支持 |
| 运行形态 | 前台 / 后台 / 计划任务 / Windows 服务 | 前台 / systemd (user 或 system) / 容器 |

非目标：macOS、图形安装包与冻结分发、逐条功能对等（能力降级 + 明确告知即可）、多实例共享状态目录。

### 2.2 已经做对的部分

- 依赖全为纯 Python 或双平台 wheel，不需要 `pywin32`；`uv.lock` 已是通用解析结果。
- 文件读写显式 `encoding="utf-8"`；路径统一 `pathlib` + `expanduser()`。
- 权限黑白名单同时覆盖 POSIX 与 Windows 语义（盘符 / UNC / `%VAR%` / `del /f` / `reg delete`）。
- IPC 用 TCP + 自签 TLS + 令牌，不用 Unix socket / 命名管道，协议层天然跨平台。
- 图片 MIME 用显式映射而非 `mimetypes`（注册表不可靠）。

### 2.3 关键平台耦合点

| ID | 位置 | 问题 | 严重度 |
|---|---|---|---|
| F-01 | `.gitignore` | `uv.lock` 未入库 → 两平台解析不可复现 | P0 |
| F-02 | `transport/runfile.py` | `pid_alive()` 用 `os.kill(pid, 0)`；Windows 上等于 `TerminateProcess` | P0 |
| F-03 | `cli/commands/core.py` | `desk core stop` 发 SIGTERM；Windows 上直接强杀，跳过清理链路 | P0 |
| F-04 | `cli/commands/core.py` | `Popen(start_new_session=True)` 在 Windows 被忽略，关终端带走 daemon | P0 |
| F-05 / F-06 | `tools/builtin/bash.py`、`permissions/preview.py` | 工具名 `bash`，实际是 `%COMSPEC%`；预览固定 `bash -n`，与执行解释器不一致 | P1 |
| F-09 | `core/host/config.py`、`transport/runfile.py`、`core/host/app.py` | 状态目录固定 `~/.desk`，服务账号下解析不可控 | P1 |
| F-10 | `transport/tls.py`、`runfile.py` | `chmod 0600` 仅 POSIX 生效，Windows 私钥依赖继承 ACL | P1 |
| F-15 | `core/mcp/client.py` | Windows 上 `npx` / `uvx` 是 `.cmd` shim，`create_subprocess_exec` 直接失败 | P2 |
| F-16 | `bash.py`、`mcp/client.py` | 超时只 `kill()` 直接子进程，孙进程残留 | P2 |
| F-12 / F-13 / F-14 | `bash.py`、`preview.py` | OEM 代码页输出按 UTF-8 解码；磁盘根 / loadavg 平台差异 | P2 |

> 完整 F-01~F-23 清单在历史版本 `CROSS_PLATFORM_PLAN.md` 中（已并入本文后删除）；
> 复现方式：F-02/F-03/F-04 用 20 行脚本即可；F-06 在 Windows 跑 `echo %OS%` 能看到
> 「预览通过、执行失败」。

### 2.4 方案要点

**① `hostenv` 平台抽象层**（把平台语义收口到一个包，业务只调抽象接口）

```
core/hostenv/
├── env.py          # HostEnv: family / shell / state_home / is_elevated / capability()
├── state.py        # state_dir() 及子路径；DESK_HOME 解析与创建 / ACL
├── process.py      # pid_alive / terminate / kill_tree / spawn_detached
├── shell.py        # ShellSpec 注册表 / detect / syntax_check / quote / decode
├── sysinfo/        # software_windows.py、software_linux.py、disk.py
└── capabilities.py # 能力声明，供工具描述与降级错误使用
```

迁移顺序（低风险优先）：`state.py` → `process.py` + `core.shutdown` → `shell.py` →
`sysinfo/*` → `capabilities.py`。

**② 进程与信号**

- 存活探测改 `psutil.pid_exists()` + `Process.is_running()`（不用 `os.kill`）。
- 停止通道改为协议命令：新增 `core.shutdown` RPC（受令牌保护），复用现有优雅关闭链路；
  兜底顺序 RPC（10s）→ 平台信号（POSIX SIGTERM）→ 平台强杀（Windows `taskkill /PID /T /F`、POSIX SIGKILL）。
- 后台启动用 `spawn_detached()`：POSIX `start_new_session=True`；Windows
  `DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP`，stdout/stderr 写
  `~/.desk/logs/core.bootstrap.log`（`DEVNULL` 会吞掉启动期崩溃信息）。
- Windows 额外注册 `SIGBREAK`，并用 `SetConsoleCtrlHandler` 监听 `CTRL_CLOSE_EVENT`。

**③ Shell 与命令执行**

保留工具名 `bash`（Skills、文档、历史会话都引用了它），实现改为 `ShellSpec`：

| 项 | 决策 |
|---|---|
| 内置 shell | `cmd`（无语法校验）、`powershell`、`pwsh`、`bash`（`bash -n`）、`sh`（`sh -n`） |
| 选择顺序 | 显式 `shell` 参数 → `DESK_SHELL` → 平台默认（Win：pwsh > powershell > cmd；Linux：bash > sh） |
| 预览一致性 | 预览与执行**共用同一个 ShellSpec**；无校验器时输出「该 shell 不支持静态语法校验」，不给「通过」 |
| PowerShell 校验 | `[System.Management.Automation.Language.Parser]::ParseInput(...)`，不执行 |
| 输出解码 | 按 `ShellSpec` 声明的编码（或 `locale.getpreferredencoding`）解码，`errors="replace"`；不强行 UTF-8 解 OEM |
| 进程树 | 超时/取消 `kill_tree()`：Windows `taskkill /T /F`，POSIX `killpg` → SIGKILL |
| 危险特征 | 现有正则保留，新增 PowerShell 组（`Remove-Item`/`ri`/`del`、`Stop-Process`、`Set-ExecutionPolicy`、`Invoke-WebRequest`/`iwr`、`Start-Process -Verb RunAs`），并加「命令名归一化」处理别名 |

**④ 状态目录与权限**

- 引入 `DESK_HOME`（默认仍是 `~/.desk`，零迁移），所有子路径由 `state_dir()` 派生，
  删掉散落的 `Path.home() / ".desk"` 与 `~/.desk/...` 字面量。
- 服务化场景必须在部署配置里显式设 `DESK_HOME`（如 `C:\ProgramData\DeskAgent`、`/var/lib/deskagent`），
  并在启动日志打印解析后的绝对路径。
- Windows 私钥保护：`DESK_HOME` 创建时收紧 ACL（`icacls ... /inheritance:r /grant:r "<user>:(OI)(CI)F"`）；
  `os.chmod` 保持现状（不要误以为它保护了 Windows）。
- `core/engine/runs.py` 的 `Path("runs")` 改为会话目录派生（cwd 在服务化后不可控）。
- 路径守卫加 Windows 保留名（`CON`/`NUL`/`COM1-9`）、尾随点空格、ADS 冒号，仅在 `os.name == "nt"` 启用。

**⑤ 子进程与 MCP**

- Windows `.cmd` shim：先 `shutil.which()`（按 `PATHEXT` 解析），命中 `.cmd/.bat` 时用
  `cmd.exe /d /s /c "<abs> <args>"` 加壳；配置里也允许直接写 `npx.cmd`。
- 事件循环：启动时断言 loop 支持子进程（必要时切 `WindowsProactorEventLoopPolicy`），加单测覆盖。

**⑥ 依赖与打包**

- 从 `.gitignore` 移除 `uv.lock` 并提交，CI 用 `uv lock --check` + `uv sync --locked`。
- 校验 wheel 收录 `web/static/**`、`core/skills/builtin/**/SKILL.md`、`core/agents/builtin/*.toml`；
  干净 venv 装 wheel 后 `desk --version`、`desk-web` 静态页可用。
- 版本号单一来源（`pyproject.toml` 或 `__version__` 二选一），`.python-version` 固定 3.12。

### 2.5 部署形态

| 形态 | 适用 | 关键约束 |
|---|---|---|
| 单机桌面（Windows） | 个人电脑，需要注册表 / 软件 / GPU 本机能力 | 用户身份运行；计划任务（`ONLOGON`）或 WinSW/NSSM 服务 |
| 单机桌面（Linux） | 开发机 / 工作站 | `systemd --user` + `loginctl enable-linger` |
| 无头服务器 + Web | 远程访问、长期运行 | 必须设 `DESK_WEB_TOKEN`；反向代理终止 TLS |
| 容器（core + web 同容器） | 演示、CI | 只能管理容器自身；必须挂 `/data`、设 token；基座用 Debian/Ubuntu（不用 Alpine） |
| WSL2 | Windows 上的 Linux 开发 | 只能管理 WSL，不作为交付形态 |

- Windows 服务**不要用 SYSTEM**（`~` 指向 systemprofile、权限过大）；session 0 无交互审批，
  必须配 Web 审批或接受「超时 = 拒绝」。
- `DESK_WEB_HOST` 改为非回环且 token 为空时应打 WARNING（与 IPC 降级告警同风格）。
- **不要**为「重启失败」手动加 `SO_REUSEADDR`：Windows 上它允许多个 socket 绑同端口，属安全退化。

### 2.6 验收（DoD 摘要）

- [ ] 两平台 `uv sync --locked` / `desk-core` / `ping` / `run` / `desk-tui` / `desk-web` 全通
- [ ] 两平台 `bash` 工具按各自 shell 执行，**预览结论 == 执行结果**
- [ ] 后台启动后关闭终端 daemon 存活；停止后 5s 内退出、run 文件清理、无孤儿进程
- [ ] `DESK_HOME` 生效且状态不外溢；私钥仅属主可读；非回环 + 无 token 有告警
- [ ] wheel 干净安装可用；systemd unit / WinSW 模板经一次真实安装验证
- [ ] README / RUNBOOK 无 POSIX-only 误导命令

### 2.7 里程碑

| 里程碑 | 内容 | 预估 |
|---|---|---|
| M0 基线 | 提交 `uv.lock`、建 CI 矩阵（ubuntu-22.04/24.04 + windows-latest）、双平台跑通现有测试 | 0.5d |
| M1 进程/信号 | `hostenv/process.py`、`state.py`、`core.shutdown`、`spawn_detached` | 2d |
| M2 Shell | `shell.py`、预览同源校验、输出解码、`kill_tree` | 1.5d |
| M3 能力工具 | Linux software 后端、disk/loadavg 修正、port 提示、MCP shim | 1.5d |
| M4 部署物 | systemd unit、WinSW/NSSM 模板、Dockerfile、防火墙/ACL 脚本 | 1d |
| M5 文档 | 平台分册、故障表增补 | 0.5d |

### 2.8 待决问题

1. Windows 默认 shell：PowerShell 7 优先（需用户装）还是 5.1（系统自带）？建议 7 优先、5.1 兜底。
2. `DESK_HOME` 默认值：保持 `~/.desk`（零迁移）还是 Windows 改 `%LOCALAPPDATA%`？建议保持 + 允许覆盖。
3. Windows 服务形态是否纳入 0.x 交付，还是只给「计划任务 + 前台」？
4. Linux 发行版优先级：Debian 系优先，RHEL / Arch 作为增量？
5. macOS 是否在本轮抽象层里预留（成本低但无测试资源）？

## 3. 网络沙箱（L1：强制网络审批层）

把「网络行为」从 bash 审批中独立出来，做成**不可被 `session_allow` / `always_*_global` /
`allow_patterns` / 缓存绕过**的强制层：网络命令永远需要当场确认（或按模式 block / allowlist）。

```toml
[sandbox]
mode = "ask"   # off | ask | block | allowlist
```

| 环节 | 设计 |
|---|---|
| 静态检测 | `policy.py` 新增 `NETWORK_HEURISTICS`（与 outside-cwd 启发式同构）：curl / wget / git clone\|fetch\|pull\|push / pip install\|download / npm install\|ci\|publish / ssh / scp / nc / telnet / ping / python urllib\|socket\|requests 等；边界匹配避免误伤（`cat curl.txt` 不命中） |
| 强制层 | `manager._trace()` 中置于 outside-cwd 之后、session 缓存之前：`ask` 强制 ASK（只接受单次决策、不写缓存）；`block` 直接拒绝；`allowlist` 只放行 `allow_patterns` 命中的网络命令 |
| 预览 | `permissions/preview.py` 命中网络规则时标注「将发起网络访问（目标不可静态确定）」 |

非目标：过滤代理 / 目的地级管控、`network.jsonl` 审计、MCP 子进程注入、AppContainer / 防火墙；
只覆盖 `bash` 这一路径。涉及文件：`core/host/config.py`、`permissions/policy.py`、`manager.py`、
`preview.py`、新增 `tests/unit/core/permissions/test_network_heuristics.py`。

## 4. 性能优化

**结论**：不整体重写 C++/Rust——单次 run 墙钟 80~95% 是 LLM 网络 I/O，本地 Python 只是胶水，
重写会作废 Skills / MCP 生态，收益趋近于零。任何优化前先做**基线测量**
（loop 内 LLM / 工具 / 事件分阶段计时 + 空闲 RSS / CPU 采样）。

### A 级：事件总线本地热点（最高 ROI）

- A1 事件发布并发扇出（当前串行 await 所有订阅者）
- A2 序列化只做一次（trace / 广播 / 落盘各自重复序列化）
- A3 TraceWriter 批量 flush（当前每条同步 flush，卡事件循环）
- A4 token 事件节流 + 不落盘（当前每个 token 逐条广播并写 events.jsonl）

### B 级：阻塞事件循环的同步调用

- B1 session 落盘复用文件句柄（当前每条消息 open/close）

> 原 B1/B2 的 `psutil` / 注册表采集已随 `system_query` 拆除移除，系统查询改由 Skill 走
> 异步子进程。

### C 级：端到端延迟

- C1 并行执行多个工具调用（当前串行 `for`）
- C2 prompt caching 增强（当前仅 system 与最后一个 tool schema 打 `cache_control`）
- C3 工具 schema 缓存（`tool_schemas()` 每步重建）

### D 级：资源占用

- D1 懒加载 anthropic / httpx（daemon 启动即 import 并构造 compact provider）
- D2 trace / events.jsonl 保留策略（轮转与清理）
- D3 缩短关闭看门狗限时（`_SHUTDOWN_WATCHDOG_S = 15.0`）

**明确不做**：整体 C++/Rust 重写、uvloop（Windows 不可用）、PyInstaller/Nuitka 冻结打包（属分发问题）、
orjson 替换（pydantic-core 已够快，A2 落地后再评估）。

**顺序**：基线测量 → A（A4 → A2 → A1 → A3）→ B → C → D。

## 5. Skill 后续

详见 [SKILLS.md](SKILLS.md) 第 8 节，摘要：

| 阶段 | 内容 | 验收 |
|---|---|---|
| P1 | Skill 资源目录访问（`PathPolicy` 读白名单 + `bash` 的 `cwd` 参数） | 带 `scripts/` 的 Skill 能读参考文件、跑脚本（仍走审批） |
| P2 | 多 root 发现（`[skills].dirs` / `DESK_SKILLS_DIRS`）、项目根探测 | 任意目录的 Skill 可见 |
| P3 | `skill.list` RPC + `desk skill list/show/doctor` + TUI / Web 列表 | 三端列表一致 |
| P4 | 解析诊断（非法 name、重名、超限）、install / 版本管理 | 写错的 Skill 不再静默消失 |

安全边界不变：Skill 目录默认只读，脚本只能经 `bash` 执行，`use_skill` 本身不授予任何工具。

## 6. 桌面管家工具集（清理 / 卸载 / 进程管理）

DeskAgent 的长期定位是**个人桌面管家**：用一句话指挥电脑完成监控、清理、卸载、进程管理等任务。
其中清理、卸载、结束进程都不可逆，落地时的硬约束是：

1. 默认 **dry-run 预览**（先列出将要删除 / 卸载 / 结束的对象）；
2. 预览后仍走**权限审批**，且这类操作应视为强制屏障（不接受「全局记住」）；
3. **白名单保护**：系统关键路径与关键进程不可触碰；
4. **审计**：每次破坏性操作写 `~/.desk/audit/operations.jsonl`。

规划中的数据与配置（均未实现）：

| 项 | 用途 |
|---|---|
| `~/.desk/clean_whitelist.toml` | 清理白名单 / 保护路径 |
| `~/.desk/audit/operations.jsonl` | 破坏性操作审计流水 |
| `[monitor]` 配置段 | 监控阈值与采样频率 |

当前的系统查询已由 [SKILLS.md](SKILLS.md) 的 `system-health` / `port-inspector` /
`installed-software` 只读实现；破坏性动作仍只通过 `bash` + 审批完成，尚无专用工具。
