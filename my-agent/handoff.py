# -*- coding: utf-8 -*-
"""强制汇报板（Handoff Board）：成员之间每轮工作结束的强制通信留痕。

任何智能体每一轮工作结束，都必须把「做了什么 / 产出 / 验证 / 遗留」汇报给相关人员
（通常是发起者 + 审查员）。汇报进入：
1. 内存看板（审查员验收时读取，其他成员可拉取）；
2. handoff.jsonl 永久留痕。
"""
import json
import os
import threading
import time

import config

_PATH = os.path.join(getattr(config, "PROJECT_DIR", os.path.dirname(os.path.abspath(__file__))), "handoff.jsonl")
_lock = threading.Lock()
_board = []          # 最近的内存汇报
_MAX_KEEP = 50


def post(sender, recipient, kind, summary, artifacts=None, extra=""):
    """投递一份强制工作汇报。

    sender/recipient: 成员名（主智能体会话名 / quick-N / subagent_xxx / 审查员）
    kind: round_finish（一轮完成）/ interim（阶段汇报）/ review（审查结论）/ dispatch（外派）
    summary: 汇报正文；artifacts: 产出文件/URL 列表；extra: 附加说明（如耗时）。
    返回完整汇报记录。
    """
    rec = {
        "time": time.strftime("%Y-%m-%d %H:%M:%S"),
        "ts": time.time(),
        "from": str(sender)[:60],
        "to": str(recipient)[:60],
        "kind": str(kind)[:20],
        "summary": str(summary or "")[:2000],
        "artifacts": [str(a)[:200] for a in (artifacts or [])][:15],
        "extra": str(extra or "")[:200],
    }
    with _lock:
        _board.append(rec)
        if len(_board) > _MAX_KEEP:
            del _board[:len(_board) - _MAX_KEEP]
        try:
            with open(_PATH, "a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        except OSError:
            pass
        # S3 遗留补齐：同时落可信存储（store）。留痕不是关键路径，存储不可用不能影响主流程。
        try:
            import store
            store.handoff_add(rec["from"], rec["to"], rec["kind"], rec["summary"],
                              artifacts=rec["artifacts"])
        except Exception:  # noqa: BLE001  存储不可用/未初始化 → 吞掉，JSONL 仍是权威留痕
            pass
    return rec


def recent(n=8):
    """最近 n 条汇报（审查员验收 / 其他成员了解项目动态用）。"""
    with _lock:
        return list(_board[-n:])


def recent_text(n=8):
    """供拼入提示词的纯文本汇报摘要。"""
    items = recent(n)
    if not items:
        return "（暂无成员汇报）"
    lines = []
    for r in items:
        arts = f"｜产出：{', '.join(r['artifacts'][:5])}" if r["artifacts"] else ""
        lines.append(f"· [{r['time'][11:]}] {r['from']} → {r['to']}（{r['kind']}）{arts}\n  {r['summary'][:220]}")
    return "\n".join(lines)
