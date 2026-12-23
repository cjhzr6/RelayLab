"""S17 independent reference and information-boundary tests."""
from copy import deepcopy
import json
from pathlib import Path

from evals.paired_cases import check, fixtures, oracle
from evals.paired_score import compare, schedule


def test_oracles():
    """Known small examples, including refunds before purchase and equal days."""
    data = fixtures()[0][0]
    assert [oracle(i, data) for i in range(6)] == [
        [(1, 0), (2, 1), (3, 1), (4, 0)], [(1, 2)],
        [(1, 2, 2000), (2, 7, 1000), (3, 1, 0), (4, 1, 0)],
        [(1, 1, 4), (2, 7, 7)], [(1, 0), (2, 1000), (3, 200), (4, 0)],
        [(1,), (2,), (3,), (7,)]]
    edge = dict(users=[1], orders=[[4, 1, 2, 3, "paid"], [1, 1, 1, 5, "refund"],
                                  [3, 1, 2, 2, "refund"], [2, 1, 2, 8, "paid"]])
    assert oracle(5, edge) == [(4,)]
    assert oracle(4, edge) == [(1, 5)]
    assert check(0, "DELETE FROM users") != "pass"
    assert check(0, "SELECT id,0 FROM users") != "pass"


def test_mutations():
    """No malformed input or partial coverage passes final checks."""
    for h in (True, False):
        assert check(6, "[[10],[10,1,-1],[-1,10,1]]", h) == "pass"
        assert check(7, "[[0,2,5],[0,4,5,6]]", h) == "pass"
        for invalid in ["[[true]]", "[[1.1]]", "[]", "[[]]", "[[13]]"]:
            assert check(7, invalid, h) != "pass"
    assert check(6, "[[10],[10,1,-1]]") == "pass"
    assert check(6, "[[10],[10,1,-1]]", True) != "pass"


def test_replay():
    """Replay sanitized evidence and flip hidden labels without changing actions."""
    path = Path(__file__).resolve().parents[2] / "docs" / "s17-results.json"
    data = json.loads(path.read_text(encoding="utf8"))
    rows = data["receipts"]
    assert compare(rows, data["hint"]) == data["policies"]
    altered = deepcopy(rows)
    for row in altered.values():
        row["ok"] = not row["ok"]
    for g in (0, 1):
        for i in range(8):
            assert rows[f"{i}-{g}D"]["prompt"] == rows[f"{i}-{g}Q"]["prompt"]
        for repair in ("none", "same", "switch"):
            paths = schedule(rows, "auto", g, repair)
            assert paths == schedule(altered, "auto", g, repair)
            assert all(len(path) <= 2 for path in paths)
            for path in paths:
                if len(path) == 2:
                    assert rows[path[0]]["public"] not in ("pass", "missing")
                    assert path[0][:-1] == path[1][:3]


def test_review_challenges_inflated_claim():
    """A false headline must fail even if the trace still looks plausible."""
    import pytest
    from checkpoint_review import ROOT, review
    docs = ROOT / "docs"
    data, stress = [json.loads((docs / name).read_text(encoding="utf8"))
                    for name in ("s17-results.json", "s17-stress.json")]
    assert any("路径相同" in message for message in review(data, stress))
    data["policies"]["0-auto-none"]["count"] = 8
    with pytest.raises(ValueError, match="成功数"):
        review(data, stress)
