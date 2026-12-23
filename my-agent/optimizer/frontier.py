"""Calibration and single-provider promotion from matched independent outcomes."""
from statistics import mean, stdev
from math import sqrt


def paired_bound(deltas, z=1.645):
    """Approximate one-sided lower bound. A diagnostic, not a guarantee."""
    if len(deltas) < 2:
        return -1.
    return mean(deltas) - z * stdev(deltas) / sqrt(len(deltas))


def calibrate(rows, gap=.03):
    """Select on calibration data only. Each row maps model -> (success, cost)."""
    rows = list(rows)
    if not rows or not rows[0] or not 0 <= gap <= 1:
        raise ValueError("invalid calibration")
    if any(r.keys() != rows[0].keys() for r in rows):
        raise ValueError("unpaired calibration")
    if any(v[0] not in (0, 1) or not 0 <= v[1] < float("inf")
           for r in rows for v in r.values()):
        raise ValueError("invalid outcome")
    metrics = {m: (mean(r[m][0] for r in rows), mean(r[m][1] for r in rows))
               for m in rows[0]}
    top = max(x[0] for x in metrics.values())
    return min((m for m in metrics if metrics[m][0] >= top-gap),
               key=lambda m: (metrics[m][1], -metrics[m][0], m))


def contextual(rows, gap=.03, minimum=20):
    """Require positive paired evidence before overriding a cheap global incumbent."""
    rows = list(rows)
    default = calibrate((r for _, r in rows), gap)
    overrides = {}
    for context in sorted({c for c, _ in rows}):
        group = [r for c, r in rows if c == context]
        if len(group) < minimum:
            continue
        other = calibrate(group, gap)
        lift = [r[other][0]-r[default][0] for r in group]
        if other != default and paired_bound(lift) > 0:
            overrides[context] = other
    return default, overrides
