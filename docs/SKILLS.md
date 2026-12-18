# Skills（技能）

> 状态：**加载流程 / 目录规范 / 用户全局 Skill / 内置 Skills 均已实现**；「Skill 资源目录访问、多 root、
> `desk skill` 管理命令」尚未实现（见 §8）。本文是 Skill 的唯一文档，合并了原先的加载流程文档与设计稿。
> 相关：工具与审批见 [FEATURES.md](FEATURES.md)，规划见 [PLAN.md](PLAN.md)。

## 1. Skill 是什么

Skill 是一个 **Markdown 指令包**（front-matter + 正文），不是代码插件：加载后正文作为上下文
注入模型，由模型按其中流程调用常规工具完成特定任务。

| 不做什么 | 说明 |
|---|---|
| 不新增工具、不绕过审批 | Skill 只是提示词；其步骤仍走 `bash` / `write_file` 等工具的权限审批 |
| 不自动按关键词触发 | 由模型判断（`skill_catalog`）或用户 `/name` 显式触发 |

两条加载路径：

```
① 隐式（模型判断）                        ② 显式（用户选择）
用户请求                                   /review src/
  → skill_catalog（列出 name + description）    → 解析 name + 参数
  → 模型判断：需要 / 不需要；只选一个           → 正文注入 system_prompt_extra
  → use_skill(name)（加载正文）                 → 记为已加载，跳过 catalog
  → 进入下一阶段前再 catalog
```

## 2. 目录与查找优先级

优先级（高 → 低）：

| 顺序 | 路径 | 说明 |
|---|---|---|
| 1 | `<项目>/.desk/skills/` | 项目本地（相对 daemon 启动目录） |
| 2 | `~/.desk/skills/` | 用户全局；daemon 启动时自动创建（Windows：`C:\Users\<你>\.desk\skills`） |
| 3 | `src/desk_agent/core/skills/builtin/` | 内置，随包分发 |

同名 Skill 高优先级覆盖低优先级。

两种布局都支持：

```
~/.desk/skills/hello/SKILL.md   # 目录式（主格式，与 Claude Skills 约定一致）
~/.desk/skills/hello.md         # 扁平文件（旧格式兼容）
```

- 同一 root 内目录式优先于同名扁平文件；根目录下的 `README.md` / `SKILL.md` 被忽略（不算 Skill）。
- 保存后无需重启 daemon：下一次 `skill_catalog` 重新扫描；TUI 和 Web 的 `/` 补全在打开时重新扫描。

## 3. front-matter 规范

```markdown
---
name: hello
description: 用一句话向用户问好
allowed_tools:
  - read_file
  - bash
---
请用中文向用户问好，并复述 $ARGUMENTS。
```

| 字段 | 必需 | 规则 |
|---|---|---|
| `name` | 否 | 缺省用目录名（扁平文件用文件名）；不能含 `/` `\` `:`、不能是绝对路径或 `..` |
| `description` | 建议 | 单行摘要；catalog 只取首行、截断到 160 字符；缺失显示 `(no description)` |
| `allowed_tools` | 否 | 也接受 `allowed-tools`；支持 YAML 列表与内联 `[read_file, bash]` |

容错：UTF-8 / UTF-8 BOM / UTF-16 BOM、CRLF、`description: >` 折叠块均能解析；
`name` 与目录名不一致时按 frontmatter 声明名也能被 `use_skill` 找到。

`$ARGUMENTS` 在正文中被替换为调用时传入的参数串。

## 4. 加载流程（核心机制）

### 4.1 `skill_catalog`（判断闸门）

| 项 | 内容 |
|---|---|
| 参数 | 无 |
| 权限 | 默认 `ALLOW`（只读本地 Markdown） |
| 作用 | 返回全部 Skill 的 `name` + 一行 `description`，并**打开「本阶段最多加载一个」的闸门** |

返回示例（`N` 为已安装数量，按 name 排序，最多 50 条）：

```text
# Skill catalog (7 installed)

Decide whether exactly ONE skill fits the current task stage.
- If one clearly fits: call use_skill(name) with that single name.
- If none fits: load nothing and continue with the regular tools.
- One skill per catalog call. Call skill_catalog again before loading another.

- review: 对指定路径做代码审查，输出严重/建议/可选三级分类
- summarize: 将当前 session 对话压缩为人类可读摘要
```

没有任何 Skill 时返回 `No skills are installed...`，闸门保持关闭，`use_skill` 不会出现在工具清单里。

### 4.2 `use_skill`（加载正文）

| 项 | 内容 |
|---|---|
| 参数 | `name`（必填）、`arguments`（可选，替换 `$ARGUMENTS`） |
| 权限 | 默认 `ALLOW` |
| 作用 | 把**一个** Skill 的正文作为 tool_result 返回，并记为已加载 |

返回结构（正文用 `--- BEGIN SKILL <name> ---` / `--- END SKILL <name> ---` 包起来，
避免与工具结果里的其他内容混淆）：

```text
# Skill loaded: review
<description>
Follow these instructions for the current stage. Call skill_catalog again before loading another skill.

--- BEGIN SKILL review ---
<正文，$ARGUMENTS 已替换>
--- END SKILL review ---
```

错误分支：

| 情况 | 返回 |
|---|---|
| 没先调用 `skill_catalog` | 提示先调用 `skill_catalog`（`is_error=True`） |
| `name` 不存在 | 列出当前可用 name，提示重新 catalog |
| 单 run 已加载 5 个 | 提示达到上限，继续用已加载 Skill 与常规工具 |

即使模型「幻觉」直接调 `use_skill`，`invoke_tool` 仍会走状态检查并返回上述错误，闸门不会被绕过。

### 4.3 闸门状态机

实现位于 `core/skills/runtime.py`：

```text
selection_open = False, loaded = {}

skill_catalog
   └─► selection_open = True（无 Skill 时保持 False）
          ├─ use_skill(name) ─► selection_open = False；loaded[name] = skill
          │                        └─► 想加载下一个：必须再调 skill_catalog
          └─ 没有合适的 Skill ─► 直接用常规工具；闸门本阶段仍可用
```

- `can_load = selection_open and len(loaded) < 5`
- 上限：单 run 最多 5 个 Skill、catalog 最多 50 条、描述 160 字符（Runtime 常量）。
- `SkillRun` 每次 run 新建，**不跨 run 继承**；子 Agent 各自一份。

### 4.4 工具可见性

`BaseTool.is_available()` 默认为真，`ToolRegistry.tool_schemas()` 只返回可用的工具：

| 时机 | 工具清单 |
|---|---|
| run 第 1 步 | 只有 `skill_catalog` |
| catalog 返回后 | `use_skill` 出现 |
| `use_skill` 成功后 | `use_skill` 再次消失，直到下一次 catalog |

常规工具不受影响，始终可用——Skill 只是「加载」受约束，不是「工具」受约束。

### 4.5 系统提示协议

注册了 `skill_catalog` 的 run 会把 `SKILL_PROTOCOL` 追加进 system prompt（子 Agent 无该工具时不注入）：

1. 每个新用户请求的第一件事是 `skill_catalog`；
2. 只在「恰好一个 Skill 明显匹配」时调用 `use_skill`；
3. 一次 catalog 最多加载一个；
4. 进入新阶段时重新 catalog；
5. 不臆造 name；
6. 系统已注入显式 `/name` Skill 时跳过 catalog。

显式 `/name` 的正文写入 `ExecutionContext.system_prompt_extra`，**不替换基础 prompt**：
Agent 身份、工具规范、安全约束不丢；记忆层（Global / Project / Session Notes）仍最后追加。

### 4.5.1 运行环境与 bash 命令约束

core 启动时探测一次本机运行环境（Windows/macOS/Linux 详细版本、构建号、架构、内核与 Python；
Windows 为 `cmd.exe`，POSIX 为 `/bin/sh`），以 `## 运行环境 Runtime Environment` 段注入
system prompt，所有 run 与子 Agent 共用同一份结果。模型不需要也不应再自行探测平台或 Shell。

- Windows 环境：`bash` 工具实际通过 `cmd.exe` 执行；禁止调用 `powershell`/`pwsh` 或 PowerShell
  cmdlet，工具执行前会按命令文本拒绝。
- 所有环境：`bash` 命令只允许 ASCII 字符（禁止中文/CJK 及其他非 ASCII），工具描述与运行时校验
  双重约束。
- 因此系统类 Skill（`port-inspector`、`system-health`、`installed-software`）的平台探测步骤已删除，
  Windows 示例全部改为 cmd 原生命令，并写入最小事实集与停止条件。

### 4.6 事件与审计

`skill.invoked` 事件带 `via` 字段：`explicit`（用户 `/name`）或 `catalog`（模型加载）。
catalog 本身不新增事件——它就是一次普通工具调用，由 `tool.call_started` / `tool.call_finished` 覆盖。
TUI / Web 只读 `skill_name` / `arguments`，无需改动。

## 5. 显式 `/name` 路径

`desk chat` / TUI / Web 输入 `/review src/`：

1. `SessionManager` 解析 name + arguments；
2. 找到 Skill 后：正文写入 `system_prompt_extra`、记为已加载（`SkillRun.seed`）、
   `allowed_tools` 非空时作为工具白名单、发布 `skill.invoked(via="explicit")`；
3. 找不到同名 Skill → 按普通消息处理（旧行为保留）。

显式路径**绕过 catalog 闸门**：用户已完成选择。隐式加载不应用 `allowed_tools`
（工具任何阶段都必须可用），`allowed_tools` 只保留显式路径的白名单语义。

## 6. 内置 Skills

| Skill | 用途 | allowed_tools |
|---|---|---|
| `init` | 分析项目，生成 `.desk/context.md` | `read_file` `list_dir` `write_file` `bash` |
| `review` | 代码审查，输出严重/建议/可选三级分类 | `read_file` `list_dir` `bash` |
| `summarize` | 把当前会话整理成人类可读摘要 | `note_save` |
| `orchestrate` | planner → executor → reviewer 三阶段子 Agent 工作流 | `spawn_agent` `agent_result` `task` |
| `port-inspector` | 端口占用只读排查；仅明确要求时给安全释放建议 | `bash` |
| `installed-software` | 已安装软件与版本（Windows 注册表优先） | `bash` |
| `system-health` | CPU / 内存 / 磁盘 / 进程 / 网络 / 电池 / GPU / OS | `bash` |

后三个替代了已删除的 `system_query` 工具，因此**会触发 shell 审批**（`bash` 默认 ASK）。
旧的自定义 Skill / 角色配置若还写着 `system_query` 或 `task_create` / `task_update` /
`task_list` / `task_get`，需改为新 Skill 名或统一后的 `task(action=...)`。

## 7. 写一个自己的 Skill

```bash
mkdir -p ~/.desk/skills/hello
cat > ~/.desk/skills/hello/SKILL.md <<'EOF'
---
name: hello
description: 用一句话向用户问好
allowed_tools: [read_file]
---
请用中文问好，并复述：$ARGUMENTS
EOF
```

保存后下一次 `skill_catalog` 即可见；在 TUI 输入 `/hello` 走显式路径。

## 8. 未实现（后续）

- **资源目录访问**：`Skill` 不带 `root`，绝对路径与 `..` 被 `path_guard` 拒绝，因此 `scripts/`、
  `references/` 这类资源目前用不了（计划：`PathPolicy` 读白名单 + `bash` 的 `cwd` 参数）。
- **多 root 发现**：只有项目 / 用户 / 内建三级，无 `[skills].dirs` / `DESK_SKILLS_DIRS`。
- **管理面**：无 `skill.list` RPC、无 `desk skill list/show/doctor`、TUI / Web 无 Skill 列表。
- **解析诊断 / 安装**：非法 name、重名、超限目前只写日志；不做安装、版本与市场。

排期与验收见 [PLAN.md](PLAN.md) 第 5 节。

## 9. 代码位置与测试

| 文件 | 内容 |
|---|---|
| `core/skills/loader.py` | 三级发现、目录式 / 扁平解析、BOM 容错、`$ARGUMENTS` 渲染 |
| `core/skills/runtime.py` | `SkillRun` 状态机、catalog / 加载 / 显式注入文本、上限常量 |
| `core/skills/tools.py` | `SkillCatalogTool`、`UseSkillTool`、`skill.invoked` 事件 |
| `core/tools/base.py` / `registry.py` | `is_available()` 与 schema 过滤 |
| `core/engine/loop.py` / `core/engine/context.py` | `SKILL_PROTOCOL` 注入、`system_prompt_extra` 追加 |
| `core/engine/runner.py` / `core/session/manager.py` | 每 run 建 `SkillRun` / 显式 `/name` 语义 |
| `core/subagent/tool.py` | 子 Agent 独立 `SkillRun`（受角色 `allowed_tools` 过滤） |
| `core/permissions/policy.py` | 两个 Skill 工具默认 `allow` |

测试位于 `tests/unit/core/skills/`：`test_loader.py`（发现、目录/扁平布局、编码与优先级）、
`test_runtime.py`（catalog / 闸门 / 上限 / 未知 name）、`test_tools.py`（工具调用、事件、可见性）、
`test_workflow.py`（prompt 组合 / loop 调度 / runner 接线 / 显式注入）、`test_builtin.py`
（7 个内置 Skill 可解析、白名单正确）、`test_list_command.py`（`skill.list`）。
