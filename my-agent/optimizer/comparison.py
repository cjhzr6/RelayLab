"""Explicit fixed-model control for the synthetic tasks. Never update routing history."""
import argparse
import getpass
import json
import os
import time
from pathlib import Path
from tempfile import TemporaryDirectory

from .school import CASES, MODELS, INSTRUCTION, TOKEN_ENVELOPE, request, _judge


def fixed_control(model, send):
    """One request per case, with the same input and evaluator as a first attempt."""
    rows = []
    with TemporaryDirectory() as tmp:
        for case, (task, expected) in CASES.items():
            row = dict(case=case, model=model, tokens=None, verdict="unverified")
            rows.append(row)
            start = time.monotonic()
            try:
                response = send(model, INSTRUCTION + task)
                tokens = (response.get("usage") or {}).get("total_tokens")
                if type(tokens) is not int or tokens <= 0:
                    row["reason"] = "unknown usage"
                    break
                row["tokens"] = tokens
                if tokens > TOKEN_ENVELOPE:
                    row["reason"] = "token envelope exceeded"
                    break
                check = _judge(response["choices"][0], expected, Path(tmp) / "patch.txt")
                row.update(verdict=check.verdict, reason=check.reason)
            except Exception as exc:
                row["reason"] = type(exc).__name__
            finally:
                row["seconds"] = round(time.monotonic() - start, 3)
            if row["verdict"] == "unverified":
                break
    return rows


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", required=True)
    parser.add_argument("--model", choices=MODELS, required=True)
    args = parser.parse_args()
    key = os.getenv("SUFE_API_KEY") or getpass.getpass("SUFE API key: ")
    data = fixed_control(args.model, lambda model, prompt: request(key.strip(), model, prompt))
    print(json.dumps(data, indent=2))
    raise SystemExit(max({"pass": 0, "fail": 1, "unverified": 2}[row["verdict"]] for row in data))
