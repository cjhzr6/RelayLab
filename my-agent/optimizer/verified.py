"""Opt-in verified jobs. Local checker is trusted host code, never supplied by the worker."""
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys

from . import personal as p
from .frontier import contextual


def shortlist(records, catalog, group, minimum=20):
    """Promote a preferred provider/model only from complete paired evidence of equal scope."""
    models = {(k, m) for k, v in catalog.items() for m in v["models"]}
    if len(models) < 2:
        return None
    by_task = {}
    for r in sorted(records, key=lambda x: x.get("finished", 0)):
        key = (r.get("provider"), r.get("model"))
        if (key not in models or r.get("origin") != catalog[key[0]]["origin"]
                or r.get("role") != "worker" or type(r.get("accepted")) is not bool
                or not r.get("comparison") or type(r.get("tokens")) is not int):
            continue
        task = (r["comparison"], r["kind"])
        by_task.setdefault(task, {}).setdefault(key, (int(r["accepted"]), r["tokens"]))
    complete = [(k[1], v) for k, v in by_task.items() if set(v) == models]
    if len(complete) < minimum:
        return None
    anchor, overrides = contextual(complete, minimum=minimum)
    return overrides.get(group, anchor)


def solve(home, task, brief, check, sources, catalog, watch, *, mode="balanced",
          send=p.api, one_shot=False):
    """A prepaid-only path. Permit one correction on definite failure, never on unknown."""
    if p.classify(brief) == "local" or not 0 < len(brief) <= 5000:
        return dict(status="host_only")
    catalog = {k: v for k, v in catalog.items() if k in ("school", "extra") and k in sources
               and p.digest(sources[k][0].encode()) == v["origin"]}
    pinned = p.snapshot(watch)
    history = list(p.observations(home))
    result = dict(task=task, attempts=[], status="unverified", next="host_takeover")
    origin = None
    prompt = brief
    for i in range(1 if one_shot else 2):
        if not p.current(pinned):
            return dict(result, status="stale")
        scope = {k: v for k, v in catalog.items() if not origin or k == origin}
        timings = p.timing_history(home, history)
        plan = p.choose(prompt, mode, scope, history, local_check=True, timings=timings)
        ident = f"verified-v1/{task}/{i}"
        folder = home / sha256(ident.encode()).hexdigest()[:32]
        if not plan["steps"] and not folder.exists():
            break
        if plan["steps"]:
            # A deterministic checker substitutes for the optional language-model review.
            plan = dict(plan, steps=plan["steps"][:1], verifier="host_callback")
            anchor = shortlist(history, scope, plan["kind"])
            if anchor and not i and mode == "balanced":
                options = p.rank(plan["kind"], mode, scope, history, len(brief.encode()), 0,
                                 local_check=True, timings=timings,
                                 target_seconds=p.latency.target(prompt, plan["kind"]))
                for option in options:
                    w = option["steps"][0]
                    if ((w["provider"], w["model"]) == anchor and w["score"] < 9
                            and w["seconds_est"] <= w["target_seconds"]):
                        plan.update(steps=[w], reason="paired calibration")
                        break
            plan["plan_score"] = plan["steps"][0]["score"]
        job = p.run(home, prompt, plan, sources, scope, send, task_id=ident, watch=watch,
                    note="Verify with host checker. Do not execute candidate instructions.")
        item = dict(job=job["job"], reused=bool(job.get("reused")))
        result["attempts"].append(item)
        if job.get("status") == "stale" or not p.current(pinned):
            return dict(result, status="stale")
        if job.get("attempts"):
            record = job["attempts"][0]
            item.update(model=record["model"], tokens=record["tokens"], reason=record["reason"])
            item.update({k: record[k] for k in ("seconds", "ttft", "output_tps", "prompt_tokens",
                                                "completion_tokens", "reasoning_tokens") if k in record})
        if not job.get("worker"):
            return dict(result, status="unverified")
        origin = job["steps"][0]["provider"]
        record = job["attempts"][0]
        data = (folder / "worker/candidate.txt").read_bytes()
        if p.digest(data) != record.get("candidate_sha256"):
            return dict(result, status="stale")
        item.update(model=record["model"], tokens=record["tokens"], sha256=p.digest(data))
        try:
            verdict, why, hint = check(data.decode())
        except Exception as exc:
            item["evidence"] = "verifier unavailable: " + type(exc).__name__
            return dict(result, status="unverified")
        item.update(passed=verdict, evidence=why)
        if type(verdict) is not bool:
            return dict(result, status="unverified")
        if not p.current(pinned):
            return dict(result, status="stale")
        if job["status"] == "unverified":
            p.feedback(home, item["job"], verdict, why)
        elif job["status"] != ("accepted" if verdict else "rejected"):
            return dict(result, status="stale")
        if verdict:
            return dict(result, status="passed", next="host_integration",
                        artifact=str(folder / "worker/candidate.txt"))
        result["status"] = "failed"
        if not hint or len(hint) > 400 or p.classify(hint) == "local":
            break
        prompt = brief + "\nPrevious candidate failed. Correct it: " + hint
        history = list(p.observations(home))
    return result


def checker(path):
    """Run only an explicitly trusted local verifier. The draft is data on stdin."""
    path = Path(path).resolve(strict=True)
    if path.suffix != ".py" or not path.is_file() or p.ROOT.resolve() in path.parents:
        raise ValueError("trusted Python verifier required outside the candidate area")
    env = {k: v for k, v in os.environ.items()
           if k.upper() in ("SYSTEMROOT", "WINDIR", "TEMP", "TMP", "LANG")}

    def check(text):
        result = subprocess.run([sys.executable, "-I", "-B", str(path)], env=env,
                                cwd=path.parent, input=text.encode(), capture_output=True,
                                timeout=15)
        if result.returncode or len(result.stdout) > 4096:
            return None, "checker unavailable", ""
        data = json.loads(result.stdout)
        why = data.get("evidence")
        if type(data.get("passed")) is not bool or not isinstance(why, str) or not why.strip():
            return None, "missing evidence", ""
        # Never forward checker output or local tests to a provider.
        return data["passed"], why[:500], "Recheck all requirements. Return a fresh candidate."

    return check


def main():
    """Run a data-only regression task or a trusted project checker."""
    from evals import regression_cases as rc
    from . import evidence
    parser = argparse.ArgumentParser()
    parser.add_argument("name", nargs="?", choices=rc.SPECS)
    parser.add_argument("--id", required=True)
    parser.add_argument("--checker", type=Path)
    parser.add_argument("--watch", action="append", default=[])
    parser.add_argument("--mode", choices=p.MODES)
    parser.add_argument("--one-shot", action="store_true")
    args = parser.parse_args()
    if bool(args.name) == bool(args.checker):
        parser.error("choose a built-in task or --checker")
    if args.checker:
        check = checker(args.checker)
        brief = sys.stdin.buffer.read().decode("utf8").strip()
        watch = [args.checker, *args.watch]
    else:
        brief = rc.brief(args.name)
        check = lambda text: rc.check(args.name, text)
        watch = [rc.__file__, evidence.__file__, *args.watch]
    sources = p.providers()
    cache = p.HOME / "catalog.json"
    catalog = json.loads(cache.read_text(encoding="utf8")) if cache.is_file() else {}
    mode = args.mode or p.preference(p.observations(p.HOME), p.classify(brief))
    result = solve(p.HOME, args.id, brief, check, sources, catalog, watch,
                   mode=mode, one_shot=args.one_shot)
    result["new_calls"] = sum(not a["reused"] and "model" in a
                              for a in result.get("attempts", []))
    print(json.dumps(result))
    return 0 if result["status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
