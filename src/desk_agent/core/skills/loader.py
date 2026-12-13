from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from pathlib import Path

logger = logging.getLogger(__name__)


@dataclass
class Skill:
    name: str
    description: str
    system_prompt_template: str
    allowed_tools: list[str] = field(default_factory=list)


# frontmatter 以 --- 开头、以 --- 结束；兼容 CRLF 与无结尾换行。
_FRONTMATTER_RE = re.compile(
    r"^---[ \t]*\r?\n(.*?)\r?\n---[ \t]*(?:\r?\n|$)",
    re.DOTALL,
)


# 去掉 YAML 标量两侧的引号（只处理最简单的单/双引号形式）。
def _unquote(value: str) -> str:
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        return value[1:-1]
    return value


# 清理工具名：去掉行尾 YAML 注释（工具名不会包含 "#"，因此可安全截断）。
def _clean_tool(value: str) -> str:
    value = value.strip()
    if " #" in value:
        value = value.split(" #", 1)[0].strip()
    return _unquote(value)


# 校验 Skill 名可用于路径拼接，避免 use_skill 通过 ../ 逃出 Skill 根目录。
def _is_safe_skill_name(name: str) -> bool:
    if not name or name in {".", ".."}:
        return False
    if "\x00" in name or "/" in name or "\\" in name:
        return False
    if ":" in name or Path(name).is_absolute():
        return False
    return True


# 读取 Skill 文本：兼容 UTF-8（含 BOM）与 Windows 记事本常见的 UTF-16 BOM。
def _read_skill_text(path: Path) -> str:
    raw = path.read_bytes()
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return raw.decode("utf-16")
    return raw.decode("utf-8-sig")


# 解析 Markdown skill 文件，提取 frontmatter 和正文 system prompt。
# 目录式 name/SKILL.md 缺省 name 时，以父目录名作为 skill 名（而不是字面量 "SKILL"）。
# 使用容错读取：Windows 记事本 / PowerShell 写出的 BOM 不应让 frontmatter 失效。
def _parse_skill_file(path: Path) -> Skill:
    text = _read_skill_text(path)
    name = path.parent.name if path.name.lower() == "skill.md" else path.stem
    description = ""
    allowed_tools: list[str] = []
    body = text

    m = _FRONTMATTER_RE.match(text)
    if m:
        front = m.group(1)
        body = text[m.end() :]
        lines = front.splitlines()
        i = 0
        in_allowed_tools = False
        while i < len(lines):
            raw = lines[i]
            stripped = raw.strip()
            if not stripped:
                i += 1
                continue

            # 顶格行是 frontmatter 的 key；缩进行属于上一个 key 的值。
            if not raw[0].isspace():
                in_allowed_tools = False
                key, sep, value = stripped.partition(":")
                if not sep:
                    i += 1
                    continue
                key = key.strip()
                value = value.strip()
                if key == "name":
                    if value:
                        name = _unquote(value)
                elif key == "description":
                    # YAML 块标量：> (折叠) 或 | (保留换行)，后续缩进行是内容
                    if value in (">", "|"):
                        fold = value == ">"
                        parts: list[str] = []
                        i += 1
                        while i < len(lines) and lines[i].startswith((" ", "\t")):
                            parts.append(lines[i].strip())
                            i += 1
                        description = (
                            " ".join(parts) if fold else "\n".join(parts)
                        ).strip()
                        continue
                    description = _unquote(value)
                elif key in ("allowed_tools", "allowed-tools"):
                    inline = value.strip()
                    if " #" in inline:
                        inline = inline.split(" #", 1)[0].strip()
                    if inline.startswith("[") and inline.endswith("]"):
                        allowed_tools.extend(
                            _clean_tool(item.strip())
                            for item in inline[1:-1].split(",")
                            if item.strip()
                        )
                    elif inline:
                        allowed_tools.extend(
                            _clean_tool(item.strip())
                            for item in inline.split(",")
                            if item.strip()
                        )
                    else:
                        in_allowed_tools = True
            elif in_allowed_tools and stripped.startswith("- "):
                tool = _clean_tool(stripped[2:].strip())
                if tool:
                    allowed_tools.append(tool)
            i += 1

    # 去重但保留声明顺序，避免重复工具名影响 registry 判断。
    allowed_tools = list(dict.fromkeys(allowed_tools))
    return Skill(
        name=name,
        description=description,
        system_prompt_template=body.strip(),
        allowed_tools=allowed_tools,
    )


# 按三级优先级（项目本地 > 用户全局 > 内建）查找并解析 skill。
# 用户全局目录是 ~/.desk/skills（Windows: C:\Users\<user>\.desk\skills），
# 目录式 <name>/SKILL.md 与扁平 <name>.md 都支持。
class SkillLoader:
    _BUILTIN_DIR = Path(__file__).parent / "builtin"

    # 用户全局 Skill 根目录。每次调用都重新取 home，便于测试与切换用户。
    @classmethod
    def user_skills_dir(cls) -> Path:
        return Path.home() / ".desk" / "skills"

    # 确保用户全局目录存在；daemon 启动时调用，用户可直接往里放 Skill。
    @classmethod
    def ensure_user_skills_dir(cls) -> Path:
        path = cls.user_skills_dir()
        path.mkdir(parents=True, exist_ok=True)
        return path

    # 低 -> 高优先级，供扫描时让高优先级覆盖同名 Skill。
    def _roots_low_to_high(self) -> list[Path]:
        return [
            self._BUILTIN_DIR,
            self.user_skills_dir(),
            Path.cwd() / ".desk" / "skills",
        ]

    # 高 -> 低优先级，供 resolve 时优先命中项目 / 用户 Skill。
    def _roots_high_to_low(self) -> list[Path]:
        return list(reversed(self._roots_low_to_high()))

    # 同一 root 内目录式优先于扁平文件。
    # 根目录的 README.md / SKILL.md 不是合法 Skill 布局，忽略以免污染 catalog。
    @staticmethod
    def _iter_skill_files(root: Path) -> list[Path]:
        if not root.is_dir():
            return []
        try:
            files = [
                f
                for f in sorted(root.glob("*.md"))
                if f.is_file()
                and not f.name.startswith(".")
                and f.name.lower() not in {"readme.md", "skill.md"}
            ]
            children = sorted(root.iterdir())
        except OSError as exc:
            logger.warning("skill: cannot read directory %s: %s", root, exc)
            return []
        for child in children:
            if not child.is_dir() or child.name.startswith("."):
                continue
            skill_file = child / "SKILL.md"
            if skill_file.is_file():
                files.append(skill_file)
        return files

    # 按优先级查找 skill 文件；未找到返回 None。
    # frontmatter 的 name 与目录名不一致时，回退到全量扫描按声明名匹配。
    def resolve(self, name: str) -> Skill | None:
        if not _is_safe_skill_name(name):
            return None
        for root in self._roots_high_to_low():
            for path in (root / name / "SKILL.md", root / f"{name}.md"):
                if not path.is_file():
                    continue
                try:
                    skill = _parse_skill_file(path)
                except Exception as exc:
                    # 当前候选损坏时继续尝试同 root 的兼容格式 / 更低优先级 root
                    logger.warning("skill: failed to parse %s: %s", path, exc)
                    continue
                if not _is_safe_skill_name(skill.name):
                    logger.warning(
                        "skill: ignoring %s with unsafe name %r", path, skill.name
                    )
                    continue
                return skill
        for skill in self.list_all_skills():
            if skill.name == name:
                return skill
        return None

    # 列出所有可用 skill 名称（去重后以高优先级为准）。
    def list_all(self) -> list[str]:
        return [skill.name for skill in self.list_all_skills()]

    # 列出所有可用 Skill 对象（含描述）；项目本地覆盖同名用户 / 内建 Skill。
    def list_all_skills(self) -> list[Skill]:
        seen: dict[str, Skill] = {}
        for root in self._roots_low_to_high():
            for path in self._iter_skill_files(root):
                try:
                    skill = _parse_skill_file(path)
                except Exception as exc:
                    logger.warning("skill: failed to parse %s: %s", path, exc)
                    continue
                if not _is_safe_skill_name(skill.name):
                    logger.warning(
                        "skill: ignoring %s with unsafe name %r", path, skill.name
                    )
                    continue
                seen[skill.name] = skill
        return list(seen.values())

    # 将 $ARGUMENTS 替换为用户传入的参数字符串
    def render_prompt(self, skill: Skill, arguments: str) -> str:
        return skill.system_prompt_template.replace("$ARGUMENTS", arguments)
