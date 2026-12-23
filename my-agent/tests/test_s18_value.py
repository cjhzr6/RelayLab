"""Auditable holdout and budget tests."""
from copy import deepcopy
import json
from pathlib import Path

from evals.s18_cases import oracle, fixtures, passed
from evals.s18 import paths, summarize
from optimizer.coverage import fit


def test_mutation_witnesses():
    """All requested mutations can be killed within the size limits."""
    witnesses = [[[2, 3], [-5]], [[1, 1], [0, 1, 2, 1]], [[5], [-5, -1, 2]],
                 [[1, 1, 2], [1, 3, 2, 4], [1, 2, 3, 1]]]
    for i, x in enumerate(witnesses, 8):
        assert passed(i, json.dumps(x))
        assert not passed(i, "[[1]]")
        assert not passed(i, "[[true]]")
        assert not passed(i, "[[6]]")


def test_oracles():
    """Hand-checked public rows and day/id ordering edge."""
    data = fixtures()[0][0]
    assert [oracle(i, data) for i in range(8)] == [
        [(2, 1000)], [(1, 0), (2, 1), (3, 1), (4, 0)],
        [(1, 2), (2, 1), (3, 0), (4, 0)], [], [(1, 300), (2, 1000)],
        [(1, 0), (2, 0), (3, 1), (4, 0)], [(2, 0), (3, 0)], [(1, 2), (2, 0)]]
    edge = dict(users=[1], orders=[[4, 1, 3, 4, "paid"], [3, 1, 3, 5, "refund"],
                                  [2, 1, 2, 2, "paid"], [1, 1, 2, 1, "refund"]])
    assert oracle(3, edge) == [(2,), (4,)]
    assert oracle(5, edge) == [(1, 2)]
    assert oracle(6, edge) == [(1, 6)]
    assert not passed(3, "DELETE FROM users")


def test_published_paths():
    """Flip every hidden outcome. Decisions must stay unchanged."""
    data = json.loads((Path(__file__).resolve().parents[2] / "docs/s18-results.json").read_text(encoding="utf8"))
    cal, rows, pair = data["cal"], data["rows"], data["selected"]
    assert data["pairs"] == fit(cal)
    assert pair == next(p["order"] for p in fit(cal) if "Q" in p["order"])
    altered = deepcopy(rows)
    for arm in altered.values():
        for row in arm:
            row["ok"] = not row["ok"]
    traces = paths(cal, rows, pair)
    assert traces == paths(cal, altered, pair)
    for k, trace in traces.items():
        result = data["policies"][k]
        assert all(result[key] == val for key, val in summarize(rows, trace).items())
        assert result["independent"] == [i for i, step in enumerate(trace) if rows[step[-1]][i]["ok"]]
        assert sorted(result["independent"]+result["false_pass"]+result["escalate"]) == list(range(12))
        if k != "uncapped" and not k.endswith("-12"):
            assert result["calls"] <= 15
        for i, step in enumerate(trace):
            assert len(step) == len(set(step)) <= 2
            if len(step) == 2:
                assert not rows[step[0]][i]["gate"]
            assert len({r[i]["prompt"] for r in rows.values()}) == 1


def test_review_rejects_wrong_claim():
    """Do not allow a rescued result to count as an independent success."""
    import pytest
    from checkpoint_review import review_s18, ROOT
    data = json.loads((ROOT / "docs/s18-results.json").read_text(encoding="utf8"))
    assert any("同路" in note for note in review_s18(data))
    data["policies"]["online"]["independent"].append(4)
    with pytest.raises(ValueError):
        review_s18(data)
