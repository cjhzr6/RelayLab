"""SWE-bench Verified frozen replay. Only numeric public metadata, no submitted code."""
import argparse
import gzip
from collections import Counter
from hashlib import sha256
import json
from math import log, sqrt
from pathlib import Path
from random import Random
from statistics import mean
from urllib.request import urlopen

from optimizer.frontier import contextual, paired_bound

REV = "40f164d5b8f1d249bf95a6df8b74b577fd8e519d"
MODELS = ["deepseek-3-2-high","gpt-5-2-high","gpt-5-mini","minimax-2-5-high","glm-5-high","kimi-k2-5-high","gemini-3-flash-high","claude-4-5-sonnet-high"]
DIGEST = "3629752bb7c3ce2e8059b7e0834571d41fd8d07d0ab21629e94e3f6111c5150d"
FOLDER = Path(__file__).resolve().parents[1] / ".delegations" / "swe16"
MULTI = ["deepseek-3-2", "gpt-5-2-high", "gpt-5-mini", "minimax-2-5", "glm-5",
         "kimi-k2-5", "gemini-3-flash", "claude-4-5-sonnet"]
MULTI_DIGEST = "b1bf5da358c79739d69131982b97d480ff92cd4c5e1be7d7adc6392d682a6cbe"


def validate(rows):
    """Reject missing, reordered model columns or changed records."""
    payload = json.dumps(sorted(rows), separators=(",", ":")).encode()
    if sha256(payload).hexdigest() != DIGEST:
        raise ValueError("unexpected benchmark snapshot")
    return sorted(rows, key=lambda r: sha256(("relay16/"+r[0]).encode()).digest())


def download(multilingual=False):
    """Fetch only per-instance aggregate outcomes from the pinned GitHub revision."""
    series = []
    for model in (MULTI if multilingual else MODELS):
        prefix = "verified/20260217_mini-v2.0.0_"
        if multilingual:
            day = "16" if model == "minimax-2-5" else "13"
            prefix = f"multilingual/202602{day}_mini-v2.0.0a0_"
        url = (f"https://raw.githubusercontent.com/SWE-bench/experiments/{REV}/"
               f"evaluation/{prefix}{model}/per_instance_details.json")
        with urlopen(url, timeout=30) as response:
            series.append(json.load(response))
    keys = sorted(set().union(*(s.keys() for s in series)))
    rows = [[key, *[[int(s[key]["resolved"]), s[key]["cost"], s[key]["api_calls"]]
                    if key in s else None for s in series]] for key in keys]
    if multilingual:
        external(rows, MODELS[3])
    else:
        validate(rows)
    FOLDER.mkdir(exist_ok=True, parents=True)
    for i in range((len(rows)+99)//100):
        name = ("m" if multilingual else "") + str(i)
        (FOLDER / f"{name}.json").write_text(json.dumps(rows[100*i:100*i+100]), encoding="utf8")


def external(rows, anchor):
    """Apply the already selected model family without refitting to Multilingual."""
    if sha256(json.dumps(rows, separators=(",", ":")).encode()).hexdigest() != MULTI_DIGEST:
        raise ValueError("unexpected multilingual snapshot")
    common = [r[1:] for r in rows if None not in r]
    frozen = MODELS.index(anchor)
    results = {}
    for i, model in enumerate(MULTI):
        delta = [r[frozen][0] - r[i][0] for r in common]
        results[model] = dict(solved=sum(r[i][0] for r in common),
                              usd=round(sum(r[i][1] for r in common), 6),
                              wins=delta.count(1), losses=delta.count(-1),
                              interval95=[round(paired_bound(delta, z), 6) for z in (1.96, -1.96)])
    return dict(anchor=MULTI[frozen], n=len(common), omitted=[r[0] for r in rows if None in r],
                test=results, sha256=MULTI_DIGEST)


def stream(method, records, seed=16):
    """No calibration. Only the selected outcome is observed. Cost penalty 0.15 per USD."""
    rng = Random(seed)
    stats, chosen = {}, []
    for t, (repo, row) in enumerate(records):
        group = repo if method == "context_ts" else "*"
        state = stats.setdefault(group, {m: [0, 0, 0.] for m in MODELS})

        def score(m):
            n, wins, cost = state[m]
            if method == "random":
                return rng.random()
            if method == "ucb":
                return ((wins - .15*cost) / n + sqrt(2*log(t+1)/n)) if n else float("inf")
            return rng.betavariate(1+wins, 1+n-wins) - .15*(cost+.25)/(n+1)

        model = max(MODELS, key=score)
        chosen.append(model)
        ok, price, _ = row[model]
        stats[group][model][0] += 1
        stats[group][model][1] += ok
        stats[group][model][2] += price
    return chosen


def repository_holdout(records):
    """Leave each repo out once. Secondary sensitivity analysis, not a fresh benchmark."""
    summary = {}
    for repo in sorted({c for c, _ in records}):
        anchor, _ = contextual((c, r) for c, r in records if c != repo)
        cases = [r for c, r in records if c == repo]
        summary[repo] = dict(anchor=anchor, n=len(cases),
                            solves=sum(r[anchor][0] for r in cases),
                            cost=round(sum(r[anchor][1] for r in cases), 6),
                            deepseek=sum(r[MODELS[0]][0] for r in cases))
    return summary


def repeated(records):
    """Sensitivity to model sampling on the same task order, not new test sets."""
    result = {}
    for method in ("random", "ucb", "ts", "context_ts"):
        points = []
        for seed in range(30):
            picks = stream(method, records, seed)
            points.append([sum(row[m][i] for (_, row), m in zip(records, picks)) for i in (0, 1)])
        result[method] = dict(solved=round(mean(x[0] for x in points), 3),
                              usd=round(mean(x[1] for x in points), 4))
    return result


def replay(rows):
    """200 calibration tasks, 300 untouched tasks, static decisions frozen at split."""
    records = [(x[0].rsplit("-", 1)[0], dict(zip(MODELS, x[1:]))) for x in validate(rows)]
    train, test = records[:200], records[200:]
    anchor, overrides = contextual(train)
    choices = {m: [m]*len(test) for m in MODELS}
    choices["calibrated"] = [overrides.get(c, anchor) for c, _ in test]
    for method in ("random", "ucb", "ts", "context_ts"):
        choices[method] = stream(method, test)
    results = {}
    for name, actions in choices.items():
        observed = [row[m] for (_, row), m in zip(test, actions)]
        solved = sum(x[0] for x in observed)
        cost = sum(x[1] for x in observed)
        results[name] = dict(solved=solved, usd=round(cost, 5), per_solve=round(cost/solved, 5),
                             calls=sum(x[2] for x in observed), selection=Counter(actions))
    comparisons = {}
    picked = choices["calibrated"]
    for base in MODELS:
        delta = [r[m][0]-r[base][0] for (_, r), m in zip(test, picked)]
        cost_d = [r[m][1]-r[base][1] for (_, r), m in zip(test, picked)]
        diff, sd = mean(delta), 1.96
        comparisons[base] = dict(wins=delta.count(1), losses=delta.count(-1),
            diff=round(diff, 6), lower95_one_sided=round(paired_bound(delta), 6),
            interval95=[round(paired_bound(delta, z), 6) for z in (sd, -sd)],
            mean_usd_delta=round(mean(cost_d), 6),
            usd_interval95=[round(paired_bound(cost_d, z), 6) for z in (sd, -sd)])
    train_table = {m: dict(solved=sum(r[m][0] for _, r in train),
                           usd=round(sum(r[m][1] for _, r in train), 5)) for m in MODELS}
    return dict(revision=REV, sha256=DIGEST, calibration=train_table,
                anchor=anchor, overrides=overrides, test_n=len(test), test=results,
                comparisons=comparisons, repeated=repeated(test),
                repo_holdout=repository_holdout(records))


def full_report(use_download=False):
    """Recompute both reports from pinned metadata."""
    if use_download:
        rows = [row for i in range(5)
                for row in json.loads((FOLDER / f"{i}.json").read_text(encoding="utf8"))]
        multi = [row for i in range(4)
                 for row in json.loads((FOLDER / f"m{i}.json").read_text(encoding="utf8"))]
    else:
        snapshot = Path(__file__).with_name("swe_scores.json.gz")
        rows, multi = json.loads(gzip.decompress(snapshot.read_bytes()))
    result = replay(rows)
    result["external"] = external(multi, result["anchor"])
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--download", action="store_true")
    parser.add_argument("--html", type=Path)
    args = parser.parse_args()
    fetch = args.download
    if fetch:
        download()
        download(True)
    result = full_report(fetch)
    if args.html:
        if args.html.suffix.lower() != ".html":
            parser.error("expected HTML output")
        template = Path(__file__).with_name("verified_view.html").read_text(encoding="utf8")
        args.html.write_text(template.replace("__DATA__", json.dumps(result)), encoding="utf8")
    print(json.dumps(result, indent=2))
