"""Rank a direct route or one optional repair without calling any models."""
from decimal import Decimal, InvalidOperation, localcontext

ZERO = Decimal(0)
MODES = ("economy", "balanced", "quality")


def number(value, probability=False):
    """Bound precision so totals, products and comparisons stay exact."""
    try:
        d = Decimal(str(value))
    except (InvalidOperation, ValueError):
        raise ValueError("invalid number") from None
    if (not d.is_finite() or d < 0 or d > (1 if probability else 10**12)
            or abs(d.as_tuple().exponent) > 12):
        raise ValueError("invalid number or precision")
    return d


def _id(model):
    if not isinstance(model, dict) or not isinstance(model.get("id"), str) or not model["id"].strip():
        raise ValueError("invalid id")
    return model["id"]


def _costs(row):
    values = []
    for actual, bound in (("cash", "cap"), ("plus", "plus_cap")):
        if actual == "plus" and actual not in row and bound not in row:
            values.extend((ZERO, ZERO))
            continue
        if row.get(actual) is None or row.get(bound) is None:
            return None
        value, cap = number(row[actual]), number(row[bound])
        if value > cap:
            raise ValueError("cost exceeds cap")
        values.extend((value, cap))
    return values


def plan(spec: dict) -> dict:
    """Compute the best feasible route under the supplied estimates and hard caps."""
    if not isinstance(spec, dict) or not isinstance(spec.get("models"), list):
        raise ValueError("invalid models")
    mode = spec.get("mode", "balanced")
    if mode not in MODES:
        raise ValueError("invalid mode")
    cash_limit = number(spec.get("cash_limit", 0))
    plus_limit = number(spec.get("plus_limit", 0))
    weight = number(spec.get("plus_weight", 0))
    minimum = number(spec.get("min_success", 0), True)
    ids = {_id(m) for m in spec["models"]}
    if len(ids) != len(spec["models"]):
        raise ValueError("duplicate id")
    feasible, rejected = [], []
    with localcontext() as ctx:
        ctx.prec = 96
        for model in spec["models"]:
            p = number(model.get("p"), True)
            f = number(model.get("f"), True)
            if p + f > 1:
                raise ValueError("invalid probabilities")
            first_cost = _costs(model)
            repairs = model.get("repairs", [])
            if not isinstance(repairs, list):
                raise ValueError("invalid repairs")
            seen = set()
            for repair in [None, *repairs]:
                name = None
                r, extra = ZERO, [ZERO] * 4
                if repair is not None:
                    name = _id(repair)
                    if name not in ids or name in seen:
                        raise ValueError("undefined or duplicate repair")
                    seen.add(name)
                    r = number(repair.get("r"), True)
                    extra = _costs(repair)
                entry = {"first": model["id"], "repair": name}
                if first_cost is None or extra is None:
                    rejected.append(dict(entry, reason="unknown cost or cap"))
                    continue
                success = p + f * r
                cash, cap = first_cost[0] + f * extra[0], first_cost[1] + extra[1]
                plus, plus_cap = first_cost[2] + f * extra[2], first_cost[3] + extra[3]
                if cap > cash_limit:
                    reason = "cash limit exceeded"
                elif plus_cap > plus_limit:
                    reason = "plus limit exceeded"
                elif success < minimum:
                    reason = "minimum success not met"
                else:
                    entry.update(success=str(success), cash=str(cash), cap=str(cap),
                                 plus=str(plus), plus_cap=str(plus_cap))
                    primary = {"economy": cash, "balanced": cash + weight * plus,
                               "quality": -success}[mode]
                    feasible.append(((primary, cash, plus, -success, name is not None), entry))
                    continue
                rejected.append(dict(entry, reason=reason))
    candidates = [row for _, row in sorted(feasible, key=lambda pair: pair[0])]
    return {"selected": candidates[0] if candidates else None,
            "candidates": candidates, "rejected": rejected}
