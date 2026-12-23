"""SQLite 状态存储（WAL）：业务状态的唯一写入口。

设计要点（S3）：

1. **单写入口**：收件箱、折叠记忆、run/step/tool_call、审批、汇报都走这里；
   `history.json` / `ui_chat.json` 仍是聊天展示用的原样 JSON（任务书允许保留）。
2. **WAL + busy_timeout=5000 + 进程内单写锁**：多线程并发写不会 `database is locked`；
   事务一律 `BEGIN IMMEDIATE`，短事务，不跨网络调用。
3. **逐条消费**：收件箱从"一次 drain 全部、只处理第一条"改为 `claim_next()` → 处理 → `ack()`，
   未 ack 的消息保持 pending，进程崩溃也不会丢。
4. **记忆事务化**：`add_auto()` 在事务内分配 key，两个 MemoryStore 实例并发写也不会互相覆盖。
5. **一次性迁移**：旧 `inbox.json` / `memory.json` 首次启动导入后改名为 `*.migrated`，
   迁移本身幂等（`dedupe_id` 唯一索引 + 只导入一次）。
"""
import hashlib
import json
import os
import sqlite3
import threading
import time
import uuid

import config

_SCHEMA = """
CREATE TABLE IF NOT EXISTS runs(
    id TEXT PRIMARY KEY, session TEXT, task TEXT, status TEXT,
    created_at TEXT, updated_at TEXT,
    budget_tokens INTEGER, used_tokens INTEGER,
    budget_usd REAL, cost_usd REAL);

CREATE TABLE IF NOT EXISTS steps(
    id TEXT PRIMARY KEY, run_id TEXT, idx INTEGER, kind TEXT, status TEXT, payload TEXT,
    started_at TEXT, ended_at TEXT, UNIQUE(run_id, idx));

CREATE TABLE IF NOT EXISTS tool_calls(
    id TEXT PRIMARY KEY, run_id TEXT, step_id TEXT, tool TEXT, args_json TEXT, args_hash TEXT,
    status TEXT, result_json TEXT, idempotency_key TEXT, attempt INTEGER, side_effect TEXT,
    started_at TEXT, ended_at TEXT);

CREATE TABLE IF NOT EXISTS approvals(
    id TEXT PRIMARY KEY, run_id TEXT, step_id TEXT, tool_call_id TEXT, action_hash TEXT,
    nonce TEXT, shown_args TEXT, status TEXT, expires_at TEXT, decided_at TEXT);

CREATE TABLE IF NOT EXISTS inbox(
    id INTEGER PRIMARY KEY AUTOINCREMENT, session TEXT, from_session TEXT, message TEXT,
    dedupe_id TEXT UNIQUE, status TEXT, created_at TEXT);

CREATE TABLE IF NOT EXISTS memory_items(
    key TEXT PRIMARY KEY, summary TEXT, full TEXT, updated_at TEXT);

CREATE TABLE IF NOT EXISTS handoffs(
    id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, sender TEXT, recipient TEXT, kind TEXT,
    summary TEXT, artifacts TEXT);

CREATE TABLE IF NOT EXISTS verified_progress(
    id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT, session TEXT, task TEXT,
    verdict TEXT, score INTEGER, evidence TEXT, artifacts TEXT, created_at TEXT);

CREATE TABLE IF NOT EXISTS schema_version(version INTEGER);

CREATE INDEX IF NOT EXISTS idx_inbox_pending ON inbox(session, status, id);
CREATE INDEX IF NOT EXISTS idx_tool_calls_run ON tool_calls(run_id, status);
CREATE INDEX IF NOT EXISTS idx_steps_run ON steps(run_id, idx);
"""

SCHEMA_VERSION = 1

_write_lock = threading.RLock()
_local = threading.local()
_init_lock = threading.Lock()
_initialized = set()
_migrated = set()


def now():
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def db_path():
    return os.getenv("AGENT_STATE_DB") or getattr(config, "STATE_DB_PATH", "state.db")


def _connect(path):
    conn = sqlite3.connect(path, timeout=5.0, isolation_level=None,
                           check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=5000")
    conn.execute("PRAGMA synchronous=NORMAL")
    return conn


def _init(conn):
    path = db_path()
    with _init_lock:
        if path in _initialized:
            return
        conn.executescript(_SCHEMA)
        row = conn.execute("SELECT version FROM schema_version").fetchone()
        if row is None:
            conn.execute("INSERT INTO schema_version(version) VALUES (?)", (SCHEMA_VERSION,))
        _initialized.add(path)


def conn():
    path = db_path()
    cached = getattr(_local, "conns", None)
    if cached is None:
        cached = _local.conns = {}
    c = cached.get(path)
    if c is None:
        d = os.path.dirname(os.path.abspath(path))
        if d:
            os.makedirs(d, exist_ok=True)
        c = _connect(path)
        cached[path] = c
    _init(c)
    return c


def close_all():
    """测试/退出用：关闭当前线程的连接。"""
    for c in list(getattr(_local, "conns", {}).values()):
        try:
            c.close()
        except sqlite3.Error:
            pass
    _local.conns = {}
    _initialized.clear()
    _migrated.clear()


def _tx(fn):
    """短事务：进程内单写锁 + BEGIN IMMEDIATE，失败回滚。"""
    with _write_lock:
        c = conn()
        c.execute("BEGIN IMMEDIATE")
        try:
            out = fn(c)
        except Exception:
            c.execute("ROLLBACK")
            raise
        c.execute("COMMIT")
        return out


def _query(sql, params=()):
    return conn().execute(sql, params).fetchall()


def _one(sql, params=()):
    return conn().execute(sql, params).fetchone()


# ---------------------------------------------------------------- inbox
def _dedupe(from_session, created_at, message):
    raw = f"{from_session or ''}|{created_at or ''}|{message or ''}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def inbox_add(session, message, from_session="", dedupe_id=None, created_at=None):
    """投递一条消息；dedupe_id 重复则忽略（幂等）。返回 inbox id 或 None。"""
    created_at = created_at or now()
    dedupe_id = dedupe_id or _dedupe(from_session, created_at, message)

    def run(c):
        cur = c.execute(
            "INSERT OR IGNORE INTO inbox(session, from_session, message, dedupe_id, status, created_at)"
            " VALUES (?,?,?,?, 'pending', ?)",
            (session, from_session or "", message or "", dedupe_id, created_at))
        if cur.rowcount == 0:
            return None
        return cur.lastrowid

    return _tx(run)


def claim_next(session):
    """取一条 pending 并标记 claimed（逐条消费，替代 drain 全量）。"""
    def run(c):
        row = c.execute(
            "SELECT id, from_session, message, created_at FROM inbox"
            " WHERE session=? AND status='pending' ORDER BY id LIMIT 1", (session,)).fetchone()
        if row is None:
            return None
        c.execute("UPDATE inbox SET status='claimed' WHERE id=?", (row["id"],))
        return {"id": row["id"], "from": row["from_session"],
                "message": row["message"], "time": row["created_at"]}

    return _tx(run)


def ack(message_id, status="done"):
    """处理完落 ack；失败可 status='failed'，需要重试则 release。"""
    return _tx(lambda c: c.execute(
        "UPDATE inbox SET status=? WHERE id=?", (status, message_id)).rowcount)


def release(message_id):
    """把 claimed 退回 pending（处理异常，下次还能再取）。"""
    return _tx(lambda c: c.execute(
        "UPDATE inbox SET status='pending' WHERE id=? AND status='claimed'", (message_id,)).rowcount)


def pending_count(session):
    row = _one("SELECT COUNT(*) AS n FROM inbox WHERE session=? AND status='pending'", (session,))
    return int(row["n"]) if row else 0


def inbox_add_batch(session, items):
    """批量投递（迁移用），返回实际插入条数。"""
    n = 0
    for it in items or []:
        if inbox_add(session, it.get("message", ""), it.get("from", ""),
                     created_at=it.get("time")):
            n += 1
    return n


def migrate_inbox_json(session_dir, session):
    """把旧 inbox.json 一次性导入 SQLite，然后改名 .migrated（幂等）。"""
    path = os.path.join(session_dir, "inbox.json")
    key = ("inbox", os.path.abspath(path))
    if key in _migrated or not os.path.isfile(path):
        return 0
    try:
        with open(path, "r", encoding="utf-8") as f:
            items = json.load(f)
    except (OSError, json.JSONDecodeError):
        items = []
    if not isinstance(items, list):
        items = []
    n = inbox_add_batch(session, items)
    try:
        os.replace(path, path + ".migrated")
    except OSError:
        pass
    _migrated.add(key)
    return n


# ---------------------------------------------------------------- memory
def memory_upsert(key, summary, full):
    def run(c):
        c.execute(
            "INSERT INTO memory_items(key, summary, full, updated_at) VALUES (?,?,?,?)"
            " ON CONFLICT(key) DO UPDATE SET summary=excluded.summary, full=excluded.full,"
            " updated_at=excluded.updated_at",
            (key, summary or "", full or "", now()))
        return key

    return _tx(run)


def memory_add_auto(summary, full):
    """事务内分配 m1/m2/…，并发安全（不再用 len(keys)+1 猜 key）。"""
    def run(c):
        n = 0
        for row in c.execute("SELECT key FROM memory_items WHERE key LIKE 'm%'").fetchall():
            try:
                n = max(n, int(str(row["key"])[1:]))
            except ValueError:
                continue
        key = f"m{n + 1}"
        c.execute(
            "INSERT INTO memory_items(key, summary, full, updated_at) VALUES (?,?,?,?)",
            (key, summary or "", full or "", now()))
        return key

    return _tx(run)


def memory_get(key):
    row = _one("SELECT key, summary, full FROM memory_items WHERE key=?", (key,))
    return dict(row) if row else None


def memory_all():
    rows = [dict(r) for r in _query("SELECT key, summary, full, updated_at FROM memory_items")]
    return sorted(rows, key=lambda d: (len(str(d["key"])), str(d["key"])))


def memory_keys():
    return [d["key"] for d in memory_all()]


def memory_count():
    row = _one("SELECT COUNT(*) AS n FROM memory_items")
    return int(row["n"]) if row else 0


def import_memory_json_once(path):
    """旧 memory.json → memory_items（只在表为空且旧文件存在时导一次）。"""
    key = ("memory", os.path.abspath(path))
    if key in _migrated or not os.path.isfile(path):
        return 0
    _migrated.add(key)
    if memory_count() > 0:
        return 0
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, json.JSONDecodeError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    n = 0
    for k, v in data.items():
        if isinstance(v, dict):
            memory_upsert(str(k), str(v.get("summary", "")), str(v.get("full", "")))
            n += 1
    try:
        os.replace(path, path + ".migrated")
    except OSError:
        pass
    return n


# ---------------------------------------------------------------- runs / steps / tool_calls
def new_id(prefix=""):
    return f"{prefix}{uuid.uuid4().hex}"


def run_create(run_id, session, task, budget_tokens=None, budget_usd=None,
               status="running"):
    ts = now()

    def fn(c):
        c.execute(
            "INSERT INTO runs(id, session, task, status, created_at, updated_at,"
            " budget_tokens, used_tokens, budget_usd, cost_usd)"
            " VALUES (?,?,?,?,?,?,?,0,?,0)",
            (run_id, session, task or "", status, ts, ts, budget_tokens, budget_usd))
        return run_id

    return _tx(fn)


def run_update(run_id, status=None, used_tokens=None, cost_usd=None):
    sets, params = ["updated_at=?"], [now()]
    if status is not None:
        sets.append("status=?")
        params.append(status)
    if used_tokens is not None:
        sets.append("used_tokens=?")
        params.append(int(used_tokens))
    if cost_usd is not None:
        sets.append("cost_usd=?")
        params.append(float(cost_usd))
    params.append(run_id)
    return _tx(lambda c: c.execute(f"UPDATE runs SET {', '.join(sets)} WHERE id=?", params).rowcount)


def run_get(run_id):
    row = _one("SELECT * FROM runs WHERE id=?", (run_id,))
    return dict(row) if row else None


def runs_by_status(status):
    return [dict(r) for r in _query("SELECT * FROM runs WHERE status=? ORDER BY created_at", (status,))]


def next_step_idx(run_id):
    row = _one("SELECT COALESCE(MAX(idx), 0) AS n FROM steps WHERE run_id=?", (run_id,))
    return int(row["n"]) + 1 if row else 1


def step_create(run_id, kind="react", status="running", payload=None, idx=None, step_id=None):
    idx = idx or next_step_idx(run_id)
    step_id = step_id or f"{run_id}:s{idx}"

    def fn(c):
        c.execute(
            "INSERT INTO steps(id, run_id, idx, kind, status, payload, started_at)"
            " VALUES (?,?,?,?,?,?,?)",
            (step_id, run_id, idx, kind, status,
             json.dumps(payload, ensure_ascii=False, default=str) if payload else "", now()))
        return step_id

    return _tx(fn)


def step_update(step_id, status, payload=None):
    def fn(c):
        if payload is None:
            return c.execute("UPDATE steps SET status=?, ended_at=? WHERE id=?",
                             (status, now(), step_id)).rowcount
        return c.execute("UPDATE steps SET status=?, payload=?, ended_at=? WHERE id=?",
                         (status, json.dumps(payload, ensure_ascii=False, default=str),
                          now(), step_id)).rowcount

    return _tx(fn)


def tool_call_start(run_id, step_id, tool, args_json, args_hash, side_effect="none",
                    idempotency_key=None, tool_call_id=None):
    """**先记录再执行**：插入 status=running 并提交，崩溃后能据此判断结果不明。"""
    tool_call_id = tool_call_id or new_id("tc_")
    idem = idempotency_key or hashlib.sha256(
        f"{run_id}|{tool}|{args_hash}".encode("utf-8")).hexdigest()

    def fn(c):
        c.execute(
            "INSERT INTO tool_calls(id, run_id, step_id, tool, args_json, args_hash, status,"
            " idempotency_key, attempt, side_effect, started_at)"
            " VALUES (?,?,?,?,?,?, 'running', ?, 1, ?, ?)",
            (tool_call_id, run_id, step_id or "", tool, args_json, args_hash, idem,
             side_effect, now()))
        return tool_call_id

    return _tx(fn)


def tool_call_finish(tool_call_id, status, result_json=None):
    return _tx(lambda c: c.execute(
        "UPDATE tool_calls SET status=?, result_json=?, ended_at=? WHERE id=?",
        (status, result_json or "", now(), tool_call_id)).rowcount)


def tool_calls_by_status(run_id, status):
    return [dict(r) for r in _query(
        "SELECT * FROM tool_calls WHERE run_id=? AND status=? ORDER BY started_at", (run_id, status))]


def tool_call_get(tool_call_id):
    row = _one("SELECT * FROM tool_calls WHERE id=?", (tool_call_id,))
    return dict(row) if row else None


# ---------------------------------------------------------------- approvals
def approval_create(approval_id, run_id, step_id, tool_call_id, action_hash, nonce,
                    shown_args, expires_at, status="pending"):
    def fn(c):
        c.execute(
            "INSERT INTO approvals(id, run_id, step_id, tool_call_id, action_hash, nonce,"
            " shown_args, status, expires_at) VALUES (?,?,?,?,?,?,?,?,?)",
            (approval_id, run_id, step_id, tool_call_id, action_hash, nonce, shown_args,
             status, expires_at))
        return approval_id

    return _tx(fn)


def approval_get(approval_id):
    row = _one("SELECT * FROM approvals WHERE id=?", (approval_id,))
    return dict(row) if row else None


def approval_decide(approval_id, status):
    return _tx(lambda c: c.execute(
        "UPDATE approvals SET status=?, decided_at=? WHERE id=? AND status='pending'",
        (status, now(), approval_id)).rowcount)


def approval_invalidate(approval_id, status="voided"):
    """强制改写审批状态（批准后参数变化 → voided）。"""
    return _tx(lambda c: c.execute(
        "UPDATE approvals SET status=?, decided_at=? WHERE id=? AND status IN ('pending','approved')",
        (status, now(), approval_id)).rowcount)


def approvals_pending(run_id=None):
    if run_id:
        rows = _query("SELECT * FROM approvals WHERE status='pending' AND run_id=?", (run_id,))
    else:
        rows = _query("SELECT * FROM approvals WHERE status='pending'")
    return [dict(r) for r in rows]


# ---------------------------------------------------------------- handoffs
def handoff_add(sender, recipient, kind, summary, artifacts=None, ts=None):
    return _tx(lambda c: c.execute(
        "INSERT INTO handoffs(ts, sender, recipient, kind, summary, artifacts) VALUES (?,?,?,?,?,?)",
        (ts or now(), sender or "", recipient or "", kind or "",
         summary or "", json.dumps(artifacts or [], ensure_ascii=False))).lastrowid)


# ---------------------------------------------------------------- 可信进展
# 只在**验收通过**后写入：这是长任务恢复时唯一可信的状态来源，
# 区别于 agent 的自我汇报（handoffs / history 都是被审查方的话）。
def progress_add(run_id, session, task, verdict, score=0, evidence="", artifacts=None):
    """记一条已验证进展。verdict 必须是 pass 才该调用（调用方保证）。"""
    return _tx(lambda c: c.execute(
        "INSERT INTO verified_progress(run_id, session, task, verdict, score, evidence, artifacts, created_at)"
        " VALUES (?,?,?,?,?,?,?,?)",
        (run_id or "", session or "", str(task or "")[:2000], str(verdict or ""),
         int(score or 0), str(evidence or "")[:4000],
         json.dumps(artifacts or [], ensure_ascii=False), now())).lastrowid)


def progress_list(run_id=None, session=None, limit=20):
    """按时间倒序取已验证进展。"""
    if run_id:
        sql, args = ("SELECT * FROM verified_progress WHERE run_id=? ORDER BY id DESC LIMIT ?",
                     (run_id, int(limit)))
    elif session:
        sql, args = ("SELECT * FROM verified_progress WHERE session=? ORDER BY id DESC LIMIT ?",
                     (session, int(limit)))
    else:
        sql, args = ("SELECT * FROM verified_progress ORDER BY id DESC LIMIT ?", (int(limit),))
    return [dict(r) for r in _query(sql, args)]


def handoffs_recent(limit=8):
    rows = _query("SELECT * FROM handoffs ORDER BY id DESC LIMIT ?", (int(limit),))
    out = []
    for r in reversed(rows):
        d = dict(r)
        try:
            d["artifacts"] = json.loads(d.get("artifacts") or "[]")
        except json.JSONDecodeError:
            d["artifacts"] = []
        out.append(d)
    return out
