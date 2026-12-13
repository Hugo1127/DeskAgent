# Skill 加载流程架构（SKILL_LOADING）

> 状态：**已实现**（架构层）。
> 范围：模型如何「发现 → 判断 → 加载」Skill。
> 不在本期：`docs/SKILLS.md` 中的额外 root / 任意目录、Skill 资源路径白名单、
> `desk skill` 管理命令等。这些继续按设计稿排期，本文不重复。

## 1. 一句话结论

Skill 不再作为「系统提示里预先塞进去的清单」，也不再只是斜杠宏；
它变成一条**被工具闸门约束的固定流程**：

```
用户输入
  → 模型调用 skill_catalog（拿到全部 Skill 的 name + description）
  → 模型判断：需要 / 不需要；需要的话只选一个
  → 需要：模型调用 use_skill(name)（加载该 Skill 的完整指令）
  → 不需要：直接用常规工具继续
任务进入下一阶段
  → 模型再次调用 skill_catalog
  → 再判断、再最多加载一个
```

常规工具在任何阶段都直接可用；只有 Skill 的加载受这条流程约束。

## 2. 目标与非目标

### 2.1 目标

1. 每次用户请求都有一次明确的 Skill 判断，而不是让模型「凭印象」加载。
2. 判断依据是运行期真实发现到的 `name + description`，不是写死在 prompt 里的列表。
3. 模型一次判断最多加载一个 Skill；下一次加载必须重新判断。
4. 判断行为可审计：`skill_catalog` / `use_skill` 都是普通工具调用，会出现在
   `tool.call_started` / `tool.call_finished` 事件与 trace 中。
5. 不破坏现有 `/name args` 显式触发。
6. 不引入新的权限面：两个工具都是只读、默认 `allow`。

### 2.2 非目标

- 多 root / 任意目录发现（见 `docs/SKILLS.md`）；
- Skill 资源（`scripts/`、`references/`）的路径访问；
- 自动按关键词触发 Skill；
- Skill 市场、安装、版本管理；
- 在 OS 层隔离 Skill 脚本。

## 3. 工具设计

### 3.1 `skill_catalog`

| 项 | 内容 |
|---|---|
| 参数 | 无 |
| 权限 | 默认 `allow` |
| 作用 | 返回当前发现到的全部 Skill 的 `name` + 一行 `description`，并打开「本阶段最多加载一个」的闸门 |
| 可见性 | 常驻 |

返回示例：

```text
# Skill catalog (N installed)

Decide whether exactly ONE skill fits the current task stage.
- If one clearly fits: call use_skill(name) with that single name.
- If none fits: load nothing and continue with the regular tools.
- One skill per catalog call. Call skill_catalog again before loading another.

- archify: Create polished, validated architecture diagrams.
- review: 对指定路径做代码审查，输出严重/建议/可选三级分类
- review [already loaded]: ...
```

没有安装任何 Skill 时返回：

```text
No skills are installed. Continue with the regular tools; there is nothing to load.
```

这种情况闸门保持关闭，`use_skill` 不会出现在工具清单里。

### 3.2 `use_skill`

| 项 | 内容 |
|---|---|
| 参数 | `name`（必填）、`arguments`（可选，替换 `$ARGUMENTS`） |
| 权限 | 默认 `allow` |
| 作用 | 加载**一个** Skill 的完整指令，作为 tool_result 返回给模型 |
| 可见性 | **只在 `skill_catalog` 之后、且本次选择尚未用掉时出现** |

返回结构：

```text
# Skill loaded: review
<description>

Follow these instructions for the current stage.
Call skill_catalog again before loading another skill.

--- BEGIN SKILL review ---
<SKILL.md 正文，$ARGUMENTS 已替换>
--- END SKILL review ---
```

错误分支：

| 情况 | 返回 |
|---|---|
| 没先调用 `skill_catalog` | 提示先调用 `skill_catalog`（`is_error=True`） |
| name 不存在 | 列出当前可用 name，提示重新调用 `skill_catalog` |
| 单 run 已加载 5 个 | 提示达到上限，继续用已加载的 Skill 与常规工具 |

> 即使模型绕过工具清单直接「幻觉」调用 `use_skill`，`invoke_tool` 仍会走到
> 状态检查并返回上述错误，闸门不会被绕过。

## 4. 闸门状态机

实现位于 `src/desk_agent/core/skills/runtime.py`：

```text
selection_open = False, loaded = {}

skill_catalog
   └─► selection_open = True（无 Skill 时保持 False）
          │
          ├─ use_skill(name) ─► selection_open = False；loaded[name] = skill
          │                         └─► 想加载下一个：必须再调 skill_catalog
          │
          └─ 没有合适的 Skill ─► 直接用常规工具；闸门可在本阶段后续使用
```

关键字段：

- `selection_open`：本次判断是否还能被消费；
- `loaded`：本 run 已加载的 Skill（用于 catalog 标记、去重计数、上限）；
- `can_load`：`selection_open and len(loaded) < max_loaded`；
- `max_loaded = 5`、`max_catalog = 50`（Runtime 常量，后续可进配置）。

`SkillRun` 每次 `run_and_capture` 新建，**不跨 run 继承**；子 Agent 各自一份。

## 5. 工具可见性

`BaseTool` 新增：

```python
def is_available(self) -> bool:
    return True
```

`ToolRegistry.tool_schemas()` 只返回 `is_available()` 为真的工具。
`UseSkillTool.is_available()` 直接读 `SkillRun.can_load`，因此：

- 第 1 步：清单里只有 `skill_catalog`，没有 `use_skill`；
- `skill_catalog` 返回后的下一步：`use_skill` 出现；
- `use_skill` 成功后：`use_skill` 再次消失，直到下一次 `skill_catalog`。

常规工具不受影响，始终在清单中。

## 6. 系统提示协议

`AgentLoop` 在注册了 `skill_catalog` 的 run 中，把 `SKILL_PROTOCOL` 追加到
system prompt，明确写死：

1. 每个新用户请求的第一件事是 `skill_catalog`；
2. 只在「恰好一个 Skill 明显匹配」时调用 `use_skill`；
3. 一次 catalog 最多加载一个；
4. 进入新阶段时重新 catalog；
5. 不臆造 name；
6. 系统已注入显式 `/name` Skill 时跳过 catalog，仅在需要另一个时再判断。

子 Agent 或受限工具集没有 `skill_catalog` 时不注入该协议，避免要求模型调用
不存在的工具。

### 6.1 与基础系统提示的关系

显式 `/name` 的 Skill 指令现在写入 `ExecutionContext.system_prompt_extra`，
追加在基础 prompt / Skill 协议之后，**不再整体替换** `system_prompt`：

- Agent 身份、工具规范、安全约束不会丢；
- `$ARGUMENTS` 只在 Skill 正文内替换；
- 记忆层（Global / Project / Session Notes）仍然最后追加。

## 7. 显式 `/name` 兼容路径

用户输入 `/review src/` 时：

1. `SessionManager` 解析 name + arguments；
2. 找到 Skill 后：
   - 把渲染后的正文写入 `system_prompt_extra`；
   - 把 Skill 传给 runner，在 `SkillRun.seed()` 记为「已加载」；
   - `allowed_tools` 非空时沿用原工具白名单；
   - 发布 `skill.invoked`，`via="explicit"`；
3. 找不到同名 Skill 时按普通消息处理（保留旧行为）。

显式路径**绕过** catalog 闸门：用户已经完成选择，不需要再让模型判断一次。

## 8. 事件与审计

`skill.invoked` 增加字段：

```python
via: Literal["explicit", "catalog"] = "explicit"
```

- `explicit`：用户 `/name`；
- `catalog`：模型通过 `skill_catalog` → `use_skill` 加载。

catalog 本身不需要新事件：它就是一次普通工具调用，已有
`tool.call_started` / `tool.call_finished` 覆盖。

TUI / Web 不需要改动即可兼容（它们只读 `skill_name` / `arguments`）。

## 9. 代码位置

| 文件 | 内容 |
|---|---|
| `core/skills/runtime.py` | `SkillRun` 状态机、catalog / 加载文本格式、上限常量 |
| `core/skills/tools.py` | `SkillCatalogTool`、`UseSkillTool`、事件发布 |
| `core/skills/loader.py` | Skill 发现与解析；支持用户全局 `~/.desk/skills`、目录式 / 扁平布局、BOM 容错 |
| `core/tools/base.py` / `registry.py` | `is_available()` 与 schema 过滤 |
| `core/loop.py` | `SKILL_PROTOCOL` 注入 |
| `core/context.py` | `system_prompt_extra`、Skill 协议追加、保留基础提示 |
| `core/runner.py` | 每 run 创建 `SkillRun`，注册 Skill 工具 |
| `core/session/manager.py` | 显式 `/name` 的注入语义与 `via` |
| `core/subagent/tool.py` | 子 Agent 独立 `SkillRun`（受角色 `allowed_tools` 过滤） |
| `core/permissions/policy.py` | 两个 Skill 工具默认 allow |
| `core/bus/events.py` | `skill.invoked.via` |

### 9.1 已迁移的内置场景 Skill

原 `system_query` 工具已删除，按场景拆成三个内置 Skill（`core/skills/builtin/`，
每个都是主流目录式 `name/SKILL.md` 布局）：

| Skill | 覆盖原 `system_query` 类别 | 说明 |
|---|---|---|
| `port-inspector` | `port` | 端口占用、PID/进程/命令行、安全释放建议；含自身进程保护 |
| `installed-software` | `software` | Windows 注册表三视图；Linux/macOS 包管理器降级 |
| `system-health` | `monitor` | CPU / 内存 / 磁盘 / 进程 / 网络 / 电池 / GPU / OS |

这三个 Skill 的 `allowed_tools` 都是 `bash`，执行时会触发 shell 审批；
原先零审批的 `system_query` 已按设计取舍移除。

> 迁移注意：自定义 Skill / agent profile 里如果还写着 `system_query`、
> `task_create` / `task_update` / `task_list` / `task_get`，需要改成
> 新 Skill 名或统一后的 `task`，否则对应工具不会出现在白名单 registry 中。

### 9.2 用户全局 Skill

用户不需要改配置，把 Skill 放进用户目录即可：

```text
C:\Users\<user>\.desk\skills\<skill-name>\SKILL.md
# 或 Linux / macOS
~/.desk/skills/<skill-name>/SKILL.md
```

- daemon 启动时自动创建 `~/.desk/skills`，创建失败只告警，不阻塞启动；
- 目录式 `name/SKILL.md` 与扁平 `name.md` 都支持，同一目录下目录式优先；
- `SKILL.md` 的 `name` 可省略（默认取目录名）；目录名与 `name` 不一致时，
  按 frontmatter 声明名也能被 `use_skill` 找到；
- 文件带 UTF-8 / UTF-16 BOM 或 CRLF 也能解析；
- 查找优先级：项目 `.desk/skills` > 用户 `~/.desk/skills` > 内建；
- 保存后无需重启 daemon：下一次 `skill_catalog` 会重新扫描；TUI 的 `/` 补全
  在打开时重新扫描，因此新 Skill 也能立即出现在补全列表中。

## 10. 测试

`tests/unit/test_skills.py` 覆盖：

- catalog 返回 name + description、排序、空列表；
- 未 catalog 时 `use_skill` 不可用 / 调用报错；
- 一次 catalog 只能加载一个；下一次必须重新 catalog；
- 未知 name 返回可用列表；
- 单 run 上限 5；
- `use_skill` 在工具清单中动态出现 / 消失；
- `skill.invoked` 的 `via="catalog"`；
- 基础 system prompt 保留 + Skill 协议 / 显式 Skill 追加；
- AgentLoop 中真实的 catalog → use_skill → 继续执行序列；
- SessionManager 的 `/name` 注入与 `tool_whitelist`。

`tests/unit/test_builtin_skills.py` 校验 3 个系统查询 Skill 能被解析、白名单为 `bash`；
`tests/unit/test_task_tool.py` 校验 4 个旧 task 工具合并为 `task(action=...)` 后的
create/update/list/get、依赖清理与旧工具名不再注册。
`tests/unit/test_skills.py` 还覆盖用户全局 `~/.desk/skills` 的目录式 / 扁平发现、
frontmatter 名与目录名不一致、BOM 解析、`allowed_tools` 不被无关列表污染。

## 11. 已知取舍与后续

| 问题 | 当前取舍 |
|---|---|
| 是否强制「第一步必须是 catalog」 | Prompt 明确要求 + `use_skill` 闸门保证「Skill 只能在判断之后加载」；不强行拦截常规工具，保留「工具任何阶段可用」 |
| catalog 重复调用 | 允许；每次调用刷新一次选择机会，便于多阶段任务 |
| 已加载 Skill 再次加载 | 允许（例如上下文压缩后正文丢失），不增加 `loaded` 计数 |
| Skill 正文注入方式 | 隐式：tool_result；显式：`system_prompt_extra` |
| 隐式加载是否应用 `allowed_tools` | 不应用。工具在任何阶段都必须可用；`allowed_tools` 只保留显式 `/name` 的既有白名单语义 |
| 资源路径 | 未做；`use_skill` 目前只返回正文，不返回不可访问的 root |
| 多 root / 任意目录 | 未做；继续按 `docs/SKILLS.md` 排期 |
