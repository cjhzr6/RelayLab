"""S11-D：可信状态——已验证进展落进可信存储，恢复时优先从它重建。全部不联网。"""
import pytest

import handoff
import runtime
import sessions
import store


@pytest.fixture(autouse=True)
def fresh(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_STATE_DB", str(tmp_path / "state.db"))
    monkeypatch.setattr(sessions, "ROOT", str(tmp_path / "sessions"))
    store.close_all()
    yield
    store.close_all()


def test_progress_roundtrip():
    """写入后能按 run_id 取回，字段完整。"""
    store.progress_add("r1", "sess", "做个网页", "pass", score=91,
                       evidence="门禁通过", artifacts=["pytest -q"])
    rows = store.progress_list(run_id="r1")
    assert len(rows) == 1
    assert rows[0]["verdict"] == "pass" and rows[0]["score"] == 91
    assert "门禁通过" in rows[0]["evidence"]
    assert "pytest -q" in rows[0]["artifacts"]


def test_progress_isolated_by_run():
    """不同 run 的进展互不串。"""
    store.progress_add("r1", "s", "A", "pass", score=90)
    store.progress_add("r2", "s", "B", "pass", score=80)
    assert len(store.progress_list(run_id="r1")) == 1
    assert store.progress_list(run_id="r1")[0]["task"] == "A"


def test_handoff_dual_writes_to_store():
    """S3 遗留补齐：handoff.post 也要落 store.handoff_add。"""
    handoff.post("主智能体", "审查员", "round_finish", "做完了 X", artifacts=["a.py"])
    rows = store.handoffs_recent(limit=5)
    assert rows, "handoff 应已双写进 store"
    assert any("做完了 X" in (r.get("summary") or "") for r in rows)


def test_resume_prefers_trusted_progress():
    """有已验证进展时，resume_run 要给出 prefer_trusted=True。"""
    rid = "run_d1"
    store.run_create(rid, "sess", "任务")
    r0 = runtime.resume_run(rid)
    assert r0["ok"] is True
    assert r0["verified_progress"] == [] and r0["prefer_trusted"] is False

    store.progress_add(rid, "sess", "任务", "pass", score=88, evidence="外部事实核验通过")
    r1 = runtime.resume_run(rid)
    assert r1["prefer_trusted"] is True
    assert r1["verified_progress"][0]["verdict"] == "pass"
    assert r1["verified_progress"][0]["score"] == 88


def test_resume_survives_missing_table(monkeypatch):
    """存储异常时 resume_run 不能炸，退回旧行为。"""
    rid = "run_d2"
    store.run_create(rid, "sess", "任务")
    monkeypatch.setattr(store, "progress_list",
                        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    r = runtime.resume_run(rid)
    assert r["ok"] is True and r["verified_progress"] == []
