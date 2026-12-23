"""审批绑定到具体动作（S4）：action_hash + nonce + TTL + 一次性消费。

旧实现是一个全局 `threading.Event`：两个并发审批会互相唤醒，一次"批准"可能放行两个动作。
现在每次待审动作都有独立记录：

- `request_approval()` 生成 `id / nonce / expires_at(180s)`，写入 `approvals(status=pending)`，
  并注册自己的 `Event`；并发审批互不影响。
- `consume()` 校验存在、`pending`、未过期、nonce 匹配，且**只允许消费一次**；
  过期自动置 `expired`。
- `action_hash = sha256(tool|args_hash|cwd|run_id|step_id)`；文件写入额外绑定目标真实路径
  与内容 sha256，命令绑定规范化后的完整命令串 —— 参数一改哈希就变，必须重新审批。
- `action_matches()` 供执行前二次校验：参数变了就作废重审。
"""
import hashlib
import json
import os
import threading
import time
import uuid

import config
import contracts  # noqa: F401  （契约集中在一处，便于后续扩展）
import store

APPROVAL_TTL = int(os.getenv("AGENT_APPROVAL_TTL", "180"))

_TS_FMT = "%Y-%m-%dT%H:%M:%S"

_WRITE_TOOLS = {"write_file", "edit_file"}
_CMD_TOOLS = {"run_command", "run_python"}

# approval_id -> threading.Event（每个审批独立，杜绝串台）
_waiters = {}
_decisions = {}
_lock = threading.Lock()


def _now_ts():
    return time.strftime(_TS_FMT)


def _parse_ts(text):
    try:
        return time.mktime(time.strptime(text, _TS_FMT))
    except (TypeError, ValueError):
        return 0.0


def _sha(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _real_target(path):
    """目标文件真实路径（审批与执行必须看同一个绝对路径）。"""
    base = os.path.abspath(getattr(config, "PROJECT_DIR", os.getcwd()))
    return os.path.realpath(os.path.join(base, str(path or "")))


def _normalize_cmd(command):
    """规范化命令：折叠空白，保留完整参数串（不做任何截断）。"""
    return " ".join(str(command or "").split())


def canonical_args(tool, args):
    """规范化参数串：排序键 + 紧凑分隔符 + 中文不转义。"""
    payload = dict(args or {})
    if tool in _WRITE_TOOLS:
        payload["__target"] = _real_target(payload.get("path", ""))
        if tool == "write_file":
            payload["__content_sha256"] = _sha(str(payload.get("content", "")))
        else:
            payload["__old_sha256"] = _sha(str(payload.get("old", "")))
            payload["__new_sha256"] = _sha(str(payload.get("new", "")))
    if tool in _CMD_TOOLS:
        key = "command" if tool == "run_command" else "code"
        normalized = _normalize_cmd(payload.get(key, ""))
        payload[key] = normalized           # 规范化后的完整命令串（空白差异不算新动作）
        payload["__command"] = normalized
    return json.dumps(payload, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False, default=str)


def action_hash(tool, canonical, run_id="", step_id=""):
    cwd = os.path.abspath(getattr(config, "PROJECT_DIR", os.getcwd()))
    return _sha(f"{tool}|{_sha(canonical)}|{cwd}|{run_id or ''}|{step_id or ''}")


def _shown(tool, canonical, h):
    """给 UI 看的一行摘要：工具 + 规范化参数 + 目标路径 + 哈希前 8 位。"""
    try:
        data = json.loads(canonical)
    except json.JSONDecodeError:
        data = {}
    target = data.get("__target") or data.get("path") or data.get("__command") or ""
    brief = canonical if len(canonical) <= 220 else canonical[:220] + "…"
    return f"{tool} · {brief}" + (f" · 目标：{target}" if target else "") + f" · #{h[:8]}"


def request_approval(tool, args, run_id="", step_id="", tool_call_id="", reason="",
                     ttl=APPROVAL_TTL):
    """登记一次待审批动作；返回句柄（dict）。存储不可用时返回 None（调用方保守拒绝）。"""
    canonical = canonical_args(tool, args)
    h = action_hash(tool, canonical, run_id, step_id)
    approval_id = "ap_" + uuid.uuid4().hex
    nonce = uuid.uuid4().hex
    expires_at = time.strftime(_TS_FMT, time.localtime(time.time() + ttl))
    try:
        store.approval_create(approval_id, run_id or "", step_id or "", tool_call_id or "",
                              h, nonce, _shown(tool, canonical, h), expires_at)
    except Exception:  # noqa: BLE001  记不下来就不许执行
        return None
    ev = threading.Event()
    with _lock:
        _waiters[approval_id] = ev
    return {"id": approval_id, "nonce": nonce, "tool": tool, "args": dict(args or {}),
            "canonical": canonical, "action_hash": h, "expires_at": expires_at,
            "run_id": run_id or "", "step_id": step_id or "", "reason": reason or "",
            "shown": _shown(tool, canonical, h)}


def submit(approval_id, decision):
    """UI/CLI 回填决定：只唤醒对应 id 的等待者，不影响其他审批。"""
    with _lock:
        _decisions[approval_id] = bool(decision)
        ev = _waiters.get(approval_id)
    if ev is not None:
        ev.set()
        return True
    return False


def consume(approval_id, nonce, decision):
    """一次性消费：存在 + pending + 未过期 + nonce 匹配，缺一不可。"""
    row = store.approval_get(approval_id)
    if row is None:
        return False
    if row.get("status") != "pending":
        return False  # 已被消费过（或已过期/作废）
    if row.get("nonce") != nonce:
        store.approval_decide(approval_id, "invalid")
        return False
    if time.time() > _parse_ts(row.get("expires_at")):
        store.approval_decide(approval_id, "expired")
        return False
    if decision:
        return bool(store.approval_decide(approval_id, "approved"))
    store.approval_decide(approval_id, "rejected")
    return False


def await_decision(handle, timeout=None):
    """阻塞等待用户决定（默认 TTL），超时按拒绝处理并标记 expired。"""
    approval_id = handle["id"]
    remaining = max(0.0, _parse_ts(handle["expires_at"]) - time.time())
    wait_for = remaining if timeout is None else min(timeout, remaining)
    with _lock:
        ev = _waiters.get(approval_id)
    if ev is not None:
        ev.wait(timeout=wait_for)
    with _lock:
        decision = _decisions.pop(approval_id, None)
        _waiters.pop(approval_id, None)
    if decision is None:
        store.approval_decide(approval_id, "expired")
        return False
    return consume(approval_id, handle["nonce"], decision)


def action_matches(handle, tool, args, run_id="", step_id=""):
    """执行前二次校验：当前调用的 action_hash 必须等于审批记录。"""
    canonical = canonical_args(tool, args)
    current = action_hash(tool, canonical, run_id, step_id)
    return current == handle.get("action_hash")


def invalidate(approval_id, status="voided"):
    """作废一条审批（已批准但参数变化时也要能作废，故不受 pending 限制）。"""
    return store.approval_invalidate(approval_id, status)


def pending(limit=20):
    return store.approvals_pending()[:limit]


def get(approval_id):
    return store.approval_get(approval_id)
