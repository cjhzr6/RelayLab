"""Synthetic providers only. No secrets or online inference."""
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from pathlib import Path

import pytest

from optimizer import personal as p, wallet
from optimizer.portfolio import PAID

SOURCE = {"beijing": (p.BEIJING, "test")}
CAT = {"beijing": dict(origin=p.digest(p.BEIJING.encode()), models=[*PAID, "unpriced"])}


def paid_plan():
    return p.choose("text", "balanced", CAT, [], 20)


def reply(*args):
    return {"usage": dict(prompt_tokens=1000, completion_tokens=100, total_tokens=1100),
            "choices": [dict(finish_reason="stop", message={"content": "result"})]}


def test_settlement_resume_and_stale(tmp_path):
    plan = paid_plan()
    assert plan["reserve_cny"] == "3.5"
    assert plan["steps"][0]["model"] == "qwen3.8-flash"
    result = p.run(tmp_path, "text", plan, SOURCE, CAT, paid_send=reply, task_id="case")
    assert Decimal(result["estimated_cny"]) == Decimal(".00107")
    db = tmp_path / "budget.sqlite"
    assert wallet.balance(db) == Decimal("19.99893")
    p.feedback(tmp_path, result["job"], True, "independent check")
    again = p.run(tmp_path, "text", plan, SOURCE, CAT, paid_send=lambda *_: pytest.fail(),
                  task_id="case")
    assert again["reused"] and again["status"] == "accepted"
    assert again["evidence"] == "independent check"
    with pytest.raises(ValueError):
        p.run(tmp_path, "changed", plan, SOURCE, CAT, task_id="case")
    Path(result["worker"]).write_text("altered")
    assert p.resume(tmp_path, result["job"])["status"] == "stale"
    assert "accepted" not in next(p.observations(tmp_path))


def test_unknown_keeps_reservation(tmp_path):
    def missing(*args):
        row = reply()
        row.pop("usage")
        return row
    plan = p.choose("complex", "quality", CAT, [], 20)
    assert len(plan["steps"]) == 2
    result = p.run(tmp_path, "complex", plan, SOURCE, CAT, paid_send=missing)
    assert result["estimated_cny"] is None and result["usage"]["calls"] == 1
    assert wallet.balance(tmp_path / "budget.sqlite") == Decimal("4.5")
    assert not p.choose("text", "balanced", CAT, [], 3)["steps"]


def test_dependency_change_blocks_reuse(tmp_path):
    source = tmp_path / "input.txt"
    source.write_text("v1")
    def remote(_, payload):
        assert "internal reminder" not in str(payload)
        return reply()
    r = p.run(tmp_path, "text", paid_plan(), SOURCE, CAT, paid_send=remote,
              task_id="test", watch=[source], note="internal reminder")
    assert p.resume(tmp_path, r["job"])["note"] == "internal reminder"
    p.feedback(tmp_path, r["job"], True, "checked")
    source.write_text("v2")
    stale = p.run(tmp_path, "text", paid_plan(), SOURCE, CAT, task_id="test",
                  watch=[source], paid_send=lambda *_: pytest.fail())
    assert stale["status"] == "stale" and "worker" not in stale
    assert "accepted" not in next(p.observations(tmp_path))
    source.unlink()
    assert p.resume(tmp_path, r["job"])["status"] == "stale"


def test_paid_concurrency(tmp_path):
    db = tmp_path / "budget.sqlite"
    with ThreadPoolExecutor(8) as ex:
        holds = list(ex.map(lambda i: wallet.hold(db, str(i), paid_plan()["steps"]), range(8)))
    assert sum(holds) == 5 and wallet.balance(db) == Decimal("2.5")


def test_capabilities_speed_preferences():
    c = {"school": dict(origin="source", models=["a", "b"])}
    row = dict(origin="source", role="worker", kind="code", candidate_sha256="hash",
               accepted=True, tokens=600, preference="quality")
    history = [dict(row, model=m, seconds=t) for m, t in [("a", 70), ("b", 1)]]
    assert p.choose("python", "balanced", c, history)["steps"][0]["model"] == "b"
    assert p.preference(history, "code") == "balanced"
    assert p.preference(history*2, "code") == "quality"
    assert p.preference(history*2, "text") == "balanced"
    history[1]["accepted"] = False
    assert p.choose("python", "balanced", c, history)["steps"][0]["model"] == "a"


def test_poor_service_can_switch_but_economy_prefers_school():
    c = dict(CAT, school=dict(origin="s", models=["a"]))
    history = [dict(origin="s", model="a", role="worker", kind="text", tokens=600,
                    candidate_sha256="abc", accepted=False, seconds=60)]
    assert p.choose("text", "balanced", c, history, 20)["steps"][0]["provider"] == "beijing"
    assert p.choose("text", "economy", c, history, 20)["steps"][0]["provider"] == "school"
    assert p.choose("text", "balanced", c, history, 0)["steps"][0]["provider"] == "school"
    assert wallet.bill(PAID[0], dict(usage={"total_tokens": 10})) is None


def test_recent_labels_matter_more():
    c = {"school": dict(origin="s", models=["a", "b"])}
    rows = [dict(origin="s", model=m, role="worker", kind="text", tokens=600,
                 candidate_sha256="ok", accepted=(m == "b") == (i >= 10), finished=i)
            for i in range(20) for m in ("a", "b")]
    assert p.choose("text", "balanced", c, rows)["steps"][0]["model"] == "b"
    assert p.choose("text", "balanced", c, rows, decay=1)["steps"][0]["model"] == "a"
