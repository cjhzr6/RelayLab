"""Offline two-stage stochastic program. Synthetic units only, no dispatch."""
from dataclasses import dataclass, fields
from decimal import Decimal as D
from itertools import product

from .router import number


@dataclass(frozen=True)
class World:
    """Conditional success and diagnostic rates, in synthetic scenarios."""
    ready: D | str = ".65"
    direct: D | str = ".68"
    strong: D | str = ".92"
    easy: D | str = ".94"
    blocked: D | str = ".47"
    keep_ready: D | str = ".97"
    keep_blocked: D | str = ".86"
    repair_d: D | str = ".55"
    repair_g: D | str = ".72"
    detect: D | str = ".75"
    audit_detect: D | str = ".9"
    audit_reject_good: D | str = ".01"
    transfer: D | str = ".25"

    def __post_init__(self):
        for field in fields(self):
            value = number(getattr(self, field.name), field.name != "transfer")
            object.__setattr__(self, field.name, value)


@dataclass(frozen=True)
class Outcome:
    """Expected outcomes plus componentwise worst-path reservations."""
    good: D
    bad: D
    cash: D
    quota: D
    time: D
    cash_cap: D
    quota_cap: D

    @property
    def risk(self):
        return self.bad / (self.good + self.bad) if self.good + self.bad else None


def branch(w, action, signal=None):
    """Backward evaluation of mandatory test, conditional repair and optional audit."""
    model, retry, audit = action
    if model == "D":
        p = {None: w.direct, True: w.easy, False: w.blocked}[signal]
        repair = w.repair_d
    else:
        p = {None: w.strong, True: w.keep_ready, False: w.keep_blocked}[signal]
        repair = w.repair_g
    again = (1 - p) * w.detect * retry
    correct = p + again * repair
    missed = ((1 - p) + again * (1 - repair)) * (1 - w.detect)
    good = correct * (1 - audit * w.audit_reject_good)
    bad = missed * (1 - audit * w.audit_detect)
    # Basic local checks included. Extra audit runs only on a public pass.
    extra_time = 2 * audit * (correct + missed)
    cost = 1 + again
    cap = 1 + retry
    if model == "D":
        transfer = w.transfer if signal is not None else D(0)
        return Outcome(good, bad, cost + transfer, D(0), cost + transfer + extra_time,
                       D(cap) + transfer, D(0))
    work = 4 if signal is None else 3
    usage = work + 2 * again
    return Outcome(good, bad, D(0), usage, usage + extra_time, D(0), D(work + 2 * retry))


def evaluate(w, policy):
    """A policy sees the milestone signal only, never truth or world identity."""
    if len(policy) == 1:
        return branch(w, policy[0])
    a, b = (branch(w, action, signal) for action, signal in zip(policy, (True, False)))

    def mean(x, y):
        return w.ready * x + (1 - w.ready) * y

    return Outcome(mean(a.good, b.good), mean(a.bad, b.bad), mean(a.cash, b.cash),
                   1 + mean(a.quota, b.quota), 1 + mean(a.time, b.time),
                   max(a.cash_cap, b.cash_cap), 1 + max(a.quota_cap, b.quota_cap))


ACTIONS = tuple(product("DG", (0, 1), (0, 1)))
POLICIES = tuple((a,) for a in ACTIONS) + tuple(product(ACTIONS, repeat=2))


@dataclass(frozen=True)
class Limits:
    """Both release quality and resource limits are mandatory in every world."""
    floor: D | str = ".89"
    risk: D | str = ".02"
    cash: D | str = "3"
    quota: D | str = "6"
    price: D | str = "1"
    delay: D | str = ".1"

    def __post_init__(self):
        for field in fields(self):
            value = number(getattr(self, field.name), field.name in ("floor", "risk"))
            object.__setattr__(self, field.name, value)

    def accepts(self, o):
        return (o.cash_cap <= self.cash and o.quota_cap <= self.quota
                and o.good >= self.floor and o.good + o.bad > 0
                and o.bad <= self.risk * (o.good + o.bad))

    def score(self, o):
        return o.cash + self.price * o.quota + self.delay * o.time


def solve(worlds, limits, policies=POLICIES):
    """Exact deterministic policy enumeration with scenario-wise feasibility."""
    worlds = tuple(worlds)
    if not worlds:
        raise ValueError("at least one scenario required")
    feasible = []
    for policy in policies:
        outcomes = [evaluate(w, policy) for w in worlds]
        if all(limits.accepts(o) for o in outcomes):
            feasible.append((max(map(limits.score, outcomes)), len(policy), policy))
    return min(feasible)[2] if feasible else None
