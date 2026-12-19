"""Progressive-disclosure SKILL.md extension."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from harness.schema import tool
from harness.types import Event, Message, Text

if TYPE_CHECKING:
    from harness.types import Deny, RunContext


@dataclass(frozen=True, slots=True)
class _Skill:
    name: str
    description: str
    content: str


def _strip_quotes(value: str) -> str:
    if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
        return value[1:-1]
    return value


def _parse_frontmatter(text: str) -> dict[str, str]:
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return {}

    meta: dict[str, str] = {}
    for line in lines[1:]:
        if line.strip() == "---":
            return meta
        key, sep, raw_val = line.partition(":")
        if sep:
            meta[key.strip()] = _strip_quotes(raw_val.strip())
    return {}


def _parse_skill_file(path: Path) -> _Skill:
    content = path.read_text(encoding="utf-8")
    meta = _parse_frontmatter(content)
    name = meta.get("name") or path.parent.name
    description = meta.get("description", "")
    return _Skill(name=name, description=description, content=content)


def _format_skill_index(skills: dict[str, _Skill]) -> str:
    lines = ["Available skills (call load_skill(name) to load full instructions):"]
    for skill in skills.values():
        suffix = f": {skill.description}" if skill.description else ""
        lines.append(f"- {skill.name}{suffix}")
    return "\n".join(lines)


class _SkillIndexHook:
    def __init__(self, catalog: str) -> None:
        self._catalog = catalog

    async def on(self, event: Event, ctx: RunContext) -> Event | Deny | None:
        if event.type != "before_model":
            return None
        messages = list(event.data.get("messages", []))
        injected = [Message(role="system", parts=[Text(self._catalog)]), *messages]
        return Event("before_model", {**event.data, "messages": injected})


def _resolve_skills_dir(raw_dir: str, harness: Any) -> Path:
    base_dir = Path(harness.config.get("_base_dir") or harness.workspace)
    candidate = (base_dir / raw_dir).resolve()
    if candidate.is_dir():
        return candidate
    fallback = (Path(harness.workspace) / raw_dir).resolve()
    return fallback if fallback.is_dir() else candidate


class Plugin:
    """Discover SKILL.md playbooks, inject a compact index, and expose load_skill."""

    def __init__(self, dir: str = "./skills") -> None:
        self._dir = dir
        self._skills: dict[str, _Skill] = {}

    async def setup(self, harness: Any) -> None:
        """Scan skill directory, register load_skill tool, and attach index hook."""
        skills_dir = _resolve_skills_dir(self._dir, harness)
        self._skills.clear()

        if skills_dir.is_dir():
            for skill_file in sorted(skills_dir.glob("*/SKILL.md")):
                skill = _parse_skill_file(skill_file)
                self._skills[skill.name] = skill

        @tool(name="load_skill")
        def load_skill(name: str) -> str:
            """Load the full SKILL.md instructions for a named skill."""
            skill = self._skills.get(name)
            if skill is None:
                return f"Unknown skill: {name}"
            return skill.content

        harness.add_tool(load_skill)
        if self._skills:
            harness.add_hook(_SkillIndexHook(_format_skill_index(self._skills)))

    async def teardown(self) -> None:
        """Clear cached skill index."""
        self._skills.clear()
