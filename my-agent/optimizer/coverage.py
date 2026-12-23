"""Small-sample routing under a retry budget, independent of any provider."""
from itertools import permutations


def eligible(row):
    """Only complete, on-time deliveries can be used."""
    return row["finish"] == "stop" and 0 < row["seconds"] <= 25


def fit(rows):
    """Screen ordered pairs by gated coverage, then serial time and money."""
    pairs = []
    for a, b in permutations(sorted(rows), 2):
        used = []
        wins = []
        if len(rows[a]) != len(rows[b]):
            raise ValueError("unpaired")
        for i, x in enumerate(rows[a]):
            if x["prompt"] != rows[b][i]["prompt"]:
                raise ValueError("mismatched prompt")
            used.append(x)
            if eligible(x) and not x["gate"]:
                used.append(rows[b][i])
            if eligible(used[-1]) and used[-1]["gate"]:
                wins.append(i)
        pairs.append(dict(order=a+b, wins=wins, seconds=round(sum(r["seconds"] for r in used), 2),
                          cash=round(sum(float(r["cash"]) for r in used), 8)))
    return sorted(pairs, key=lambda r: (-len(r["wins"]), r["seconds"], r["cash"], r["order"]))


def estimate(samples, family):
    """Partial pooling: shrink family observations toward the global mean."""
    group = [x for x in samples if x["family"] == family]
    p0 = (1+sum(x["gate"] for x in samples))/(2+len(samples))
    prob = (2*p0+sum(x["gate"] for x in group))/(2+len(group))
    delay = (10+sum(x["seconds"] for x in samples))/(1+len(samples))
    return prob, delay


def route(cal, cases, pair, *, adaptive=True, update=True, limit=3, priority=True):
    """First pass, then optimal additive expected rescue count for unit-cost slots.

    cases supplies only task family and a callback. Lookups never see other arms'
    verdicts. Second-pass probabilities use paired calibration failures only.
    """
    a, b = pair
    history = {k: list(cal[k]) for k in pair}
    traces, pending = [], []
    for i, (family, observe) in enumerate(cases):
        def key(arm):
            prob, delay = estimate(history[arm], family)
            return -prob, delay, arm != a
        first = min(pair, key=key) if adaptive else a
        other = b if first == a else a
        row = observe(first)
        traces.append([first])
        if update:
            history[first].append(dict(row, family=family))
        if not eligible(row) or row["gate"]:
            continue
        matched = [y for x, y in zip(cal[first], cal[other]) if eligible(x) and not x["gate"]]
        prob, delay = estimate(matched, family)
        pending.append(((-prob, delay, i) if priority else (i,), i, other))
    for _, i, other in sorted(pending)[:limit]:
        traces[i].append(other)
    return traces
