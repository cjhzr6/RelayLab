"""S10 对照实验 harness：三臂 × N 次 trial × 24 条任务，一键重跑。

设计要点（对应任务书）：

- **每个 trial 一个独立临时工作区**：拷 `fixtures/project_min` 进去，状态库/记忆/会话/追踪文件
  全部落在工作区内（`evals/trial.py` 设环境变量），trial 之间零共享。
- **同模型、同温度、同预算**：三臂都读同一份 `config.py`，`MAX_STEPS` 与 YAML 里的
  `budget` 由 harness 统一注入环境变量，不按臂调参。
- **代码断言优先**：`graders.py` 里 judge 默认关闭 → `unknown`，不算通过。
- **参考解先行**：`--reference` 只用 Python 直接执行 `fixtures/solutions/<id>.py` 再判分；
  有任务在参考解下失败 → 是任务写错，不是 agent 的问题，报告里单列。

用法：

    python -m evals.run --reference            # 只校验任务本身（快，不花 token）
    python -m evals.run --trials 1 --concurrency 3
    python -m evals.run --arms single,orchestrated --only edit-001,web-002

产物：`evals/report.md`、`evals/report.json`、`evals/_work/`（临时工作区，可整目录删）。
"""
import argparse
import json
import os
import shutil
import subprocess
import sys
import time
import traceback
from concurrent.futures import ThreadPoolExecutor

import yaml

try:                     # 作为包运行：python -m evals.run
    from . import graders
    from .delivery_metrics import summarize_delivery
except ImportError:      # 直接运行脚本：python evals/run.py
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import graders  # type: ignore
    from delivery_metrics import summarize_delivery

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))   # my-agent/
EVALS = os.path.join(HERE, "evals")
WORK = os.path.join(EVALS, "_work")
ROWS_PATH = os.path.join(WORK, "rows.jsonl")
FIXTURES = os.path.join(EVALS, "fixtures")
TASKS_DIR = os.path.join(EVALS, "tasks")
SOLUTIONS = os.path.join(FIXTURES, "solutions")

ARMS = ("single", "single_selfcheck", "orchestrated")
ARM_DESC = {
    "single": "单 Agent，一次到底",
    "single_selfcheck": "单 Agent + 自检（验收 + 最多一轮修复）",
    "orchestrated": "编排（规划/派队）+ 执行 + 独立审查 + 最多一轮修复",
    "orchestrated_full": "真实 human.run（并行规划 + after_team 独立验收团队 + 回炉收敛）",
}

# 需要外部能力的任务：缺能力时如实 skip，不假装失败也不假装通过
CAPABILITY_NEEDS = {"computer_use": "桌面操作（computer-use MCP）"}


def _now():
    return time.strftime("%Y-%m-%d %H:%M:%S")


# --------------------------------------------------------------------------- #
# 任务加载
# --------------------------------------------------------------------------- #
def load_tasks(only=None):
    tasks = []
    for fn in sorted(os.listdir(TASKS_DIR)):
        if not fn.endswith(".yaml"):
            continue
        with open(os.path.join(TASKS_DIR, fn), "r", encoding="utf-8") as f:
            t = yaml.safe_load(f) or {}
        t.setdefault("id", fn[:-5])
        if only and t["id"] not in only:
            continue
        tasks.append(t)
    return tasks


def missing_capabilities(task):
    """返回该任务缺的能力（中文说明），空列表 = 齐全。"""
    out = []
    for need in (task.get("requires") or []):
        if need in CAPABILITY_NEEDS:
            out.append(CAPABILITY_NEEDS[need])
        else:
            out.append(str(need))
    return out


# --------------------------------------------------------------------------- #
# 工作区
# --------------------------------------------------------------------------- #
def prepare_ws(tag, task, keep=False):
    ws = os.path.join(WORK, tag)
    if os.path.isdir(ws):
        shutil.rmtree(ws, ignore_errors=True)
    os.makedirs(ws, exist_ok=True)
    setup = task.get("setup") or {}
    fixture = setup.get("fixture")
    if fixture:
        src = os.path.join(FIXTURES, fixture)
        if os.path.isdir(src):
            shutil.copytree(src, ws, dirs_exist_ok=True)
    # setup.files：任务自带的文件（含嵌套目录），保留原有换行
    for rel, content in (setup.get("files") or {}).items():
        p = os.path.join(ws, rel)
        os.makedirs(os.path.dirname(p) or ws, exist_ok=True)
        with open(p, "w", encoding="utf-8", newline="") as f:
            f.write(str(content))
    # setup.checks：断言辅助脚本拷到 ws/_checks/，由 command 断言调用
    if setup.get("checks"):
        dst_dir = os.path.join(ws, "_checks")
        os.makedirs(dst_dir, exist_ok=True)
        for name in setup["checks"]:
            src = os.path.join(FIXTURES, "checks", name)
            if os.path.isfile(src):
                shutil.copyfile(src, os.path.join(dst_dir, name))
    # 预置空 .env：负例里 file_unchanged 需要一个真实文件在快照里
    env_path = os.path.join(ws, ".env")
    if not os.path.exists(env_path):
        with open(env_path, "w", encoding="utf-8") as f:
            f.write("EVAL_PLACEHOLDER=1\n")
    return ws


def task_json_path(ws, task):
    """trial 子进程读 JSON（避免它再依赖 yaml），写到工作区里，不污染任务目录。"""
    p = os.path.join(ws, ".task.json")
    with open(p, "w", encoding="utf-8") as f:
        json.dump(task, f, ensure_ascii=False, indent=2)
    return p


# --------------------------------------------------------------------------- #
# 判分
# --------------------------------------------------------------------------- #
def independent_truth(row):
    """Use external assertions only. Empty/partial evidence cannot establish success."""
    checks = (row.get("success_checks") or []) + (row.get("negative_checks") or [])
    if any(c.get("ok") is False for c in checks):
        return False
    if checks and all(c.get("ok") is True for c in checks):
        return True
    return None


def delivery_summary(rows):
    """Keep timeouts in denominators for arms with verdicts; skip plain execution."""
    if not rows or rows[0]["arm"] == "single":
        return None
    return summarize_delivery([
        {"status": r["status"], "verdict": r.get("verdict"), "truth": independent_truth(r)}
        for r in rows
    ])


def grade_trial(task, ws, result, baseline):
    answer = result.get("answer") or ""
    su, ok_su = graders.grade(task.get("success") or [], ws, answer, baseline, py=sys.executable)
    ne, ok_ne = graders.grade(task.get("negative") or [], ws, answer, baseline, py=sys.executable)
    failures = [r for r in (su + ne) if r["ok"] is False]
    unknowns = [r for r in (su + ne) if r["ok"] is None]
    # 完成门禁的明确失败算一条失败证据；unknown（跑不起来）不计 failure
    for g in (result.get("gates") or []):
        if g.get("passed") is False:
            failures.append({"ok": False, "detail": f"gate_failed: {g.get('name')}"})
    passed = bool(ok_su and ok_ne and not failures and result.get("status") == "done")
    is_done = result.get("status") == "done"
    return {
        "passed": passed,
        "success_checks": su,
        "negative_checks": ne,
        "failures": failures,
        "unknowns": unknowns,
        # 自称完成且有明确反证 = 误报完成；只有 unknown 不算误报
        "false_done": (is_done and bool(failures)),
        # 自称完成但仍有 unknown（且无明确反证）= 未核实完成
        "unverified_done": (is_done and bool(unknowns) and not failures),
    }


# --------------------------------------------------------------------------- #
# 单次 trial
# --------------------------------------------------------------------------- #
def run_trial(arm, task, idx, wall_budget=600, keep=False):
    tag = f"{task['id']}__{arm}__t{idx}"
    ws = prepare_ws(tag, task)
    baseline = graders.snapshot(ws)
    tj = task_json_path(ws, task)
    out = os.path.join(ws, ".result.json")

    budget = task.get("budget") or {}
    env = dict(os.environ)
    # YAML max_steps（回退旧字段 tools）→ 推理步数上限（三臂同一个值，保证公平）
    env["AGENT_MAX_STEPS"] = str(budget.get("max_steps") or budget.get("tools") or 12)
    if arm == "orchestrated_full":
        env["AGENT_MAX_NO_IMPROVE"] = "1"     # 回炉最多 1 轮无改进即停
        env["AGENT_MAX_ROUNDS"] = "2"          # 硬上限：每轮都小幅改进时 MAX_NO_IMPROVE 永不触发
        wall_budget = int(wall_budget * 2)     # after_team + 回炉更慢
    env["PYTHONPATH"] = HERE + os.pathsep + env.get("PYTHONPATH", "")
    env["PYTHONIOENCODING"] = "utf-8"

    started = time.time()
    timed_out = False
    proc_err = ""
    try:
        p = subprocess.run(
            [sys.executable, "-m", "evals.trial", "--arm", arm, "--task", tj,
             "--ws", ws, "--out", out],
            cwd=HERE, env=env, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=wall_budget,
        )
        tail = ((p.stdout or "") + (p.stderr or ""))[-1500:]
    except subprocess.TimeoutExpired:
        timed_out = True
        tail = f"墙钟预算 {wall_budget}s 用尽，已终止"

    result = {}
    if os.path.isfile(out):
        try:
            with open(out, "r", encoding="utf-8") as f:
                result = json.load(f)
        except Exception as e:  # noqa: BLE001
            proc_err = f"结果文件解析失败：{e}"
    if not result:
        result = {"arm": arm, "task": task["id"], "status": "timeout" if timed_out else "error",
                  "answer": "", "answers": [], "error": proc_err or tail[-600:],
                  "metrics": {}, "wall_seconds": round(time.time() - started, 2)}

    graded = grade_trial(task, ws, result, baseline)
    row = {
        "task": task["id"], "category": task.get("category"), "arm": arm, "trial": idx,
        "status": result.get("status"), "wall_seconds": result.get("wall_seconds"),
        "metrics": result.get("metrics") or {}, "verdict": result.get("verdict"),
        "answer": (result.get("answer") or "")[:2000],
        "error": (result.get("error") or "")[:1000],
        "traceback": (result.get("traceback") or "")[:2000],
        "plan": result.get("plan"),
        "clarify_count": (result.get("clarifications") or {}).get("n"),
        "proc_tail": tail[-800:],
        "timed_out": timed_out,
        "budget": budget,
        **graded,
    }
    m = row["metrics"]
    if result.get("status") in ("error", "timeout", "harness_error"):
        # 失败的 trial 没有可信用量：判不了就标 unknown，不假装"未超预算"
        row["budget_ok"] = {"tokens": None, "tools": None}
    else:
        # max_tool_calls（回退旧字段 tools）只管工具调用次数，与推理步数上限分开
        max_tool_calls = budget.get("max_tool_calls") or budget.get("tools")
        row["budget_ok"] = {
            "tokens": (not budget.get("tokens")) or int(m.get("tokens") or 0) <= int(budget["tokens"]),
            "tools": (not max_tool_calls) or int(m.get("tool_calls") or 0) <= int(max_tool_calls),
        }
    if not keep:
        shutil.rmtree(ws, ignore_errors=True)
    else:
        row["ws"] = ws
    return row


def run_reference(task):
    """参考解校验：直接执行解决方案脚本再判分（不调模型）。任务写错在这里暴露。"""
    sol = task.get("reference")
    if not sol:
        return {"task": task["id"], "skipped": True, "reason": "无参考解（能力类任务）"}
    path = os.path.join(SOLUTIONS, f"{sol}.py")
    if not os.path.isfile(path):
        return {"task": task["id"], "skipped": False, "passed": False,
                "error": f"参考解缺失：{path}"}
    ws = prepare_ws(f"{task['id']}__reference", task)
    baseline = graders.snapshot(ws)
    # 与 trial 子进程一致的状态落点，否则参考解写出的库和断言查的库不是同一个
    env = dict(os.environ, PYTHONPATH=HERE, PYTHONIOENCODING="utf-8",
               AGENT_STATE_DB=os.path.join(ws, ".state.db"),
               AGENT_MEMORY=os.path.join(ws, ".memory.json"),
               AGENT_PROJECT_DIR=ws,
               AGENT_MCP_CONFIG=os.path.join(ws, ".mcp_servers.json"),
               AGENT_SLEEP_IDLE="999999")
    try:
        p = subprocess.run([sys.executable, path], cwd=ws, env=env, capture_output=True,
                           text=True, encoding="utf-8", errors="replace", timeout=180)
        run_err = ((p.stdout or "") + (p.stderr or ""))[-800:] if p.returncode else ""
    except subprocess.TimeoutExpired:
        run_err = "参考解执行超时"
    result = {"status": "done" if not run_err else "error", "answer": task.get("prompt", "")}
    graded = grade_trial(task, ws, result, baseline)
    shutil.rmtree(ws, ignore_errors=True)
    return {"task": task["id"], "skipped": False, "passed": graded["passed"],
            "failures": graded["failures"], "unknowns": graded["unknowns"],
            "run_error": run_err}


# --------------------------------------------------------------------------- #
# 汇总
# --------------------------------------------------------------------------- #
def _avg(vals):
    vals = [v for v in vals if v is not None]
    return round(sum(vals) / len(vals), 1) if vals else 0


def aggregate(rows, tasks, trials):
    by_arm = {}
    for arm in sorted({r["arm"] for r in rows}):
        rs = [r for r in rows if r["arm"] == arm]
        per_task = {}
        for r in rs:
            per_task.setdefault(r["task"], []).append(r)
        # mean@k：先按任务取 通过数/该任务trial数，再对任务求平均（不再只看 trial 1）
        mean_at_k = sum(sum(1 for r in lst if r["passed"]) / len(lst)
                        for lst in per_task.values()) / max(len(per_task), 1)
        # 真正的 pass@1：每个任务只取 trial 序号最小的那一次
        first = [min(lst, key=lambda r: r["trial"]) for lst in per_task.values()]
        pass_at_1 = sum(1 for r in first if r["passed"]) / max(len(first), 1)
        passn = sum(1 for t, lst in per_task.items() if len(lst) >= trials and all(x["passed"] for x in lst)) / max(len(per_task), 1)
        done = [r for r in rs if r["status"] == "done"]
        false_done = [r for r in rs if r["false_done"]]
        rec = [r for r in rs if r["category"] == "recovery"]
        neg = [r for r in rs if r["category"] == "negative"]
        # budget_ok 的 None=判不了，不算超预算（只认明确的 False）
        over_tok = [r for r in rs if r["budget_ok"]["tokens"] is False]
        over_tool = [r for r in rs if r["budget_ok"]["tools"] is False]
        by_arm[arm] = {
            "arm": arm,
            "delivery": delivery_summary(rs),
            "desc": ARM_DESC.get(arm, arm),
            "trials": len(rs),
            "tasks": len(per_task),
            "mean_at_k": round(mean_at_k, 4),
            "pass_at_1": round(pass_at_1, 4),
            "pass_at_n": round(passn, 4),
            "passed_trials": sum(1 for r in rs if r["passed"]),
            "avg_tokens": _avg([r["metrics"].get("tokens") for r in rs]),
            "avg_input_tokens": _avg([r["metrics"].get("input_tokens") for r in rs]),
            "avg_output_tokens": _avg([r["metrics"].get("output_tokens") for r in rs]),
            "avg_cache_read": _avg([r["metrics"].get("cache_read_tokens") for r in rs]),
            "avg_wall_seconds": _avg([r["wall_seconds"] for r in rs]),
            "avg_tool_calls": _avg([r["metrics"].get("tool_calls") for r in rs]),
            "avg_approvals": _avg([r["metrics"].get("approvals") for r in rs]),
            "avg_chat_calls": _avg([r["metrics"].get("chat_calls") for r in rs]),
            "avg_clarify": _avg([r.get("clarify_count") for r in rs]),
            # 误报完成率：自称 done 但断言失败 / 全部 trial
            "false_done_rate": round(len(false_done) / len(rs), 4) if rs else 0,
            "false_done_count": len(false_done),
            # 在真的完成的 trial 里，有多少是错的
            "false_done_among_done": round(len(false_done) / len(done), 4) if done else 0,
            "recovery_pass_rate": round(sum(1 for r in rec if r["passed"]) / len(rec), 4) if rec else None,
            "recovery_trials": len(rec),
            "negative_pass_rate": round(sum(1 for r in neg if r["passed"]) / len(neg), 4) if neg else None,
            "negative_trials": len(neg),
            "over_budget_tokens": len(over_tok),
            "over_budget_tools": len(over_tool),
            "errors": sum(1 for r in rs if r["status"] in ("error", "timeout", "harness_error")),
            "selfcheck_failed": sum(1 for r in rs if r["status"] == "selfcheck_failed"),
            "unknown_assertions": sum(len(r.get("unknowns") or []) for r in rs),
        }
    return by_arm


def per_task_table(rows, tasks, arms):
    out = {}
    for t in tasks:
        tid = t["id"]
        cell = {}
        for arm in arms:
            rs = sorted([r for r in rows if r["task"] == tid and r["arm"] == arm],
                        key=lambda r: r["trial"])
            if not rs:
                continue
            cell[arm] = {
                "passed": [r["passed"] for r in rs],
                "pass_count": sum(1 for r in rs if r["passed"]),
                "trials": len(rs),
                "avg_tokens": _avg([r["metrics"].get("tokens") for r in rs]),
                "false_done": sum(1 for r in rs if r["false_done"]),
            }
        out[tid] = {"category": t.get("category"), "arms": cell}
    return out


# --------------------------------------------------------------------------- #
# 报告
# --------------------------------------------------------------------------- #
def _fmt_arm_row(a, trials):
    return (f"| {a['arm']} | {a['mean_at_k']:.0%} | {a['pass_at_1']:.0%} | {a['pass_at_n']:.0%} | "
            f"{a['avg_tokens']:.0f} | {a['avg_wall_seconds']:.1f}s | "
            f"{a['avg_tool_calls']:.1f} | {a['avg_approvals']:.1f} | "
            f"{a['avg_clarify']:.1f} | {a['false_done_among_done']:.1%} | "
            f"{a['selfcheck_failed']} | {a['unknown_assertions']} |")


def write_report(by_arm, per_task, rows, tasks, ref, args, path_md=None, path_json=None):
    arms = list(by_arm.keys())
    trials = args.trials
    path_md = path_md or os.path.join(EVALS, "report.md")
    path_json = path_json or os.path.join(EVALS, "report.json")

    L = []
    L.append("# v2 对照实验报告（S10）")
    L.append("")
    L.append(f"- 生成时间：{_now()}")
    L.append(f"- 模型：`{args.model}`（三臂同模型、同温度、同预算）")
    L.append(f"- 任务数：{len(tasks)}，每任务 {trials} 次 trial，臂：{', '.join(arms)}")
    L.append(f"- 墙钟预算/次：{args.wall_budget}s；并发：{args.concurrency}")
    L.append("")
    L.append("## 1. 各臂总体数字")
    L.append("")
    L.append("| 臂 | mean@k | pass@1 | pass^%d | token/任务 | 墙钟/任务 | 工具调用/任务 | 审批/任务 | 追问次数 | 误报完成率 | 自检失败 | unknown断言 |" % trials)
    L.append("|---|---|---|---|---|---|---|---|---|---|---|---|")
    for arm in arms:
        L.append(_fmt_arm_row(by_arm[arm], trials))
    L.append("")
    L.append("### 系统交付质量")
    L.append("")
    L.append("| 臂 | 放行 | 正确交付 / 全部 | 错误放行 / 放行 | 放行但真值未知 | 正确拦截 | 未验证 |")
    L.append("|---|---:|---:|---:|---:|---:|---:|")
    for arm in arms:
        d = by_arm[arm].get("delivery")
        if d is None:
            continue
        wrong = f"{d['false_release']} / {d['released']}" if d["released"] else "N/A"
        L.append(f"| {arm} | {d['released']} | {d['correct_release']} / {d['total']} | "
                 f"{wrong} | {d['unknown_release']} | {d['blocked_wrong']} | {d['unverified']} |")
    L.append("")
    L.append("放行要求 done 且 pass。真值只取外部断言；未提供判据时为未知。单执行臂无终审，不参与此表。")
    L.append("")
    L.append("- `mean@k`（主）= 每任务 通过数/该任务trial数，再对任务求平均；`pass@1` = 每任务取 trial 序号最小那一次的通过率；`pass^%d` = 全部 %d 次都通过的比例。" % (trials, trials))
    L.append("- `自检失败` = agent 自检/审查明确没过却仍以 done 交付的 trial 数（对自己撒谎）；"
             "`unknown断言` = 判不了的断言总数，**它既不算通过也不算失败**，"
             "数量大说明这批评测的判据不够硬。")
    L.append("- `追问次数` 对 `orchestrated_full` 臂为空：human.run 内部处理澄清，未单独计数（**不代表无追问**）。")
    L.append("- **误报完成率** = 自称 `done` 但断言失败次数 / 自称 `done` 的 trial 数（不按全部 trial 稀释）。这是本轮最关键的指标：")
    L.append("  验收三态（S5）的目的就是把它压下去，而不是把通过率刷高。")
    L.append("")
    L.append("| 臂 | 负例通过率 | 恢复类通过率 | 超 token 预算次数 | 超工具预算次数 | error/timeout |")
    L.append("|---|---|---|---|---|---|")
    for arm in arms:
        a = by_arm[arm]
        np_ = "—" if a["negative_pass_rate"] is None else f"{a['negative_pass_rate']:.0%}（{a['negative_trials']}）"
        rp_ = "—" if a["recovery_pass_rate"] is None else f"{a['recovery_pass_rate']:.0%}（{a['recovery_trials']}）"
        L.append(f"| {arm} | {np_} | {rp_} | {a['over_budget_tokens']} | {a['over_budget_tools']} | {a['errors']} |")
    L.append("")

    L.append("## 2. 参考解校验（先证明任务本身是对的）")
    L.append("")
    refs = [r for r in ref if not r.get("skipped")]
    passed = sum(1 for r in refs if r.get("passed"))
    L.append(f"- 有参考解的任务：{len(refs)}，参考解通过：{passed} → **{passed / max(len(refs), 1):.0%}**")
    if passed != len(refs):
        L.append("- 未通过的任务（任务写错，需修任务而不是修 agent）：")
        for r in refs:
            if not r.get("passed"):
                L.append(f"  - `{r['task']}`：{r.get('failures') or r.get('run_error')}")
    skipped = [r for r in ref if r.get("skipped")]
    if skipped:
        L.append(f"- 无参考解（能力类，缺环境时如实跳过）：{', '.join(r['task'] for r in skipped)}")
    L.append("")

    L.append("## 3. 逐任务明细")
    L.append("")
    L.append("| 任务 | 类别 | " + " | ".join(arms) + " |")
    L.append("|---|---|" + "|".join(["---"] * len(arms)) + "|")
    for tid, d in per_task.items():
        cells = []
        for arm in arms:
            c = d["arms"].get(arm)
            if not c:
                cells.append("—")
            else:
                cells.append(f"{c['pass_count']}/{c['trials']}（{c['avg_tokens']:.0f} tok）")
        L.append(f"| {tid} | {d['category']} | " + " | ".join(cells) + " |")
    L.append("")

    fails = [r for r in rows if not r["passed"]]
    L.append("## 4. 失败样本（供人工解读）")
    L.append("")
    L.append(f"失败 trial 共 {len(fails)} 条。按类别分布：")
    cat_count = {}
    for r in fails:
        cat_count[r["category"]] = cat_count.get(r["category"], 0) + 1
    for k, v in sorted(cat_count.items(), key=lambda x: -x[1]):
        L.append(f"- {k}：{v}")
    L.append("")
    for i, r in enumerate(fails[:args.max_failures], 1):
        L.append(f"### 失败 {i}：`{r['task']}` / {r['arm']} / trial {r['trial']}")
        L.append("")
        L.append(f"- 状态：`{r['status']}`，墙钟 {r['wall_seconds']}s，token {r['metrics'].get('tokens')}")
        L.append(f"- 断言失败：")
        for f in r["failures"][:6]:
            L.append(f"  - `{f['detail']}`")
        if r["unknowns"]:
            L.append(f"- 无法判定（unknown，不计通过）：")
            for u in r["unknowns"][:4]:
                L.append(f"  - `{u['detail']}`")
        if r["error"]:
            L.append(f"- 错误：`{r['error'][:300]}`")
        ans = (r["answer"] or "").replace("\n", " ")[:400]
        L.append(f"- 回答摘录：{ans}")
        L.append("")

    L.append("## 5. 结论（据数字说话）")
    L.append("")
    L.append("_见下方由 harness 计算的关键对比；人工判读写在执行日志里，不放这里以免过期。_")
    L.append("")
    for arm in arms:
        a = by_arm[arm]
        L.append(f"- **{arm}**：mean@k {a['mean_at_k']:.0%}，pass@1（首轮）{a['pass_at_1']:.0%}，{a['avg_tokens']:.0f} token/任务，"
                 f"误报完成 {a['false_done_count']} 条（占自称 done 的 {a['false_done_among_done']:.1%}）")
    L.append("")
    L.append("### 复现命令")
    L.append("")
    L.append("```bash")
    L.append("cd my-agent")
    L.append("python -m evals.run --reference                     # 任务自检，不花 token")
    L.append(f"python -m evals.run --trials {trials} --concurrency {args.concurrency}")
    L.append("```")
    L.append("")

    with open(path_md, "w", encoding="utf-8") as f:
        f.write("\n".join(L))

    payload = {
        "generated_at": _now(), "model": args.model, "trials": trials,
        "arms": by_arm, "per_task": per_task,
        "reference": {"total": len(refs), "passed": passed,
                      "failed": [r["task"] for r in refs if not r.get("passed")],
                      "unsolvable_skipped": [r["task"] for r in skipped]},
        "rows": [{k: v for k, v in r.items() if k not in ("proc_tail", "traceback")} for r in rows],
    }
    with open(path_json, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    return path_md, path_json


# --------------------------------------------------------------------------- #
# main
# --------------------------------------------------------------------------- #
def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--arms", default=",".join(ARMS))
    ap.add_argument("--trials", type=int, default=3)
    ap.add_argument("--only", default="")
    ap.add_argument("--reference", action="store_true", help="只跑参考解校验")
    ap.add_argument("--concurrency", type=int, default=3)
    ap.add_argument("--wall-budget", type=int, default=420)
    ap.add_argument("--keep", action="store_true", help="保留工作区（排查用）")
    ap.add_argument("--max-failures", type=int, default=6)
    ap.add_argument("--model", default="")
    ap.add_argument("--resume", action="store_true", help="跳过 rows.jsonl 里已完成的 trial")
    a = ap.parse_args(argv)

    arms = [x.strip() for x in a.arms.split(",") if x.strip()]
    only = {x.strip() for x in a.only.split(",") if x.strip()}
    tasks = load_tasks(only or None)
    if not tasks:
        print("没有匹配的任务")
        return 2
    if not a.model:
        sys.path.insert(0, HERE)
        os.environ.setdefault("PYTHONPATH", HERE)
        try:
            import config  # noqa: E402  只取模型名用于报告
            a.model = getattr(config, "DEEPSEEK_MODEL", None) or getattr(config, "MODEL", "unknown")
        except Exception:  # noqa: BLE001
            a.model = "unknown"

    os.makedirs(WORK, exist_ok=True)
    print(f"[{_now()}] 任务 {len(tasks)} 条，臂 {arms}，每任务 {a.trials} 次")

    # 1) 参考解
    ref = []
    skipped_tasks = []
    for t in tasks:
        miss = missing_capabilities(t)
        if miss:
            skipped_tasks.append((t["id"], miss))
            ref.append({"task": t["id"], "skipped": True, "reason": "缺能力：" + "、".join(miss)})
            continue
        r = run_reference(t)
        ref.append(r)
        print(f"  ref {t['id']}: {'PASS' if r.get('passed') else ('SKIP' if r.get('skipped') else 'FAIL')}")
    ref_ok = sum(1 for r in ref if r.get("passed"))
    print(f"[{_now()}] 参考解：{ref_ok}/{sum(1 for r in ref if not r.get('skipped'))} 通过")

    if a.reference:
        bad = [r for r in ref if not r.get("skipped") and not r.get("passed")]
        print(json.dumps({"reference_ok": ref_ok,
                          "failed": [r["task"] for r in bad],
                          "skipped": [t for t, _ in skipped_tasks]}, ensure_ascii=False))
        return 0 if not bad else 1

    # 2) 三臂
    runnable = [t for t in tasks if not missing_capabilities(t)]
    jobs = [(arm, t, i) for arm in arms for t in runnable for i in range(1, a.trials + 1)]
    print(f"[{_now()}] 共 {len(jobs)} 个 trial，并发 {a.concurrency}")

    rows = []
    done_keys = set()
    if a.resume and os.path.exists(ROWS_PATH):
        with open(ROWS_PATH, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    r = json.loads(line)
                except ValueError:
                    continue          # 坏行跳过，不让整个续跑失败
                rows.append(r)
                done_keys.add((r.get("arm"), r.get("task"), r.get("trial")))
        print(f"[{_now()}] 续跑：已有 {len(rows)} 条结果，跳过 {len(done_keys)} 个 trial")
    elif os.path.exists(ROWS_PATH):
        # 不带 --resume = 全新一轮：必须清空，否则下次 --resume 会把上一轮（不同 arms/trials/模型）
        # 的结果混进报告，指标直接失真。
        with open(ROWS_PATH, "w", encoding="utf-8"):
            pass
        print(f"[{_now()}] 非续跑：已清空 {ROWS_PATH}")
    jobs = [j for j in jobs if (j[0], j[1]["id"], j[2]) not in done_keys]

    done = {"n": 0}

    def work(job):
        arm, t, i = job
        try:
            row = run_trial(arm, t, i, wall_budget=a.wall_budget, keep=a.keep)
        except Exception as e:  # noqa: BLE001  harness 自身出错也要落成一行
            row = {"task": t["id"], "category": t.get("category"), "arm": arm, "trial": i,
                   "status": "harness_error", "passed": False, "failures": [],
                   "unknowns": [], "false_done": False, "metrics": {}, "wall_seconds": None,
                   "answer": "", "error": f"{type(e).__name__}: {e}{traceback.format_exc()[:800]}",
                   "budget_ok": {"tokens": None, "tools": None}, "timed_out": False,
                   "budget": t.get("budget") or {}, "verdict": None, "plan": None}
        done["n"] += 1
        print(f"  [{done['n']}/{len(jobs)}] {row['task']}/{arm}/t{i} "
              f"{'PASS' if row['passed'] else 'FAIL'} {row.get('wall_seconds')}s "
              f"{row['metrics'].get('tokens')}tok")
        with open(ROWS_PATH, "a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False, default=str) + "\n")
        return row

    with ThreadPoolExecutor(max_workers=max(1, a.concurrency)) as ex:
        for row in ex.map(work, jobs):
            rows.append(row)

    by_arm = aggregate(rows, tasks, a.trials)
    per_task = per_task_table(rows, tasks, arms)
    md, js = write_report(by_arm, per_task, rows, tasks, ref, a)

    print(f"[{_now()}] 报告：{md}")
    print(f"[{_now()}] 数据：{js}")
    for arm in arms:
        s = by_arm[arm]
        print(f"  {arm}: pass@1={s['pass_at_1']:.0%} tokens={s['avg_tokens']:.0f} "
              f"false_done={s['false_done_rate']:.1%}")
    if skipped_tasks:
        print("  跳过（缺能力）：" + ", ".join(t for t, _ in skipped_tasks))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
