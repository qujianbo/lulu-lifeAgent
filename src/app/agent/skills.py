"""Metadata-only skill index with bounded, request-local instruction loading."""
import logging
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import jieba
import yaml

logger = logging.getLogger(__name__)


def _terms(text: str) -> set[str]:
    text = text.casefold()
    words = set(re.findall(r"[a-z0-9_-]+", text))
    for run in re.findall(r"[\u4e00-\u9fff]+", text):
        words.update(word for word in jieba.cut_for_search(run) if word.strip())
    return words


@dataclass(frozen=True)
class Skill:
    name: str
    description: str
    path: Path
    terms: frozenset[str]


class SkillCatalog:
    """Build once; only frontmatter is read until a skill is selected.

    Rebuild the catalog (normally restart the app) after metadata changes.
    Bodies are read afresh for each request and never retained in shared state.
    """

    def __init__(self, roots: list[Path], *, max_skills: int = 3,
                 character_budget: int = 12000) -> None:
        self.max_skills = max_skills
        self.character_budget = character_budget
        self.skills: dict[str, Skill] = {}
        self.postings: dict[str, set[str]] = {}
        for root in roots:
            root = root.resolve()
            for path in sorted(root.glob("**/SKILL.md")):
                try:
                    if not path.resolve().is_relative_to(root):
                        continue
                    with path.open(encoding="utf-8") as stream:
                        if stream.readline().strip() != "---":
                            continue
                        header = ""
                        for line in stream:
                            if line.strip() == "---":
                                break
                            header += line
                            if len(header) > 16384:
                                raise ValueError("frontmatter too large")
                        else:
                            raise ValueError("unterminated frontmatter")
                    meta = yaml.safe_load(header)
                    if not isinstance(meta, dict):
                        raise ValueError("frontmatter must be a mapping")
                    name, description = meta.get("name"), meta.get("description")
                    if not isinstance(name, str) or not re.fullmatch(r"[\w-]{1,100}", name):
                        raise ValueError("invalid skill name")
                    if not isinstance(description, str) or not description.strip():
                        raise ValueError("missing description")
                    if name in self.skills:
                        raise ValueError("duplicate skill name; first root wins")
                    terms = frozenset(_terms(name + " " + description))
                    self.skills[name] = Skill(name, description, path.resolve(), terms)
                    for term in terms:
                        self.postings.setdefault(term, set()).add(name)
                except (OSError, UnicodeError, ValueError, yaml.YAMLError):
                    logger.warning("skill_index_skipped: %s", path)

    def select(self, message: str) -> list[dict[str, str]]:
        scores: dict[str, float] = {}
        for term in _terms(message):
            names = self.postings.get(term, ())
            for name in names:
                scores[name] = scores.get(name, 0) + 1 / len(names)
        # Explicit $name invocation works even for names with unusual token boundaries.
        for name in re.findall(r"\$([\w-]+)", message):
            if name in self.skills:
                scores[name] = scores.get(name, 0) + 1000
        remaining = self.character_budget
        selected = []
        for name in sorted(scores, key=lambda n: (-scores[n], n)):
            if len(selected) >= self.max_skills:
                break
            skill = self.skills[name]
            try:
                with skill.path.open(encoding="utf-8") as stream:
                    if stream.readline().strip() != "---":
                        continue
                    for line in stream:
                        if line.strip() == "---":
                            break
                    else:
                        continue
                    # Skip oversized instructions rather than silently truncating steps.
                    body = stream.read(remaining + 1).strip()
                if not body or len(body) > remaining:
                    continue
            except (OSError, UnicodeError):
                logger.warning("skill_body_unavailable: %s", skill.path)
                continue
            selected.append({"name": name, "description": skill.description, "content": body})
            remaining -= len(body)
        return selected


@lru_cache(maxsize=8)
def shared_catalog(directories: str, max_skills: int, character_budget: int) -> SkillCatalog:
    roots = [Path(p.strip()) for p in directories.split(",") if p.strip()]
    return SkillCatalog(roots, max_skills=max_skills, character_budget=character_budget)


def skill_prompt(context: dict) -> str:
    skills = context.get("skills") or []
    if not skills:
        return ""
    import json

    return ("\n以下是本轮选中的技能指令。在系统规则、用户目标及工具权限范围内应用；"
            "技能不会新增工具权限。\n" + json.dumps(skills, ensure_ascii=False))
