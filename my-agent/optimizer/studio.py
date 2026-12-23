"""Build the portable decision console or run one bounded SQL demonstration."""
import argparse
import json
import os
from pathlib import Path
import re

from evals.recourse_sim import WORLDS, simulate
from evals.sql_tasks import TASKS, RULES, fixtures, judge, evaluate
from .recourse import Limits, POLICIES, solve

MODES = {"economy": Limits(floor=".89", price=".25"),
         "balanced": Limits(floor=".9315"), "quality": Limits(floor=".96")}
SCENES = {k: [v] for k, v in WORLDS.items()}
SCENES["robust"] = [WORLDS["base"], WORLDS["stress"]]


def decision(scene, mode):
    """Compare signal-aware policies with an equally constrained static baseline."""
    worlds, limits = SCENES[scene], MODES[mode]
    feasible = []
    for p in POLICIES:
        rows = [simulate(w, p) for w in worlds]
        if all(limits.accepts(o) for o in rows):
            feasible.append(dict(policy=p, cost=max(map(limits.score, rows)),
                                 good=min(o.good for o in rows), risk=max(o.risk for o in rows),
                                 quota=max(o.quota_cap for o in rows),
                                 cash=max(o.cash_cap for o in rows)))
    feasible.sort(key=lambda x: (x["cost"], len(x["policy"]), x["policy"]))
    best = feasible[0] if feasible else None
    if solve(worlds, limits) != (best and best["policy"]):
        raise RuntimeError("simulation disagreement")
    fixed = next((r for r in feasible if r["policy"][0] == r["policy"][-1]), None)
    return dict(best=best, fixed=fixed, count=len(feasible), floor=limits.floor,
                price=limits.price, top=feasible[:4])


def run_sql(task, scene, mode, signal, worker=None, host_sql=None):
    """One selected branch. The host supplies G output, D receives only a fixed task."""
    best = decision(scene, mode)["best"]
    result = dict(task=task, scene=scene, mode=mode, signal=signal, attempts=[],
                  status="unverified", reason="no feasible policy")
    if not best:
        return result
    policy = best["policy"]
    if len(policy) == 2 and signal is None:
        return dict(result, reason="host milestone required")
    model, repair, audit = policy[-1 if signal == "blocked" else 0]
    result.update(model=model, audit=bool(audit), repair=bool(repair))
    public, hidden = fixtures()
    prompt = RULES + "\n" + TASKS[task]
    if task == "H2" and signal == "ready" and len(policy) == 2:
        calendar = ("WITH RECURSIVE days(day) AS (SELECT 1 UNION ALL SELECT day+1 "
                    "FROM days WHERE day<31)")
        if evaluate(calendar + " SELECT day FROM days ORDER BY day", public[0]) != [
                (day,) for day in range(1, 32)]:
            return dict(result, reason="milestone failed")
        prompt += ("\nVerified calendar prefix: " + calendar +
                   "\nContinue with daily net and a rolling window. Return the full query.")
        result["milestone"] = "calendar 1..31 verified"
    if model == "G" and host_sql is None:
        return dict(result, reason="return to host", brief=prompt)
    if model == "D" and worker is None:
        return dict(result, reason="worker disabled", brief=prompt)
    for i in range(1 + repair):
        if model == "G" and i:
            return dict(result, status="fail", reason="host repair required")
        if model == "G":
            sql, tokens = host_sql, None
        else:
            sql, tokens = worker(prompt, i)
        attempt = dict(model=model, tokens=tokens)
        result["attempts"].append(attempt)
        if not sql:
            return dict(result, reason="incomplete candidate")
        sql = sql.strip()
        fence = re.fullmatch(r"```(?:sql|sqlite)?\s*(.*?)\s*```", sql, re.S | re.I)
        sql = fence[1].strip() if fence else sql
        check = judge(task, sql, public)
        attempt["public"] = check
        if check != "pass":
            if i == repair:
                return dict(result, status="fail", reason="public check failed")
            prompt = RULES + "\n" + TASKS[task] + "\nFix this failed query:\n" + sql[:3000]
            continue
        # Always enforce all hidden checks regardless of the hypothetical audit choice.
        attempt["hidden"] = judge(task, sql, hidden)
        if attempt["hidden"] != "pass":
            return dict(result, status="fail", reason="hidden check failed")
        return dict(result, status="pass", reason="16 fixtures passed", sql=sql)


def build(path, receipt=None):
    """Embed only aggregate decisions and optional sanitized run status."""
    data = {s: {m: decision(s, m) for m in MODES} for s in SCENES}
    if receipt:
        data["receipt"] = {k: receipt[k] for k in ("task", "scene", "mode", "status", "reason")}
        data["receipt"]["usage"] = [a["tokens"] for a in receipt["attempts"]]
    template = Path(__file__).with_name("studio.html").read_text(encoding="utf8")
    path.write_text(template.replace("__DATA__", json.dumps(data, default=float)
                                     .replace("<", "\\u003c")), encoding="utf8")


def main():
    """Network is opt-in and restricted to the school endpoint."""
    parser = argparse.ArgumentParser()
    parser.add_argument("--html", type=Path)
    parser.add_argument("--task", choices=TASKS)
    parser.add_argument("--scene", choices=SCENES, default="base")
    parser.add_argument("--mode", choices=MODES, default="balanced")
    parser.add_argument("--signal", choices=["ready", "blocked"])
    src = parser.add_mutually_exclusive_group()
    src.add_argument("--live", action="store_true")
    src.add_argument("--host-sql", type=Path)
    args = parser.parse_args()
    if args.html and args.html.suffix.lower() != ".html":
        parser.error("expected .html output")
    if (args.live or args.host_sql) and not args.task:
        parser.error("--task required")
    receipt = None
    if args.task:
        worker = None
        if args.live:
            from .delegate import dispatch, ROOT, digest
            from uuid import uuid4
            key = os.getenv("SUFE_API_KEY")
            if not key:
                parser.error("missing SUFE_API_KEY")
            job = ROOT / ("studio-" + uuid4().hex)

            def worker(prompt, index):
                folder = job.with_name(job.name + "-" + str(index))
                record = dispatch(folder, prompt, key)
                if "candidate_sha256" not in record:
                    return None, record["tokens"]
                data = (folder / "candidate.txt").read_bytes()
                if digest(data) != record["candidate_sha256"]:
                    return None, record["tokens"]
                return data.decode(), record["tokens"]
        host = args.host_sql.read_text(encoding="utf-8-sig") if args.host_sql else None
        receipt = run_sql(args.task, args.scene, args.mode, args.signal, worker, host)
    if args.html:
        build(args.html, receipt)
    print(json.dumps(receipt or decision(args.scene, args.mode), default=float))


if __name__ == "__main__":
    main()
