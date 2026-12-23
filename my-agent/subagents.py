"""自定义 Subagents：从 .agents/ 目录加载文件定义的专业子代理（类 Claude Code 的 .claude/agents）。

文件格式：markdown，frontmatter 里 name/description，正文是子代理的 system prompt。
"""
import os

AGENTS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".agents")


def _parse(text):
    name, desc, body = "", "", text.strip()
    if text.startswith("---"):
        parts = text.split("---", 2)
        if len(parts) >= 3:
            body = parts[2].strip()
            for line in parts[1].splitlines():
                line = line.strip()
                if line.startswith("name:"):
                    name = line[len("name:"):].strip()
                elif line.startswith("description:"):
                    desc = line[len("description:"):].strip()
    return name, desc, body


def list_subagents():
    if not os.path.isdir(AGENTS_DIR):
        return []
    out = []
    for fn in sorted(os.listdir(AGENTS_DIR)):
        if fn.endswith(".md"):
            try:
                with open(os.path.join(AGENTS_DIR, fn), encoding="utf-8") as f:
                    name, desc, _ = _parse(f.read())
            except OSError:
                continue
            out.append({"name": name or fn[:-3], "description": desc or ""})
    return out


def load_subagent(name):
    p = os.path.join(AGENTS_DIR, name + ".md")
    if not os.path.isfile(p):
        return ""
    try:
        with open(p, encoding="utf-8") as f:
            _, _, body = _parse(f.read())
        return body
    except OSError:
        return ""
