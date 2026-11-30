"""Skill 机制：仿照 Claude Code 的 Agent Skills。

存储结构（与 Claude Code 完全一致）：
    <skills_dir>/<skill-name>/SKILL.md

SKILL.md 头部可选 YAML frontmatter（name / description），
正文为该 Skill 的执行说明 / 步骤 / 给 Agent 的指令：

    ---
    name: git-review
    description: 代码审查时使用，检查 diff、潜在 bug 与提交规范。
    ---
    当用户 @git-review 时，依次执行：
    1. 运行 `git status` 与 `git diff` 查看变更；
    2. 审查 ...

用户在输入框输入 @ 会弹出 Skill 列表（可多选）；发送后，
对应 SKILL.md 会以 <skill v3>name</skill> 标签注入模型上下文。
"""
from __future__ import annotations

import os
import re
import time
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

from .config import _config_dir

SKILLS_SUBDIR = "skills"
SKILL_FILE = "SKILL.md"

# 形如 @git-review 的提及 token
MENTION_RE = re.compile(r"@([A-Za-z0-9_.-]+)")
# YAML frontmatter 块：--- ... ---
SKILL_FRONT_RE = re.compile(r"\A\s*---\s*\r?\n(.*?)\r?\n---\s*\r?\n?", re.DOTALL)
YAML_LINE_RE = re.compile(
    r"^(name|description|model|allowed-tools)\s*:\s*(.*)$", re.IGNORECASE)
# Skill 名称/slug 校验：字母、数字、下划线、点、连字符，且不以特殊字符开头
SLUG_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_.-]*$")

CREATE_TEMPLATE = """---
name: {name}
description: {description}
---

# {name}

在这里编写该 Skill 的功能说明、触发时机与执行步骤，Agent 会在
用户 @选中该 Skill 后读取其中的全部内容并按其执行。
- 支持多行 Markdown、列表、代码块；
- 可以要求 Agent 分步骤执行、输出指定格式、调用特定命令等。

## 示例步骤
1. 步骤一：…
2. 步骤二：…
3. 总结并输出结果。
"""
@dataclass
class Skill:
    """一个已加载的 Skill。content 为 SKILL.md 的完整原文。"""

    name: str
    description: str = ""
    content: str = ""
    path: str = ""
    created_at: float = 0.0

    def to_dict(self) -> Dict[str, Any]:
        return {"name": self.name, "description": self.description,
                "content": self.content, "path": self.path}


def _build_frontmatter(name: str, description: str) -> str:
    desc = " ".join((description or "").split())
    return (f"---\nname: {name}\n"
            + (f"description: {desc}\n" if desc else "")
            + "---")


def _read_skill_file(md_path: str, fallback_name: str) -> Skill:
    """读取单个 SKILL.md，解析 frontmatter（缺失则用目录名兜底）。"""
    with open(md_path, "r", encoding="utf-8") as fp:
        raw = fp.read()
    meta: Dict[str, str] = {}
    body = raw
    m = SKILL_FRONT_RE.match(raw)
    if m and "name" in m.group(1):
        for line in m.group(1).splitlines():
            lm = YAML_LINE_RE.match(line.strip())
            if lm:
                meta[lm.group(1).lower()] = \
                    lm.group(2).strip().strip("\"'").strip()
        body = raw[m.end():]
    name = (meta.get("name") or "").strip() or fallback_name
    return Skill(name=name,
                 description=meta.get("description", ""),
                 content=raw,
                 path=md_path,
                 created_at=float(os.path.getmtime(md_path)))


class SkillStore:
    """磁盘上的 Skill 仓库（<skills_dir>/<名称>/SKILL.md）。"""

    def __init__(self, base_dir: Optional[str] = None) -> None:
        base = base_dir or os.path.join(_config_dir(), SKILLS_SUBDIR)
        base = os.path.abspath(base)
        if os.path.basename(base).lower() != SKILLS_SUBDIR:
            base = os.path.join(base, SKILLS_SUBDIR)
        self.base_dir = base
        try:
            os.makedirs(base, exist_ok=True)
        except OSError:
            pass  # 只读环境等；读操作会再兜底
        self._cache: Dict[str, Skill] = {}
# ---------------- 路径 ---------------- #
    def dir_of(self, name: str) -> str:
        return os.path.join(self.base_dir, name)

    def path_of(self, name: str) -> str:
        return os.path.join(self.dir_of(name), SKILL_FILE)

    # ---------------- 校验 / 规范化 ---------------- #
    @staticmethod
    def validate_slug(name: str) -> str:
        name = (name or "").strip().strip("@")
        if not name:
            raise ValueError("Skill 名称不能为空。")
        if len(name) > 64:
            raise ValueError("Skill 名称过长（最多 64 个字符）。")
        if not SLUG_RE.match(name):
            raise ValueError(
                "非法名称：仅允许字母、数字、下划线、点、连字符，"
                "且必须以字母/数字开头。")
        return name

    # ---------------- 查询 ---------------- #
    def list_skills(self) -> List[Skill]:
        """扫描 base_dir 下所有含 SKILL.md 的子目录。"""
        skills: List[Skill] = []
        if not os.path.isdir(self.base_dir):
            return skills
        try:
            names = sorted(os.listdir(self.base_dir))
        except OSError:
            return skills
        for name in names:
            md = os.path.join(self.base_dir, name, SKILL_FILE)
            if not os.path.isfile(md):
                continue
            try:
                skill = _read_skill_file(md, name)
            except OSError:
                continue
            skills.append(skill)
            self._cache[skill.name.lower()] = skill
        return skills

    def get_skill(self, name: str) -> Optional[Skill]:
        name = (name or "").strip().strip("@")
        if not SkillStore.validate_slug_or_none(name):
            return None
        md = self.path_of(name)
        if not os.path.isfile(md):
            return None
        try:
            skill = _read_skill_file(md, name)
            self._cache[name.lower()] = skill
            return skill
        except OSError:
            return None

    @staticmethod
    def validate_slug_or_none(name: str) -> bool:
        try:
            SkillStore.validate_slug(name)
            return True
        except ValueError:
            return False

    def skill_exists(self, name: str) -> bool:
        return bool(self.get_skill(name))
# ---------------- 增删改 ---------------- #
    def create_skill(self, name: str, description: str = "",
                     content: str = "") -> Skill:
        name = self.validate_slug(name)
        md_dir = self.dir_of(name)
        md = self.path_of(name)
        if os.path.isdir(md_dir) and os.path.isfile(md):
            raise ValueError(f"Skill [{name}] 已存在，请使用其它名称。")
        os.makedirs(md_dir, exist_ok=True)
        body = content or ""
        if not body.lstrip().startswith("---"):
            body = (_build_frontmatter(name, description) + "\n\n"
                    + body.strip("\n") + "\n")
        with open(md, "w", encoding="utf-8") as fp:
            fp.write(body)
        skill = _read_skill_file(md, name)
        self._cache[name.lower()] = skill
        return skill

    def update_skill(self, name: str, description: Optional[str] = None,
                     content: Optional[str] = None) -> Skill:
        """更新已有 Skill。

        - content 非空且与现有正文不同时，以 content 覆盖全文（编辑器返回的
          即为完整 SKILL.md，含 frontmatter）；
        - description 显式传入时，一律同步改写 frontmatter 中的 description 行
          （即使同时改了 content —— 避免编辑器对内容做 strip 造成误判）。
        """
        name = self.validate_slug(name)
        existing = self.get_skill(name)
        if existing is None:
            raise ValueError(f"Skill [{name}] 不存在，无法编辑。")
        new_desc = existing.description if description is None \
            else " ".join((description or "").split())
        raw = existing.content
        if content is not None and content != existing.content:
            if content.lstrip().startswith("---"):
                raw = content
            else:
                raw = _build_frontmatter(name, new_desc) + "\n\n" \
                    + content.strip("\n") + "\n"
        if description is not None:
            raw = _rewrite_description(raw, name, new_desc)
        with open(existing.path, "w", encoding="utf-8") as fp:
            fp.write(raw)
        skill = _read_skill_file(existing.path, name)
        self._cache[name.lower()] = skill
        return skill

    def delete_skill(self, name: str) -> bool:
        name = self.validate_slug(name)
        md_dir = self.dir_of(name)
        if not os.path.isdir(md_dir):
            return False
        import shutil
        shutil.rmtree(md_dir, ignore_errors=True)
        self._cache.pop(name.lower(), None)
        return True

    def rename_skill(self, old_name: str, new_name: str,
                     description: Optional[str] = None) -> Skill:
        """重命名 Skill（保留正文；frontmatter 名称与描述随之更新）。"""
        old_name = self.validate_slug(old_name)
        new_name = self.validate_slug(new_name)
        old = self.get_skill(old_name)
        if old is None:
            raise ValueError(f"Skill [{old_name}] 不存在，无法重命名。")
        if new_name == old_name:
            return self.update_skill(old_name, description=description)
        if self.skill_exists(new_name):
            raise ValueError(f"Skill [{new_name}] 已存在，无法重命名。")
        body = _strip_frontmatter(old.content)
        new_desc = " ".join(
            (description if description is not None else old.description).split())
        raw = _build_frontmatter(new_name, new_desc) + "\n\n" + body
        os.makedirs(self.dir_of(new_name), exist_ok=True)
        with open(self.path_of(new_name), "w", encoding="utf-8") as fp:
            fp.write(raw)
        self.delete_skill(old_name)
        skill = _read_skill_file(self.path_of(new_name), new_name)
        self._cache[new_name.lower()] = skill
        return skill

    # ---------------- 文本工具（输入框 / 发送时使用） ---------------- #
    def resolve_mentions(self, text: str) -> List[Skill]:
        """从用户输入解析真实存在的 Skill（按出现顺序、去重）。"""
        result: List[Skill] = []
        seen: set = set()
        if not text:
            return result
        for token in MENTION_RE.findall(text):
            skill = self.get_skill(token)
            if skill is not None and skill.name.lower() not in seen:
                result.append(skill)
                seen.add(skill.name.lower())
        return result

    @staticmethod
    def strip_mentions(text: str, skills: List[Skill]) -> str:
        """只移除已匹配到 Skill 的 @提及，未知名 token 原样保留。"""
        if not text or not skills:
            return text
        names = {s.name.lower() for s in skills}

        def _repl(m: "re.Match[str]") -> str:
            return "" if m.group(1).lower() in names else m.group(0)

        out = MENTION_RE.sub(_repl, text)
        out = re.sub(r"\s{2,}", " ", out)
        return out.strip(" ") if out.strip() != "@" else ""

    @staticmethod
    def build_context(skills: List[Skill]) -> str:
        """把被调用的 Skills 组装成注入模型的上下文文本。"""
        if not skills:
            return ""
        tags = " ".join(f"<skill v3>{s.name}</skill>" for s in skills)
        parts = [
            f"用户通过 @ 调用了 {len(skills)} 个 Skill：{tags}",
            "请严格遵循每个 Skill 的 SKILL.md 内容执行对应步骤：",
        ]
        for s in skills:
            parts.append("\n".join([
                f"\n--- 📂 {s.name}/SKILL.md ---",
                (s.content or "").rstrip(),
            ]))
        parts.append("\n[Skill 内容结束]")
        return "\n".join(parts)


def _strip_frontmatter(raw: str) -> str:
    m = SKILL_FRONT_RE.match(raw)
    if m and "name" in m.group(1):
        return raw[m.end():].lstrip("\n")
    return raw.lstrip("\n")


def _rewrite_description(raw: str, name: str, new_desc: str) -> str:
    """同步改写 raw 中 frontmatter 的 description 行（保留其它字段）。

    若 raw 没有 frontmatter，则按 name/new_desc 重新包一层 frontmatter。
    """
    m = SKILL_FRONT_RE.match(raw)
    if not m:
        return (_build_frontmatter(name, new_desc) + "\n\n"
                + raw.strip("\n") + "\n")
    found = False
    new_lines: List[str] = []
    for line in m.group(1).splitlines():
        lm = YAML_LINE_RE.match(line.strip())
        if lm and lm.group(1).lower() == "description":
            new_lines.append(f"description: {new_desc}")
            found = True
        else:
            new_lines.append(line)
    if not found:
        new_lines.insert(1, f"description: {new_desc}")
    return (raw[:m.start(1)] + "\n".join(new_lines) + raw[m.end(1):])