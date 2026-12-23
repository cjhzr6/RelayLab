"""Exact offline forward simulation, independent of backward policy scoring."""
from dataclasses import replace
from decimal import Decimal as D
import json

from optimizer.recourse import Limits, Outcome, POLICIES, World, evaluate, solve


def paths(w, policy):
    """Enumerate observable milestones and latent execution/test events separately."""
    if len(policy) == 1:
        roots = [(D(1), policy[0], (w.direct, w.strong), 0)]
    else:
        roots = [(w.ready, policy[0], (w.easy, w.keep_ready), 1),
                 (1 - w.ready, policy[1], (w.blocked, w.keep_blocked), 1)]
    for weight, (model, retry, audit), rates, probe in roots:
        cheap = model == "D"
        cash = 1 + probe * w.transfer if cheap else D(0)
        quota = D(probe if cheap else 4)
        active = weight
        for attempt in range(1 + retry):
            if attempt:
                cash += int(cheap)
                quota += 0 if cheap else 2
                p = w.repair_d if cheap else w.repair_g
            else:
                p = rates[0 if cheap else 1]
            duration = cash + quota
            for truth, mass in ((True, active*p), (False, active*(1-p))):
                caught = 0 if truth else mass*w.detect
                if not truth:
                    active = caught
                    if attempt == retry:
                        yield caught, "blocked", cash, quota, duration
                rejected = (mass - caught) * audit * (
                    w.audit_reject_good if truth else w.audit_detect)
                yield rejected, "blocked", cash, quota, duration + 2*audit
                yield mass-caught-rejected, "good" if truth else "bad", cash, quota, duration + 2*audit


def simulate(w, policy):
    """Sum all leaves, including failed attempts and audit false positives."""
    rows = list(paths(w, policy))
    assert sum(r[0] for r in rows) == 1
    assert all(r[0] >= 0 for r in rows)
    return Outcome(*(sum(r[0] for r in rows if r[1] == label) for label in ("good", "bad")),
                   *(sum(r[0]*r[k] for r in rows) for k in (2, 3, 4)),
                   *(max(r[k] for r in rows) for k in (2, 3)))


BASE = World()
STRESS = replace(BASE, easy=".75", detect=".55", repair_d=".35")
WORLDS = dict(base=BASE, stress=STRESS, simple=replace(BASE, direct=".95"),
              long_context=replace(BASE, transfer="2"),
              blind_spot=replace(BASE, detect=".4", audit_detect=".4", strong=".8",
                                 keep_ready=".85", keep_blocked=".68"))


def report():
    """Freeze the chosen policy before testing out-of-design scenarios."""
    limits = Limits()
    comparisons = {
        "fixed_D": [p for p in POLICIES if len(p) == 1 and p[0][0] == "D"],
        "fixed_G": [p for p in POLICIES if len(p) == 1 and p[0][0] == "G"],
        "always_delegate": [p for p in POLICIES if len(p) == 2 and p[0] == p[1] and p[0][0] == "D"],
        "no_signal": [p for p in POLICIES if p[0] == p[-1]],
        "adaptive": POLICIES,
        "robust": POLICIES,
    }
    result = {}
    for name, candidates in comparisons.items():
        training = [BASE, STRESS] if name == "robust" else [BASE]
        chosen = solve(training, limits, candidates)
        # For infeasible baselines expose their best correct delivery for diagnosis only.
        fallback = max(candidates, key=lambda x: evaluate(BASE, x).good) if not chosen else None
        row = dict(selected=chosen, infeasible_example=fallback)
        for label, w in WORLDS.items():
            o = simulate(w, chosen or fallback)
            row[label] = dict(vars(o), risk=o.risk, score=limits.score(o), feasible=limits.accepts(o))
        result[name] = row
    result["reoptimize"] = {k: solve([w], limits) for k, w in WORLDS.items()}
    result["quota_price"] = {v: solve([BASE], replace(limits, price=v))
                             for v in ("0", ".25", ".5", "1", "2")}
    result["quality_sweep"] = {}
    for floor in (".89", ".92", ".9315", ".94", ".96"):
        target = replace(limits, floor=floor)
        pair = {}
        for name in ("no_signal", "adaptive"):
            policy = solve([BASE], target, comparisons[name])
            pair[name] = None
            if policy:
                o = simulate(BASE, policy)
                pair[name] = dict(policy=policy, good=o.good, risk=o.risk, score=target.score(o))
        result["quality_sweep"][floor] = pair
    result["inputs"] = dict(limits=vars(limits), worlds={k: vars(w) for k, w in WORLDS.items()})
    return result


if __name__ == "__main__":
    print(json.dumps(report(), default=str, indent=2))
