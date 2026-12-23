"""Offline planner and reproducible local verification demo."""
import argparse
import getpass
import os
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from .execution import execute, verify, Receipt
from .pricing import quote
from .router import plan, MODES

EXAMPLE = Path(__file__).with_name("example.json")
FIXTURE = Path(__file__).resolve().parents[1] / "evals/fixtures/project_min/config.py"


def check_config(path):
    """Check a config as data, never import or run the supplied Python file."""
    from dod import GateResult
    try:
        base = FIXTURE.read_text(encoding="utf-8")
        if base.count("MAX_STEPS = 24") != 1:
            raise ValueError("fixture changed")
        expected = base.replace("MAX_STEPS = 24", "MAX_STEPS = 32")
        ok = path.read_text(encoding="utf-8") == expected
    except (OSError, ValueError):
        ok = None
    return verify([GateResult("only MAX_STEPS = 32", ok, None, "", 0)])


def demo(spec, scenario):
    """Use a disposable workspace and simulated costs, never a live provider."""
    with TemporaryDirectory() as tmp:
        path = Path(tmp) / "config.py"
        base = FIXTURE.read_text(encoding="utf-8")

        def write(model, feedback, cash_cap, plus_cap):
            if scenario == "timeout":
                raise TimeoutError()
            if scenario != "missing":
                good = scenario == "pass" or (scenario == "repair" and feedback is not None)
                path.write_text(base.replace("MAX_STEPS = 24", "MAX_STEPS = 32") if good else base,
                                encoding="utf-8")
            return Receipt(str(cash_cap), str(plus_cap))

        result = execute(spec, Path(tmp) / "demo.db", "local-demo", write, lambda: check_config(path))
        return dict(result, simulated=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    for name in ("plan", "demo"):
        command = commands.add_parser(name)
        command.add_argument("--mode", choices=MODES)
        command.add_argument("--spec", type=Path, default=EXAMPLE)
        if name == "demo":
            command.add_argument("--scenario", choices=("pass", "repair", "fail", "missing", "timeout"),
                                 default="repair")
    test = commands.add_parser("verify", help="check an edit-001 config fixture only")
    test.add_argument("path", type=Path)
    price = commands.add_parser("quote", help="price a JSON object with usage and rates")
    price.add_argument("path", type=Path)
    school = commands.add_parser("school", help="synthetic config tasks, offline unless --live")
    school.add_argument("--case", choices=("steps", "timeout", "both", "all"), default="steps")
    school.add_argument("--mode", choices=MODES, default="balanced")
    school.add_argument("--history", type=Path, default=Path("school-history.db"))
    school.add_argument("--live", action="store_true", help="use SUFE only, at most two calls per case")
    args = parser.parse_args()
    try:
        if args.action == "school":
            from .school import CASES, request, run_case
            send = None
            if args.live:
                key = os.getenv("SUFE_API_KEY") or getpass.getpass("SUFE API key: ")
                if not key.strip():
                    parser.error("school API key required")
                def send(model, prompt):
                    return request(key.strip(), model, prompt)
            results = []
            for case in (CASES if args.case == "all" else [args.case]):
                row = run_case(args.history, case, args.mode, send)
                results.append(row)
                if args.live and row["verdict"] == "unverified":
                    break
            print(json.dumps(results, indent=2))
            if args.live:
                return max({"pass": 0, "fail": 1, "unverified": 2}[r["verdict"]] for r in results)
            return 0
        if args.action == "quote":
            data = json.loads(args.path.read_text(encoding="utf-8-sig"), parse_float=str)
            if not isinstance(data, dict):
                raise ValueError("expected object")
            cost = quote(data.get("usage"), data.get("rates"))
            print(json.dumps({"yuan": None if cost is None else str(cost)}))
            return 2 if cost is None else 0
        if args.action == "verify":
            outcome = check_config(args.path)
            result = {"verdict": outcome.verdict, "reason": outcome.reason}
        else:
            spec = json.loads(args.spec.read_text(encoding="utf-8-sig"), parse_float=str)
            if not isinstance(spec, dict):
                raise ValueError("expected object")
            if args.mode:
                spec["mode"] = args.mode
            if args.action == "plan":
                result = plan(spec)
                result["mode"] = spec.get("mode", "balanced")
                result["example"] = args.spec == EXAMPLE
            else:
                result = demo(spec, args.scenario)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if args.action == "plan":
        return 0 if result["selected"] else 2
    return {"pass": 0, "fail": 1, "unverified": 2}[result["verdict"]]


if __name__ == "__main__":
    raise SystemExit(main())
