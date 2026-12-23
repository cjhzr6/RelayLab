"""Offline S17 paired replay. No network, no holdout feedback to policy."""
from decimal import Decimal
import json

from optimizer import personal as p
from .paired_cases import TASKS, check
from .paired_collect import read, MODELS, OUT


def select(task, history, remaining):
    """Invoke the existing production rule, using only observed public outcomes."""
    catalog = {key: dict(origin=p.digest(url.encode()), models=[MODELS[a]])
               for key, url, a in [("school", p.SCHOOL, "D"), ("beijing", p.BEIJING, "Q")]}
    plan = p.choose(task, "balanced", catalog, history, remaining, local_check=True)
    if not plan["steps"]:
        return None
    return "D" if plan["steps"][0]["provider"] == "school" else "Q"


def schedule(rows, base, guided, repair, *, order=None):
    """Produce a trace before seeing any hidden labels."""
    history, trace = [], []
    remaining = Decimal("12.9559678")
    for i in range(len(TASKS)) if order is None else order:
        task = TASKS[i]
        a = select(task, history, remaining) if base == "auto" else base
        if not a:
            trace.append([])
            continue
        key = f"{i}-{guided}"
        path = [key+a]
        row = rows[path[0]]
        status = row["public"]
        obs = dict(kind=p.classify(task), finished=len(trace), role="worker", model=MODELS[a],
                   origin=p.digest((p.SCHOOL if a == "D" else p.BEIJING).encode()),
                   tokens=row["tokens"], seconds=row["seconds"])
        if status != "missing":
            obs.update(accepted=status == "pass", candidate_sha256=row["sha"])
        history.append(obs)
        if repair != "none" and status not in ("pass", "missing"):
            b = a if repair == "same" else ("Q" if a == "D" else "D")
            path.append(key+b+status)
        remaining -= sum(Decimal(rows[k]["cash"]) for k in path)
        trace.append(path)
    return trace


def metrics(rows, paths, batch=None):
    """Score the last delivered answer, charging every underlying call."""
    used = [rows[k] for path in paths for k in path]
    wins = [i for i, path in enumerate(paths) if path and rows[path[-1]]["ok"]]
    return dict(wins=wins, count=len(wins), calls=len(used),
                tokens=sum(r["tokens"] or 0 for r in used),
                unknown=sum(r["tokens"] is None for r in used),
                cash=str(sum(Decimal(r["cash"]) for r in used)),
                seconds=round(sum(r["seconds"] for r in used)+(batch or {}).get("seconds", 0), 2),
                trace=paths)


def audit(i, name):
    """Strip contents from the export. Preserve response fingerprints."""
    row = read(name)
    answer = row.pop("answer")
    if answer and check(i, answer) != row["public"]:
        raise ValueError("public outcome changed")
    return dict(row, sha=p.digest(answer.encode()),
                ok=row["public"] == "pass" and check(i, answer, True) == "pass")


def compare(rows, hint):
    """Cross all predefined treatment factors."""
    return {f"{g}-{base}-{retry}": metrics(rows, schedule(rows, base, g, retry), hint if g else None)
            for g in (0, 1) for base in ("D", "Q", "auto") for retry in ("none", "same", "switch")}


def escalations():
    """Send only unresolved task IDs to the isolated host, never worker text."""
    ids = []
    for i in range(len(TASKS)):
        key = f"{i}-0"
        status = read(key+"D")["public"]
        if status not in ("missing", "pass"):
            status = read(key+"Q"+status)["public"]
        if status != "pass":
            ids.append(i)
    return ids


def extension(rows):
    """Charge the entire host turn and replace only public failures."""
    ids = escalations()
    host = read("rescue") if ids else {}
    answers = host.pop("answers", {})
    assert sorted(map(int, answers)) == ids
    paths = schedule(rows, "D", 0, "switch")
    scores = metrics(rows, paths, host)
    host_wins = [i for i in ids if all(check(i, answers[str(i)], h) == "pass" for h in (False, True))]
    wins = sorted(scores["wins"] + host_wins)
    return dict(scores, escalated=ids, host=host, host_wins=host_wins, wins=wins, count=len(wins))


def report():
    """Build a sanitized report from local receipts."""
    rows = {}
    for i in range(len(TASKS)):
        for g in (0, 1):
            prefix = f"{i}-{g}"
            for a in MODELS:
                rows[prefix+a] = audit(i, prefix+a)
            for reason in {rows[prefix+a]["public"] for a in MODELS} - {"pass", "missing"}:
                for a in MODELS:
                    name = prefix+a+reason
                    rows[name] = audit(i, name)
    direct, hint = read("direct"), read("hint")
    answers = direct.pop("answers")
    hint.pop("answers")
    direct["wins"] = [i for i in range(len(TASKS))
                      if all(check(i, answers[str(i)], h) == "pass" for h in (False, True))]
    stopped = {}
    for file in sorted(OUT.glob("[0-7]-?Q.json")):
        row = json.loads(file.read_text(encoding="utf8"))
        ans = row.pop("answer")
        i = int(file.name[0])
        stopped[file.stem] = dict(row, sha=p.digest(ans.encode()),
                                  ok=row["public"] == "pass" and check(i, ans, True) == "pass")
    return dict(direct=direct, hint=hint, receipts=rows, policies=compare(rows, hint),
                stopped=stopped, extension=extension(rows))


if __name__ == "__main__":
    print(json.dumps(report(), indent=2, sort_keys=True))
