"""Seed-paired synthetic stream. Only the chosen arm receives a label."""
import json
import random
from collections import Counter
from statistics import mean

from optimizer.personal import choose
from optimizer.portfolio import PAID, tariff

A, B, C = "deepseek-v4-flash", "qwen3.8-27b", PAID[0]
CATALOG = {"school": dict(origin="school", models=[A, B]),
           "beijing": dict(origin="beijing", models=[C])}
KINDS = {"text": "summarize", "code": "python function"}


def trial(seed, strategy, change):
    """Artificial specialization flips midway. These are not measurements of the named models."""
    rng = random.Random(seed)
    history, usage = [], Counter()
    for t in range(120):
        kind = rng.choice(list(KINDS))
        # Counterfactuals exist only in this simulator and never enter the routing state.
        favours_a = (kind == "text") != (change and t >= 60)
        rates = {A: .94 if favours_a else .58, B: .58 if favours_a else .94, C: .86}
        outcomes = {m: rng.random() < rate for m, rate in rates.items()}
        durations = {A: 18, B: 18, C: 4}
        if strategy in ("adaptive", "frozen", "window"):
            plan = choose(KINDS[kind], "balanced", CATALOG,
                          history if strategy != "frozen" else [], 20-usage["cash"],
                          decay=1 if strategy == "window" else .90)
            if not plan["steps"]:
                usage["host"] += 1
                continue
            model = plan["steps"][0]["model"]
        else:
            model = strategy
        ok = outcomes[model]
        usage["accepted"] += int(ok)
        usage["seconds"] += durations[model]
        usage["paid_calls"] += int(model == C)
        usage["cash"] += float(tariff(C, 200, 400)) if model == C else 0
        history.append(dict(origin="beijing" if model == C else "school", role="worker",
                            kind=kind, accepted=ok, model=model, tokens=600, finished=t,
                            seconds=durations[model], candidate_sha256="simulated"))
    return usage


def report():
    """Report mean counts per 120 tasks with identical streams across policy arms."""
    out = {}
    for change in (False, True):
        group = out["shift" if change else "stable"] = {}
        for name, strategy in [("fixed_A", A), ("fixed_B", B), ("fixed_C", C),
                               ("frozen", "frozen"), ("window", "window"), ("adaptive", "adaptive")]:
            rows = [trial(seed, strategy, change) for seed in range(20, 40)]
            group[name] = {k: round(mean(r[k] for r in rows), 6)
                           for k in ("accepted", "host", "cash", "paid_calls", "seconds")}
    return out


if __name__ == "__main__":
    print(json.dumps(report(), indent=2))
