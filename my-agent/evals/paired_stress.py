"""Post-S17 diagnostic. Fresh randomized public probes and independent stress set."""
import json
import random
import sys

from .paired_cases import TASKS, oracle, evaluate, check, re, sqlite3
from .paired_collect import read
from .paired_score import metrics, audit
from .paired_host import run


def probe(seed):
    """Sample heterogeneous event streams, including empty accounts."""
    rng = random.Random(seed)
    return dict(users=[1, 2, 3, 4, 5], orders=[
        [k, rng.randint(1, 4), rng.randint(1, 12), rng.choice([0, 10, 500, 750, 1500]),
         rng.choice(["paid", "paid", "refund", "pending"])] for k in range(1, 41)])


def passes(i, answer, start, count):
    """No original hidden cases influence the route."""
    if i >= 6:
        return True
    sql = re.sub(r"^\x60{3}(?:sql|json)?\s*|\x60{3}$", "", answer.strip(), flags=re.I).strip()
    try:
        for seed in range(start, start+count):
            data = probe(seed)
            if evaluate(sql, data) != oracle(i, data):
                return False
        return True
    except (sqlite3.Error, ValueError, OverflowError):
        return False


def route():
    """Static D-Q-GPT cascade with a stronger gate. No learning or oracle."""
    paths, ids = [], []
    for i in range(len(TASKS)):
        paths.append([])
        for a in "DQ":
            name = f"{i}-0{a}"
            row = read(name)
            paths[-1].append(name)
            if row["public"] == "missing":
                ids.append(i)
                break
            if row["public"] == "pass" and passes(i, row["answer"], 1000, 4):
                break
        else:
            ids.append(i)
    return paths, ids


def score():
    """Include fresh stress results for all fixed baselines."""
    paths, ids = route()
    host = read("stress") if ids else {}
    answers = host.pop("answers", {})
    assert set(answers) == set(map(str, ids))
    direct = read("direct")["answers"]
    rows = {f"{i}-0{a}": audit(i, f"{i}-0{a}") for i in range(8) for a in "DQ"}
    results = {}
    for a in ["D", "Q", "GPT", "cascade"]:
        wins = []
        for i in range(8):
            if a == "GPT":
                answer = direct[str(i)]
            elif a == "cascade":
                answer = answers[str(i)] if i in ids else read(paths[i][-1])["answer"]
            else:
                answer = read(f"{i}-0{a}")["answer"]
            if (all(check(i, answer, h) == "pass" for h in (False, True))
                    and passes(i, answer, 1000, 4) and passes(i, answer, 2000, 128)):
                wins.append(i)
        results[a] = wins
    cost = metrics(rows, paths, host)
    return dict(cost={k: v for k, v in cost.items() if k not in ("wins", "count")},
                escalated=ids, host=host, wins=results)


if __name__ == "__main__":
    if sys.argv[1:] == ["--live-host"]:
        run("stress", route()[1])
    else:
        print(json.dumps(score(), indent=2))
