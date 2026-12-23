"""多会话 + 跨会话通信（@提及）。

每个会话有独立的历史(history.json)，保存在 sessions/<name>/ 下；收件箱自 S3 起落在
`state.db` 的 `inbox` 表（逐条 claim/ack，崩了也不丢消息）。
- @会话名 消息 → 把消息投递到该会话的「收件箱」（SQLite，幂等去重）
- 会话启动时逐条领取收件箱消息并注入上下文

持久化保证（关闭/崩溃不丢）：
- history.json ：智能体模型上下文（原子落盘，任务中每步都存）
- ui_chat.json ：界面聊天流的完整镜像（用户所见即所存，变更即存）
- runtime.json ：运行态（任务进行中被关闭时，重启显示「中断」标记）
- 所有写入走「临时文件 + os.replace」原子替换，写到一半被杀死也不会损坏旧文件。
"""
import json
import os
import re
import threading
import time
import uuid

import store

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "sessions")
_APP_STATE = os.path.join(ROOT, "_app.json")        # 应用级状态（上次会话等）
_FOLLOWUPS = os.path.join(ROOT, "_followups.json")  # 审查员排队需求（跨重启保留）

# 会话名白名单（S7）：中文/字母/数字/下划线/连字符/点，1-40 字。
# 点是为了兼容历史会话名（如「Three.js文档调研会话」），但 "." ".." 与含路径分隔符的名字一律拒绝。
_NAME_RE = re.compile(r"^[A-Za-z0-9_\-\u4e00-\u9fff.]{1,40}$")


def validate_name(name):
    """校验会话名，返回安全名；非法直接抛 ValueError。

    会话名会被拼进 `sessions/<name>/`，这里挡住路径穿越（`../`、绝对路径、盘符、控制字符）
    与 Windows 会静默修正的名字（尾部空格/点）。
    """
    n = "" if name is None else str(name)
    if not _NAME_RE.match(n):
        raise ValueError(
            f"非法会话名：{name!r}（只允许中文、字母、数字、下划线、连字符、点，1-40 字）")
    if n in (".", "..") or "/" in n or "\\" in n or ":" in n:
        raise ValueError(f"非法会话名：{name!r}（不允许路径分隔符或 . / ..）")
    if n != n.strip() or n.endswith(".") or n.startswith("."):
        raise ValueError(f"非法会话名：{name!r}（不允许首尾空格/点）")
    if n.startswith("_"):        # _app.json / _followups.json 等应用级文件的保留前缀
        raise ValueError(f"非法会话名：{name!r}（下划线开头为系统保留）")
    return n


def _dir(name):
    return os.path.join(ROOT, validate_name(name))


_ensure_lock = threading.Lock()


def _atomic_write_json(path, data):
    """原子写 JSON：先写唯一临时文件再 os.replace。

    临时文件名带 pid/线程/uuid：多线程同时写同一目标不会争抢同一个 .tmp
    （Windows 上争抢会直接 PermissionError）。
    """
    d = os.path.dirname(path)
    if d:
        os.makedirs(d, exist_ok=True)
    tmp = f"{path}.{os.getpid()}.{threading.get_ident()}.{uuid.uuid4().hex[:8]}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False)
        f.flush()
        try:
            os.fsync(f.fileno())
        except OSError:
            pass
    os.replace(tmp, path)


def _read_json(path, default):
    if not os.path.isfile(path):
        return default
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, json.JSONDecodeError):
        return default


def ensure(name):
    d = _dir(name)
    with _ensure_lock:
        os.makedirs(d, exist_ok=True)
        p = os.path.join(d, "history.json")
        if not os.path.isfile(p):
            _atomic_write_json(p, [])
    # 旧 inbox.json 一次性导入 SQLite 并改名 .migrated（幂等，失败不影响启动）
    try:
        store.migrate_inbox_json(d, name)
    except Exception:  # noqa: BLE001
        pass
    return d


def list_sessions():
    if not os.path.isdir(ROOT):
        return "（无会话）"
    names = sorted(
        d for d in os.listdir(ROOT)
        if os.path.isdir(os.path.join(ROOT, d)) and not d.startswith("_")
    )
    return "\n".join(f"- {n}" for n in names) if names else "（无会话）"


def all_session_names():
    if not os.path.isdir(ROOT):
        return []
    return sorted(
        d for d in os.listdir(ROOT)
        if os.path.isdir(os.path.join(ROOT, d)) and not d.startswith("_")
    )


def send_to(name, message, from_session):
    """投递到目标会话收件箱（SQLite；同一秒内相同内容重复投递会被去重）。"""
    ensure(name)
    return store.inbox_add(name, message, from_session)


def claim_next(name):
    """领取一条待处理消息并标记 claimed；没有则返回 None。"""
    ensure(name)
    return store.claim_next(name)


def ack(message_id, status="done"):
    return store.ack(message_id, status)


def release(message_id):
    """处理失败时把消息退回 pending，下次还能再取。"""
    return store.release(message_id)


def pending_count(name):
    return store.pending_count(name)


def save_history(name, messages):
    ensure(name)
    _atomic_write_json(os.path.join(_dir(name), "history.json"), messages)


def load_history(name):
    p = os.path.join(_dir(name), "history.json")
    data = _read_json(p, [])
    return data if isinstance(data, list) else []


# ---------- 界面聊天流镜像（用户在窗口里看到的全部对话，关闭后原样恢复） ---------- #
def save_ui_chat(name, items):
    ensure(name)
    _atomic_write_json(os.path.join(_dir(name), "ui_chat.json"), items)


def load_ui_chat(name):
    data = _read_json(os.path.join(_dir(name), "ui_chat.json"), [])
    if not isinstance(data, list):
        return []
    # 只保留 Gradio Chatbot 能渲染的合法消息
    clean = []
    for m in data:
        if isinstance(m, dict) and m.get("role") in ("user", "assistant"):
            content = m.get("content")
            if isinstance(content, str) and content:
                clean.append({"role": m["role"], "content": content})
    return clean


# ---------- 运行态（重启时判断上次是否在任务执行中被关闭） ---------- #
def save_runtime(name, data):
    ensure(name)
    _atomic_write_json(os.path.join(_dir(name), "runtime.json"), data)


def load_runtime(name):
    data = _read_json(os.path.join(_dir(name), "runtime.json"), {})
    return data if isinstance(data, dict) else {}


# ---------- 应用级状态（记住上次所在会话） ---------- #
def save_app_state(data):
    _atomic_write_json(_APP_STATE, data)


def load_app_state():
    data = _read_json(_APP_STATE, {})
    return data if isinstance(data, dict) else {}


def last_session(default="default"):
    name = str(load_app_state().get("last_session") or "").strip()
    try:
        name = validate_name(name)
    except ValueError:
        return default
    if os.path.isdir(_dir(name)):
        return name
    return default


# ---------- 审查员排队需求（忙时插话里「等主任务做完再执行」的队列） ---------- #
def save_followups(items):
    _atomic_write_json(_FOLLOWUPS, items)


def load_followups():
    data = _read_json(_FOLLOWUPS, [])
    return [str(x) for x in data if isinstance(x, str) and x.strip()] if isinstance(data, list) else []
