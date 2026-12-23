"""Latency evidence for live routing. No network probes or imported quality labels."""
import json
import math
from pathlib import Path
from statistics import median
import time

TIMEOUTS = {"ReadTimeout", "ConnectTimeout", "Timeout", "TimeoutExpired"}


def beijing_timings(home, origin, models):
    """Use only local S21 non-thinking service times; never load quality or school data."""
    for stage in ("s21", "s21b"):
        for file in (home / stage).glob("*-?.json"):
            try:
                r = json.loads(file.read_text(encoding="utf8"))
                if r["model"] in models and r["cash"] is not None and r["seconds"] > 0:
                    yield dict(origin=origin, model=r["model"], seconds=r["seconds"],
                               reason=r["finish"], kind="code", role="worker",
                               finished=file.stat().st_mtime, experiment=True)
            except (OSError, ValueError, TypeError, KeyError):
                continue


def campus_timings(home, origin):
    """Only match local S18 campus receipts against the corresponding public metadata."""
    folder = home / "s18"
    if not folder.is_dir():
        return
    try:
        data = json.loads((Path(__file__).resolve().parents[2]/"docs/s18-results.json").read_text(encoding="utf8"))
        for stage, group, arms in (("cal", "cal", "DVL"), ("test", "rows", "D")):
            for a in arms:
                for i, meta in enumerate(data[group][a]):
                    file = folder / f"{stage}-{a}-{i}.json"
                    if not file.is_file():
                        continue
                    row = json.loads(file.read_text(encoding="utf8"))
                    if all(row.get(k) == meta[k] for k in ("prompt", "model", "seconds", "finish", "tokens")):
                        yield dict(origin=origin, model=meta["model"], seconds=meta["seconds"],
                                   reason=meta["finish"], kind="code", role="worker",
                                   finished=file.stat().st_mtime, experiment=True)
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return


def target(brief, kind):
    """Default interactive delay targets, never transport timeouts."""
    if kind == "complex":
        return 60
    return 5 if len(brief.encode()) <= 160 else 15


def profile(records, origin, model, kind, role, now=None):
    """Use local data only. Recent stalls matter even when historical labels look good."""
    now = time.time() if now is None else now
    matches = [r for r in records if r.get("origin") == origin and r.get("model") == model
               and r.get("role") == role and type(r.get("seconds")) in (float, int)
               and 0 < r["seconds"] < 86400 and 0 <= now-r.get("finished", 0) < 30*86400]
    same = [r for r in matches if r.get("kind") == kind]
    rows = sorted(same or matches, key=lambda r: r["finished"])[-64:]
    if not rows:
        return dict(samples=0, estimate=15, median=None, p95=None, timeout_rate=None,
                    recent=0, experiment=0, scope="cold", ttft=None, output_tps=None)
    times = sorted(r["seconds"] for r in rows)
    weights = []
    bucket = time.localtime(now).tm_hour//6
    peak = [r for r in rows if time.localtime(r["finished"]).tm_hour//6 == bucket]
    for r in rows:
        age = now-r["finished"]
        # An experiment has less influence than a normal task. Traffic shocks expire quickly.
        w = .35 if r.get("experiment") else 1
        if len(peak) >= 5 and time.localtime(r["finished"]).tm_hour//6 == bucket:
            w *= 1.5
        weights.append(w * .5**(age/(7*86400)) * (1+5*.5**(age/600)))
    total = sum(weights)
    mean = sum(r["seconds"]*w for r, w in zip(rows, weights))/total
    timeout = sum(w for r, w in zip(rows, weights) if r.get("reason") in TIMEOUTS)/total
    recent = [r for r in rows if now-r["finished"] <= 900 and not r.get("experiment")]
    delay = .65*mean + .35*median(times)
    if recent:
        delay = .5*delay + .5*median(r["seconds"] for r in recent[-3:])

    def typical(key):
        values = [r[key] for r in rows if type(r.get(key)) in (int, float)]
        return round(median(values), 3) if values else None

    return dict(samples=len(times), estimate=round(delay, 3), median=round(median(times), 3),
                p95=times[math.ceil(.95*len(times))-1] if len(times) >= 20 else None,
                timeout_rate=round(timeout, 4), recent=len(recent),
                experiment=sum(bool(r.get("experiment")) for r in rows),
                scope="same_kind" if same else "other_kind", ttft=typical("ttft"),
                output_tps=typical("output_tps"))


def adjust(info, profile, seconds_target, mode):
    """Return transparent delay penalty; exceedance and timeout risk are distinct."""
    if not math.isfinite(seconds_target) or not 0 < seconds_target <= 3600:
        raise ValueError("target must be within (0, 3600]")
    delay = profile["estimate"]
    late = max(0, delay-seconds_target)
    factor = {"economy": .6, "balanced": 1, "quality": .5}[mode]
    penalty = factor*(delay/30 + late/14 + 2*(profile["timeout_rate"] or 0))
    info.update(seconds_est=delay, latency=profile, target_seconds=seconds_target,
                time_penalty=round(penalty, 5))
    return penalty
