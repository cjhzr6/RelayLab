"""Read-only evidence check. No model, network, secrets or task execution."""
import json
import hashlib
import time
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]


def review(data, stress):
    """Reject unsupported promotion even if headline pass counts match."""
    rows = data["receipts"]
    findings = []
    covered = sum(any(rows[f"{i}-0{a}"]["ok"] for a in "DQ") for i in range(8))
    findings.append(f"原题两模型首答事后并集仅 {covered}/8，不可用隐藏答案选型。")
    def usage(batch):
        """Separate cached volume, generation and logical total."""
        u = batch["usage"]
        total = u["input_tokens"] + u["output_tokens"]
        return (total, total-u["cached_input_tokens"], u["output_tokens"])

    baseline, actual = usage(data["direct"]), usage(stress["host"])
    if all(b > 0 for b in baseline):
        delta = [f"{1-a/b:.1%}" for a, b in zip(actual, baseline)]
        findings.append("直接做与压力测试各一批。总量、去缓存量、输出相对降幅 "
                        + " / ".join(delta) + "，均非实际额度。")
    for g in (0, 1):
        for i in range(8):
            if rows[f"{i}-{g}D"]["prompt"] != rows[f"{i}-{g}Q"]["prompt"]:
                raise ValueError("首答不是同题")
        fixed = data["policies"][f"{g}-D-none"]
        auto = data["policies"][f"{g}-auto-none"]
        for plan in (fixed, auto):
            if len(plan["trace"]) != 8:
                raise ValueError("缺题")
            wins = []
            for i, path in enumerate(plan["trace"]):
                if len(path) != 1 or path[0] not in (f"{i}-{g}D", f"{i}-{g}Q"):
                    raise ValueError("首答路径错误")
                if rows[path[0]]["ok"]:
                    wins.append(i)
            if wins != plan["wins"] or len(wins) != plan["count"]:
                raise ValueError("成功数与逐题证据不符")
        if auto["trace"] == fixed["trace"]:
            findings.append(f"提示={g}，自动与固定 D 路径相同，不能归功于动态调度。")
    missed = [i for i in range(8) if rows[f"{i}-0D"]["public"] == "pass"
              and not rows[f"{i}-0D"]["ok"]]
    if missed:
        findings.append(f"校内原题公开误放行 {missed}，检查者须复查隐藏结果。")
    if stress["wins"]["GPT"] == stress["wins"]["cascade"]:
        findings.append("增强检查组与 GPT 同题持平，不能宣称质量超越。")
    if stress["cost"]["seconds"] > data["direct"]["seconds"]:
        findings.append("三级方案耗时更长。会员余额变化未知。")
    return findings


def review_s18(data):
    """Recompute observed deliveries and flag a tie with the fixed cascade."""
    plans = data["policies"]
    rows = data["rows"]
    for name, plan in plans.items():
        trace = plan["trace"]
        if len(trace) != 12 or plan["calls"] != sum(map(len, trace)):
            raise ValueError("S18 missing attempts")
        if any(len({arm[i]["prompt"] for arm in rows.values()}) != 1 for i in range(12)):
            raise ValueError("S18 different prompts")
        independent = [i for i, step in enumerate(trace) if rows[step[-1]][i]["ok"]]
        pending = [i for i, step in enumerate(trace) if not rows[step[-1]][i]["gate"]]
        if independent != plan["independent"] or pending != plan["escalate"]:
            raise ValueError("S18 inconsistent result: "+name)
    online = plans["online"]
    if not set(data["rescue"]["wins"]) <= set(online["escalate"]):
        raise ValueError("S18 invalid rescue")
    findings = []
    if online["trace"] == plans[data["selected"]+"-3"]["trace"]:
        findings.append("S18 在线方案与同预算固定级联完全同路，补做收益不能归因于学习。")
    if data["direct"]["usage"]["cached_input_tokens"] != data["rescue"]["usage"]["cached_input_tokens"]:
        findings.append("S18 两批会员缓存不同，不可把去缓存 token 差额视为会员节省。")
    return findings


def scan(docs):
    """Fingerprint the local record. Do not interpolate arbitrary document text."""
    digest = hashlib.sha256()
    for name in ("brief.md", "project-memory.md", "s17.md", "s17-protocol.md",
                 "s17-extension.md", "checkpoint-review.md", "s17-results.json", "s17-stress.json",
                 "route-review.md", "route-audit.json", "s18-results.json", "s18.md"):
        data = (docs / name).read_bytes()
        if not data.strip():
            raise ValueError(name)
        digest.update(hashlib.sha256(data).digest())
    findings = review(*(json.loads((docs / name).read_text(encoding="utf8"))
                        for name in ("s17-results.json", "s17-stress.json")))
    findings.extend(review_s18(json.loads((docs / "s18-results.json").read_text(encoding="utf8"))))
    return digest.hexdigest(), findings


def hook(event, docs, state, now):
    """Refresh on recovery, changed evidence or the next prompt after 30 minutes."""
    name = event["hook_event_name"]
    if name not in ("SessionStart", "UserPromptSubmit"):
        return {}
    try:
        version, findings = scan(docs)
        session = hashlib.sha256(event["session_id"].encode()).hexdigest()
        marker = state / (session + ".txt")
        if name == "UserPromptSubmit" and marker.is_file():
            previous = marker.read_text(encoding="ascii").split()
            if len(previous) == 2 and previous[0] == version and 0 <= now-float(previous[1]) < 1800:
                return {}
        note = ("FrugalAgent：读 docs/brief.md，先核对最新目标、预算和验收。"
                "优先比较可接受质量下的会员消耗。质疑旧结论，按证据报告。")
        if findings:
            note += "S17/S18 有归因限制，涉及实验请重跑 checkpoint_review.py。"
        try:
            state.mkdir(parents=True, exist_ok=True)
            marker.write_text(f"{version} {now}", encoding="ascii")
        except OSError:
            pass
    except (ValueError, OSError, KeyError, TypeError, IndexError, AttributeError):
        note = "FrugalAgent 检查失败，结论暂不可信。请手动运行 my-agent/checkpoint_review.py 复核。"
    return {"hookSpecificOutput": {"hookEventName": name, "additionalContext": note}}


def main():
    """Run the manual audit or handle Codex lifecycle input without retaining prompts."""
    sys.stdout.reconfigure(encoding="utf8")
    if sys.argv[1:] == ["--hook"]:
        event = json.load(sys.stdin.buffer)
        print(json.dumps(hook(event, ROOT / "docs", ROOT / "my-agent/.delegations/review", time.time())))
        return
    _, findings = scan(ROOT / "docs")
    print("先核对用户最新要求、docs/brief.md 和实时预算。摘要可被证据推翻。")
    for finding in findings:
        print(finding)


if __name__ == "__main__":
    main()
