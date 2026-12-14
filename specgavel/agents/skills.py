"""Lightweight Skill federation loader for SpecGavel."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml


@dataclass(frozen=True)
class SkillSpec:
    skill_id: str
    name: str
    description: str
    stage: str
    allowed_tools: list[str] = field(default_factory=list)
    skill_md_path: str = ""
    instructions: str = ""


def _parse_frontmatter(text: str) -> tuple[dict[str, Any], str]:
    if not text.startswith("---"):
        return {}, text
    parts = text.split("---", 2)
    if len(parts) < 3:
        return {}, text
    meta = yaml.safe_load(parts[1]) or {}
    return meta, parts[2].strip()


def discover_skills(skills_dir: str | Path) -> dict[str, SkillSpec]:
    root = Path(skills_dir)
    if not root.exists():
        return {}
    discovered: dict[str, SkillSpec] = {}
    for skill_md in sorted(root.glob("*/SKILL.md")):
        meta, body = _parse_frontmatter(skill_md.read_text(encoding="utf-8"))
        skill_id = str(meta.get("skill_id") or skill_md.parent.name)
        discovered[skill_id] = SkillSpec(
            skill_id=skill_id,
            name=str(meta.get("name") or skill_id),
            description=str(meta.get("description") or ""),
            stage=str(meta.get("stage") or "UNKNOWN"),
            allowed_tools=[str(t) for t in meta.get("allowed_tools", [])],
            skill_md_path=str(skill_md),
            instructions=body,
        )
    return discovered
