"""Codex owns the brief, review and acceptance. Workers return inert text only."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import sys

from .school import MODELS, request

ROOT = Path(__file__).resolve().parents[1] / ".delegations"
ROLES = ("worker", "planner", "tester", "code-reviewer", "debugger")


def role_prompt(role, brief):
    """Use existing role definitions without giving the remote model tools."""
    if role not in ROLES:
        raise ValueError("unknown role")
    if role == "worker":
        return brief
    import subagents
    if role == "planner":
        from orchestrator import planner_prompt
        instructions = planner_prompt(roster=[r for r in subagents.list_subagents()
                                              if r["name"] in ROLES[2:]])
    else:
        instructions = subagents.load_subagent(role)
    if not instructions:
        raise ValueError("missing role")
    return (instructions + "\n本次只有文本输入，无工具。只提出建议，不声称已运行或放行。"
            "不调用其他成员。\n任务材料：\n" + brief)


def digest(data):
    """Bind a handoff to its exact bytes."""
    return hashlib.sha256(data).hexdigest()


def summarize_usage(records):
    """Count all receipts without silently pricing missing usage at zero."""
    calls = known_tokens = unknown_calls = 0
    for rec in records:
        calls += 1
        tok = rec.get("tokens")
        if type(tok) is int and tok >= 0:
            known_tokens += tok
        else:
            unknown_calls += 1
    return dict(calls=calls, known_tokens=known_tokens, unknown_calls=unknown_calls,
                total_tokens=None if unknown_calls else known_tokens)


def dispatch(folder, brief, key, model=MODELS[2], send=request, role="worker", *,
             allowed=MODELS):
    """Reserve one local job ID before the only permitted network call."""
    if not brief.strip() or len(brief) > 6000 or not key or model not in allowed:
        raise ValueError("invalid brief, credential or model")
    prompt = role_prompt(role, brief)
    folder.mkdir(parents=True, exist_ok=False)
    record = dict(role=role, model=model, brief_sha256=digest(brief.encode()), tokens=None,
                  state="unverified", reason="interrupted")
    receipt = folder / "receipt.json"

    def save():
        """Publish metadata without logging prompts, credentials or responses."""
        tmp = receipt.with_suffix(".tmp")
        tmp.write_text(json.dumps(record, indent=2), encoding="utf8")
        tmp.replace(receipt)

    save()
    try:
        response = send(key, model, prompt, limit=2048)
        tokens = (response.get("usage") or {}).get("total_tokens")
        if type(tokens) is int and tokens >= 0:
            record["tokens"] = tokens
        choice = response["choices"][0]
        content = choice["message"]["content"]
        if choice.get("finish_reason") != "stop" or not isinstance(content, str) or not content.strip():
            record["reason"] = "incomplete"
        else:
            data = content.encode()
            (folder / "candidate.txt").write_bytes(data)
            record.update(reason="host_review_required", candidate_sha256=digest(data))
    except Exception as exc:
        record["reason"] = type(exc).__name__
    save()
    return record


def main():
    """Read just the host-selected task from stdin."""
    parser = argparse.ArgumentParser()
    parser.add_argument("job", nargs="?")
    parser.add_argument("--summary", action="store_true")
    parser.add_argument("--role", choices=ROLES, default="worker")
    parser.add_argument("--model", choices=MODELS, default=MODELS[2])
    args = parser.parse_args()
    if args.summary and args.job is None:
        records = (json.loads(p.read_text(encoding="utf8"))
                   for p in ROOT.glob("*/receipt.json"))
        print(json.dumps(summarize_usage(records)))
        return 0
    if args.summary or not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,63}", args.job or ""):
        parser.error("use a short lowercase job ID")
    try:
        result = dispatch(ROOT / args.job, sys.stdin.buffer.read().decode("utf8"),
                          os.getenv("SUFE_API_KEY"), args.model, role=args.role)
    except (OSError, ValueError) as exc:
        parser.error(type(exc).__name__ + " (check key, brief and unused job ID)")
    print(json.dumps(result))
    return 0 if "candidate_sha256" in result else 1


if __name__ == "__main__":
    sys.exit(main())
