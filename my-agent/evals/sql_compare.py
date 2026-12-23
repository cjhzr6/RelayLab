"""Prequential, paired SQL benchmark. Fixed DeepSeek baseline, no paid fallback."""
import argparse
import getpass
import json
import os
import re
import time
from pathlib import Path

import requests

from optimizer.router import plan
from optimizer.school import ENDPOINT, MODELS, profile
from .sql_tasks import ORDER, RULES, TASKS, fixtures, judge

FIXED = "deepseek-v4.1-flash"
SECOND = "deepseek-v4-flash"
LIMIT = 768


def fetch(key, model, prompt):
    if model not in MODELS:
        raise ValueError("unregistered model")
    start = time.monotonic()
    response = requests.post(ENDPOINT, headers={"Authorization": "Bearer " + key},
                             json={"model": model, "messages": [{"role": "user", "content": prompt}],
                                   "max_tokens": LIMIT, "temperature": 0},
                             timeout=(5, 120), allow_redirects=False)
    if response.status_code != 200:
        raise RuntimeError("HTTP " + str(response.status_code))
    obj = response.json()
    choice = obj["choices"][0]
    tokens = obj["usage"]["total_tokens"]
    if type(tokens) is not int or tokens <= 0:
        raise RuntimeError("missing usage")
    sql = (choice["message"].get("content") or "").strip()
    fenced = re.fullmatch(r"```(?:sql|sqlite)?\s*(.*?)\s*```", sql, re.S | re.I)
    return dict(sql=fenced[1].strip() if fenced else sql, tokens=tokens,
                seconds=round(time.monotonic()-start, 3), finish=choice["finish_reason"])


def learn(stats, attempts):
    previous = ""
    for row in attempts:
        counts = stats.setdefault((row["model"], previous), [0]*5)
        for i, value in enumerate([1, row["public"] == "pass", row["public"] != "pass",
                                   row["tokens"], 1]):
            counts[i] += value
        previous = row["model"]


def compare(send, output, secondary=False):
    public, hidden = fixtures()
    stats = {}
    rows = []
    for task in ORDER:
        route = plan(profile(stats, "balanced"))["selected"]
        cache = {}
        for arm in (("fixed", "auto", "v4") if secondary else ("fixed", "auto")):
            model_id = SECOND if arm == "v4" else FIXED
            selected = route if arm == "auto" else dict(first=model_id, repair=model_id)
            runs = []
            base = RULES + "\n" + TASKS[task]
            prompt = base
            if selected:
                for model in [selected["first"], selected["repair"]]:
                    if not model:
                        break
                    key = model, prompt
                    shared = key in cache
                    if not shared:
                        cache[key] = send(model, prompt)
                    response = cache[key]
                    query = response["sql"]
                    status = (judge(task, query, public) if response["finish"] == "stop"
                              else "incomplete output")
                    runs.append(dict(response, model=model, shared=shared, public=status))
                    if status == "pass" or status == "incomplete output":
                        break
                    prompt = (base + "\nPrevious query failed. " + status +
                              "\nFix this query:\n" + query[:1600])
            if arm == "auto":
                learn(stats, [r for r in runs if r["finish"] == "stop"])
            released = bool(runs and runs[-1]["public"] == "pass")
            # Never reveal hidden feedback to either model or to the online policy.
            correct = released and judge(task, runs[-1]["sql"], hidden) == "pass"
            row = dict(task=task, arm=arm, released=released, correct=correct, attempts=runs,
                       tokens=sum(a["tokens"] for a in runs), seconds=round(sum(a["seconds"] for a in runs), 3))
            rows.append(row)
            output.write(json.dumps(row, ensure_ascii=True) + "\n")
            output.flush()
            print(task, arm, [r["model"] for r in runs], row["tokens"], correct, flush=True)
    return rows


def extend(send, source, output, secondary=True):
    """Reuse saved paired rows for continuation or an additional fixed arm."""
    if secondary:
        from .sql_summary import audit
        audit(source)
    elif [(r["task"], r["arm"]) for r in source] != [
            (t, arm) for t in ORDER for arm in ("fixed", "auto")][:len(source)]:
        raise ValueError("not a valid paired prefix")
    stored = {}
    for row in source:
        prompt = RULES + "\n" + TASKS[row["task"]]
        for event in row["attempts"]:
            stored[event["model"], prompt] = {k: event[k] for k in ("sql", "tokens", "seconds", "finish")}
            prompt = (RULES + "\n" + TASKS[row["task"]] + "\nPrevious query failed. " +
                      event["public"] + "\nFix this query:\n" + event["sql"][:1600])

    def cached(model, prompt):
        if (model, prompt) in stored:
            return stored[model, prompt]
        if secondary and model != SECOND:
            raise ValueError("unexpected missing baseline")
        return send(model, prompt)

    rows = compare(cached, output, secondary=secondary)
    if [r for r in rows if r["arm"] != "v4"][:len(source)] != source:
        raise ValueError("unexpected baseline drift")
    return rows


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", required=True, action="store_true")
    parser.add_argument("--out", type=Path, required=True)
    sources = parser.add_mutually_exclusive_group()
    sources.add_argument("--extend", type=Path, help="add fixed v4 to complete pair logs")
    sources.add_argument("--resume", type=Path, help="continue an interrupted pair log into a new file")
    args = parser.parse_args()
    secret = os.getenv("SUFE_API_KEY") or getpass.getpass("SUFE API key: ")
    if not secret.strip():
        parser.error("key required")
    with args.out.open("x", encoding="utf8") as out:
        def send(model, prompt):
            return fetch(secret.strip(), model, prompt)
        source = args.extend or args.resume
        if source:
            extend(send, [json.loads(line) for line in source.read_text(encoding="utf8").splitlines()],
                   out, secondary=bool(args.extend))
        else:
            compare(send, out)
