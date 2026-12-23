"""Bounded execution adapter. Never parse a worker's own 'done' as evidence."""
from dataclasses import dataclass
from decimal import Decimal
from typing import Callable

from .ledger import reserve, settle
from .router import number


@dataclass(frozen=True)
class Receipt:
    cash: str | None
    plus: str | None


@dataclass(frozen=True)
class Check:
    verdict: str
    reason: str


def verify(gates):
    """Only complete, explicitly successful trusted checks allow delivery."""
    gates = list(gates)
    if any(g.passed is False for g in gates):
        return Check("fail", ", ".join(g.name for g in gates if g.passed is False))
    if not gates or any(g.passed is not True for g in gates):
        return Check("unverified", "required evidence unavailable")
    return Check("pass", "all checks passed")


def execute(spec, db, request_id, worker: Callable, check: Callable):
    """Worker receives (model_id, feedback, cash_cap, plus_cap); no implicit retries."""
    chosen = reserve(db, request_id, spec)["selected"]
    result = {"route": chosen, "attempts": [], "verdict": "unverified", "settled": False}
    if not chosen:
        result["reason"] = "no feasible plan"
        return result
    first = next(m for m in spec["models"] if m["id"] == chosen["first"])
    steps = [first]
    if chosen["repair"]:
        steps.append(next(r for r in first["repairs"] if r["id"] == chosen["repair"]))
    cash = plus = Decimal(0)
    feedback = None
    for step in steps:
        attempt = {"model": step["id"], "verdict": "unverified"}
        result["attempts"].append(attempt)
        result["verdict"] = "unverified"
        try:
            c, q = number(step["cap"]), number(step.get("plus_cap", 0))
            receipt = worker(step["id"], feedback, c, q)
            if receipt.cash is None or receipt.plus is None:
                result["reason"] = "unknown usage; reservation retained"
                return result
            cost, usage = number(receipt.cash), number(receipt.plus)
            if cost > c or usage > q:
                from .ledger import freeze
                freeze(db, request_id)
                result["reason"] = "cap violation; window frozen"
                return result
            cash += cost
            plus += usage
        except Exception as exc:
            result["reason"] = "worker error: " + type(exc).__name__
            return result
        try:
            outcome = check()
            if outcome.verdict not in ("pass", "fail", "unverified"):
                raise ValueError("invalid verdict")
            feedback = outcome.reason
            attempt["verdict"] = result["verdict"] = outcome.verdict
            result["reason"] = feedback
        except Exception as exc:
            result["reason"] = "check error: " + type(exc).__name__
            break
        if outcome.verdict != "fail":
            break
    result["settled"] = settle(db, request_id, cash, plus)
    result.update(cash=str(cash), plus=str(plus))
    return result
