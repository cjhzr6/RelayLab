"""S21 paid collection, sealed actions, post-hoc controls and isolated membership batches."""
from decimal import Decimal
from getpass import getpass
from hashlib import sha256
import json
import os
from pathlib import Path
import sys

from optimizer import personal as p, wallet
from optimizer.beijing import catalog
from optimizer.beijing_batch import request, schedule, MODELS, eligible
from .s21_cases import CAL, TEST, FAMILIES, gate
from .paired_host import run

OUT = p.HOME / "s21"
DB = p.HOME / "budget.sqlite"
FAMS = list(FAMILIES)*3


def write(file, value):
    """Never overwrite a published receipt."""
    with file.open("x", encoding="utf8") as f:
        json.dump(value, f)


def read(file):
    return json.loads(file.read_text(encoding="utf8"))


def collect():
    """Run the selected path before controls, no inference using the GPT account here."""
    OUT.mkdir(exist_ok=True, parents=True)
    key = os.getenv("RELAY_BEIJING_KEY") or getpass("Beijing key (hidden): ")
    if not set(MODELS.values()) <= set(catalog(key)):
        raise ValueError("models unavailable")
    if list(OUT.glob("*.pending")):
        raise RuntimeError("pending receipt, no retry")

    def observe(stage, i, arm):
        msg = (CAL if stage == "dev" else TEST)[i]
        digest = p.digest(msg.encode())
        file = OUT / f"{stage}-{i}-{arm}.json"
        if not file.exists():
            paid = sum(Decimal(read(f)["cash"]) for f in OUT.glob("*-*-?.json"))
            if paid >= Decimal("0.5"):
                raise RuntimeError("stop loss")
            pending = file.with_suffix(".pending")
            write(pending, dict(prompt=digest))
            result = request(DB, key, arm, msg)
            result.update(prompt=digest, family=FAMILIES[i%4])
            pending.write_text(json.dumps(result), encoding="utf8")
            pending.rename(file)
            print(stage, i, arm, result["seconds"], result["cash"], flush=True)
        return public(stage, i, arm)

    cal = {a: [] for a in MODELS}
    for i in range(len(CAL)):
        for a in ("QD" if i%2 == 0 else "DQ"):
            cal[a].append(observe("dev", i, a))
    path = schedule(cal, FAMS, lambda i, a: observe("test", i, a))
    ids = [i for i, t in enumerate(path) if not public("test", i, t[-1])["gate"]]
    manifest = dict(trace=path, ids=ids)
    file = OUT / "locked.json"
    if not file.exists():
        write(file, manifest)
    if read(file) != manifest:
        raise ValueError("trace changed")
    for i, t in enumerate(path):
        for a in MODELS:
            if a not in t:
                observe("test", i, a)


def public(stage, i, a):
    """Strip raw answers before policy access."""
    r = read(OUT / f"{stage}-{i}-{a}.json")
    msg = (CAL if stage == "dev" else TEST)[i]
    if r["prompt"] != p.digest(msg.encode()) or r["model"] != MODELS[a]:
        raise ValueError("receipt changed")
    answer = r.pop("answer")
    return dict(r, sha=p.digest(answer.encode()), gate=eligible(r) and gate("cal" if stage=="dev" else "test", i, answer))


def controls(cal, rows):
    """Replay all treatments against the same observations."""
    def solve(**kw):
        return schedule(cal, FAMS, lambda i, a: rows[a][i], **kw)
    plans = dict(online=solve(), frozen=solve(online=False), fifo=solve(priority=False), one=solve(cap=0))
    for a in MODELS:
        for cap in (0, 3, 12):
            plans[f"{a}{cap}"] = solve(first=a, priority=False, cap=cap)
    return plans


def summarize(trace, rows):
    """Report independent deliveries only."""
    items = [rows[a][i] for i, t in enumerate(trace) for a in t]
    final = [rows[t[-1]][i] for i, t in enumerate(trace)]
    return dict(trace=trace, calls=len(items), tokens=sum(r["tokens"] for r in items),
                seconds=round(sum(r["seconds"] for r in items), 3),
                cash=str(sum(Decimal(r["cash"]) for r in items)),
                wins=[i for i, r in enumerate(final) if r["ok"]],
                false_pass=[i for i, r in enumerate(final) if r["gate"] and not r["ok"]],
                ids=[i for i, r in enumerate(final) if not r["gate"]])


def host(role, ids):
    if not ids:
        return dict(wins=[], seconds=0, usage={})
    r = read(OUT / (role+".json"))
    answers = r.pop("answers")
    if sorted(map(int, answers)) != list(ids):
        raise ValueError("batch changed")
    return dict(r, wins=[i for i in ids if all(gate("test", i, answers[str(i)], h) for h in (False, True))])


def final():
    manifest = read(OUT / "locked.json")
    cal = {a: [public("dev", i, a) for i in range(len(CAL))] for a in MODELS}
    rows = {a: [public("test", i, a) for i in range(len(TEST))] for a in MODELS}
    plans = controls(cal, rows)
    if manifest["trace"] != plans["online"]:
        raise ValueError("changed route")
    for a, records in rows.items():
        for i, r in enumerate(records):
            r["ok"] = r["gate"] and gate("test", i, read(OUT/f"test-{i}-{a}.json")["answer"], True)
    scores = {k: summarize(t, rows) for k, t in plans.items()}
    if manifest["ids"] != scores["online"]["ids"]:
        raise ValueError("changed rescue list")
    return dict(cal=cal, rows=rows, scores=scores, direct=host("direct", range(12)),
                rescue=host("rescue", manifest["ids"]))


if __name__ == "__main__":
    if sys.argv[1:] == ["--paid"]:
        collect()
    elif sys.argv[1:] == ["--direct"]:
        run("direct", specs=TEST, out=OUT)
    elif sys.argv[1:] == ["--rescue"]:
        run("rescue", read(OUT/"locked.json")["ids"], specs=TEST, out=OUT)
    else:
        print(json.dumps(final(), indent=2))
