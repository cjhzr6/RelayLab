"""Reproducible selection and paired replay. Live GPT rescue requires an explicit flag."""
import json
import sys
from pathlib import Path

from optimizer.coverage import eligible, fit, route
from .s18_collect import OUT, CAL, path, p
from .s18_cases import TASKS, passed
from .paired_collect import read
from .paired_cases import check
from .paired_stress import passes
from .paired_host import run


def load(file):
    """Read a private receipt."""
    return json.loads(file.read_text(encoding="utf8"))


def cell(stage, arm, i):
    """Remove model text, check identity, and calculate the public signal only."""
    dev = stage == "cal"
    row = read(f"{i}-0Q") if dev and arm == "Q" else load(path(stage, arm, i))
    task = (CAL if dev else TASKS)[i]
    if row["prompt"] != p.digest(task.encode()) or not row["seconds"]:
        raise ValueError(f"incomplete or changed: {stage} {arm} {i}")
    ans = row.pop("answer")
    row.setdefault("cash", "0")
    row.setdefault("finish", "unknown")
    family = "sql" if i < (6 if dev else 8) else "test"
    if dev:
        good = check(i, ans) == "pass" and passes(i, ans, 1000, 4)
        if family == "test":
            good = good and check(i, ans, True) == "pass"
    else:
        good = passed(i, ans)
    return dict(row, family=family, sha=p.digest(ans.encode()), gate=bool(good and eligible(row)))


def screen():
    """Only old tasks can select the arms."""
    cal = {a: [cell("cal", a, i) for i in range(8)] for a in "DVLQ"}
    pairs = fit(cal)
    return dict(cal=cal, pairs=pairs, selected=next(r["order"] for r in pairs if "Q" in r["order"]))


def paths(cal, rows, pair):
    """Use the selected public results only. No final labels."""
    cases = [(("sql" if i < 8 else "test"), lambda a, j=i: rows[a][j]) for i in range(12)]
    result = {"single-"+a: [[a] for _ in cases] for a in rows}
    for order in [pair, pair[::-1]]:
        for cap in (3, 12):
            result[f"{order}-{cap}"] = route(cal, cases, order, adaptive=False, priority=False, limit=cap)
    for key, args in [("online", {}), ("frozen", dict(update=False)), ("fifo", dict(priority=False)),
                      ("one", dict(limit=0)), ("uncapped", dict(limit=12))]:
        result[key] = route(cal, cases, pair, **args)
    return result


def summarize(rows, trace):
    """Charge every used observation, including timeouts."""
    used = [rows[a][i] for i, step in enumerate(trace) for a in step]
    ids = [i for i, step in enumerate(trace) if not rows[step[-1]][i]["gate"]]
    return dict(trace=["".join(t) for t in trace], escalate=ids, calls=len(used),
                seconds=round(sum(x["seconds"] for x in used), 2),
                tokens=sum(x["tokens"] or 0 for x in used),
                unknown=sum(x["tokens"] is None for x in used),
                cash=round(sum(float(x["cash"]) for x in used), 8))


def plan():
    """Freeze before final scoring."""
    data = screen()
    pair = data["selected"]
    rows = {a: [cell("test", a, i) for i in range(12)] for a in sorted(set(pair+"D"))}
    policies = {k: summarize(rows, v) for k, v in paths(data["cal"], rows, pair).items()}
    return dict(data, rows=rows, policies=policies)


def host(role, ids):
    """Never attribute tokens from one subset to another."""
    if not ids:
        return dict(wins=[], seconds=0, usage={})
    data = load(OUT / (role+".json"))
    ans = data.pop("answers")
    if sorted(map(int, ans)) != list(ids):
        raise ValueError("different rescue set")
    data["wins"] = [i for i in ids if passed(i, ans[str(i)]) and passed(i, ans[str(i)], True)]
    return data


def final():
    """Apply hidden validators after action selection and batch scheduling."""
    data = plan()
    if load(OUT / "actions.json") != data:
        raise ValueError("changed after freeze")
    for a, arm in data["rows"].items():
        for i, row in enumerate(arm):
            row["ok"] = row["gate"] and passed(i, load(path("test", a, i))["answer"], True)
    for pol in data["policies"].values():
        pol["independent"] = [i for i, t in enumerate(pol["trace"]) if data["rows"][t[-1]][i]["ok"]]
        pol["false_pass"] = sorted(set(range(12))-set(pol["independent"])-set(pol["escalate"]))
    ids = data["policies"]["online"]["escalate"]
    data["rescue"] = host("rescue", ids)
    data["direct"] = host("direct", range(12))
    return data


if __name__ == "__main__":
    if sys.argv[1:] == ["screen"]:
        data = screen()
        print(data["pairs"])
    elif sys.argv[1:] == ["freeze"]:
        data = plan()
        with (OUT / "actions.json").open("x", encoding="utf8") as f:
            json.dump(data, f)
        print(data["policies"]["online"])
    elif sys.argv[1:] == ["--live-rescue"]:
        data = load(OUT / "actions.json")
        if data != plan():
            raise ValueError("stale plan")
        run("rescue", data["policies"]["online"]["escalate"], specs=TASKS, out=OUT)
    else:
        print(json.dumps(final(), indent=2))
