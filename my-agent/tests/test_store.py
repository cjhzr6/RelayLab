"""S3：SQLite 状态存储验收——逐条消费不丢、记忆事务不覆盖、并发不锁库。"""
import json
import threading
import time
from pathlib import Path

import pytest

import notebook
import sessions
import store


@pytest.fixture(autouse=True)
def fresh_db(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_STATE_DB", str(tmp_path / "state.db"))
    store.close_all()
    yield
    store.close_all()


def test_sequential_three_messages_all_consumed():
    for i in range(3):
        sessions.send_to("s1", f"消息{i}", "src")
    got = []
    while True:
        it = sessions.claim_next("s1")
        if not it:
            break
        got.append(it["message"])
        sessions.ack(it["id"])
    assert got == ["消息0", "消息1", "消息2"]  # 旧实现 drain 后只处理第一条


def test_concurrent_delivery_and_consumption():
    errors = []

    def deliver(n):
        try:
            for i in range(4):
                sessions.send_to("s2", f"t{n}-{i}", f"w{n}")
        except Exception as e:  # noqa: BLE001
            errors.append(e)

    threads = [threading.Thread(target=deliver, args=(n,)) for n in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors, f"投递报错（可能 database is locked）：{errors}"
    assert store.pending_count("s2") == 16

    seen, lock = [], threading.Lock()

    def consume():
        try:
            while True:
                it = sessions.claim_next("s2")
                if not it:
                    return
                with lock:
                    seen.append(it["id"])
                sessions.ack(it["id"])
        except Exception as e:  # noqa: BLE001
            errors.append(e)

    consumers = [threading.Thread(target=consume) for _ in range(4)]
    for t in consumers:
        t.start()
    for t in consumers:
        t.join()

    assert not errors, f"消费报错：{errors}"
    assert len(seen) == 16
    assert len(set(seen)) == 16          # 每条只被消费一次
    assert store.pending_count("s2") == 0


def test_claim_is_exclusive_and_release_works():
    sessions.send_to("s3", "只此一条", "a")
    first = sessions.claim_next("s3")
    assert first is not None
    assert sessions.claim_next("s3") is None  # claimed 后不会二次领取
    sessions.release(first["id"])
    again = sessions.claim_next("s3")
    assert again and again["id"] == first["id"]
    sessions.ack(again["id"])
    assert store.pending_count("s3") == 0


def test_memory_two_instances_do_not_overwrite():
    a, b = notebook.MemoryStore(), notebook.MemoryStore()
    barrier = threading.Barrier(2)

    def add(ms, text):
        barrier.wait()
        ms.add_auto(text, text + "（全文）")

    t1 = threading.Thread(target=add, args=(a, "甲"))
    t2 = threading.Thread(target=add, args=(b, "乙"))
    t1.start()
    t2.start()
    t1.join()
    t2.join()

    lines = a.summary_lines()
    assert len(lines) == 2                       # 两条都在（旧实现快照覆盖会丢一条）
    assert {e["summary"] for e in store.memory_all()} == {"甲", "乙"}
    assert len(set(a.keys())) == 2               # key 在事务内分配，不撞车


def test_memory_recall_and_missing():
    ms = notebook.MemoryStore()
    key = ms.add_auto("摘要A", "全文A")
    assert ms.recall(key) == "全文A"
    assert ms.collapse(key) == "摘要A"
    assert "未找到记忆条目" in ms.recall("不存在")


def test_legacy_inbox_json_migrated_once(tmp_path, monkeypatch):
    root = tmp_path / "sessions"
    monkeypatch.setattr(sessions, "ROOT", str(root))

    d = root / "legacy"
    d.mkdir(parents=True)
    (d / "history.json").write_text("[]", encoding="utf-8")
    legacy = [{"from": "x", "message": "旧消息1", "time": "2026-12-01 10:00:00"},
              {"from": "x", "message": "旧消息1", "time": "2026-12-01 10:00:00"},  # 完全重复
              {"from": "y", "message": "旧消息2", "time": "2026-12-01 10:00:01"}]
    (d / "inbox.json").write_text(json.dumps(legacy, ensure_ascii=False), encoding="utf-8")

    sessions.ensure("legacy")
    assert not (d / "inbox.json").exists()
    assert (d / "inbox.json.migrated").exists()
    assert store.pending_count("legacy") == 2      # 去重后 2 条（dedupe_id 唯一）

    # 迁移幂等：再 ensure 一次不会重复导入
    store._migrated.clear()
    sessions.ensure("legacy")
    assert store.pending_count("legacy") == 2


def test_legacy_memory_json_import(tmp_path):
    p = tmp_path / "memory.json"
    p.write_text(json.dumps({"m1": {"summary": "s1", "full": "f1"}}), encoding="utf-8")
    ms = notebook.MemoryStore(str(p))
    assert ms.recall("m1") == "f1"
    assert not p.exists() and Path(str(p) + ".migrated").exists()


def test_no_lock_errors_under_parallel_writes():
    stop = time.time() + 2
    errors = []

    def writer(n):
        try:
            while time.time() < stop:
                store.inbox_add("busy", f"m{n}-{time.time()}", f"w{n}")
                store.memory_upsert("k1", "s", "f")
        except Exception as e:  # noqa: BLE001
            errors.append(e)

    threads = [threading.Thread(target=writer, args=(n,)) for n in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors, f"出现错误（含 database is locked）：{errors}"
