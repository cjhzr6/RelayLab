"""Offline checks for bounded routing, evidence isolation and real dispatch guards."""
from itertools import product
import json
from pathlib import Path
import sys

import pytest
from optimizer import beijing_jobs as cli
from optimizer.beijing_batch import verified_batch, MODELS
from optimizer.call_budget import plan
from evals.budget_replay import replay


def pairs():
    """Alternating success makes an extra trial useful."""
    return {arm: [dict(family="testing", gate=(j == k), finish="stop", seconds=1,
                       cash=".001", prompt=str(j)) for j in range(2)]
            for k, arm in enumerate("QD")}


def test_dp_matches_exhaustive():
    """Enumerate every assignment for three items including refusal."""
    for k, r in product(range(7), range(4)):
        out = plan(pairs(), ["testing"] * 3, k, r)
        scores = {route: x["utility"] for route, x in out["evidence"]["testing"].items()}
        scores[""] = 0
        best = max(sum(scores[a] for a in seq) for seq in product(scores, repeat=3)
                   if sum(map(len, seq)) <= k and sum(len(a) == 2 for a in seq) <= r)
        assert sum(scores[a] for a in out["routes"]) == pytest.approx(best)
        assert out["max_calls"] <= k and out["max_retries"] <= r


def test_reject_stale_and_missing():
    """Unknown families remain at the host. Refuse unpaired data."""
    assert plan(pairs(), ["unknown"], 1)["routes"] == [""]
    cal = pairs()
    cal["D"].reverse()
    with pytest.raises(ValueError):
        plan(cal, ["testing"], 1)
    for k in (-1, True, 25):
        with pytest.raises(ValueError):
            plan(pairs(), ["testing"], k)


@pytest.mark.parametrize("verdict,expected", [(None, 1), (False, 2), (True, 1)])
def test_stops(verdict, expected):
    """Only a definite rejection can spend the second slot."""
    seen = []

    def send(i, a, text):
        seen.append(a)
        return dict(answer="[]", seconds=1, model=MODELS[a], finish="stop", cash="0.01")

    job = ("testing", "public", None, lambda s: verdict)
    report, _ = verified_batch(pairs(), [job], send, cap=1, max_calls=2)
    assert len(seen) == expected
    assert report["host"] == ([] if verdict else [0])


def test_zero_cap(monkeypatch, capsys):
    """Even a live ID cannot spend when the budget is zero."""
    demo = Path(cli.__file__).with_name("beijing-example.json")
    monkeypatch.setattr(sys, "argv", ["test", str(demo), "--max-calls", "0", "--live-id", "never"])
    monkeypatch.setattr(cli.p, "fallback", lambda: pytest.fail("accessed provider"))
    cli.main()
    out = json.loads(capsys.readouterr().out)
    assert out["host"] == [2, 3] and out["calls"] == 0 and not out["remote_ids"]


def test_locked_budget_report():
    """Preserve negative results and the fixed comparator."""
    rows = replay()
    assert rows["cap-8"]["calls"] == 6
    assert len(rows["cap-8"]["wins"]) == 7
    assert len(rows["D2"]["wins"]) == 9
    assert rows["online"] == rows["Q2"]
