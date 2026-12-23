"""Single synthetic SUFE probe per explicitly chosen model. No retries or fallback."""
import argparse
import getpass
import json
import time

import requests

BASE = "https://newapi.sufe.edu.cn/v1"
PROMPT = 'Return only a JSON array. Sort [8,2,2,5] ascending, removing duplicates.'
MODELS = ("deepseek-v4-flash", "deepseek-v4.1-flash", "qwen3.8-27b")


def probe(key, model):
    if model not in MODELS:
        raise ValueError("Unknown model")
    result = {"model": model, "verdict": "unverified"}
    start = time.monotonic()
    try:
        response = requests.post(
            BASE + "/chat/completions",
            headers={"Authorization": "Bearer " + key},
            json={"model": model, "messages": [{"role": "user", "content": PROMPT}],
                  "max_tokens": 96, "temperature": 0},
            timeout=(5, 35), allow_redirects=False,
        )
        result["http"] = response.status_code
        if response.status_code == 200:
            payload = response.json()
            usage = payload.get("usage") or {}
            for field in ("prompt_tokens", "completion_tokens", "total_tokens"):
                value = usage.get(field)
                result[field] = value if type(value) is int else None
            choice = payload["choices"][0]
            if choice.get("finish_reason") == "stop":
                try:
                    answer = json.loads(choice["message"]["content"])
                except (ValueError, TypeError):
                    answer = None
                result["verdict"] = "pass" if answer == [2, 5, 8] else "fail"
            else:
                result["incomplete"] = True
    except (requests.RequestException, ValueError, KeyError, TypeError, IndexError, AttributeError) as exc:
        result["error"] = type(exc).__name__
    result["seconds"] = round(time.monotonic() - start, 2)
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("models", choices=MODELS, nargs="+")
    args = parser.parse_args()
    key = getpass.getpass("SUFE API key: ")
    for model in dict.fromkeys(args.models):
        print(json.dumps(probe(key, model)), flush=True)
