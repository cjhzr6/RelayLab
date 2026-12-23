"""Exercise actual archived candidates and fail-closed transitions without network."""
import json
from pathlib import Path

import pytest

from evals import regression_cases as rc, check_usage_sql
from optimizer import verified as v, personal as p

HERE = Path(__file__).resolve().parents[1]
DATA = json.loads((HERE / "evals/regression-evidence.json").read_text(encoding="utf8"))
SOURCE = {"school": ("https://example.test/v1", "fake")}
CAT = {"school": dict(models=["a", "b"], origin=p.digest(SOURCE["school"][0].encode()))}


def reply(content):
    return {"usage": {"total_tokens": 100}, "choices": [
        {"finish_reason": "stop", "message": {"content": content}}]}


@pytest.mark.parametrize("name", list(rc.SPECS))
def test_frozen_artifacts(name):
    item = DATA[name]
    for record in item["attempts"]:
        if "raw" in record:
            assert p.digest(record["raw"].encode()) == record["sha256"]
            assert rc.check(name, record["raw"])[0] is record["passed"]
        else:
            assert record["reason"] == "ReadTimeout"
    cases = [c["rows"] for c in item["cases"]]
    assert rc.check(name, json.dumps(cases))[0]
    for case in item["cases"]:
        assert rc.oracle(name, case["rows"]) == case["expected"]


def test_retry_and_resume(tmp_path):
    rows = DATA["usage"]["attempts"]
    calls = []

    def send(source, body):
        calls.append(body["model"])
        return reply(rows[len(calls)-1]["raw"])

    def run():
        return v.solve(tmp_path, "unique", rc.brief("usage"),
                       lambda text: rc.check("usage", text), SOURCE, CAT, [rc.__file__], send=send)

    out = run()
    assert out["status"] == "passed" and len(out["attempts"]) == 2
    assert out["attempts"][0]["passed"] is False
    assert all(t["reused"] for t in run()["attempts"]) and len(calls) == 2
    assert sorted(r["accepted"] for r in p.observations(tmp_path)) == [False, True]
    Path(out["artifact"]).write_text("changed")
    assert run()["status"] == "stale" and len(calls) == 2


def test_unknown_checker_and_no_secret(tmp_path):
    def fail(_):
        raise ValueError("private details")

    out = v.solve(tmp_path, "case", "Python task", fail, SOURCE, CAT, [],
                  send=lambda *_: reply("pass"))
    assert out["status"] == "unverified" and len(out["attempts"]) == 1
    assert "private details" not in str(out)
    assert "accepted" not in next(p.observations(tmp_path))
    result = v.solve(tmp_path, "case2", "密码", fail, SOURCE, CAT, [])
    assert result["status"] == "host_only"


def test_external_checker(tmp_path):
    check = v.checker(check_usage_sql.__file__)
    sql = """WITH s AS (SELECT *,row_number() over(partition by job order by seq desc) r
             FROM snapshots) SELECT CASE WHEN count(*) != count(tokens) OR min(tokens)<0
             THEN NULL ELSE coalesce(sum(tokens),0) END FROM s WHERE r=1"""
    assert check(sql)[0]
    for bad in ["delete from snapshots", "select sum(tokens) from snapshots",
                "select load_extension('x')", "select 0; select 1"]:
        assert not check(bad)[0]
    out = v.solve(tmp_path, "sql", "SQL", check, SOURCE, CAT, [check_usage_sql.__file__],
                  send=lambda *_: reply(sql))
    assert out["status"] == "passed" and len(out["attempts"]) == 1


def test_only_identical_paired_tasks():
    rows = []
    for task in range(20):
        for m in ("a", "b"):
            rows.append(dict(role="worker", provider="school", model=m, kind="code",
                             origin=CAT["school"]["origin"], comparison=str(task),
                             tokens=10 if m == "a" else 20, accepted=True))
    assert v.shortlist(rows[:-1], CAT, "code") is None
    assert v.shortlist(rows, CAT, "code") == ("school", "a")
    rows[-1]["origin"] = "other"
    assert v.shortlist(rows, CAT, "code") is None
