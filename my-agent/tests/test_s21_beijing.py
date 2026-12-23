"""No live providers. Verify Beijing isolation, cost, tool boundaries and locked evidence."""
from decimal import Decimal
import json
from pathlib import Path
import sys

import pytest

from optimizer import personal as p
from optimizer.batch_tools import ci_plan, reconcile, extract
from optimizer.beijing_batch import request, verified_batch, MODELS
from evals import s21, s21_followup as follow
from evals.s21_cases import gate, sql

DOCS = Path(__file__).resolve().parents[2]/"docs"


def test_only_and_pause(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(p, "HOME", tmp_path)
    monkeypatch.setenv("SUFE_API_KEY", "fake")
    monkeypatch.delenv("RELAY_PREPAID_BASE", raising=False)
    monkeypatch.setattr(sys, "argv", ["app", "pause-school"])
    p.main()
    assert p.providers() == {}
    monkeypatch.setattr(sys, "argv", ["app", "resume-school"])
    p.main()
    assert set(p.providers()) == {"school"}
    capsys.readouterr()
    monkeypatch.setattr(p, "providers", lambda: pytest.fail("prepaid client touched"))
    monkeypatch.setattr(sys, "argv", ["app", "resources", "--beijing-only"])
    p.main()
    assert json.loads(capsys.readouterr().out)["prepaid"] == {}


def test_billing_and_wrong_identity(tmp_path):
    db = tmp_path/"ledger"
    def send(source, payload):
        assert source[0] == p.BEIJING and payload["enable_thinking"] is False
        return dict(model=MODELS["Q"], usage=dict(prompt_tokens=50,completion_tokens=10,total_tokens=60),
                    choices=[dict(finish_reason="stop",message=dict(content="ok"))])
    r = request(db, "fake", "Q", "test", send)
    assert Decimal(r["cash"]) == Decimal(".000067")
    with pytest.raises(ValueError):
        request(db, "fake", "D", "test", send)
    assert p.wallet.balance(db) == Decimal("7.999933")


def test_frozen_actions():
    d = json.loads((DOCS/"s21-results.json").read_text(encoding="utf8"))
    plans = s21.controls(d["cal"], d["rows"])
    for key, trace in plans.items():
        assert s21.summarize(trace,d["rows"]) == d["scores"][key]
    for arm in d["rows"].values():
        for row in arm:
            row["ok"] = not row["ok"]
    assert plans == s21.controls(d["cal"],d["rows"])
    d["cal"]["Q"].reverse()
    with pytest.raises(ValueError):
        s21.controls(d["cal"],d["rows"])


def test_fresh_jobs():
    for i, (_, _, local, check) in enumerate(follow.jobs()):
        if local:
            assert check(local())
            assert follow.check(i, local(), True)
    assert reconcile([["x",2],["x",0],["y",True]]) == [0,["y"]]
    with pytest.raises(ValueError):
        ci_plan(4, [[2,1,0]])
    assert ci_plan(2, [[2,1,-1],[2,1,-1]]) == [0]
    assert extract("reason\n```json\n[1]\n```", "planning") == "[1]"
    assert gate("test", 1, "[32,[]]")
    assert not sql.valid("SELECT 1.0", [([],1)], strict=True)


def test_no_call_for_local_or_unknown():
    jobs = [("billing", "", lambda: "[0,[]]", lambda text: True),
            ("sql", "private", None, None)]
    trace, answers = verified_batch({}, jobs, lambda *_: pytest.fail("network"))
    assert trace["host"] == [1] and answers == {0:"[0,[]]"}


def test_closed_loop_stops_on_unknown():
    d = json.loads((DOCS/"s21-results.json").read_text(encoding="utf8"))
    jobs = [("testing","ok",None,lambda raw: None)]
    calls = []
    def invoke(i, arm, msg):
        calls.append(arm)
        return dict(model=MODELS[arm], answer="[]", seconds=1, finish="stop", cash=".01")
    trace, answers = verified_batch(d["cal"], jobs, invoke, cap=1)
    assert trace["host"] == [0] and len(calls) == 1 and not answers

def test_demo_preview_and_paid_guard(tmp_path, monkeypatch, capsys):
    """Verify preview isolation and one-use approval with a fake Beijing receipt."""
    from optimizer import beijing_jobs as cli
    demo = Path(cli.__file__).with_name("beijing-example.json")
    monkeypatch.setattr(p, "HOME", tmp_path)
    monkeypatch.setattr(p, "fallback", lambda: {"shortlist": list(MODELS.values())})
    monkeypatch.setenv("RELAY_BEIJING_KEY", "offline")
    calls = []

    def fake(db, key, arm, brief):
        calls.append(brief)
        return dict(model=MODELS[arm], seconds=1, cash="0.001", answer="[]", finish="stop")

    monkeypatch.setattr(cli, "request", fake)
    monkeypatch.setattr(cli.wallet, "balance", lambda db: 1)
    monkeypatch.setattr(sys, "argv", ["preview", str(demo)])
    cli.main()
    out = json.loads(capsys.readouterr().out)
    assert not calls and out["remote_ids"] == [2] and out["max_paid_calls"] == 1
    assert out["host"] == [3] and len(out["local_results"]) == 2
    sys.argv.extend(["--live-id", "once"])
    cli.main()
    result = json.loads(capsys.readouterr().out)
    assert result["host"] == [2, 3] and result["calls"] == 1
    with pytest.raises(SystemExit):
        cli.main()
    assert len(calls) == 1 and "run-a" not in calls[0]


def test_local_verification_independent(monkeypatch, tmp_path, capsys):
    """Inject plausible producer errors. Neither preview nor execution may accept them."""
    from optimizer import beijing_jobs as cli
    billing = dict(type="billing", rows=[["a", 5], ["a", 0], ["b", False]])
    plan = dict(type="planning", seconds=2, checks=[[1, 2, -1], [2, 9, 0], [1, 2, -1]])
    assert cli.verify_local(billing, '[0, ["b"]]')
    assert not cli.verify_local(billing, '[false, ["b"]]')
    assert cli.verify_local(plan, "[0, 2]")
    for invalid in ["[0]", "[1]", "[0, 1]", "[false, 2]", "[2, 0]", "bad"]:
        assert not cli.verify_local(plan, invalid)
    monkeypatch.setattr(cli, "reconcile", lambda rows: [5, []])
    monkeypatch.setattr(cli, "ci_plan", lambda cap, checks: [1])
    batch = [billing, plan]
    path = tmp_path / "jobs.json"
    path.write_text(json.dumps(batch), encoding="utf8")
    monkeypatch.setattr(sys, "argv", ["preview", str(path)])
    cli.main()
    report = json.loads(capsys.readouterr().out)
    assert report["host"] == [0, 1] and report["local_results"] == {}
    trace, accepted = verified_batch({}, cli.prepare(batch), None, cap=0)
    assert trace["host"] == [0, 1] and not accepted


def test_ci_tie_breaks():
    """Lower time, then lexicographic ID order decide ties."""
    from optimizer.beijing_jobs import verify_local
    item = dict(type="planning", seconds=3, checks=[[3, 1, -1], [2, 1, -1], [2, 1, -1]])
    assert verify_local(item, "[1]")
    assert not verify_local(item, "[0]") and not verify_local(item, "[2]")
