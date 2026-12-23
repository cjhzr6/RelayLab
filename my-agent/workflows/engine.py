"""LangGraph 试点的对外接口：只有 ``start`` / ``resume`` / ``status``。

为什么单独抽一层：主程序（agent.py）一行都不 import 本模块，试点可以被整目录删除；
删除后唯一残留是 ``workflows/spike_state.db``（检查点库）和 handoffs 里的历史记录。

``thread_id = run_id``，所以同一 run 的所有检查点都在一条线程里，恢复时只需 run_id。
"""
import os
import sqlite3
import threading

import contracts
import store

HERE = os.path.dirname(os.path.abspath(__file__))
STATE_DB = os.path.join(HERE, "spike_state.db")
SESSION = "workflow_spike"

_lock = threading.RLock()
_conn = None
_saver = None
_graph = None


def db_path():
    return os.environ.get("AGENT_WORKFLOW_DB") or STATE_DB


def _connect():
    path = db_path()
    d = os.path.dirname(os.path.abspath(path))
    if d:
        os.makedirs(d, exist_ok=True)
    conn = sqlite3.connect(path, check_same_thread=False, timeout=15)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=15000")
    return conn


def saver():
    global _conn, _saver
    with _lock:
        if _saver is None:
            from langgraph.checkpoint.sqlite import SqliteSaver
            _conn = _connect()
            _saver = SqliteSaver(_conn)
            _saver.setup()
        return _saver


def graph():
    global _graph
    with _lock:
        if _graph is None:
            from workflows.graph_spike import build_graph
            _graph = build_graph(saver())
        return _graph


def close():
    """测试隔离用：关连接、丢缓存（下次调用重新打开同一个库）。"""
    global _conn, _saver, _graph
    with _lock:
        try:
            if _conn is not None:
                _conn.close()
        except Exception:  # noqa: BLE001
            pass
        _conn = _saver = _graph = None


def _cfg(run_id):
    return {"configurable": {"thread_id": run_id}}


def _task_text(task):
    if isinstance(task, str):
        return task
    return f"{task.get('doc') or 'AGENTS.md'} → {task.get('out') or 'reports/spike.md'}"


def start(task, run_id=None):
    """启动一次试点流程，返回 run_id。会一路跑到审批点然后挂起（或以异常结束）。"""
    if isinstance(task, str):
        task = {"task": task}
    run_id = run_id or store.new_id("wf_")
    if store.run_get(run_id) is None:
        store.run_create(run_id, SESSION, _task_text(task),
                         status=contracts.RunStatus.RUNNING.value)
    try:
        # durability="sync"：每个节点边界的检查点同步落盘。
        # 默认异步（后台批量刷）时，硬退出（kill -9 / os._exit）会丢掉最后的检查点，
        # 恢复就退化成"从头再跑"，S9 要求的"副作用最多一次"无法保证。
        graph().invoke(dict(task), _cfg(run_id), durability="sync")
    except BaseException:
        store.run_update(run_id, status=contracts.RunStatus.FAILED.value)
        raise
    st = status(run_id)
    if st.get("awaiting"):
        store.run_update(run_id, status=contracts.RunStatus.AWAITING_APPROVAL.value)
    return run_id


def resume(run_id, decision=None):
    """从断点继续。

    - 停在审批点：``decision`` 是 approve/reject，用 ``Command(resume=...)`` 唤醒；
    - 停在别的节点（崩溃恢复）：``decision`` 忽略，直接 ``invoke(None)`` 继续跑；
    - 已经结束：原样返回结果，不重复执行。
    """
    from langgraph.types import Command

    st = status(run_id)
    if not st.get("exists"):
        return {"run_id": run_id, "status": "missing",
                "error": "该 run 没有检查点（可能从未开始执行）"}
    if st.get("done"):
        return _result(run_id, st, note="该 run 已结束，未重复执行")

    if st.get("awaiting"):
        if decision is None:
            return {"run_id": run_id, "status": "awaiting_approval",
                    "interrupt": st.get("interrupt"), "error": "审批点需要 decision（approve/reject）"}
        payload = Command(resume=decision)
    else:
        payload = None

    try:
        graph().invoke(payload, _cfg(run_id), durability="sync")
    except BaseException:
        store.run_update(run_id, status=contracts.RunStatus.FAILED.value)
        raise

    st = status(run_id)
    if st.get("awaiting"):
        store.run_update(run_id, status=contracts.RunStatus.AWAITING_APPROVAL.value)
    elif st.get("done"):
        values = st.get("values") or {}
        ok = values.get("approval") == "approve"
        store.run_update(run_id, status=contracts.RunStatus.DONE.value if ok
                         else contracts.RunStatus.STOPPED.value)
    return _result(run_id, st)


def _result(run_id, st, note=""):
    values = st.get("values") or {}
    out = {"run_id": run_id, "values": values,
           "status": ("awaiting_approval" if st.get("awaiting")
                      else "done" if st.get("done") else "running"),
           "approval": values.get("approval"),
           "written": bool(values.get("written")),
           "skipped": bool(values.get("skipped")),
           "path": values.get("out"),
           "written_sha256": values.get("written_sha256"),
           "draft_sha256": values.get("draft_sha256"),
           "summary": values.get("summary") or ""}
    if note:
        out["note"] = note
    return out


def status(run_id):
    """读检查点：是否挂起在审批点、下一步是什么、当前 state 是什么。"""
    snap = graph().get_state(_cfg(run_id))
    values = dict(getattr(snap, "values", None) or {})
    next_nodes = list(getattr(snap, "next", None) or ())
    interrupts = []
    for task in (getattr(snap, "tasks", None) or ()):
        for it in (getattr(task, "interrupts", None) or ()):
            interrupts.append({"id": getattr(it, "id", None), "value": getattr(it, "value", None)})
    return {
        "run_id": run_id,
        "exists": bool(values) or bool(next_nodes) or bool(interrupts),
        "next": next_nodes,
        "awaiting": bool(interrupts),
        "interrupt": interrupts[0]["value"] if interrupts else None,
        "interrupts": interrupts,
        "values": values,
        "done": (not next_nodes) and (not interrupts) and bool(values),
    }
