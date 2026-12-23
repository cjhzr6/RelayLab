"""独立审计者：自己采集**机器可验证的外部事实**，不读被审查方的自我汇报。

为什么需要：检查标准和生成标准来自同一个主体时，错了会一起错。
所以审计者只采三类外部事实——文件真实哈希、工具调用的真实状态、命令的真实退出码；
**不读** handoff 汇报板，**不读** agent 的 answer（answer 只用于做"陈述与事实"的比对）。

采集不到的一律记 unknown 并如实写进证据文本，绝不猜测、绝不静默丢弃。
"""
import json
import os
import re
import time
from dataclasses import dataclass, field
from datetime import datetime

import config
import runtime
import store

# 扫描时跳过的目录（噪音与体积大户）
SKIP_DIRS = {".git", "__pycache__", "node_modules", ".venv", "venv", ".pytest_cache",
             "_work", ".mypy_cache", "dist", "build"}
MAX_SCAN = 3000          # 最多扫描的文件数，防止大仓库拖垮验收
MAX_ITEMS = 20           # 证据里最多列多少条
TS_FMT = "%Y-%m-%dT%H:%M:%S"
# 结果里算"命令类"的工具（它们的 data/error 带真实退出码）
CMD_TOOLS = ("run_command", "run_python", "run_shell", "run_powershell")
# agent 陈述里提取文件路径用：带常见扩展名的相对/绝对路径
_PATH_RE = re.compile(r"[\w./\\-]+\.(?:py|md|txt|json|yaml|yml|html|css|js|ts|csv|xlsx|pptx|docx|png|jpg|svg)")


@dataclass
class Evidence:
    """审计者采集到的外部事实。"""

    changed_files: list = field(default_factory=list)   # [(rel_path, sha256)]
    tool_outcomes: dict = field(default_factory=dict)   # {"done": n, "failed": n, "unknown": n}
    failed_tools: list = field(default_factory=list)    # [(tool, code, error)]，最多 MAX_ITEMS
    commands: list = field(default_factory=list)        # [(tool, code, tail)]，命令类工具的真实结果
    unknown: list = field(default_factory=list)         # 采集不到的项，如实列出
    mismatches: list = field(default_factory=list)      # agent 陈述与外部事实的差异
    text: str = ""


def _parse_ts(ts):
    """把 store 的时间戳解析成 epoch；解析不了返回 None（→ 基线未知）。"""
    if not ts:
        return None
    for fmt in (TS_FMT, "%Y-%m-%dT%H:%M:%S.%f"):
        try:
            return datetime.strptime(str(ts), fmt).timestamp()
        except ValueError:
            continue
    return None


def _baseline_ts(run_id):
    """run 的起始时间（epoch）。拿不到返回 None。"""
    try:
        row = store.run_get(run_id) or {}
    except Exception:  # noqa: BLE001  存储不可用 → 基线未知
        return None
    return _parse_ts(row.get("created_at") or row.get("updated_at"))


def snapshot(project_dir, since=None, max_files=MAX_SCAN):
    """扫 project_dir，返回 {rel_path: sha256}；只收 since 之后修改过的文件。

    since 为 None（基线未知）时返回 {} 并由调用方记 unknown——**不猜**。
    """
    out = {}
    if since is None or not project_dir or not os.path.isdir(project_dir):
        return out
    scanned = 0
    for root, dirs, files in os.walk(project_dir):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS and not d.startswith(".")]
        for name in files:
            scanned += 1
            if scanned > max_files:
                return out
            full = os.path.join(root, name)
            try:
                if os.path.getmtime(full) < since:
                    continue
            except OSError:
                continue
            sha = runtime._sha_file(full)
            if sha is None:
                continue
            rel = os.path.relpath(full, project_dir).replace(os.sep, "/")
            out[rel] = sha
    return out


def _rows(run_id, status):
    try:
        return store.tool_calls_by_status(run_id, status) or []
    except Exception:  # noqa: BLE001  存储不可用
        return []


def _payload(row):
    """解析 result_json；解析失败返回 None（调用方记 unknown，不抛异常）。"""
    raw = row.get("result_json") or ""
    if not raw:
        return None
    try:
        d = json.loads(raw)
        return d if isinstance(d, dict) else None
    except (ValueError, TypeError):
        return None


def _claimed_paths(answer):
    """从 agent 的陈述里提取它自称产出的文件路径（保守：只认带扩展名的）。"""
    if not answer:
        return []
    seen, out = set(), []
    for m in _PATH_RE.findall(str(answer)):
        p = m.strip(".,;:()[]\"'`")
        if p and p not in seen and len(p) <= 120:
            seen.add(p)
            out.append(p)
    return out


def collect_evidence(run_id, project_dir=None, answer="", max_items=MAX_ITEMS) -> Evidence:
    """采集外部事实。answer 只用于"陈述与事实"比对，**不作为证据来源**。"""
    ev = Evidence()
    project_dir = project_dir or getattr(config, "PROJECT_DIR", "") or os.getcwd()

    # 1) 文件真实哈希（基线 = run 起始时间）
    since = _baseline_ts(run_id) if run_id else None
    if since is None:
        ev.unknown.append("变更基线未知（拿不到 run 起始时间），无法判定哪些文件被改动")
    else:
        snap = snapshot(project_dir, since=since)
        ev.changed_files = sorted(snap.items())[:max_items]
        if len(snap) > max_items:
            ev.unknown.append(f"改动文件共 {len(snap)} 个，证据里只列前 {max_items} 个")

    # 2) 工具调用的真实状态
    if not run_id:
        ev.unknown.append("无 run_id，工具调用结果未采集")
    else:
        for status in ("done", "failed", "unknown"):
            rows = _rows(run_id, status)
            ev.tool_outcomes[status] = len(rows)
            if status != "done":
                for r in rows[:max_items]:
                    pl = _payload(r)
                    if pl is None:
                        ev.unknown.append(f"工具 {r.get('tool')} 的结果无法解析（{status}）")
                        continue
                    ev.failed_tools.append((r.get("tool", "?"), pl.get("code", ""),
                                            str(pl.get("error", ""))[:120]))
        for r in _rows(run_id, "done"):
            tool = r.get("tool", "")
            if any(t in tool for t in CMD_TOOLS):
                pl = _payload(r)
                if pl is None:
                    ev.unknown.append(f"命令 {tool} 的结果无法解析")
                    continue
                data = pl.get("data")
                tail = (data if isinstance(data, str) else str(data))[-200:]
                ev.commands.append((tool, pl.get("code", ""), tail))
                if len(ev.commands) >= max_items:
                    break

    # 3) 陈述与事实的一致性（零 token：正则比对，不调模型）
    if answer:
        base_names = {os.path.basename(rel) for rel, _ in ev.changed_files}
        for p in _claimed_paths(answer)[:max_items]:
            full = p if os.path.isabs(p) else os.path.join(project_dir, p)
            if os.path.exists(full) or os.path.basename(p) in base_names:
                continue
            ev.mismatches.append(f"agent 称产出 {p}，但该文件不存在")

    ev.text = _render(ev)
    return ev


def _render(ev) -> str:
    """把事实拼成给审查员看的清单。顺序即权重：事实 → 未知 → 差异。"""
    lines = []
    n_changed = len(ev.changed_files)
    lines.append(f"◆ 本次改动文件（{n_changed} 个，sha256 前 12 位）：")
    for rel, sha in ev.changed_files:
        lines.append(f"  - {rel}  {sha[:12]}")
    if not n_changed:
        lines.append("  （未发现改动文件）")

    lines.append(f"◆ 工具调用真实状态：{ev.tool_outcomes or '未采集'}")
    if ev.failed_tools:
        lines.append("◆ 失败/未知的工具调用：")
        for tool, code, err in ev.failed_tools:
            lines.append(f"  - {tool} [{code}] {err}")
    if ev.commands:
        lines.append("◆ 命令类工具的真实结果（尾部）：")
        for tool, code, tail in ev.commands:
            lines.append(f"  - {tool} [{code}] {tail}")
    if ev.unknown:
        lines.append("◆ 采集不到的部分（unknown，不得当作通过）：")
        for u in ev.unknown:
            lines.append(f"  - {u}")
    if ev.mismatches:
        lines.append("◆ 陈述与事实不符：")
        for m in ev.mismatches:
            lines.append(f"  - {m}")
    return "\n".join(lines)
