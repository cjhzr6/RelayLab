"""Independent checks for caps, settlement, bounded repairs and offline CLI."""
import json
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from types import SimpleNamespace

import pytest

from optimizer.__main__ import EXAMPLE, demo, check_config, FIXTURE
from optimizer.execution import execute, Receipt, verify, Check
from optimizer.ledger import reserve, settle
from optimizer.router import plan


@pytest.fixture
def spec():
    return json.loads(EXAMPLE.read_text())


def test_modes(spec):
    routes = [plan(dict(spec, mode=m))["selected"] for m in ("economy", "balanced", "quality")]
    assert [r["first"] for r in routes] == ["plus", "flash", "medium"]
    assert routes[1]["repair"] == "medium"
    assert Decimal(routes[1]["cap"]) == Decimal(".30")
    assert Decimal(routes[1]["cash"]) == Decimal(".15")
    spec["models"][0]["repairs"][0].update(cash=".45", cap=".45")
    spec.update(cash_limit=".50", plus_limit=0)
    assert plan(spec)["selected"]["first"] == "medium"
    spec["cash_limit"] = ".19"
    assert plan(spec)["selected"] is None


@pytest.mark.parametrize("value", [True, "-1", "nan", "Infinity", "1e-100", "0.1234567890123"])
def test_invalid_numbers(spec, value):
    spec["models"][0]["p"] = value
    with pytest.raises(ValueError):
        plan(spec)


def test_unknown_cost_and_quota(spec):
    spec["models"][2]["plus_cap"] = None
    assert plan(dict(spec, mode="economy"))["selected"]["first"] == "flash"
    spec["models"][0].pop("cap")
    assert plan(spec)["selected"]["first"] == "medium"


def test_concurrent_reservations_and_crash(tmp_path, spec):
    db = tmp_path / "ledger.db"
    spec["plus_limit"] = 0
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda i: reserve(db, str(i), spec)["selected"], range(4)))
    assert sum(bool(r) for r in results) == 1
    winner = str(next(i for i, r in enumerate(results) if r))
    with pytest.raises(ValueError):
        reserve(db, winner, spec)
    assert not settle(db, winner, None, "0")
    assert reserve(db, "after-crash", spec)["selected"] is None
    assert settle(db, winner, ".05", 0)
    assert settle(db, winner, ".05", 0)
    with pytest.raises(ValueError):
        settle(db, winner, ".03", 0)
    assert reserve(db, "next", spec)["selected"]["first"] == "medium"
    with pytest.raises(ValueError):
        reserve(db, "changed", dict(spec, cash_limit=500))


@pytest.mark.parametrize("scenario,verdict,n,settled", [
    ("pass", "pass", 1, True), ("fail", "fail", 2, True),
    ("repair", "pass", 2, True), ("missing", "unverified", 1, True),
    ("timeout", "unverified", 1, False)])
def test_demo(spec, scenario, verdict, n, settled):
    result = demo(spec, scenario)
    assert (result["verdict"], len(result["attempts"]), result["settled"]) == (verdict, n, settled)


def test_no_implicit_delivery(tmp_path):
    assert verify([]).verdict == "unverified"
    assert verify(iter([SimpleNamespace(passed=None)])).verdict == "unverified"
    assert check_config(FIXTURE).verdict == "fail"
    path = tmp_path / "config.py"
    path.write_text(FIXTURE.read_text(encoding="utf-8").replace("24", "32"), encoding="utf-8")
    assert check_config(path).verdict == "pass"
    with path.open("a") as f:
        f.write("raise AssertionError('must not execute')")
    assert check_config(path).verdict == "fail"


def test_check_failure_stops(tmp_path, spec):
    def broken():
        raise ValueError("internal")
    result = execute(spec, tmp_path/"state.db", "check", lambda *a: Receipt(".02", "0"), broken)
    assert result["settled"] and result["verdict"] == "unverified"
    assert len(result["attempts"]) == 1


def test_cap_violation_freezes(tmp_path, spec):
    db = tmp_path / "cost.db"
    result = execute(spec, db, "1", lambda *a: Receipt(".06", "0"), lambda: Check("pass", ""))
    assert not result["settled"] and result["verdict"] == "unverified"
    with pytest.raises(ValueError, match="frozen"):
        reserve(db, "2", spec)


def test_timeout_during_repair(tmp_path, spec):
    def worker(model, feedback, *_):
        if feedback:
            raise TimeoutError()
        return Receipt(".01", "0")
    result = execute(spec, tmp_path/"state.db", "timeout", worker, lambda: Check("fail", "retry"))
    assert [a["verdict"] for a in result["attempts"]] == ["fail", "unverified"]
    assert result["verdict"] == "unverified" and not result["settled"]
