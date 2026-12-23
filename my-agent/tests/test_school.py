"""Offline school adapter, feedback and external delivery evidence."""
import sqlite3
from contextlib import closing

import pytest

from optimizer import school
from optimizer.comparison import fixed_control
from evals.run import delivery_summary


def answer(content, tokens=64, finish="stop"):
    return {"choices": [{"message": {"content": content}, "finish_reason": finish}],
            "usage": {"total_tokens": tokens}}


def test_realistic_repair(tmp_path):
    path = tmp_path / "events.db"
    calls = []

    def send(model, prompt):
        calls.append((model, prompt))
        if len(calls) == 1:
            return answer('{"MAX_STEPS": 20}')
        return answer('{"MAX_STEPS": 32}')

    result = school.run_case(path, "steps", "balanced", send)
    assert len(calls) == 2 and calls[0][0] != calls[1][0]
    assert "incorrect value" in calls[1][1]
    assert result["verdict"] == "pass" and result["tokens"] == 128
    assert result["cash_yuan"] is None
    assert result["verified_changes"] == {"MAX_STEPS": 32}
    stats = school.observe(path)
    assert stats[(calls[0][0], "")][:3] == [1, 0, 1]
    assert stats[(calls[1][0], calls[0][0])][:3] == [1, 1, 0]
    # A cheap failure + cheap successful repair is still cheaper than an untried pair.
    next_plan = school.run_case(path, "steps", "balanced")
    assert next_plan["first"] == calls[0][0]
    assert float(next_plan["estimated_tokens"]) == pytest.approx(179.2)


def test_switch_away_from_expensive_failure(tmp_path):
    path = tmp_path / "expensive.db"
    row = school.run_case(path, "steps", "economy", lambda *_: answer("{}", 400))
    assert len(row["attempts"]) == 1
    assert school.run_case(path, "steps", "balanced")["first"] != row["first"]


@pytest.mark.parametrize("content", [
    "bad", "[]", '{"MAX_STEPS":32.0}', '{"MAX_STEPS":true}',
    '{"MAX_STEPS":0,"MAX_STEPS":32}', '{"MAX_STEPS":32,"other":1}',
    '{"MAX_STEPS":"__import__(42)"}'])
def test_bad_patch_never_runs(tmp_path, content):
    result = school.run_case(tmp_path/"h.db", "steps", "balanced", lambda *_: answer(content))
    assert result["verdict"] == "fail"
    assert result["verified_changes"] is None and len(result["attempts"]) == 2


@pytest.mark.parametrize("payload", [answer("{}", None), answer("{}", 100, "length"),
                                    answer("{}", 3000), {}, answer("{}", True)])
def test_unverified_stops(tmp_path, payload):
    result = school.run_case(tmp_path/"h.db", "steps", "balanced", lambda *_: payload)
    assert result["verdict"] == "unverified" and len(result["attempts"]) == 1


def test_no_automatic_probe_or_retry(tmp_path):
    path = tmp_path / "events.db"
    assert school.run_case(path, "steps", "balanced")["attempts"] == []

    def timeout(*_):
        raise TimeoutError("never log this text")

    result = school.run_case(path, "steps", "balanced", timeout)
    assert len(result["attempts"]) == 1 and result["tokens"] is None
    assert "never log" not in str(result)
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("SELECT count(*) FROM probes").fetchone()[0] == 1


def test_transport_has_no_redirect_or_paid_fallback(monkeypatch):
    hits = []

    def reject(url, **kwargs):
        hits.append(url)
        assert kwargs["allow_redirects"] is False
        assert kwargs["json"]["max_tokens"] == 160
        return type("Response", (), {"status_code": 307})

    monkeypatch.setattr(school.requests, "post", reject)
    with pytest.raises(RuntimeError):
        school.request("dummy", school.MODELS[0], "synthetic")
    assert hits == ["https://newapi.sufe.edu.cn/v1/chat/completions"]


def test_delivery_checks_are_independent():
    row = {"arm": "orchestrated_full", "status": "done", "verdict": "pass"}
    failed = dict(row, success_checks=[{"ok": False}])
    summary = delivery_summary([row, failed, dict(failed, verdict="fail"),
                                dict(row, status="timeout", verdict=None)])
    assert summary["total"] == 4
    assert summary["false_release"] == summary["unknown_release"] == summary["blocked_wrong"] == 1
    assert not summary["correct_release"]
    assert delivery_summary([dict(row, arm="single")]) is None


def test_control_same_prompts_no_learning(tmp_path):
    import json
    path = tmp_path / "records.db"
    prompts = []
    expected = {school.INSTRUCTION + task: patch for task, patch in school.CASES.values()}

    def send(model, prompt):
        prompts.append(prompt)
        return answer(json.dumps(expected[prompt]))

    for case in school.CASES:
        assert school.run_case(path, case, "balanced", send)["verdict"] == "pass"
    before = school.observe(path)
    rows = fixed_control(school.MODELS[1], send)
    assert len(rows) == len(school.CASES) and all(r["verdict"] == "pass" for r in rows)
    assert prompts == list(expected) * 2
    assert school.observe(path) == before


def test_control_stops_on_unknown():
    rows = fixed_control(school.MODELS[1], lambda *_: answer("{}", None))
    assert len(rows) == 1 and rows[0]["verdict"] == "unverified"
