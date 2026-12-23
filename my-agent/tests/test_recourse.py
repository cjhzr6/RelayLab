"""Independent checks for deterministic two-stage optimization."""
from dataclasses import replace
from decimal import Decimal as D

import pytest

from evals.recourse_sim import BASE, STRESS, WORLDS, simulate
from optimizer.recourse import Limits, POLICIES, World, evaluate, solve


def test_public_miss_plus_retry_miss():
    w = World(direct=".8", repair_d=".6")
    o = evaluate(w, (("D", 1, 1),))
    assert o.good == D(".8811")
    assert o.bad == D(".0065")  # (.05 first miss + .015 retry miss) * .1
    assert o.cash == D("1.15") and o.cash_cap == 2
    assert o.time - o.cash == D("1.91")


@pytest.mark.parametrize("world", list(WORLDS.values()) + [
    World(ready="0", detect="0", direct="0"),
    World(ready="1", detect="1", audit_reject_good="1")])
def test_independent_forward_tree(world):
    assert len(set(POLICIES)) == 72
    for policy in POLICIES:
        assert simulate(world, policy) == evaluate(world, policy)


def test_caps_not_means():
    p = (("D", 0, 0), ("G", 0, 1))
    o = simulate(BASE, p)
    assert o.quota < 3 < o.quota_cap and o.cash < 1 < o.cash_cap
    assert solve([BASE], Limits(quota="3"), [p]) is None
    assert solve([BASE], Limits(cash="1"), [p]) is None


def test_scenario_constraints_and_minimax():
    limits = Limits()
    chosen = solve([BASE, STRESS], limits)
    assert not limits.accepts(simulate(STRESS, solve([BASE], limits)))
    scores = {}
    for p in POLICIES:
        outcomes = [simulate(w, p) for w in (BASE, STRESS)]
        if all(map(limits.accepts, outcomes)):
            scores[p] = max(map(limits.score, outcomes))
    assert scores[chosen] == min(scores.values())
    assert solve([WORLDS["blind_spot"]], limits) is None
    assert solve([WORLDS["simple"]], limits) == (("D", 0, 0),)


def test_reject_invalid_and_undefined():
    with pytest.raises(ValueError):
        replace(BASE, ready="1.1")
    with pytest.raises(ValueError):
        solve([], Limits())
    with pytest.raises(ValueError):
        Limits(price="-1")
    o = simulate(World(direct="0", detect="1"), (("D", 0, 0),))
    assert o.risk is None and not Limits(floor="0").accepts(o)
