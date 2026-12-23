"""Read-only Qianwen Beijing catalog and published-rate comparison. No generation."""
import argparse
import getpass
import json
import os
from pathlib import Path
import re
import subprocess
import sys

import requests

from .pricing import quote

BASE = "https://cn-beijing.maas.qianwenaiapi.com/compatible-mode/v1"
CACHE = Path(__file__).resolve().parents[1] / ".delegations/personal/beijing-models.json"
SHORTLIST = ("qwen3-coder-flash", "kimi-k2.7-code", "deepseek-v4.1-flash",
             "deepseek-v4-pro", "qwen3.8-27b", "qwen3.8-flash", "qwen3.8-max",
             "qwen4-35b-a3b", "qwen4-max", "kimi-k3.1-pro", "glm-5.4",
             "MiniMax/MiniMax-M4", "stepfun/step-5", "deepseek-v4-flash-0731")
# Ordinary synchronous text. DeepSeek uses the higher peak tariff for comparison.
PRICES = {"qwen3.8-flash": ("0.8", "2.7"), "deepseek-v4-flash-0731": ("3", "9"),
          "qwen3.8-max": ("12", "36")}


def catalog(key):
    """Query only the pinned /models endpoint. Windows uses system TLS and stdin headers."""
    if not re.fullmatch(r"[A-Za-z0-9._-]+", key):
        raise ValueError("invalid key format")
    url = BASE + "/models"
    if sys.platform == "win32":
        curl = Path(os.environ["SystemRoot"]) / "System32" / "curl.exe"
        reply = subprocess.run([str(curl), "-q", "-fsS", "--max-time", "20",
                                "--header", "@-", url], timeout=23, capture_output=True,
                               input=("Authorization: Bearer " + key + "\n").encode())
        if reply.returncode:
            raise ValueError("catalog request failed")
        data = json.loads(reply.stdout)
    else:
        reply = requests.get(url, headers={"Authorization": "Bearer " + key},
                             timeout=(5, 15), allow_redirects=False)
        if reply.status_code != 200:
            raise ValueError("catalog request failed")
        data = reply.json()
    if not isinstance(data, dict) or not isinstance(data.get("data"), list):
        raise ValueError("invalid catalog")
    return sorted({m["id"] for m in data["data"] if isinstance(m, dict)
                   and isinstance(m.get("id"), str)
                   and re.fullmatch(r"[A-Za-z0-9._:/-]{1,128}", m["id"])})


def compare(inputs=4000, outputs=1000, ids=None):
    """Never price unknown models or imply that catalog visibility equals successful inference."""
    if any(type(v) is not int or v < 0 for v in (inputs, outputs)):
        raise ValueError("invalid counts")
    usage = dict(input_tokens=inputs, output_tokens=outputs, cache_read_tokens=0)
    rows = {}
    for name, (prompt, completion) in PRICES.items():
        if ids is not None and name not in ids:
            continue
        cost = quote(usage, dict(input=prompt, cached=prompt, output=completion))
        rows[name] = format(cost, "f")
    return dict(source="published" if ids is None else "account_catalog",
                usage=usage, estimated_cny=rows, inference_enabled=False)


def fallback(path=CACHE):
    """Show a local, unverified shortlist separately from executable prepaid models."""
    try:
        ids = json.loads(path.read_text(encoding="utf8"))
        if not isinstance(ids, list) or not all(isinstance(x, str) for x in ids):
            raise ValueError("invalid model list")
    except (OSError, ValueError):
        return compare()
    return dict(compare(ids=ids), source="cached_account_catalog", count=len(set(ids)),
                shortlist=[m for m in SHORTLIST if m in ids])


def main():
    """No credentials required for the default offline comparison."""
    parser = argparse.ArgumentParser()
    parser.add_argument("--account", action="store_true")
    parser.add_argument("--inputs", type=int, default=4000)
    parser.add_argument("--outputs", type=int, default=1000)
    args = parser.parse_args()
    ids = None
    if args.account:
        key = os.getenv("RELAY_BEIJING_KEY")
        if not key and sys.stdin.isatty():
            key = getpass.getpass("Qianwen Beijing API key: ")
        if not key:
            parser.error("use RELAY_BEIJING_KEY or a private terminal")
        try:
            ids = catalog(key)
        except (OSError, ValueError, subprocess.SubprocessError):
            parser.error("catalog unavailable; no generation attempted")
    result = compare(args.inputs, args.outputs, ids)
    if ids is not None:
        CACHE.parent.mkdir(parents=True, exist_ok=True)
        CACHE.write_text(json.dumps(ids, indent=2), encoding="utf8")
        result.update(count=len(ids), ids=ids)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
