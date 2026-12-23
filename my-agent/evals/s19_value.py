"""Offline S19 audit. No external calls. Freeze trial parameters before execution."""
import json
from pathlib import Path
from random import Random
from itertools import product
from math import prod
import sys

ROOT = Path(__file__).resolve().parents[2]
SKILL = ROOT / ".agents/skills/frugalagent-router"
sys.path.insert(0, str(SKILL / "scripts"))
from relay_policy import Router


def replay():
    """S18 post-hoc transfer, dev stats only. No borrowing GPT outputs for new subsets."""
    d = json.loads((ROOT / "docs/s18-results.json").read_text(encoding="utf8"))
    cal = d["cal"]
    models = {}
    for a, b in ("QD", "DQ"):
        stats = {}
        for family in ("sql", "test"):
            first = [x["gate"] for x in cal[a] if x["family"] == family]
            repair = [x["gate"] for x, y in zip(cal[a], cal[b]) if x["family"] == family
                      and not y["gate"] and y["finish"] == "stop" and y["seconds"] <= 25]
            stats[family] = dict(first=[sum(first), len(first)], after={b: [sum(repair), len(repair)]})
        models[a] = dict(stats=stats, cap=int(a == "Q"), cash=int(a == "Q"),
                         seconds=sum(r["seconds"] for r in cal[a])/len(cal[a]))
    # Here a money unit is one full Q call reservation, with a cap of 12 such calls.
    tasks = [dict(id=str(i), family="sql" if i < 8 else "test", allow=["D", "Q"],
                  host=2, verified=True) for i in range(12)]
    result = {}
    for setup in (0, 8, "worst"):
        engine = Router(dict(setup=8 if setup == "worst" else setup, tasks=tasks, calls=15,
                             dependence="worst" if setup == "worst" else "observed",
                             aligned=True, budget=12, models=models,
                             cash_weight=.03, time_weight=.02))
        report = engine.execute(lambda key, a: d["rows"][a][int(key)]["gate"])
        used = [d["rows"][e["model"]][int(e["task"])] for e in report["events"]]
        result[setup] = dict(independent=sum(r["ok"] for r in used), host=report["host"],
                             trace=[e["task"]+e["model"] for e in report["events"]],
                             seconds=round(sum(r["seconds"] for r in used), 2),
                             cash=round(sum(float(r["cash"]) for r in used), 8))
    return result


def synthetic(correlated=False, exact=False):
    """Keep first marginals unchanged. Vary only dependence within each task."""
    rng = Random(1919)
    if exact:
        probs = [.7, 0, .1, .2] if correlated else [.56, .14, .24, .06]
        atoms = list(zip([(0, 0), (0, 1), (1, 0), (1, 1)], probs))
        worlds = [([v for v, _ in w], prod(p for _, p in w)) for w in product(atoms, repeat=4)]
    else:
        worlds = [([(rng.random(), rng.random()) for _ in range(4)], 1/5000) for _ in range(5000)]
        if correlated:
            worlds = [([(x, x) for x, _ in world], weight) for world, weight in worlds]
    models = {}
    for a, b, first, cost in [("A", "B", [6, 8], .15), ("B", "A", [7, 8], .85)]:
        models[a] = dict(cap=0, cash=0, seconds=cost,
                         stats={"x": dict(first=first, after={b: first.copy()})})
    tasks = [dict(id=str(i), family="x", verified=True, allow=["A","B"], host=1) for i in range(4)]
    spec = dict(setup=8, calls=6, budget=0, models=models, tasks=tasks, cash_weight=0, time_weight=1)
    out = {}
    for strategy in ("full", "worst", "ignore_setup", "fixed_AB", "fixed_BA"):
        policy = Router(dict(spec, setup=0 if strategy == "ignore_setup" else 8,
                             aligned=True, dependence="worst" if strategy == "worst" else "observed"))
        total = batches = calls = 0
        for world, weight in worlds:
            def invoke(task, a):
                i = int(task)
                p = {"A": .7, "B": .8}[a]
                return world[i][int(a == "B")] < p

            if strategy.startswith("fixed"):
                a, b = strategy[-2:]
                failed = [t["id"] for t in tasks if not invoke(t["id"], a)]
                arms = [a]*4+[b]*min(2, len(failed))
                missing = len(failed)-sum(invoke(key, b) for key in failed[:2])
            else:
                r = policy.execute(invoke)
                arms = [e["model"] for e in r["events"]]
                missing = len(r["host"])
            total += weight*(8*bool(missing)+missing+sum(models[a]["seconds"] for a in arms))
            batches += weight*bool(missing)
            calls += weight*len(arms)
        out[strategy] = dict(mean_loss=round(total, 7), batch_rate=round(batches, 7),
                             mean_calls=round(calls, 7))
        if strategy in ("full", "worst"):
            out[strategy]["bellman_loss"] = round(policy.value(*policy.start)[0], 6)
    return out


if __name__ == "__main__":
    print(json.dumps(dict(s18=replay(), synthetic=synthetic(), correlated=synthetic(True),
                          exact=synthetic(False, True), exact_nested=synthetic(True, True)), indent=2))
