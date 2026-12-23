"""Offline paired diagnostics. No synthetic priors or automatic activation."""


def pairs(rows):
    """Count both, left only, right only, neither and invalid matched outcomes."""
    counts = [0] * 5
    for left, right in rows:
        if type(left) is bool and type(right) is bool:
            counts[2 * (not left) + (not right)] += 1
        else:
            counts[4] += 1
    return tuple(counts)


def usage(rows):
    """Sum only final cumulative receipts, ignoring superseded unknowns."""
    latest = dict(rows)
    if any(type(v) is not int or v < 0 for v in latest.values()):
        return None
    return sum(latest.values())


def fresh(rows):
    """Check latest contiguous revision independently for each task."""
    states = {}
    for task, revision, verdict in rows:
        old, ok = states.get(task, (revision, True))
        states[task] = revision, (old != revision or ok) and verdict == "pass"
    return {task for task, (_, ok) in states.items() if ok}


def interval(k, n):
    """Marginal 95% Wilson interval for a binomial proportion, for diagnostics."""
    if type(k) is not int or type(n) is not int or not 0 <= k <= n:
        raise ValueError("expected integer counts 0 <= k <= n")
    if not n:
        return None
    z = 1.96
    center = (k + z*z/2) / (n + z*z)
    delta = z * (k*(n-k)/n + z*z/4)**0.5 / (n + z*z)
    return (0 if k == 0 else center-delta, 1 if k == n else center+delta)
