"""run 状态机（S6）：启动、恢复、unknown 处理、预算与取消。

核心不变量：**先记录再执行**。
每次有副作用的工具调用，都在执行前把 `tool_calls(status=running, idempotency_key)` 提交落库；
执行后更新 `done/failed`。进程在两者之间崩溃，留下 `running` 记录，重启时据此判断"结果不明"，
而不是猜测或重复执行。

能力矩阵（决定崩溃后能不能自动重放）：

- ``read``：只读（读文件、列目录、grep、browser_see/get_text、cu_inspect/list/focus）——可安全重放；
- ``project_write``：项目内写入（write_file/edit_file/run_command/run_python）——按目标文件当前 sha256
  与 args 对账：一致视为已执行；不一致/目标不存在则重新执行；无法判断则 unknown 问用户；
- ``external``：外部副作用（MCP 非只读、cu_click/type/press/launch、浏览器点击、网络、发消息）——
  **永不自动重试**，标 unknown，要求人工确认。
"""
import hashlib
import json
import os
import subprocess
import threading
import time

import config
import contracts
import store
import tracing

# ---------------------------------------------------------------- 能力矩阵
READ_TOOLS = {
    "read_file", "list_dir", "glob", "grep", "git_status", "git_diff",
    "browser_see", "browser_eval", "browser_get_text", "browser_wait",
    "cu_list_apps", "cu_inspect", "cu_see", "cu_focus", "cu_wait_window",
    "list_memory", "recall_memory", "search_memory", "list_skills", "load_skill",
    "load_skill_reference", "list_sessions", "look_at_image", "visual_inspect",
    "calculator", "get_current_time", "transcribe_audio",
}

WRITE_TOOLS = {
    "write_file", "edit_file", "run_command", "run_python", "git_commit",
    "write_note", "record_idea", "log_pitfall", "update_tasks", "report_round",
    "screenshot_web",
}

EXTERNAL_TOOLS = {
    "browser_open", "browser_click", "browser_type", "browser_press", "browser_scroll",
    "browser_close", "cu_click", "cu_type", "cu_press", "cu_set_value", "cu_action",
    "cu_scroll", "cu_drag", "cu_launch", "cu_close_window",
    "send_to_session", "spawn_session", "spawn_subagent", "web_search",
}


def classify_side_effect(tool, args=None):
    """工具副作用级别（未登记的工具一律 external：最保守）。"""
    if not tool:
        return contracts.SideEffect.EXTERNAL.value
    if tool.startswith("mcp__"):
        return contracts.SideEffect.EXTERNAL.value
    if tool in READ_TOOLS:
        return contracts.SideEffect.READ.value
    if tool in WRITE_TOOLS:
        return contracts.SideEffect.PROJECT_WRITE.value
    return contracts.SideEffect.EXTERNAL.value


# ---------------------------------------------------------------- run / step
def new_run(session, task, budget_tokens=None, budget_usd=None, run_id=None):
    run_id = run_id or store.new_id("run_")
    store.run_create(run_id, session, task, budget_tokens=budget_tokens,
                     budget_usd=budget_usd, status=contracts.RunStatus.RUNNING.value)
    tracing.bind(run_id, "")
    return store.run_get(run_id)


def ensure_run(run_id, session, task=""):
    """幂等创建 run：已有记录就直接用（供 ``_run`` 在没走 start_task 时兜底）。"""
    if not run_id:
        run_id = tracing.new_run_id(session or "")
    row = store.run_get(run_id)
    if row is None:
        store.run_create(run_id, session or "", task or "",
                         status=contracts.RunStatus.RUNNING.value)
        row = store.run_get(run_id)
    return row


def new_step(run_id, kind="react", status="running", payload=None, idx=None):
    return store.step_create(run_id, kind=kind, status=status, payload=payload, idx=idx)


def step_done(step_id, payload=None):
    return store.step_update(step_id, contracts.RunStatus.DONE.value, payload)


def step_failed(step_id, payload=None):
    return store.step_update(step_id, contracts.RunStatus.FAILED.value, payload)


def step_status(step_id, status, payload=None):
    """任意步骤状态（interrupted 等），步骤状态是自由文本。"""
    return store.step_update(step_id, status, payload)


def finish_run(run_id, status):
    return store.run_update(run_id, status=status)


# 任务结果的 status → run 状态
_RESULT_TO_RUN = {
    "done": contracts.RunStatus.DONE.value,
    "stopped": contracts.RunStatus.STOPPED.value,
    "need_clarification": contracts.RunStatus.PENDING.value,
    "error": contracts.RunStatus.FAILED.value,
}


def close_run(run_id, result_status=None):
    """任务收尾：把 run 落到终态（None/未知结果一律 unknown，绝不假装完成）。"""
    if not run_id:
        return 0
    status = _RESULT_TO_RUN.get(result_status, contracts.RunStatus.UNKNOWN.value)
    return store.run_update(run_id, status=status)


def add_usage(run_id, tokens):
    """累加 token 用量（预算检查用）。"""
    if not run_id or not tokens:
        return
    row = store.run_get(run_id)
    if not row:
        return
    used = int(row.get("used_tokens") or 0) + int(tokens)
    store.run_update(run_id, used_tokens=used)


def budget_exceeded(run_id):
    row = store.run_get(run_id)
    if not row:
        return False
    budget = row.get("budget_tokens")
    used = row.get("used_tokens") or 0
    return bool(budget) and int(used) > int(budget)


# ---------------------------------------------------------------- tool_calls
def begin_tool(run_id, step_id, tool, args, side_effect=None):
    """**执行前**插入 running 记录并提交；返回 tool_call_id。"""
    args_json = tracing.canonical(args or {})
    a_hash = tracing.args_hash(args or {})
    side = side_effect or classify_side_effect(tool, args)
    idem = hashlib.sha256(f"{run_id}|{tool}|{a_hash}".encode("utf-8")).hexdigest()
    return store.tool_call_start(run_id, step_id, tool, args_json, a_hash,
                                 side_effect=side, idempotency_key=idem)


def finish_tool(tool_call_id, result):
    """**执行后**落结果：ok→done，失败→failed。"""
    r = contracts.as_tool_result(result)
    payload = json.dumps({"ok": r.ok, "code": r.code, "error": r.error[:500],
                          "data": (r.data if isinstance(r.data, (str, int, float, bool, list, dict, type(None)))
                                   else str(r.data))}, ensure_ascii=False, default=str)
    return store.tool_call_finish(
        tool_call_id, contracts.RunStatus.DONE.value if r.ok else contracts.RunStatus.FAILED.value,
        payload)


def _sha_file(path):
    try:
        with open(path, "rb") as f:
            return hashlib.sha256(f.read()).hexdigest()
    except OSError:
        return None


def _abs_target(path):
    base = os.path.abspath(getattr(config, "PROJECT_DIR", os.getcwd()))
    return os.path.abspath(os.path.join(base, str(path or "")))


def _args_of(tool_call):
    try:
        return json.loads(tool_call.get("args_json") or "{}")
    except json.JSONDecodeError:
        return {}


def reconcile(tool_call):
    """对账一个中断的写操作：already_applied / re_execute / unknown。

    只做文件级判断，**不执行任何东西**；执行由调用方在人工确认/自动重放时进行。
    """
    tool = tool_call.get("tool") or ""
    side = tool_call.get("side_effect") or classify_side_effect(tool)
    args = _args_of(tool_call)

    if side == contracts.SideEffect.READ.value:
        return {"action": "replay", "requires_confirmation": False,
                "reason": "只读操作可安全重放"}
    if side == contracts.SideEffect.EXTERNAL.value:
        return {"action": "unknown", "requires_confirmation": True,
                "reason": "外部副作用结果不明，永不自动重试，需人工确认"}

    # project_write：按目标文件现状对账
    if tool == "write_file":
        target = _abs_target(args.get("path", ""))
        current = _sha_file(target)
        want = hashlib.sha256(str(args.get("content", "")).encode("utf-8")).hexdigest()
        if current is None:
            return {"action": "unknown", "requires_confirmation": True,
                    "reason": "目标文件不存在，无法判断是否已写入"}
        if current == want:
            return {"action": "already_applied", "requires_confirmation": False,
                    "reason": "目标文件 sha256 与待写内容一致，视为已执行"}
        return {"action": "re_execute", "requires_confirmation": False,
                "reason": "目标内容与待写内容不一致，需要重新执行"}

    if tool == "edit_file":
        target = _abs_target(args.get("path", ""))
        if not os.path.isfile(target):
            return {"action": "unknown", "requires_confirmation": True,
                    "reason": "目标文件不存在，无法判断是否已编辑"}
        try:
            with open(target, "r", encoding="utf-8", errors="replace") as f:
                text = f.read()
        except OSError:
            return {"action": "unknown", "requires_confirmation": True, "reason": "文件不可读"}
        old, new = str(args.get("old", "")), str(args.get("new", ""))
        if new and new in text and (not old or old not in text):
            return {"action": "already_applied", "requires_confirmation": False,
                    "reason": "新内容已在文件中且旧内容已消失，视为已执行"}
        return {"action": "re_execute", "requires_confirmation": False,
                "reason": "文件内容与预期不符，需要重新执行"}

    # run_command / run_python / git_commit：无法从文件状态判断
    return {"action": "unknown", "requires_confirmation": True,
            "reason": "命令类写操作无法对账，结果不明，需人工确认"}


def apply_reconcile(tool_call, executor):
    """按对账结论处置一个中断的写操作，保证副作用最多一次。

    - ``already_applied``：不再执行（这就是"只写一次"的保证）；
    - ``replay`` / ``re_execute``：调用 executor(tool, args) 重放；
    - ``unknown``：不执行，留给人工确认（外部动作永不自动重试）。

    返回 ``{"action", "executed", "result"?, "reason"}``。
    """
    d = reconcile(tool_call)
    action = d["action"]
    if action in ("replay", "re_execute"):
        result = executor(tool_call.get("tool"), _args_of(tool_call))
        return {"action": action, "executed": True, "result": result, "reason": d["reason"]}
    return {"action": action, "executed": False, "reason": d["reason"]}


_last_records = []


def recover_on_startup(session=None, notify=True):
    """启动恢复：running 的 run 里所有 running 的 tool_call 先标 unknown，再按矩阵给处置建议。"""
    global _last_records
    records = []
    for run in store.runs_by_status(contracts.RunStatus.RUNNING.value):
        if session and run.get("session") != session:
            continue
        pending = store.tool_calls_by_status(run["id"], contracts.RunStatus.RUNNING.value)
        items = []
        for tc in pending:
            store.tool_call_finish(tc["id"], contracts.RunStatus.UNKNOWN.value,
                                   json.dumps({"note": "进程中断，执行结果不明"}, ensure_ascii=False))
            d = reconcile(tc)
            items.append({"tool": tc.get("tool"), "side_effect": tc.get("side_effect"),
                          "tool_call_id": tc["id"], **d})
        store.run_update(run["id"], status=contracts.RunStatus.UNKNOWN.value)
        summary = f"上次运行「{(run.get('task') or '')[:60]}」中断，{len(items)} 个动作结果不明"
        detail = "；".join(f"{i['tool']}→{i['action']}" for i in items) or "无未完成动作"
        store.handoff_add("系统", "审查员", "recovery", f"{summary}（{detail}）",
                          artifacts=[i.get("tool_call_id", "") for i in items])
        try:
            import handoff
            handoff.post("系统", "审查员", "recovery", f"{summary}（{detail}）",
                         artifacts=[i.get("tool_call_id", "") for i in items])
        except Exception:  # noqa: BLE001
            pass
        rec = {"run_id": run["id"], "session": run.get("session"), "task": run.get("task"),
               "items": items,
               "requires_confirmation": any(i.get("requires_confirmation") for i in items)}
        records.append(rec)
        if notify:
            tracing.record("recovery", run_id=run["id"], status="unknown",
                           items=len(items))
    _last_records = records
    return records


def last_recovery():
    """本进程最近一次启动恢复的结果（UI 用来显示「上次执行结果不明」）。"""
    return list(_last_records)


def resume_run(run_id):
    """从 history.json + steps 重建上下文；unknown 写操作阻塞并提示。"""
    run = store.run_get(run_id)
    if not run:
        return {"ok": False, "error": f"找不到 run：{run_id}"}
    steps = [dict(r) for r in store._query(
        "SELECT * FROM steps WHERE run_id=? ORDER BY idx", (run_id,))]
    blocked = []
    for tc in store._query(
            "SELECT * FROM tool_calls WHERE run_id=? AND status='unknown'", (run_id,)):
        tc = dict(tc)
        if (tc.get("side_effect") in (contracts.SideEffect.PROJECT_WRITE.value,
                                      contracts.SideEffect.EXTERNAL.value)):
            blocked.append({"tool": tc.get("tool"), "tool_call_id": tc["id"],
                            "side_effect": tc.get("side_effect")})
    history = []
    try:
        import sessions
        history = sessions.load_history(run.get("session") or config.SESSION_NAME)
    except Exception:  # noqa: BLE001
        history = []
    # 可信进展（S11-D）：验收通过才写进来的事实，优先于 agent 的自我汇报重建上下文。
    try:
        verified = store.progress_list(run_id=run_id, limit=20)
    except Exception:  # noqa: BLE001  表不存在/存储异常 → 退回旧行为
        verified = []
    trusted = [{"task": (p.get("task") or "")[:200], "verdict": p.get("verdict"),
                "score": p.get("score"), "evidence": (p.get("evidence") or "")[:300],
                "created_at": p.get("created_at")} for p in verified]
    return {"ok": True, "run": run, "steps": steps, "history": history,
            "blocked": blocked, "can_resume": not blocked,
            "verified_progress": trusted,
            # 有可信进展时，恢复应优先从它重建，而不是从 history（被审查方的话）重建
            "prefer_trusted": bool(trusted)}


# ---------------------------------------------------------------- 取消
_procs = {}          # run_id -> [Popen]
_browsers = {}       # run_id -> [owner]
_lock = threading.Lock()


def register_process(run_id, proc):
    with _lock:
        _procs.setdefault(run_id or "", []).append(proc)


def register_browser(run_id, owner):
    with _lock:
        _browsers.setdefault(run_id or "", []).append(owner)


def spawn_process(cmd, cwd=None, timeout=60, shell=True, run_id=None):
    """可取消的子进程：登记到当前 run，取消时 terminate→kill→确认退出。

    返回 (returncode, stdout, stderr)；超时抛 subprocess.TimeoutExpired。
    """
    run_id = run_id if run_id is not None else tracing.current_run_id()
    proc = subprocess.Popen(cmd, shell=shell, cwd=cwd, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True)
    register_process(run_id, proc)
    try:
        out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        _kill(proc)
        raise
    finally:
        with _lock:
            lst = _procs.get(run_id or "", [])
            if proc in lst:
                lst.remove(proc)
    return proc.returncode, out, err


def _kill(proc, grace=5):
    if proc.poll() is not None:
        return True
    try:
        proc.terminate()
    except Exception:  # noqa: BLE001
        pass
    deadline = time.time() + grace
    while time.time() < deadline:
        if proc.poll() is not None:
            return True
        time.sleep(0.1)
    try:
        proc.kill()
    except Exception:  # noqa: BLE001
        pass
    try:
        proc.wait(timeout=3)
    except Exception:  # noqa: BLE001
        pass
    return proc.poll() is not None


def cancel_run(run_id, close_browsers=True):
    """取消一个 run：先杀子进程（确认退出），再关浏览器会话；run 标 stopped（不是 failed）。"""
    killed = []
    with _lock:
        procs = list(_procs.get(run_id or "", []))
        owners = list(_browsers.get(run_id or "", []))
    for p in procs:
        killed.append(_kill(p))
    if close_browsers:
        try:
            import browser_tools
            for owner in owners:
                browser_tools.close_session(owner)
        except Exception:  # noqa: BLE001
            pass
    if run_id:
        store.run_update(run_id, status=contracts.RunStatus.STOPPED.value)
    return {"processes_killed": killed, "browsers_closed": len(owners)}
