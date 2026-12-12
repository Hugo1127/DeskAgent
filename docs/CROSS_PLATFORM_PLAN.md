# DeskAgent 跨平台（Windows / Linux）适配与部署方案

> 状态：**调研 + 方案，尚不涉及代码改动**（本文只定设计、边界与验收标准）。
> 适用版本：`DeskAgent 0.0.1`（`pyproject.toml`，Python `>=3.12,<3.13`，uv 管理环境）。
> **迁移说明**：`system_query` 工具已拆为 3 个内置 Skill（`port-inspector` / `installed-software` / `system-health`），
> 系统查询改由 Skill 通过 `bash` 执行；本文中涉及 `system_query`、psutil 后端与跨平台采集的章节保留作历史设计参考，
> 原文引用的 `tests/unit/test_system_query.py` / `test_software_query.py` 也已在迁移中删除。实际验收应以 Skill 的 shell 指令为准。
> 结论一句话：**工程可行性高（依赖层几乎无障碍），真正的成本集中在 4 个平台耦合面——进程/信号、Shell 与子进程、状态目录与权限、平台能力型工具；预计 6~9 人日可做到 Linux 一等公民 + Windows 稳定化。**

---

## 1. 目标与范围

### 1.1 支持矩阵（目标态）

| 维度 | Windows | Linux |
|------|---------|-------|
| 版本 | Windows 10 22H2 / 11（x64）；ARM64 列为"尽力而为" | Ubuntu 22.04 / 24.04 LTS、Debian 12、RHEL 9 系（glibc ≥ 2.35） |
| 架构 | x64 | x86_64、aarch64 |
| Python | 3.12.x（与 `requires-python` 一致，由 uv 托管） | 3.12.x（同上；RHEL 9 自带 3.9，靠 `uv python install 3.12` 解决） |
| 终端 | Windows Terminal（推荐）、PowerShell 7 / 5.1、cmd | 任意 xterm-256color 兼容终端；legacy console 不支持 |
| 进程模型 | 前台 / 后台（分离进程）/ 计划任务 / Windows 服务 | 前台 / systemd（user 或 system）/ 容器 |

### 1.2 非目标（本期不做）

- macOS 支持（代码里已无 darwin 分支诉求，但不在验收范围）。
- 图形安装包 / MSIX / 单文件 exe 冻结分发（`docs/PERFORMANCE.md` 已把 PyInstaller/Nuitka 列为"将来交付时再议"）。
- 跨平台**功能完全对等**：`software` 类查询在 Linux 上的覆盖度天然弱于 Windows 注册表（见 §3.5），以"能力降级 + 明确告知"为准，不追求逐条对齐。
- 多用户并发 / 多实例共享同一状态目录。

### 1.3 术语

- **平台耦合点**：任何依赖 OS 语义（信号、路径、权限、外部命令、编码）的代码位置。
- **能力型工具**：结果取决于宿主 OS 的工具（`system_query`、`bash`、`read_image` 的扩展名映射等）。
- **降级契约**：能力不可用时返回结构化 `unsupported_platform` 错误 + 可执行建议，而不是抛异常或返回错误数据。

---

## 2. 现状评估

### 2.1 已经做对的部分（这是"难度不大"的底气）

| 已有基础 | 位置 | 评价 |
|---|---|---|
| uv + PEP 621 + Hatchling，依赖全为纯 Python / 双平台预编译 wheel | `pyproject.toml` | 唯一缺口是 `uv.lock` 未入库（F-01） |
| 所有文件读写显式 `encoding="utf-8"` | `session/store.py`、`trace/writer.py`、`config.py` | 已规避 Windows 默认编码坑 |
| 路径统一用 `pathlib.Path` + `expanduser()`，无字符串拼接分隔符 | 全仓 | 未发现 `os.sep` 硬编码或 `\\` 拼接 |
| 权限黑白名单已同时覆盖 POSIX 与 Windows 语义（盘符 / UNC / `%VAR%` / `del /f` / `reg delete`） | `permissions/policy.py:41-51,87-94` | 是少见的"双平台原生"设计 |
| `path_guard` 同时拦盘符绝对路径、drive-relative、`~`、`..` | `tools/path_guard.py:13-23` | 语义正确，仅缺 Windows 保留名加固（F-20） |
| Windows 专用信号分支 + 关闭看门狗 | `core/app.py:369-387` | 方向对，但终止路径没走这里（F-03） |
| psutil 采集而非调用 `wmic`/`top` 解析文本 | `tools/builtin/query/monitor.py` | 最省事的跨平台选择 |
| 图片 MIME 用显式映射而非 `mimetypes`（注册表不可靠） | `llm/image_blocks.py:22-30` | 有意识的双平台决策 |
| IPC 统一 TCP + 自签 TLS + 令牌，不用 Unix socket / 命名管道 | `core/transport/` | 天然跨平台，协议层无需改 |
| Web 层是标准 HTTP/WS | `web/server.py` | 天然跨平台 |

### 2.2 平台耦合点清单

严重度：**P0** 阻断 Linux 交付或导致数据/进程损坏；**P1** 功能不可用或行为误导；**P2** 稳定性/安全加固；**P3** 文档与体验。

| ID | 位置 | 现象 | 影响 | 严重度 |
|----|------|------|------|--------|
| F-01 | `.gitignore:14` | `uv.lock` 被忽略，未入库 | 两平台解析结果不可复现；CI 无法 `uv sync --locked`；依赖升级不可审计 | P0 |
| F-02 | `transport/runfile.py:118-140` | `pid_alive()` 用 `os.kill(pid, 0)` 探测存活 | Windows 上 `os.kill` 的语义是 `TerminateProcess`（退出码 = 信号值），探测存在"击杀"风险；且 3.12 上错误处理缺陷会抛 `SystemError`（见 §3.1） | P0 |
| F-03 | `cli/commands/core.py:86-93` | `desk core stop` 用 `os.kill(pid, SIGTERM)` | Windows 上等价强制终止，绕过 `app.py` 的 SIGTERM 处理器：不清理 run 文件、不取消 run、不 flush trace；进程已退出时未捕获异常 | P0 |
| F-04 | `cli/commands/core.py:64-69` | `Popen(start_new_session=True)` | POSIX-only 参数，Windows 上被忽略 → 后台 daemon 仍附着父控制台，关终端/父进程退出会带走它 | P0 |
| F-05 | `tools/builtin/bash.py:49-53` | 工具名 `bash`，实际走 `create_subprocess_shell`（Windows = `%COMSPEC%`） | 模型按 POSIX 语法写命令在 Windows 必失败；工具描述与真实解释器不符 | P1 |
| F-06 | `permissions/preview.py:86-148` | dry-run 固定用 `bash -n` 做语法检查 | 与执行 shell 不一致：Windows 上"预览通过"但执行失败（审批依据失真，属安全问题） | P1 |
| F-07 | `tools/builtin/query/software.py:28,178-204`、`query/tool.py:61-64` | `software` 仅实现 winreg，Linux 直接返回"仅 Windows" | Linux 上能力缺失；工具描述硬编码 Windows-only | P1 |
| F-08 | `tools/builtin/query/port.py:20-34` | 采集失败时提示"Windows 需管理员" | Linux 非 root 同样看不到他人进程，提示与建议命令不对 | P1 |
| F-09 | `config.py:17-26`、`runfile.py:19`、`app.py:281,295` | 状态目录固定 `~/.desk`（`Path.home()`） | 服务账号/系统级服务下解析到 `systemprofile` / `/root`；无统一覆盖入口 | P1 |
| F-10 | `transport/tls.py:82-94`、`runfile.py:60-79` | 私钥/令牌 `chmod 0600` 仅 POSIX 生效 | Windows 上完全依赖继承 ACL；目录若权限过宽则私钥可读 | P1 |
| F-11 | 仓库根 | 无 `.github/`、无平台矩阵 CI；测试无平台跳过策略 | 回归只能靠手工；"Windows 能跑"不可持续 | P1 |
| F-12 | `bash.py:69`、`preview.py:139` | 子进程输出按 UTF-8 解码 | Windows 下 `cmd`/`netstat` 输出为 OEM 代码页（936），中文乱码；stdout 重定向时也可能 `UnicodeEncodeError` | P2 |
| F-13 | `query/monitor.py:296` | `overview` 固定 `disk_usage("/")` | Windows 上指向"当前盘根"，随 cwd 漂移 | P2 |
| F-14 | `query/monitor.py:86-90` | `getloadavg()` 无 Windows 特判 | psutil 在 Windows 返回 `(0,0,0)`，输出"0.00 / 0.00 / 0.00"而非"不可用" | P2 |
| F-15 | `core/mcp/client.py:50-57` | `create_subprocess_exec(command)` | Windows 下 `npx`/`uvx` 等 `.cmd` shim 不能直接 exec（`WinError 193`），MCP stdio 全挂 | P2 |
| F-16 | `bash.py:58-60`、`mcp/client.py:132-140` | 超时/关闭只 `proc.kill()` | 只杀直接子进程，孙进程残留（占端口、占文件锁） | P2 |
| F-17 | `core/app.py:372-377` | 关闭依赖 SIGINT/SIGTERM | Windows 服务/计划任务场景无优雅停止通道（`TerminateProcess` 不触发 handler） | P2 |
| F-18 | `core/runs.py:7` | `RUNS_DIR = Path("runs")` 相对 cwd | 服务化后 cwd 不确定，事件落点漂移 | P2 |
| F-19 | `config.py:525-537` | 只对 IPC 关闭告警 | `DESK_WEB_HOST=0.0.0.0` 且 token 为空时无告警（服务器部署主要暴露面） | P2 |
| F-20 | `tools/path_guard.py` | 未拦 Windows 保留名 / ADS / 尾随点空格 | `CON`、`x.`、`file:stream` 语义歧义 | P3 |
| F-21 | `core/app.py:407` | 依赖默认事件循环支持子进程 | 若第三方库设置 Selector 策略，`create_subprocess_*` 直接 `NotImplementedError` | P2 |
| F-22 | `README.md:45-56`、`docs/RUNBOOK.md:29-33,107-125` | 命令为 POSIX（`cp` / `kill $(pgrep …)` / `tail -f` / `bash.exe` 探测） | Windows 用户照抄失败 | P3 |
| F-23 | `pyproject.toml:11` vs `desk_agent/__init__.py` | 版本号两处维护 | 发布时漂移 | P3 |

> 复现方式：`F-02/F-03/F-04` 可在 Windows 上用 20 行临时脚本复现（起子进程 → 探测 → 观察退出码/是否存活），无需改动仓库；`F-06` 在 Windows 上用 `bash` 工具跑 `echo %OS%` 即可看到"预览通过、执行失败"。

---

## 3. 逐项方案

### 3.1 进程与信号（F-02 / F-03 / F-04 / F-17）

**问题本质**：POSIX 的"信号 = 可捕获的异步通知"在 Windows 上不存在等价物。CPython 的 `os.kill` 在 Windows 上除 `CTRL_C_EVENT`/`CTRL_BREAK_EVENT` 外一律走 `TerminateProcess`，退出码 = 信号值（[Python 文档](https://docs.python.org/3/library/os.html#os.kill)、[gh-125298](https://github.com/python/cpython/issues/125298)）。因此：

- `pid_alive()` 在 Windows 上**不是**存活探测，而可能是"以退出码 0 结束目标进程"。
- `desk core stop` 的 `SIGTERM` 在 Windows 上**永远不会**进入 `app.py:372` 注册的处理器，优雅关闭链路（取消 run、`stop_all()`、删 run 文件、flush trace）全部被跳过。

补充实测（本机 Windows 11 / CPython 3.12.7，仅作参考不构成依赖）：对子进程调用 `os.kill(pid, 0)` 返回 `None` 且子进程存活；对不可打开的 pid 则抛异常，并被 3.12 的错误处理缺陷包装成 `SystemError`（[gh-58689 / PR #128932](https://github.com/python/cpython/pull/128932) 已修，未进入 3.12.7）。**结论：无论版本如何，都不能把 `os.kill` 当跨平台原语用。**

**方案**

1. **存活探测**统一改为 `psutil.pid_exists(pid)` + `psutil.Process(pid).is_running()`（psutil 已是直接依赖，且是唯一能正确处理 Windows 句柄/权限的层）；保留 `pid == 0` / 负值等防御。
2. **停止通道改为协议命令**：新增 `core.shutdown` RPC（受现有令牌认证保护），`desk core stop` 统一走 RPC；收到后设置 `shutdown` 事件，复用 `app.py:379-403` 的现有清理链路。
   - 保底顺序：RPC（10s 超时）→ 平台信号（POSIX `SIGTERM`）→ 平台强杀（Windows `taskkill /PID <pid> /T /F`，POSIX `SIGKILL`）。
   - 好处：一套代码、两个平台行为一致，且"停止"这个动作变成可审计的 IPC 记录（trace 里可见）。
3. **后台启动分离**：`spawn_detached()` 抽象
   - POSIX：`start_new_session=True`（现状正确）。
   - Windows：`creationflags = DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP`，stdout/stderr 重定向到 `~/.desk/logs/core.bootstrap.log`（`DEVNULL` 会吞掉启动期崩溃信息，现状 `core.py:67-68` 就有这个问题——启动失败只剩一句"未就绪"）。
   - 校验：`desk core start` 返回前用"RPC ping + 父进程退出后仍存活"双条件确认，而不是仅 ping。
4. **优雅退出兜底**：Windows 上额外注册 `signal.SIGBREAK`（Ctrl+Break），并监听 `CTRL_CLOSE_EVENT`（通过 `SetConsoleCtrlHandler`，可用 `ctypes` 少量代码实现）；容器/systemd 场景继续用 SIGTERM。

**验收**：Windows 上 `desk core start` 后关闭启动它的终端 → daemon 仍存活且 `desk ping` 通；`desk core stop` → 进程 5s 内退出、`~/.desk/run/daemon.json` 被删除、trace 文件最后一行完整；Linux 上 `systemctl --user stop` 同样 5s 内退出、无孤儿进程。

---

### 3.2 Shell 与命令执行（F-05 / F-06 / F-12 / F-16）

**问题本质**：`bash` 是工具名，不是实现。当前实现是 `asyncio.create_subprocess_shell()`，在 Linux 上等于 `/bin/sh -c`（注意：也不一定是 bash），在 Windows 上等于 `%COMSPEC% /c`（cmd.exe）。而 dry-run 预览却固定调用 `bash -n` 做语法检查（`preview.py:119-148`）。→ **"预览说的"和"实际执行的"不是同一个解释器**，这在权限审批场景是硬伤。

**三种路线**

| 方案 | 做法 | 优点 | 缺点 | 结论 |
|---|---|---|---|---|
| A 双平台原生 | Windows 默认 `powershell.exe`/`pwsh`，Linux 默认 `sh`/`bash`；工具描述按平台声明语法 | 无额外安装依赖；贴近系统管理场景（`Get-Process`、`sc`、`systemctl`） | 模型习惯的 POSIX 命令在 Windows 失效；权限黑名单需补 PowerShell 动词 | **推荐** |
| B 统一 Git Bash | Windows 强制要求 Git for Windows，全平台都用 bash | 语义完全一致，预览链路不变 | 引入强外部依赖；MSYS 路径翻译（`C:\` ↔ `/c/`）会破坏 `path_guard` 与工具间路径一致性 | 不推荐 |
| C 显式多 shell | `shell` 参数 + `DESK_SHELL` 配置，默认按平台 | 灵活、可测试、渐进迁移 | 需要维护多套语法校验与危险特征 | 采纳为 A 的扩展 |

**推荐形态（A + C）**

- 新增 `ShellSpec`：`{name, exe, argv_prefix, syntax_checker, quote_rules, dangerous_hints}`。
- 内置：`cmd`（`cmd.exe /d /s /c`，无语法校验器）、`powershell`（`powershell.exe -NoProfile -NonInteractive -Command`）、`pwsh`、`bash`（`bash -n`）、`sh`（`sh -n`）。
- 选择顺序：显式 `shell` 参数 → `DESK_SHELL` → 平台默认（Windows：`pwsh` > `powershell` > `cmd`；Linux：`bash` > `sh`）。
- **预览与执行共用同一个 `ShellSpec`**：语法校验器为 `None` 时，预览必须输出"该 shell 不支持静态语法校验（未执行）"，而不是给"✓ 通过"。这一条建议作为硬性设计约束写进代码注释与测试。
- PowerShell 真语法校验（不执行）：`[System.Management.Automation.Language.Parser]::ParseInput($cmd, [ref]$tokens, [ref]$errors)`，成本极低，收益是 Windows 上预览终于可信。
- 工具命名：**保留 `bash` 这个名字**（Skills、文档、prompt、历史会话都引用了它），但在描述里动态注入当前平台解释器与语法提示；新增 `shell` 参数用于覆盖。改名收益低、破坏面大（`docs/SKILLS.md` 的白名单按工具名匹配）。
- 危险特征：`permissions/policy.py` 现有正则保留，新增 PowerShell 组（`Remove-Item`/`ri`/`del` 别名、`Stop-Process`、`Stop-Computer`、`Set-ExecutionPolicy`、`Invoke-WebRequest`/`iwr`、`Start-Process -Verb RunAs`）。**注意**：PowerShell 别名（`ri`、`rm`、`ls`）会让正则黑名单漏判，建议在 M3 加一个"命令名归一化"步骤（解析首 token，别名表映射），纯静态检查、不执行。
- 输出解码：子进程 stdout 按 `locale.getpreferredencoding(False)` 解码并 `errors="replace"`，或由 `ShellSpec` 声明首选编码（Windows OEM 码页 ≠ ANSI 码页，稳妥做法是按 `sys.stdout.encoding` 或 `chcp` 探测，失败即 `replace`）；同时 `read_file` 已有 UTF-8 策略不动。**不要**在 Windows 上强行按 UTF-8 解码 OEM 输出。
- 进程树：超时/取消时按 `ShellSpec` 走 `kill_tree()`——Windows `taskkill /T /F`（或 Job Object，见 §4），POSIX `os.killpg(os.getpgid(pid), SIGTERM)` → 超时 `SIGKILL`。

**验收**：同一个命令在 Windows（`shell=powershell`）与 Linux（`shell=bash`）上，预览的"是否通过"与实际执行结果一致（构造 10 条正例/反例）；超时用例执行后 `psutil.Process(pid).children(recursive=True)` 为空。

---

### 3.3 子进程与 MCP（F-15 / F-21）

- **Windows `.cmd` shim**：`npx`、`uvx`、`pnpm` 在 Windows 上是 `npx.cmd`，`CreateProcess` 不能直接执行 `.cmd`。方案：启动前用 `shutil.which(command)`（`shutil.which` 会按 `PATHEXT` 解析）→ 若命中可执行则用绝对路径；若命中 `.cmd/.bat` 则走 `cmd.exe /d /s /c "<abs> <args>"`（注意参数引号，`asyncio.create_subprocess_exec` 不经过 shell，需自己加壳）。配置里也应允许写 `command = "npx.cmd"`，二者都要工作。
- **事件循环**：Python 3.8+ 在 Windows 默认 `ProactorEventLoop`，子进程可用。风险是第三方/测试代码切到 `SelectorEventLoopPolicy` 后 `create_subprocess_*` 抛 `NotImplementedError`。方案：启动时（`CoreApp.run` 入口）断言 `asyncio.get_running_loop()` 支持子进程（`hasattr(loop, "subprocess_exec")` 不足，直接 `type(loop).__name__` 判定 + 兜底 `asyncio.set_event_loop_policy(WindowsProactorEventLoopPolicy())`），并加一条单测覆盖。
- **外部工具可用性探测**：`nvidia-smi` 在 Windows 通常在 `System32`，Linux 在 `/usr/bin`，都靠 PATH 即可；但 `nvidia-smi` 的退出码/输出格式在 WSL 与原生不同，`monitor.gpu` 已做"不可用即提示"，保持。
- **说明**：`bash.py` 的 64KB 截断、`invocation.py` 的 120s 超时是平台无关的，不动。

---

### 3.4 状态目录、文件权限与原子写（F-09 / F-10 / F-18 / F-20）

**现状**：所有状态集中在 `~/.desk`（`Path.home()`），写入用"临时文件 + `Path.replace`"（`runfile.py:72-79`，跨平台正确），权限用 `os.chmod(0600)`（POSIX 生效，Windows 只改只读位）。

**方案**

1. **引入 `DESK_HOME`**（默认仍是 `~/.desk`，保持向后兼容）：所有子路径（`run/`、`logs/`、`sessions/`、`traces/`、`policy.toml`、`skills/`、`agents/`、`context.md`）统一由 `state_dir()` 派生，删除散落的 `Path.home() / ".desk"` 与 `Path("~/.desk/...")` 字面量（当前分布在 `config.py`、`runfile.py`、`app.py:281,295`、`skills/loader.py`、`agents/loader.py`、`runner.py:171`、`tui/__main__.py:11`、`permissions/storage.py:10`）。
   - 为什么不直接换 `platformdirs`：会改变现有的用户可见路径与迁移成本；`~/.desk` 在两个平台上都合法且可预测，**保持一致比"符合各平台惯例"更重要**。目录布局由 `DESK_HOME` 解决服务账号问题即可。
2. **服务化默认值**：Windows 服务（非用户账号）与 Linux 系统服务下，文档/unit 文件里**必须**显式设 `DESK_HOME`（如 `C:\ProgramData\DeskAgent`、`/var/lib/deskagent`），并在启动日志里打印解析后的绝对路径（现在 `app.py:367` 只打印 config，看不到 state 根）。
3. **Windows 私钥保护**：`DESK_HOME` 创建时在 Windows 上收紧 ACL（`icacls "<dir>" /inheritance:r /grant:r "<user>:(OI)(CI)F"`），或至少文档化"`~/.desk` 必须在用户目录内、不得放共享盘"。`os.chmod` 保持现状（不误以为它保护了 Windows）。TLS 私钥是本地 IPC 的信任锚（`docs/COMMUNICATION_SECURITY.md`），这一条建议列为 P1 的验收项而非可选项。
4. **相对路径收口**：`core/runs.py:7` 的 `Path("runs")` 改为 `state_dir()/sessions/...` 的派生（目前 `app.py` 已优先从 `~/.desk/sessions/*/runs/...` 找 `events.jsonl`，说明设计意图本来就是会话目录，只是 `runs.py` 还留了 cwd 相对路径）。服务化后 cwd 不可控，这是必然要改的。
5. **Windows 路径加固（P3）**：`path_guard` 增加保留名（`CON/PRN/AUX/NUL/COM1-9/LPT1-9`）、末尾点/空格、`:`（ADS）检查；仅在 `os.name == "nt"` 时启用，避免误伤 Linux 合法文件名。
6. **大小写不敏感**：session/run/skill id 均为小写十六进制/短名，风险低；但 `glob` 在 Windows 上可能重复命中（同一文件的两种大小写），`SessionStore.list_sessions()` 建议按 `resolve()` 去重（P3）。

**验收**：`DESK_HOME` 指向任意可写目录时，daemon 只在该目录下产生状态（用 `procmon`/`strace` 或简单的"目录快照 diff"验证）；Windows 上 `icacls` 显示私钥仅属主可读；卸载/停止后 `run/daemon.json` 一定不存在。

---

### 3.5 平台能力型工具（F-07 / F-08 / F-13 / F-14）

#### 3.5.1 `system_query.software`

| 平台 | 数据源 | 覆盖度 | 备注 |
|---|---|---|---|
| Windows | 注册表 Uninstall 三视图（现有实现，`software.py:193-195`） | 高 | 已去重、已过滤系统组件 |
| Debian/Ubuntu | `dpkg-query -W -f='${Package}\t${Version}\t${Status}\n'` | 高 | 需处理 `Status` 含 `installed` 过滤 |
| RHEL/Fedora | `rpm -qa --qf '%{NAME}\t%{VERSION}-%{RELEASE}\n'` | 高 | 只读、无需 root |
| Arch | `pacman -Q` | 高 | |
| 通用补充 | `snap list`、`flatpak list --columns=application,version` | 中 | 存在才启用 |
| 其他发行版 | 无 | 低 | 返回降级提示 |

设计：`SystemSoftwareBackend` 协议 + 后端注册表，按"探测哪个命令存在"选择；单一后端失败不影响其他；结果统一为 `(name, version, source)` 再格式化。探测结果缓存 60s（软件列表变更慢，避免每次工具调用都 fork）。
**不接受**的做法：解析 `ls /usr/share/applications`（只覆盖 GUI 桌面项，不是"已安装软件"）。
**降级契约**：当前非 Windows 平台返回的是"成功"文本（`software.py:186-190`），客户端/模型无法区分"查完了没有"与"这个平台不支持"。建议统一为 `ToolResult(is_error=True, error_type="unsupported_platform", content="...支持范围与替代查询方式")`，与 §1.3 的定义一致。

#### 3.5.2 `system_query.port`

- 采集层（psutil）跨平台一致；差异在**可见性**与**建议命令**：
  - Windows：非管理员看不到其他人进程的 `pid`（`AccessDenied`）；建议 `taskkill /PID /T /F`（已有）。
  - Linux：非 root 同样受限（`/proc/<pid>/` 属主可读），且 `psutil.net_connections()` 在部分内核上需要 `CAP_NET_ADMIN` 才有完整信息。
- 方案：错误信息与建议按平台生成（"Windows：以管理员身份运行；Linux：`sudo` 或 `ss -lptn 'sport = :<port>'`"），并在结果里区分"没有进程占用"与"看不到进程"（当前二者都表现成 `free` 或异常，容易误导模型）。这是**模型可观测性**问题，值得改。

#### 3.5.3 `system_query.monitor`

- `overview` 的磁盘根：Windows 用 `os.environ.get("SystemDrive", "C:") + "\\"`，Linux 用 `/`。
- `cpu.loadavg`：Windows 上直接输出 `load average: not available on Windows`（psutil 返回 `(0,0,0)`，不要展示假数据）。
- `battery`：笔记本 Windows 与 Linux 均有；台式机返回"no battery"，现状 OK。
- `disk`：`psutil.disk_partitions(all=False)` 在 Windows 只返回固定盘（不含网络盘），在 Linux 只返回物理挂载——语义不同但可接受，建议在输出里带上 `all=False` 的说明，避免模型误判"磁盘只有一块"。
- `gpu`：`nvidia-smi` 两侧通用；Linux 上无 NVIDIA 驱动时错误信息不同，保持现状。

**验收**：Linux 上 `system_query(category='software', name_filter='python')` 返回真实版本；Windows 上不回归；两侧 `monitor.overview` 的 disk 行指向系统盘/根。

---

### 3.6 终端、编码与 TUI（F-12 / F-22）

| 事项 | Windows | Linux | 方案 |
|---|---|---|---|
| 控制台编码 | 控制台走 UTF-16 API（PEP 528）通常正常；**重定向到文件/管道时**回退到 ANSI 码页（936）→ 中文/emoji 可能 `UnicodeEncodeError` | 一般 UTF-8 | 入口处 `sys.stdout.reconfigure(encoding="utf-8", errors="replace")`（TUI 除外）；文档建议 `PYTHONUTF8=1`；服务/计划任务里显式设置环境变量 |
| TUI（Textual） | Windows Terminal 良好；legacy conhost 缺 truecolor / resize 事件，可能出现花屏 | 正常 | 文档标注"Windows 需 Windows Terminal 或 PowerShell 7"，并在启动时检测 `WT_SESSION`/`TERM_PROGRAM` 给出警告（可选） |
| 日志中文 | `logging` 写 stderr 同样受上面影响 | 正常 | 与上面同一处理；文件 handler 已 UTF-8，不变 |
| 换行 | 写 JSONL 用 `\n`，`open(..., "a")` 在 Windows 会做 `\r\n` 转换 | `\n` | `thread.jsonl`/`events.jsonl` 是"按行解析"，`\r\n` 可被 `splitlines()` 处理，**不是 bug**；但若将来做字节级校验需统一 `newline="\n"`。建议顺手统一（P3） |
| 文档命令 | `cp`、`tail -f`、`kill $(pgrep …)` 不可用 | 可用 | README/RUNBOOK 加 Windows 对照（`Copy-Item`、`Get-Content -Wait`、`Stop-Process`） |

---

### 3.7 网络与安全（F-10 / F-19 / F-17）

- **绑定与防火墙**：默认 `127.0.0.1`，Windows 首次监听通常不弹防火墙（回环）。改为 `0.0.0.0`（`DESK_WEB_HOST`）会触发 Defender 提示，需要文档化的 `New-NetFirewallRule`（见 §7.3）。Linux 上 `ufw`/`firewalld` 同理。
- **SO_REUSEADDR**：asyncio 在 Windows 上默认不设 `SO_REUSEADDR`（POSIX 才设），因此不存在"Windows 上端口被半关闭连接抢占"的经典问题；**不要**为了"修复重启失败"手动加 `reuse_address=True`——在 Windows 上它允许多个 socket 绑同一端口，属安全退化。这一条建议写进代码注释。
- **TLS 私钥**：见 §3.4-3；另注意 `ssl.SSLContext.load_cert_chain` 在两平台行为一致（PEM），无需改。
- **Web 暴露面**：`DESK_WEB_HOST != 127.0.0.1/::1` 且 `web.token` 为空时，启动打 WARNING（与 `_warn_ipc_security_downgrade` 同风格）。这是部署到服务器时最容易踩的坑，成本一行。
- **服务身份**：Windows 服务以 SYSTEM 运行时，权限过大且 `~` 指向 systemprofile；Linux 系统服务同理。方案统一为"专用账号 + 显式 `DESK_HOME`"（§7）。

---

### 3.8 依赖、打包与入口（F-01 / F-23）

**依赖矩阵（CPython 3.12 / x86_64）**

| 依赖 | Windows | Linux (glibc) | 说明 |
|---|---|---|---|
| pydantic / pydantic-core | ✅ wheel | ✅ wheel | Rust 编译产物，双平台预编译 |
| anthropic / jiter / httpx[socks] | ✅ | ✅ | jiter 有双平台 wheel；socksio 纯 Python |
| textual / rich / markdown-it-py | ✅ | ✅ | 纯 Python；能力差异在终端（§3.6） |
| psutil | ✅ wheel | ✅ wheel | 部分指标需提权（§3.5） |
| cryptography | ✅ wheel | ✅ wheel | **musl（Alpine）需源码编译** → 容器基座用 Debian/Ubuntu |
| fastapi / starlette / uvicorn | ✅ | ✅ | 纯 Python |
| uvicorn[standard] → uvloop | ❌ 不装 | ✅ | uvicorn 自带 marker 已正确（`sys_platform != 'win32'`），`uv.lock` 中已体现 |
| uvicorn[standard] → httptools / watchfiles / websockets | ✅ wheel | ✅ wheel | |
| dev: ruff / mypy / pytest | ✅ wheel | ✅ wheel | |

结论：**不需要任何"Windows 专属依赖"或"Linux 专属依赖"**，也不需要 `pywin32`。`uv.lock` 现有内容已经是 universal resolution（含 `uvloop` 的 `sys_platform` marker 与 `pytest` 的 `colorama` marker），直接入库即可。

**动作**

1. 从 `.gitignore` 移除 `uv.lock`，提交锁文件；CI 用 `uv lock --check` + `uv sync --locked`。这是跨平台一致性的**唯一硬保证**，也顺带解决"两平台装出不同 psutil/pydantic"的隐患。
2. `pyproject.toml` 增加 `[tool.uv]` 兜底（可选）：`required-version`（避免老 uv 解析差异）。不建议加 `environments`（会人为限制跨平台解析）。
3. **wheel 数据文件**：`web/static/**`、`core/skills/builtin/**/SKILL.md`、`core/agents/builtin/*.toml` 必须进 wheel。Hatchling 默认收录包目录下文件，但 `pyproject.toml:33-34` 只声明了 `packages`，**验收必须包含**"在干净 venv 里 `pip install <wheel>` 后 `desk-web` 能加载静态页、skill 能被列出"。建议加一条构建后检查（`unzip -l` / `python -c "import importlib.resources"`）。
4. **入口脚本**：`desk`/`desk-core`/`desk-tui`/`desk-web` 由 console_scripts 生成 `.exe`（Windows）与无扩展名脚本（Linux），无需改动；文档里区分 `uv run desk` 与 `uv tool install deskagent` 后直接 `desk`。
5. **版本号单一来源**：`pyproject.toml` 与 `desk_agent/__init__.py` 二选一（建议 `hatch` 动态读取 `__version__`，或反过来由构建注入），避免发布时漂移。
6. **`.python-version` 固定 3.12**：uv 在两平台都能自动安装（Linux 尤其重要，RHEL 9 自带 3.9）。

---

### 3.9 测试与脚本（F-11）

- 现有测试大体是跨平台的（socket、tmpdir、假 `winreg` 注入），主要问题：
  - `tests/unit/test_system_query.py:40-46` 只对 monitor 的 9 个 scope 断言"非错误"；`test_software_query.py` 用假 `winreg` 覆盖了 Windows 分支，但 Linux 上 `software` 目前只会短路到"仅 Windows 可用"的提示文本（`software.py:178-190` 返回**成功**结果而非 `unsupported_platform` 错误），新后端没有对应测试。
  - `test_permission_preview.py:401` 已有 `skipif(shutil.which("bash") is None)`——正确的模式，可推广。
- 目标：**核心逻辑 0 skip（用替身），外部工具缺失才 skip 且必须带 reason**。
- 平台替身设计：把"OS 探测"收敛到 `hostenv` 后，测试通过注入 `HostEnv(is_windows=True, ...)` + 假命令（`dpkg-query`、`nvidia-smi`、`taskkill`）覆盖两个分支，不需要真的开两台机器跑单测。
- 脚本：`scripts/*.py` 目前无 POSIX 专属调用（已核查），但 `RUNBOOK` 里的 `pgrep` 兜底命令需补 Windows 版；`scripts/occupy_port.py` 天然跨平台。

---

## 4. 目标架构：`hostenv` 平台抽象层

> 定位：把"平台语义"收口到**一个包**，业务代码只调用抽象接口。不追求抽象所有 OS 能力，只抽象"当前确实分叉"的 6 类。

```
src/desk_agent/core/hostenv/
├── __init__.py        # HostEnv 单例 + 能力表
├── env.py             # HostEnv: is_windows / family / arch / is_elevated / shell
├── state.py           # state_dir() 及子路径；DESK_HOME 解析与创建/ACL
├── process.py         # pid_alive / terminate / kill_tree / spawn_detached
├── shell.py           # ShellSpec 注册表 / detect / syntax_check / quote / decode
├── sysinfo/
│   ├── software_windows.py
│   ├── software_linux.py     # dpkg / rpm / pacman / flatpak / snap
│   └── disk.py               # 系统盘根 / 挂载点语义
└── capabilities.py    # 能力声明（供工具描述与降级错误使用）
```

**接口草案（签名级，非实现）**

```python
# env.py
@dataclass(frozen=True)
class HostEnv:
    family: Literal["windows", "linux", "other"]
    shell: ShellSpec
    state_home: Path
    is_elevated: bool
    def capability(self, name: str) -> bool: ...

# process.py
def pid_alive(pid: int) -> bool: ...
async def terminate(pid: int, *, timeout_s: float = 10.0) -> bool: ...
async def kill_tree(pid: int) -> None: ...
def spawn_detached(argv: list[str], *, env: dict[str, str], cwd: Path, log: Path) -> int: ...

# shell.py
@dataclass(frozen=True)
class ShellSpec:
    name: Literal["bash", "sh", "cmd", "powershell", "pwsh"]
    argv_prefix: tuple[str, ...]
    syntax_checker: Callable[[str], Awaitable[tuple[bool, str]]] | None
    preferred_encoding: str | None
def detect_shell(explicit: str | None = None) -> ShellSpec: ...
```

**能力表（示例）**

| capability | Windows | Linux | 用途 |
|---|---|---|---|
| `shell.syntax_check` | `pwsh`/`powershell` 有；`cmd` 无 | `bash`/`sh` 有 | 预览一致性 |
| `query.software` | ✅ | ✅（按发行版） | 工具描述与降级 |
| `query.port.full_visibility` | 管理员 | root / `CAP_NET_ADMIN` | 错误提示 |
| `process.detach` | ✅（creationflags） | ✅（setsid） | 后台启动 |
| `security.file_acl` | ✅（icacls） | ✅（chmod） | 私钥保护 |

**改动边界（重要）**

- `bash` 工具名、`system_query` 的 `category/scope` 参数、IPC 协议、`~/.desk` 默认布局 **均不破坏**；新增的 `shell` 参数、`DESK_HOME`、`DESK_SHELL`、`core.shutdown` 都是**增量**。
- 工具描述（`description` / `input_schema`）改为按平台生成字符串；这是"模型可见"的改动，需要同步 `docs/SKILLS.md` 与 `docs/WIRE_PROTOCOL.md` 的示例（若有引用）。

**迁移顺序**（低风险优先）

1. `state.py`（纯路径，无行为变化）→ 全量替换字面量 `~/.desk`。
2. `process.py`（`pid_alive` / `terminate` / `spawn_detached`）+ `core.shutdown`。
3. `shell.py`（含预览一致性改造）。
4. `sysinfo/*`（software Linux 后端、disk root、loadavg）。
5. `capabilities.py` 接入工具描述与降级错误。

---

## 5. 工具调用 × 平台矩阵（目标态）

| 工具 | Windows | Linux | 差异处理 |
|---|---|---|---|
| `bash`（→ shell） | ✅ cmd / PowerShell | ✅ sh / bash | 解释器由 `ShellSpec` 决定；描述动态注入；预览同源校验 |
| `read_file` / `write_file` / `list_dir` | ✅ | ✅ | 路径守卫平台化（保留名/ADS 仅 Windows） |
| `read_image` | ✅ | ✅ | 无平台依赖 |
| `system_query.monitor` | ✅ | ✅ | disk root、loadavg 修正 |
| `system_query.port` | ✅（需管理员看全） | ✅（需 root 看全） | 建议命令与"看不到"区分 |
| `system_query.software` | ✅ 注册表 | ✅ dpkg/rpm/pacman/flatpak/snap | 后端注册表 + 降级 |
| `task_*` / `note_save` | ✅ | ✅ | 无平台依赖 |
| `spawn_agent` | ✅ | ✅ | 子 Agent 是纯 Python 协程 |
| MCP 工具 | ✅（`.cmd` shim 已解析） | ✅ | stdio/TCP 均可用 |

---

## 6. 测试与 CI 方案

### 6.1 测试分层

| 层 | 范围 | 平台要求 | 运行时机 |
|---|---|---|---|
| L1 单元 | `hostenv` 各模块、shell 选择、路径守卫、策略 | 纯替身，两平台都跑 | 每次 PR |
| L2 组件 | `system_query` 各后端（假命令输出）、`pid_alive`（真进程）、预览一致性 | 真 OS，两平台都跑 | 每次 PR |
| L3 端到端 smoke | 起 daemon → ping → 跑 monitor/port/software → stop → 断言 run 文件清理/无孤儿 | 真 OS，两平台都跑 | 每次 PR（快，< 60s） |
| L4 集成 | `-m integration`（真实 Anthropic API） | 仅 Linux + 手动/定时 | nightly |

### 6.2 CI 矩阵（GitHub Actions）

```yaml
strategy:
  fail-fast: false
  matrix:
    os: [ubuntu-22.04, ubuntu-24.04, windows-latest]
steps:
  - uses: actions/checkout@v4
  - uses: astral-sh/setup-uv@v6
  - run: uv lock --check
  - run: uv sync --locked
  - run: uv run ruff check src tests scripts
  - run: uv run mypy src
  - run: uv run pytest -m "not integration"
  - run: uv run python scripts/gen_protocol_doc.py --check
```

补充：`wheel` job —— `uv build` → 在干净 venv 里 `pip install dist/*.whl` → `desk --version` + `desk-web` 静态页 200。这是最容易漏、也最容易在 Linux 上发现（文件权限/路径大小写）的一环。

### 6.3 必测清单（对应发现的回归）

- [ ] Windows：`desk core status` 连续 100 次，daemon 不被终止（F-02）
- [ ] Windows：`desk core stop` 后 run 文件消失、trace 最后一行完整（F-03）
- [ ] Windows：关闭启动终端后 daemon 存活（F-04）
- [ ] 两平台：同一命令"预览结论 == 执行结果"（F-06）
- [ ] Linux：`software` 有结果 / 无命令时降级（F-07）
- [ ] 两平台：`DESK_HOME` 生效，状态不外溢（F-09）
- [ ] Windows：`taskkill` / POSIX：`killpg` 后无孙进程（F-16）
- [ ] 两平台：`uv sync --locked` 成功（F-01）

---

## 7. 部署方案

### 7.1 形态矩阵

| 形态 | 适用场景 | 推荐度 | 关键约束 |
|---|---|---|---|
| A. 单机桌面（Windows 原生） | 个人电脑，需要注册表/软件/GPU 等本机能力 | ★★★★★ | 用用户身份运行；`uv tool install` + 计划任务/服务 |
| B. 单机桌面（Linux 原生） | 开发机/工作站 | ★★★★★ | `systemd --user` + `enable-linger` |
| C. 无头服务器 + Web | 远程访问、长期运行 | ★★★★ | 必须设 `DESK_WEB_TOKEN`；反向代理 + TLS |
| D. 容器（core + web 同容器） | 演示、CI、托管网关 | ★★ | 只能管理容器自身；必须显式声明"不适用于桌面管家场景" |
| E. WSL2 | Windows 上的 Linux 开发 | ★★ | 跨边界访问 Windows 能力需额外桥接；不作为交付形态 |

> 关键判断：**DeskAgent 的价值在"操作本机"**。容器只能提供"自包含"的演示/网关形态（daemon 管理容器自身），不能承载"管理宿主"的语义；这一点必须写清楚，否则用户会以为"跑个容器就能管电脑"。

### 7.2 Linux

**安装（两种）**

```bash
# 方式 1：从源码（开发/自定义）
git clone <repo> && cd MyClaude
uv sync --locked
uv run desk-core

# 方式 2：装成工具（推荐给最终用户）
uv python install 3.12
uv tool install --python 3.12 .
desk-core          # 前台
```

**systemd user unit**（`~/.config/systemd/user/desk-core.service`）

```ini
[Unit]
Description=DeskAgent core daemon
After=network-online.target

[Service]
Type=simple
ExecStart=%h/.local/bin/desk-core
Environment=DESK_HOME=%h/.desk
EnvironmentFile=-%h/.desk/env
WorkingDirectory=%h
Restart=on-failure
RestartSec=2
TimeoutStopSec=20
KillMode=mixed

[Install]
WantedBy=default.target
```

```bash
systemctl --user daemon-reload
systemctl --user enable --now desk-core
loginctl enable-linger "$USER"     # 未登录也常驻（关键）
journalctl --user -u desk-core -f
```

**系统级（多用户/开机即用）**：`User=deskagent`、`StateDirectory=deskagent`、`Environment=DESK_HOME=/var/lib/deskagent`，并显式 `ReadWritePaths=`。注意：agent 需要访问用户文件才有意义，**不要**套用过度的 `ProtectHome=yes`/`ProtectSystem=strict`，否则工具全会失败——这是"安全加固"与"产品能力"的直接冲突，文档里要写明取舍。

**日志**：文件 handler（`~/.desk/logs/core.log`）已在；systemd 场景建议同时 `StandardOutput=journal` 以便 `journalctl`。`desk-web` 独立 unit，`Requires=desk-core.service`，前置 nginx/Caddy 终止 TLS。

### 7.3 Windows

**安装**

```powershell
powershell -c "irm https://astral.sh/uv/install.ps1 | iex"
uv python install 3.12
uv tool install --python 3.12 .
# 可执行文件：%USERPROFILE%\.local\bin\desk.exe
```

**前台**：`desk-core`（调试首选，日志进终端）。

**后台（三种，按可靠性递增）**

1. **修好 `desk core start`**（§3.1）：适合"我登录后它在后台跑"，随终端关闭存活。
2. **计划任务**（推荐个人用户）：
   ```powershell
   $exe = "$env:USERPROFILE\.local\bin\desk-core.exe"   # schtasks 不会展开变量，先取绝对路径
   schtasks /Create /SC ONLOGON /TN DeskAgentCore /TR "`"$exe`"" /RL LIMITED /F
   ```
   注意 `ONLOGON` 在用户会话中运行（能弹权限审批）；`ONSTART` 需存凭据且落在 session 0（无 UI，不推荐）。
3. **Windows 服务**（推荐服务器/无人值守）：用 [WinSW](https://github.com/winsw/winsw) 或 [NSSM](https://nssm.cc/) 包装（无需 `pywin32` 依赖）：
   ```xml
   <service>
     <id>DeskAgentCore</id>
     <executable>C:\Users\deskagent\.local\bin\desk-core.exe</executable>
     <env name="DESK_HOME" value="C:\ProgramData\DeskAgent"/>
     <env name="PYTHONUTF8" value="1"/>
     <logpath>C:\ProgramData\DeskAgent\logs\service</logpath>
     <onfailure action="restart" delay="10 sec"/>
   </service>
   ```
   服务账号：**不要用 SYSTEM**（`~` 指向 systemprofile、权限过大）。用专用本地账号，`icacls "C:\ProgramData\DeskAgent" /grant "<user>:(OI)(CI)F"`。session 0 下没有交互式审批，必须配 `DESK_WEB_TOKEN` 走 Web 审批，或接受"审批超时=拒绝"。

**防火墙**（仅当 `DESK_WEB_HOST=0.0.0.0`）：

```powershell
New-NetFirewallRule -DisplayName "DeskAgent Web" -Direction Inbound `
  -Protocol TCP -LocalPort 9987 -Action Allow -Profile Private
```

**编码**：计划任务/服务环境里显式 `PYTHONUTF8=1`；交互终端建议 Windows Terminal。

**升级/卸载**：`desk core stop` → `uv tool upgrade deskagent`（或重新 `uv tool install --force`）→ `desk core start`；卸载 = 停服务、删计划任务、`uv tool uninstall deskagent`、按需保留/删除 `DESK_HOME`。

### 7.4 容器（desk-core + desk-web，单容器）

> 一个容器内必须**同时**跑 daemon 与 web：`desk-web` 只是桥接客户端，daemon 不在时 UI 永远离线。容器内的 daemon 管理的是**容器自己的文件系统/进程**，不是宿主——这是产品语义上的根本限制，文档必须写明。

```dockerfile
FROM ghcr.io/astral-sh/uv:python3.12-bookworm-slim
WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-install-project
COPY . .
RUN uv sync --locked --no-dev
ENV DESK_HOME=/data DESK_WEB_HOST=0.0.0.0
EXPOSE 9987
VOLUME ["/data"]
# entrypoint：先起 desk-core（后台），再前台起 desk-web；任一退出则整容器退出
ENTRYPOINT ["deploy/docker/entrypoint.sh"]
```

`entrypoint.sh` 属于 M4 交付物，职责固定为：启动 `desk-core` → 等 `~/.desk/run/daemon.json` 出现（最多 10s）→ `exec desk-web`。

- 必须挂载 `/data`（sessions/traces/policy 持久化），必须设 `DESK_WEB_TOKEN`。
- 构建上下文必须配 `.dockerignore`（至少排除 `.venv/`、`.uv-cache/`、`.git/`、`.mypy_cache/`、`.pytest_cache/`），否则镜像构建会把本地几 GB 缓存一并搬运。
- 健康检查：`GET /api/status`（daemon 掉线时返回 `online:false`，容器仍健康，需在监控侧区分）。
- 明确限制：容器内的 `system_query` 看到的是容器，不是宿主；`bash` 在容器内执行。只适合"Web UI + 远程 LLM"演示或 CI。
- 不要在容器里用 Alpine（cryptography/psutil/httptools 需要编译，构建时间与体积都更差）。

### 7.5 远程与混合拓扑

- **Windows 客户端 + Linux daemon**：客户端通过 SSH 隧道转发 9986/9987（`ssh -L`），令牌与 TLS 固定照常生效；不要直接把 9986 暴露到网络（协议无速率限制）。
- **跨机器共享状态**：不支持。状态目录按用户/机器隔离，文档明确。
- **WSL**：daemon 跑在 WSL 内只能管理 WSL；要管理 Windows 宿主需另开原生实例。文档标注为开发便利而非交付形态。

---

## 8. 实施计划

| 里程碑 | 内容 | 产出 | 验收 | 预估 |
|---|---|---|---|---|
| M0 基线 | 提交 `uv.lock`（F-01）；建 CI 矩阵；在两平台跑通现有测试并记录失败清单 | `.github/workflows/ci.yml`、基线报告 | `uv sync --locked` 双平台通过；测试失败项已归类为 F-xx | 0.5d |
| M1 进程/信号 | `hostenv/process.py`、`state.py`、`core.shutdown` RPC、`spawn_detached`、`pid_alive` 替换（F-02/03/04/09/17/18） | 新包 + 命令改造 | §6.3 的 F-02/03/04/09 全绿；两平台 e2e smoke | 2d |
| M2 Shell | `shell.py`、预览同源校验、输出解码、`kill_tree`（F-05/06/12/16/21） | 工具与预览改造 | 预览/执行一致性用例全绿 | 1.5d |
| M3 能力工具 | `sysinfo/*`：Linux software 后端、disk/loadavg 修正、port 提示（F-07/08/13/14/15） | 后端 + 工具描述 | Linux 上三类查询均有真实结果或明确降级 | 1.5d |
| M4 部署物 | systemd unit、WinSW/NSSM 模板、Dockerfile、防火墙/ACL 脚本、wheel 校验 | `deploy/` 目录 + 文档 | 按 §7 在两平台各跑通一次安装→启动→停止→卸载 | 1d |
| M5 文档 | README/RUNBOOK 平台分册、`docs/PLATFORM.md`、故障表增补（F-19/22/23） | 文档 PR | 新人按文档在 Windows 与 Linux 各完成一次从零启动 | 0.5d |

合计 **7 人日**（含 buffer 约 8~9）。并行度为 1 人即可完成；M2 与 M3 可由两人并行（改的文件基本不重叠）。

**建议的提交切分**（每个 PR 可独立回滚）：`chore(lock+ci)` → `feat(hostenv-state/process)` → `feat(core.shutdown)` → `feat(shell)` → `feat(sysinfo)` → `chore(deploy)` → `docs(platform)`。

---

## 9. 风险与缓解

| 风险 | 影响 | 缓解 |
|---|---|---|
| PowerShell 语法/引号差异导致命令在 Windows 上大面积失败 | 用户观感"跨平台了但不好用" | 工具描述动态注入平台语法示例；M2 加 10 条典型命令的双平台回归用例 |
| 权限黑名单漏判（PS 别名 `ri`/`del`/`rm`） | 安全（危险操作绕过 ASK） | 别名归一化 + 显式新规则；宁可多问不可漏判 |
| `os.kill` 语义随 Python 版本变化 | 进程误杀 | 直接不用；统一 psutil + RPC |
| Windows 服务/计划任务拿不到用户桌面（session 0） | 审批无 UI | 文档强制"服务模式必须配 Web 审批或接受超时拒绝" |
| Linux 最小镜像缺 `bash` / 无 `dpkg` | 预览跳过、software 降级 | 能力探测 + 降级提示；容器基座固定 Debian |
| 杀软/EDR 拦截子进程 | 工具随机失败 | 文档给出白名单建议；错误信息带"可能被安全软件拦截" |
| 预览与执行仍可能漂移 | 审批失去意义 | 单一 `ShellSpec` 代码路径 + 一致性测试作为门禁 |
| 改动面扩大（`~/.desk` 全面替换） | 回归风险 | `DESK_HOME` 默认值不变 + 目录快照 diff 测试 |

---

## 10. 验收清单（DoD）

**功能**
- [ ] Windows / Linux 均能 `uv sync --locked`、`uv run desk-core`、`desk ping`、`desk run`、`desk-tui`、`desk-web`
- [ ] `bash` 工具在两平台按各自 shell 正确执行，描述与实际一致
- [ ] deny 模式对两平台危险命令均生效（含 PowerShell 别名）
- [ ] `system_query` 三类在两个平台都有真实结果或结构化降级（`unsupported_platform`）

**可靠性**
- [ ] 后台启动后关闭终端，daemon 存活（Windows/Linux）
- [ ] 停止后 5s 内退出、run 文件清理、无孤儿进程；连续 20 次 start/stop 无泄漏
- [ ] `desk core status` 对运行中/已退出/无权限进程均安全（不终止、不崩）

**安全**
- [ ] `DESK_HOME` 下私钥仅属主可读（Windows ACL / POSIX 0600）
- [ ] `DESK_WEB_HOST` 非回环且无 token 时启动告警
- [ ] 预览结论 ≤ 实际执行范围（不会"预览安全、执行危险"）

**交付**
- [ ] wheel 在干净 venv 安装后静态页/内置 skill 可用
- [ ] systemd unit / WinSW 模板经一次真实安装验证
- [ ] README、RUNBOOK、PLATFORM 三份文档在对应平台自洽（无 POSIX-only 命令误导）

---

## 11. 待决问题（需要产品/你们拍板）

1. **Windows 默认 shell**：PowerShell 7 优先（需用户装）还是 PowerShell 5.1（系统自带）？建议 5.1 兜底、7 优先。
2. **`DESK_HOME` 的默认值**：保持 `~/.desk`（一致、零迁移）还是 Windows 改用 `%LOCALAPPDATA%\DeskAgent`（更符合规范但需迁移）？建议保持 + 允许覆盖。
3. **Windows 服务形态**是否纳入 0.x 交付（需要 WinSW/NSSM 二进制或脚本），还是只交付"计划任务 + 前台"？
4. **Linux 发行版优先级**：Debian 系优先（dpkg/snap/flatpak），RHEL/Arch 作为 M3 之后增量？
5. **macOS** 是否要在本次抽象层里预留（成本很低，但测试资源为零）？

---

## 附录 A：关键文件索引

| 主题 | 文件 |
|---|---|
| 守护进程启动/信号 | [app.py](../src/desk_agent/core/app.py#L269-L408) |
| run 文件与 PID | [runfile.py](../src/desk_agent/core/transport/runfile.py#L60-L145) |
| 后台启停 | [core.py](../src/desk_agent/cli/commands/core.py#L55-L94) |
| Shell 工具 | [bash.py](../src/desk_agent/core/tools/builtin/bash.py#L42-L81) |
| dry-run 预览 | [preview.py](../src/desk_agent/core/permissions/preview.py#L83-L149) |
| 权限策略 | [policy.py](../src/desk_agent/core/permissions/policy.py#L41-L94) |
| 路径守卫 | [path_guard.py](../src/desk_agent/core/tools/path_guard.py#L13-L23) |
| 系统查询 | [monitor.py](../src/desk_agent/core/tools/builtin/query/monitor.py)、[port.py](../src/desk_agent/core/tools/builtin/query/port.py)、[software.py](../src/desk_agent/core/tools/builtin/query/software.py) |
| MCP stdio | [client.py](../src/desk_agent/core/mcp/client.py#L42-L63) |
| TLS / 权限位 | [tls.py](../src/desk_agent/core/transport/tls.py#L82-L94) |
| 配置默认值 | [config.py](../src/desk_agent/core/config.py#L14-L26) |
| 依赖与入口 | [pyproject.toml](../pyproject.toml) |
| 既有 Windows 排障 | [WINDOWS_PERMISSIONS.md](WINDOWS_PERMISSIONS.md) |
| 现有运维手册 | [RUNBOOK.md](RUNBOOK.md) |

## 附录 B：参考资料

- Python `os.kill` 语义（Windows = `TerminateProcess`）：<https://docs.python.org/3/library/os.html#os.kill>
- CPython issue #125298（`os.kill` 在 Windows 上的误解与文档修正）：<https://github.com/python/cpython/issues/125298>
- CPython PR #128932（Windows `os.kill` 错误处理修复，仅进入 3.12.8+）：<https://github.com/python/cpython/pull/128932>
- asyncio 子进程与 Windows 事件循环：<https://docs.python.org/3/library/asyncio-subprocess.html>
- uv 通用解析（锁文件跨平台可移植）：<https://docs.astral.sh/uv/concepts/resolution/>
- uv 项目同步与锁校验：<https://docs.astral.sh/uv/concepts/projects/sync/>
- uv 工具安装：<https://docs.astral.sh/uv/guides/tools/>
- uv Docker 集成：<https://docs.astral.sh/uv/guides/integration/docker/>
- WinSW（Windows 服务包装）：<https://github.com/winsw/winsw>
- NSSM：<https://nssm.cc/>
- systemd service 手册：<https://www.freedesktop.org/software/systemd/man/latest/systemd.service.html>
