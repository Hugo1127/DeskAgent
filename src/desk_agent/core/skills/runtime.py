"""一次 run 内的 Skill 判断 / 加载状态机。

固定流程（见 docs/SKILL_LOADING.md）：

    skill_catalog ──► 模型判断 ──► use_skill（最多一个）
        ▲                              │
        └────────── 下一阶段 ◄──────────┘

`skill_catalog` 只负责把 name + description 交给模型；`use_skill` 只有在
`skill_catalog` 之后才可见、可调用。加载一个 Skill 后闸门关闭，模型必须再次
调用 `skill_catalog` 才能加载下一个，从而保证「一次判断只选一个」。
"""
from __future__ import annotations

from dataclasses import dataclass, field

from desk_agent.core.skills.loader import Skill, SkillLoader

MAX_LOADED_PER_RUN = 5
MAX_CATALOG_ITEMS = 50
MAX_DESCRIPTION_CHARS = 160


class SkillGateError(RuntimeError):
    """在当前阶段尚未调用 skill_catalog 就尝试加载 Skill。"""

    def __init__(self) -> None:
        super().__init__(
            "use_skill is not available yet. Call skill_catalog first, "
            "then load exactly one skill."
        )


class SkillLimitError(RuntimeError):
    """单次 run 加载的 Skill 数量达到上限。"""

    def __init__(self, limit: int) -> None:
        super().__init__(
            f"Skill load limit reached ({limit} per run). Continue with the skills "
            "already loaded and the regular tools."
        )


class SkillNotFoundError(LookupError):
    """use_skill 传入的 name 不存在。"""

    def __init__(self, name: str, available: list[str]) -> None:
        super().__init__(name)
        self.name = name
        self.available = available


@dataclass
class SkillRun:
    """一次 run 的 Skill 选择闸门与已加载集合。"""

    loader: SkillLoader
    max_loaded: int = MAX_LOADED_PER_RUN
    max_catalog: int = MAX_CATALOG_ITEMS
    # skill_catalog 已把候选交给模型，且尚未用掉这次选择
    selection_open: bool = False
    loaded: dict[str, Skill] = field(default_factory=dict)

    # 当前是否允许调用 use_skill：必须先看过清单，且未超过单 run 上限
    @property
    def can_load(self) -> bool:
        return self.selection_open and len(self.loaded) < self.max_loaded

    # 返回所有已发现的 Skill（按 name 排序），供 catalog 展示
    def list_skills(self) -> list[Skill]:
        return sorted(self.loader.list_all_skills(), key=lambda skill: skill.name)

    # 打开选择闸门并返回全量候选；没有任何 Skill 时保持闸门关闭
    def view_catalog(self) -> list[Skill]:
        skills = self.list_skills()
        self.selection_open = bool(skills)
        return skills

    # 加载一个 Skill；成功后关闭闸门，下一次加载必须重新调用 skill_catalog
    def load(self, name: str) -> Skill:
        if len(self.loaded) >= self.max_loaded:
            raise SkillLimitError(self.max_loaded)
        if not self.selection_open:
            raise SkillGateError()
        skill = self.loader.resolve(name)
        if skill is None:
            raise SkillNotFoundError(
                name, sorted(s.name for s in self.list_skills())
            )
        self.selection_open = False
        self.loaded[skill.name] = skill
        return skill

    # 显式 /name：用户已经做完选择，直接记为已加载（不打开选择闸门）
    def seed(self, skill: Skill) -> None:
        self.loaded[skill.name] = skill


# 把 description 压缩成 catalog 用的一行摘要
def _first_line(description: str, limit: int = MAX_DESCRIPTION_CHARS) -> str:
    line = description.strip().splitlines()[0].strip() if description.strip() else ""
    if len(line) <= limit:
        return line
    return line[: limit - 1] + "…"


# 生成 skill_catalog 的工具结果：name + description + 选择规则
def format_catalog(run: SkillRun, skills: list[Skill]) -> str:
    if not skills:
        return (
            "No skills are installed. Continue with the regular tools; "
            "there is nothing to load."
        )

    visible = skills[: run.max_catalog]
    lines = [
        f"# Skill catalog ({len(skills)} installed)",
        "",
        "Decide whether exactly ONE skill fits the current task stage.",
        "- If one clearly fits: call use_skill(name) with that single name.",
        "- If none fits: load nothing and continue with the regular tools.",
        "- One skill per catalog call. Call skill_catalog again before loading another.",
        "",
    ]
    for skill in visible:
        marker = " [already loaded]" if skill.name in run.loaded else ""
        desc = _first_line(skill.description) or "(no description)"
        lines.append(f"- {skill.name}{marker}: {desc}")
    if len(skills) > len(visible):
        lines.append(f"- ... and {len(skills) - len(visible)} more (not shown)")
    if len(run.loaded) >= run.max_loaded:
        lines.extend(
            [
                "",
                f"Skill load limit reached ({run.max_loaded} per run); "
                "continue with the skills already loaded and the regular tools.",
            ]
        )
    return "\n".join(lines)


# 生成 use_skill 的工具结果：Skill 正文（已替换 $ARGUMENTS）+ 边界标记
def format_skill_load(skill: Skill, arguments: str) -> str:
    body = skill.system_prompt_template.replace("$ARGUMENTS", arguments)
    return (
        f"# Skill loaded: {skill.name}\n"
        f"{skill.description}\n\n"
        "Follow these instructions for the current stage. "
        "Call skill_catalog again before loading another skill.\n\n"
        f"--- BEGIN SKILL {skill.name} ---\n"
        f"{body}\n"
        f"--- END SKILL {skill.name} ---"
    )


# 生成显式 /name 注入 system prompt 的 Skill 段（保留基础系统提示）
def format_active_skill(skill: Skill, arguments: str) -> str:
    body = skill.system_prompt_template.replace("$ARGUMENTS", arguments)
    return (
        f"## Active Skill: {skill.name}\n"
        f"{skill.description}\n"
        "The user explicitly selected this skill with /name; it is already loaded. "
        "Follow these instructions for the current request.\n\n"
        f"{body}"
    )
