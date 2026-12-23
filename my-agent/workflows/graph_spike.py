"""LangGraph 试点图：read → draft → approve → write → finalize。

节点纪律（任务书 S9）：
- ``read`` / ``draft`` 纯函数，只碰 state，不落盘；
- ``approve`` 只有一个 ``interrupt(...)``，不包 try/except（吞掉 GraphInterrupt 会让审批直接失效）；
- ``write`` 临时文件 + ``os.replace``，目标已存在且 sha256 相同时**跳过**（幂等）；
- ``finalize`` 写汇报，返回结果。

副作用只在 ``interrupt`` 之后（``write`` 节点）发生，因此任何时刻崩溃都不会产生"审批没做却写了文件"的状态。
"""
import hashlib
import os
import sys
from typing import TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt

import contracts
import store
import system_tools


class SpikeState(TypedDict, total=False):
    task: str
    doc: str           # 源文档（相对 PROJECT_DIR）
    out: str           # 输出文件（相对 PROJECT_DIR）
    title: str
    source_sha256: str
    source_chars: int
    source_lines: int
    draft: str
    draft_sha256: str
    approval: str      # approve / reject
    written: bool
    skipped: bool
    written_sha256: str
    summary: str


def _sha(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _crash_point(name):
    """测试注入点：WF_CRASH_AT=<name> 时在指定位置硬退出（模拟 kill -9）。

    默认关闭，只有测试会设置；生产路径永远不触发。
    """
    if os.environ.get("WF_CRASH_AT") == name:
        sys.stdout.flush()
        sys.stderr.flush()
        os._exit(9)


def _bump_counter():
    """测试注入点：WF_COUNTER=<path> 时每次真正落盘就记一行，用来断言"只写一次"。"""
    path = os.environ.get("WF_COUNTER")
    if not path:
        return
    with open(path, "a", encoding="utf-8") as f:
        f.write("write\n")
        f.flush()
        os.fsync(f.fileno())


# --------------------------------------------------------------------------- #
# 节点
# --------------------------------------------------------------------------- #
def node_read(state):
    doc = state.get("doc") or "AGENTS.md"
    path = system_tools._safe_path(doc)
    if not os.path.isfile(path):
        raise ValueError(f"源文档不存在：{doc}")
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        text = f.read()
    return {"source_sha256": _sha(text), "source_chars": len(text),
            "source_lines": len(text.splitlines()), "doc": doc}


def node_draft(state):
    """从源文本生成报告草稿（确定性，不调模型，便于 sha256 复现）。"""
    doc = state.get("doc") or ""
    title = state.get("title") or f"{os.path.splitext(os.path.basename(doc))[0]} 摘要报告"
    text = ""
    p = system_tools._safe_path(doc) if doc else ""
    if p and os.path.isfile(p):
        with open(p, "r", encoding="utf-8", errors="replace") as f:
            text = f.read()
    lines = [ln.rstrip() for ln in text.splitlines() if ln.strip()]
    head = "\n".join(lines[:12]) if lines else "（源文档为空）"
    draft = (
        f"# {title}\n\n"
        f"> 由 LangGraph 试点生成（read → draft → approve → write → finalize）\n"
        f"> 源文档：{doc}\n"
        f"> 源文档 sha256：{state.get('source_sha256') or _sha(text)}\n\n"
        f"## 摘要\n\n{head}\n\n"
        f"## 统计\n\n"
        f"- 源文档行数：{state.get('source_lines', len(text.splitlines()))}\n"
        f"- 源文档字符数：{state.get('source_chars', len(text))}\n"
    )
    return {"draft": draft, "draft_sha256": _sha(draft), "title": title}


def node_approve(state):
    """唯一的审批点：只调用一次 interrupt，不包 try/except。

    第一次执行到这里图会挂起；恢复时节点重跑，``interrupt`` 返回用户的决定。
    """
    _crash_point("before_approve")
    out = state.get("out") or "reports/spike.md"
    action = {
        "action": "write_file",
        "path": out,
        "content_sha256": state.get("draft_sha256"),
        "chars": len(state.get("draft") or ""),
        "reason": "LangGraph 试点：把草稿写入项目目录",
    }
    decision = interrupt(action)
    _crash_point("after_approve")
    text = str(decision or "").strip().lower()
    if text in ("approve", "approved", "yes", "y", "ok", "true", "1", "同意", "批准"):
        text = "approve"
    elif text in ("reject", "rejected", "no", "n", "false", "0", "拒绝", "驳回"):
        text = "reject"
    else:
        # 非预期输入一律当拒绝：宁可少写，不可多写
        text = "reject"
    return {"approval": text}


def node_write(state):
    """幂等写入：临时文件 + os.replace；内容一致就跳过。"""
    if state.get("approval") != "approve":
        return {"written": False, "skipped": False}
    out = state.get("out") or "reports/spike.md"
    path = system_tools._safe_path(out)
    text = state.get("draft") or ""
    want = _sha(text)
    if os.path.isfile(path):
        with open(path, "rb") as f:
            if hashlib.sha256(f.read()).hexdigest() == want:
                return {"written": False, "skipped": True, "written_sha256": want}
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = f"{path}.tmp-{os.getpid()}"
    with open(tmp, "w", encoding="utf-8", newline="") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)
    _bump_counter()
    _crash_point("after_write")
    return {"written": True, "skipped": False, "written_sha256": want}


def node_finalize(state):
    if state.get("approval") == "approve":
        summary = (f"试点流程完成：{state.get('doc')} → {state.get('out')}，"
                   f"{'已写入' if state.get('written') else '已存在且一致（跳过写入）'}，"
                   f"sha256={state.get('written_sha256') or state.get('draft_sha256')}")
        kind = "workflow"
    else:
        summary = f"试点流程被拒绝：{state.get('doc')} 未写入任何文件"
        kind = "workflow_rejected"
    store.handoff_add("workflow_spike", "审查员", kind, summary,
                      artifacts=[state.get("out") or ""])
    return {"summary": summary}


def route_after_approve(state):
    return "write" if state.get("approval") == "approve" else "finalize"


def build_graph(checkpointer):
    g = StateGraph(SpikeState)
    g.add_node("read", node_read)
    g.add_node("draft", node_draft)
    g.add_node("approve", node_approve)
    g.add_node("write", node_write)
    g.add_node("finalize", node_finalize)

    g.add_edge(START, "read")
    g.add_edge("read", "draft")
    g.add_edge("draft", "approve")
    g.add_conditional_edges("approve", route_after_approve,
                            {"write": "write", "finalize": "finalize"})
    g.add_edge("write", "finalize")
    g.add_edge("finalize", END)
    return g.compile(checkpointer=checkpointer)


def main(argv=None):
    """CLI：

        python -m workflows.graph_spike --doc AGENTS.md --out reports/agents.md
        python -m workflows.graph_spike --run-id wf_xxx --approve
        python -m workflows.graph_spike --run-id wf_xxx --reject
        python -m workflows.graph_spike --run-id wf_xxx --status
    """
    import argparse
    import json

    from workflows import engine

    ap = argparse.ArgumentParser(description="LangGraph 单流程试点（read→draft→approve→write→finalize）")
    ap.add_argument("--doc", default="AGENTS.md", help="源文档（相对项目目录）")
    ap.add_argument("--out", default="reports/spike.md", help="输出文件（相对项目目录）")
    ap.add_argument("--title", default="", help="报告标题")
    ap.add_argument("--run-id", default="", help="已有 run（恢复时用）")
    ap.add_argument("--approve", action="store_true", help="批准写入")
    ap.add_argument("--reject", action="store_true", help="拒绝（不产生文件）")
    ap.add_argument("--status", action="store_true", help="只看状态")
    ap.add_argument("--json", action="store_true", help="输出原始 JSON")
    args = ap.parse_args(argv)

    def show(obj):
        if args.json:
            print(json.dumps(obj, ensure_ascii=False, indent=2, default=str))
        else:
            print(obj if isinstance(obj, str) else json.dumps(obj, ensure_ascii=False, default=str))

    if args.status or ((args.approve or args.reject) and args.run_id):
        if not args.run_id:
            show("恢复需要 --run-id")
            return 2
        if args.status:
            st = engine.status(args.run_id)
            show({"run_id": args.run_id, "next": st["next"], "awaiting": st["awaiting"],
                  "interrupt": st["interrupt"], "done": st["done"],
                  "approval": (st["values"] or {}).get("approval"),
                  "written": (st["values"] or {}).get("written")})
            return 0
        out = engine.resume(args.run_id, "approve" if args.approve else "reject")
        show(f"{out.get('status')}｜{out.get('summary') or out.get('error') or ''}")
        return 0 if out.get("status") in ("done", "awaiting_approval") else 1

    rid = engine.start({"doc": args.doc, "out": args.out, "title": args.title,
                        "task": f"{args.doc} → {args.out}"},
                       run_id=args.run_id or None)
    st = engine.status(rid)
    show(f"run_id={rid}")
    if st["awaiting"]:
        show(f"已挂起等待审批：{st['interrupt']}")
        show(f"批准：python -m workflows.graph_spike --run-id {rid} --approve")
        show(f"拒绝：python -m workflows.graph_spike --run-id {rid} --reject")
    else:
        show(f"未进入审批（next={st['next']}，done={st['done']}）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())


__all__ = ["build_graph", "SpikeState", "main"]
