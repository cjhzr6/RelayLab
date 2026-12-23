"""Agent Skills：完整实现 Agent Skills 开放标准（SKILL.md）。

支持：
- frontmatter 全字段解析（name/description/license/version/allowed-tools/model 等）
- 渐进式披露：list 只返回 name+description，正文/reference 按需加载
- 动态上下文注入：正文中的 `!`command`` 执行并内联结果（S7：白名单 + 无 shell）
- reference.md / reference/ / references/ 按需加载（load_skill_reference）
- scripts/ 目录通过 run_command 执行，不加载进上下文
"""
import os
import re
import shlex
import subprocess

import contracts

SKILLS_ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "skills")

# S7：动态注入只允许这些只读命令前缀（技能文件可能来自不可信来源，shell=True 等于 RCE）
# 刻意不收 `cat` / `type`：它们能把项目外（甚至 `.env`）的文件内容直接编进上下文。
_ALLOWED_PREFIXES = (
    "git status", "git log", "git diff", "git show", "git branch", "git rev-parse",
    "ls", "dir", "pwd", "echo",
    "python --version", "python3 --version", "node --version", "npm --version",
    "pip --version", "pip3 --version", "uname -a", "whoami",
)
_SHELL_META = (";", "|", "&", ">", "<", "`", "$", "\n", "\r", "%", "!")


def _parse_frontmatter(text):
    """解析 SKILL.md 的 YAML frontmatter，返回 (meta, body)。"""
    if not text.startswith("---"):
        return {}, text
    end = text.find("\n---", 3)
    if end == -1:
        return {}, text
    fm = text[3:end].strip()
    body = text[end + 4:].strip()
    meta = {}
    try:
        import yaml
        loaded = yaml.safe_load(fm)
        if isinstance(loaded, dict):
            meta = loaded
    except Exception:  # noqa: BLE001
        meta = _simple_fm(fm)
    return meta, body


def _simple_fm(fm):
    meta = {}
    for line in fm.splitlines():
        if ":" in line and not line.lstrip().startswith("-"):
            k, v = line.split(":", 1)
            meta[k.strip()] = v.strip().strip("\"'")
    return meta


def _skill_dir(name):
    return os.path.join(SKILLS_ROOT, name)


def _meta_of(name):
    p = os.path.join(_skill_dir(name), "SKILL.md")
    if not os.path.isfile(p):
        return {}
    with open(p, "r", encoding="utf-8") as f:
        meta, _ = _parse_frontmatter(f.read())
    return meta


def list_skills():
    """渐进式披露：只返回 name + description（不加载正文，节省上下文）。"""
    if not os.path.isdir(SKILLS_ROOT):
        return contracts.success("（无 skills 目录）", side_effect="read")
    out = []
    for name in sorted(os.listdir(SKILLS_ROOT)):
        meta = _meta_of(name)
        if not meta:
            continue
        desc = (meta.get("description") or "").strip()
        out.append(f"- {name}: {desc}")
    return contracts.success("\n".join(out) if out else "（无可用 skill）", side_effect="read")


def _allowed_command(cmd):
    """白名单校验：返回 argv 或 None（None = 拒绝执行）。

    - 先在**原始文本**上查元字符（管道/重定向/命令替换/换行）；先 split 会把换行吃掉；
    - 规范化后必须以允许的命令**整词**开头（`lsr` 不算 `ls`）；
    - 参数不允许绝对路径或 `..`（避免把项目外目录内容读进上下文）。
    """
    raw = str(cmd or "")
    if not raw.strip():
        return None
    if any(m in raw for m in _SHELL_META):
        return None
    text = " ".join(raw.split())
    low = text.lower()
    if not any(low == p or low.startswith(p + " ") for p in _ALLOWED_PREFIXES):
        return None
    try:
        argv = shlex.split(text, posix=False)
    except ValueError:
        return None
    argv = [a.strip('"').strip("'") for a in argv]
    if not argv:
        return None
    for a in argv[1:]:
        if os.path.isabs(a) or re.match(r"^[A-Za-z]:", a):
            return None
        if ".." in a.replace("\\", "/").split("/"):
            return None
    return argv


def _expand_dynamic(text, base_dir):
    """展开动态上下文注入：!`command` → 命令输出（只跑白名单命令，不经 shell）。"""
    pattern = re.compile(r"!`([^`]+)`")

    def repl(m):
        cmd = m.group(1)
        argv = _allowed_command(cmd)
        if not argv:
            return f"（命令未执行：`{cmd}` 不在允许列表内，或含 shell 元字符）"
        try:
            proc = subprocess.run(argv, shell=False, capture_output=True, text=True,
                                  timeout=10, cwd=base_dir)
            return (proc.stdout or proc.stderr).strip() or "（无输出）"
        except Exception as e:  # noqa: BLE001
            return f"（命令执行失败：{e}）"

    return pattern.sub(repl, text)


def load_skill(name):
    d = _skill_dir(name)
    p = os.path.join(d, "SKILL.md")
    if not os.path.isfile(p):
        return contracts.failure("skill_not_found", f"未找到 skill：{name}")
    with open(p, "r", encoding="utf-8") as f:
        meta, body = _parse_frontmatter(f.read())
    body = _expand_dynamic(body, d)
    lines = [f"# Skill: {name}"]
    if meta.get("allowed-tools"):
        lines.append(f"预授权工具：{meta.get('allowed-tools')}")
    lines.append("")
    lines.append(body)
    refs = _list_references(d)
    if refs:
        lines.append("\n## 可用参考文件（用 load_skill_reference 按需加载）")
        lines.extend(f"- {r}" for r in refs)
    return contracts.success("\n".join(lines), side_effect="read")


def _list_references(d):
    refs = []
    for cand in ("reference.md", "references.md", "forms.md"):
        if os.path.isfile(os.path.join(d, cand)):
            refs.append(cand)
    for sub in ("reference", "references"):
        rd = os.path.join(d, sub)
        if os.path.isdir(rd):
            refs += sorted(os.listdir(rd))
    return refs


def load_skill_reference(name, filename):
    d = _skill_dir(name)
    for cand in (filename, os.path.join("reference", filename), os.path.join("references", filename)):
        p = os.path.join(d, cand)
        if os.path.isfile(p):
            with open(p, "r", encoding="utf-8") as f:
                return contracts.success(f"# {name}/{filename}\n\n" + f.read(), side_effect="read")
    return contracts.failure("reference_not_found", f"未找到参考文件：{name}/{filename}")


HANDLERS = {
    "list_skills": list_skills,
    "load_skill": load_skill,
    "load_skill_reference": load_skill_reference,
}
