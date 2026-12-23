"""Live school-only calls on synthetic prompts. One bounded request per cell."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import json
import sys
import time

from optimizer import personal as p
from .paired_cases import TASKS as CAL

OUT = p.HOME / "s18"
MODELS = dict(D="deepseek-v4-flash", V="deepseek-v4.1-flash", L="qwen3.8-27b")


def path(stage, arm, i):
    """Pin each response to its stage."""
    return OUT / f"{stage}-{arm}-{i}.json"


def ask(item):
    """No free-form credentials, redirects, retries or model-generated commands."""
    stage, a, i, msg = item
    target = path(stage, a, i)
    digest = p.digest(msg.encode())
    if target.exists():
        if json.loads(target.read_text(encoding="utf8"))["prompt"] != digest:
            raise ValueError("changed input")
        return
    row = dict(prompt=digest, model=MODELS[a], tokens=None, seconds=0, answer="", finish="unknown")
    with target.open("x", encoding="utf8") as f:
        json.dump(row, f)
    start = time.monotonic()
    try:
        data = p.api(p.providers()["school"], dict(model=MODELS[a], temperature=0, max_tokens=3072,
                     messages=[dict(role="user", content=msg)]))
        row["tokens"] = data["usage"]["total_tokens"]
        choice = data["choices"][0]
        row["finish"] = choice["finish_reason"]
        if row["finish"] == "stop":
            row["answer"] = choice["message"].get("content") or ""
    except Exception as exc:
        row["finish"] = type(exc).__name__
    row["seconds"] = round(time.monotonic()-start, 2)
    target.write_text(json.dumps(row), encoding="utf8")
    print(a, i, row["finish"], row["seconds"], row["tokens"], flush=True)


def main(stage, arms):
    """Interleave requests; cap concurrency to three."""
    if stage == "cal":
        tasks = CAL
    elif stage == "test":
        from .s18_cases import TASKS as tasks
    else:
        raise ValueError(stage)
    OUT.mkdir(parents=True, exist_ok=True)
    with ThreadPoolExecutor(3) as pool:
        list(pool.map(ask, [(stage, a, i, t) for i, t in enumerate(tasks)
                            for a in (arms if i % 2 == 0 else arms[::-1])]))


if __name__ == "__main__":
    main(*sys.argv[1:])
