"""Small, deterministic portfolio optimizer. No network and no unearned labels."""
from decimal import Decimal
from math import sqrt
import time

from .beijing import PRICES
from .pricing import quote
from . import latency

PAID = ("qwen3.8-flash", "deepseek-v4-flash-0731")
# Weights in utility units per 1000 tokens, 30 seconds, yuan and unsuccessful draft.
WEIGHTS = {"economy": (1, .05, 200, 6), "balanced": (.45, .4, 50, 8),
           "quality": (.15, .15, 15, 20)}


def tariff(model, inputs, outputs):
    """Uncached text at posted peak rates. Never use this as a hard reservation."""
    i, o = PRICES[model]
    return quote(dict(input_tokens=inputs, output_tokens=outputs, cache_read_tokens=0),
                 dict(input=i, cached=i, output=o))


def estimate(rows, role, model, paid, length):
    """Rolling Beta shrinkage for delivery and availability with distinct denominators."""
    rows = sorted((r for r in rows if r["role"] == role),
                  key=lambda r: r.get("finished", 0))[-32:]
    complete = sum("candidate_sha256" in r for r in rows)
    availability = (2 + complete) / (2 + len(rows))
    labels = [r for r in rows if type(r.get("accepted")) is bool]
    a = 2 + sum(r.get("_weight", 1) for r in labels if r["accepted"])
    b = 1 + sum(r.get("_weight", 1) for r in labels if not r["accepted"])
    p = a / (a + b)
    sigma = sqrt(p * (1-p) / (a+b+1))
    safe = availability * (p - .5*sigma) if role == "worker" else availability
    seconds = [r["seconds"] for r in rows if "seconds" in r]
    delay = (60 + sum(seconds)) / (2 + len(seconds))
    prior = 600 + length
    known = [r["tokens"] for r in rows if type(r.get("tokens")) is int]
    tokens = (2*prior + sum(known)) / (2+len(known))
    if complete < len(rows):
        tokens = max(prior, tokens)
    cash = float(tariff(model, int(length), int(max(0, tokens-length)))) if paid else 0
    return dict(role=role, samples=len(labels), observations=len(rows),
                reliability=round(safe, 6), seconds_est=round(delay, 3),
                tokens_est=round(tokens), yuan_est=cash)


def rank(kind, mode, catalog, history, length, remaining, decay=.90, *, local_check=False,
         timings=None, target_seconds=15):
    """Enumerate feasible singletons and same-origin ordered pairs, including host takeover."""
    wt, wd, wc, wf = WEIGHTS[mode]
    recent = sorted((r for r in history if r["kind"] == kind),
                    key=lambda r: r.get("finished", 0), reverse=True)
    age = 0
    weighted = []
    for row in recent:
        weighted.append(dict(row, _weight=decay**age))
        age += int(row["role"] == "worker" and type(row.get("accepted")) is bool)
    writers, reviewers = [], []
    for name, entry in catalog.items():
        paid = name == "beijing"
        for model in entry["models"]:
            if paid and (model not in PAID or tariff(model, 10**6, 10**6) > Decimal(str(remaining))):
                continue
            rows = [r for r in weighted if r["origin"] == entry["origin"] and r["model"] == model]
            if any(r.get("reason") in ("ReadTimeout", "ConnectTimeout", "ConnectionError")
                   and time.time()-r.get("finished", 0) < 300 for r in rows):
                continue
            rows = [r for r in rows if r["kind"] == kind]
            for role, target in (("worker", writers), ("review", reviewers)):
                info = estimate(rows, role, model, paid, length + 600*(role == "review"))
                if timings is None:  # Reproduce the frozen historical policy.
                    cost = wt*info["tokens_est"]/1000 + wd*info["seconds_est"]/30
                else:
                    stats = latency.profile(timings, entry["origin"], model, kind, role)
                    cost = latency.adjust(info, stats, target_seconds, mode)
                    # Prepaid traffic already pays a time penalty. Metered usage is priced below.
                score = cost + wc*info["yuan_est"] + wf*(1-info["reliability"])
                target.append(dict(info, provider=name, model=model, origin=entry["origin"],
                                   score=round(score, 6)))

    def tie(step):
        return (step["provider"] != "school", step["model"] != "deepseek-v4-flash",
                "qwen" not in step["model"].lower(), step["model"])

    options = []
    wants_review = not local_check and (mode == "quality" or
                                        (kind == "complex" and mode == "balanced"))
    for w in writers:
        plans = [[w]]
        if wants_review:
            plans.extend([w, r] for r in reviewers if w["provider"] == r["provider"]
                         and w["model"] != r["model"])
        for steps in plans:
            paid = w["provider"] == "beijing"
            cap = sum((tariff(s["model"], 10**6, 10**6) for s in steps), Decimal(0)) if paid else Decimal(0)
            if cap > Decimal(str(remaining)):
                continue
            # Missing external review consumes scarce host attention.
            score = sum(s["score"] for s in steps) + 2.0*(wants_review and len(steps) == 1)
            key = (paid and mode == "economy", round(score, 6), tuple(map(tie, steps)))
            options.append((key, dict(steps=steps, plan_score=key[1], reserve_cny=str(cap))))
    options.sort(key=lambda item: item[0])
    return [x[1] for x in options]
