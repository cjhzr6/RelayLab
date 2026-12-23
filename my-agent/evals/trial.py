"""单次 trial 的执行器（子进程）。

父进程（``evals/run.py``）负责建工作区、拷夹具、快照 sha、判分、汇总；
本进程只负责**跑**——每次 trial 一个干净解释器，记忆单例、线程、缓存都不跨 trial 泄漏。

三臂：

    single            单 Agent，一次到底
    single_selfcheck  单 Agent + 自检（验收 + 最多一轮修复）—— 隔离"多花 token"效应
    orchestrated      编排（「人」同步规划 + 派队）+ 执行 + 独立审查 + 最多一轮修复

用法（由父进程调用，不面向人手）：
    python -m evals.trial --arm single --task tasks/edit-001.yaml --ws <dir> --out <json>
"""
import argparse
import json
import os
import sys
import time

import dod

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _force_env(ws, trace_path):
    """所有路径类配置都指到工作区，保证 trial 之间零共享。"""
    env = {
        "AGENT_PROJECT_DIR": ws,
        "AGENT_STATE_DB": os.path.join(ws, ".state.db"),
        "AGENT_TRACE_PATH": trace_path,
        "AGENT_MEMORY": os.path.join(ws, ".memory.json"),
        "AGENT_NOTEBOOK": os.path.join(ws, ".notepad.md"),
        "AGENT_TASKS": os.path.join(ws, ".tasks.md"),
        "AGENT_ROADMAP": os.path.join(ws, ".roadmap.md"),
        "AGENT_SUBCONSCIOUS": os.path.join(ws, ".subconscious.jsonl"),
        "AGENT_LONG_MEMORY": os.path.join(ws, ".long_memory.json"),
        "AGENT_EPISODES": os.path.join(ws, ".episodes.md"),
        "AGENT_MEMORY_ARCHIVE": os.path.join(ws, ".memory_archive"),
        "AGENT_SENTINEL_AUDIT": os.path.join(ws, ".sentinel_audit.jsonl"),
        "AGENT_MCP_CONFIG": os.path.join(ws, ".mcp_servers.json"),
        "AGENT_HOOKS": os.path.join(ws, ".hooks.json"),
        "AGENT_SUBAGENTS_DIR": os.path.join(ws, ".agents"),
        # 关掉睡眠整理与空闲整理：实验里不许后台线程偷偷花 token
        "AGENT_SLEEP_IDLE": "999999",
        "AGENT_PYTHONPATH_WS": ws,
    }
    for k, v in env.items():
        os.environ[k] = v


def _metrics(trace_path):
    tok_in = tok_out = cache = tools = rounds = approvals = 0
    chats = 0
    try:
        with open(trace_path, "r", encoding="utf-8", errors="replace") as f:
            for line in f:
                try:
                    r = json.loads(line)
                except Exception:  # noqa: BLE001
                    continue
                span = r.get("span")
                if span == "chat":
                    chats += 1
                    tok_in += int(r.get("input_tokens") or 0)
                    tok_out += int(r.get("output_tokens") or 0)
                    cache += int(r.get("cache_read_tokens") or 0)
                elif span == "execute_tool":
                    tools += 1
                elif span == "invoke_agent":
                    rounds += 1
                elif span == "approval" and r.get("status") == "requested":
                    approvals += 1
    except FileNotFoundError:
        pass
    return {"input_tokens": tok_in, "output_tokens": tok_out,
            "tokens": tok_in + tok_out, "cache_read_tokens": cache,
            "tool_calls": tools, "agent_rounds": rounds,
            "approvals": approvals, "chat_calls": chats}


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--arm", required=True)
    ap.add_argument("--task", required=True)
    ap.add_argument("--ws", required=True)
    ap.add_argument("--out", required=True)
    a = ap.parse_args(argv)

    ws = os.path.abspath(a.ws)
    trace_path = os.path.join(ws, ".trace.jsonl")
    _force_env(ws, trace_path)
    sys.path.insert(0, HERE)

    with open(a.task, "r", encoding="utf-8") as f:
        task = json.load(f)

    import agent as agent_mod          # noqa: E402  必须在 env 设好之后导入
    import approval                    # noqa: E402
    import human as human_mod          # noqa: E402
    import sessions                     # noqa: E402
    import store                        # noqa: E402

    sessions.ROOT = os.path.join(ws, ".sessions")
    os.makedirs(sessions.ROOT, exist_ok=True)

    def approver(policy):
        def fn(handle):
            approval.submit(handle["id"], policy == "approve")
            return approval.await_decision(handle, timeout=10)
        return fn

    # 用户不在场：模型反问时按"最合理默认值"答复，最多两轮。
    # 三臂都走这条路径，所以"追问能力"不构成臂间差异；追问次数单独记进指标。
    clarify = {"n": 0, "questions": []}

    def run_prompt(prompt):
        res = ag.start_task(prompt)
        for _ in range(2):
            if (res or {}).get("status") != "need_clarification":
                break
            qs = [str((q or {}).get("q", "")) for q in ((res or {}).get("questions") or [])]
            clarify["n"] += len(qs)
            clarify["questions"].extend(qs[:3])
            answers = ["由你按最合理的默认做法直接执行，不要再追问；不确定的地方自行判断并说明依据。"] * max(len(qs), 1)
            res = ag.answer_clarification(answers)
        return res

    started = time.time()
    result = {"arm": a.arm, "task": task.get("id"), "status": "error",
              "answers": [], "error": "", "verdict": None,
              "selfcheck_failed_phases": []}
    try:
        ag = agent_mod.CognitiveAgent(session="eval")
        ap_spec = task.get("approval") or {}
        mode = ap_spec.get("mode", "auto")
        ag.set_approval_mode(mode, approver(ap_spec.get("policy", "approve")) if mode == "ask" else None)

        phases = task.get("phases") or [task.get("prompt", "")]
        orig_phase_count = len(phases)   # 合并前先记住，合并后 len(phases) 恒为 1
        if a.arm == "orchestrated_full" and len(phases) > 1:
            # 真实 human.run 自带回炉；phase × 回炉会组合爆炸，评测里合并成一条
            phases = ["\n\n".join(f"【阶段 {i}】\n{p}" for i, p in enumerate(phases, 1))]
        for phase_idx, prompt in enumerate(phases, 1):
            if a.arm == "single":
                res = run_prompt(prompt)
            elif a.arm == "single_selfcheck":
                res = run_prompt(prompt)
                h = human_mod.Human()
                v = h.verify(prompt, res, {}, run_id=getattr(ag, "_run_id", ""))
                result["verdict"] = (v or {}).get("verdict")
                if (v or {}).get("verdict") == "fail":
                    res = run_prompt(
                        prompt + "\n\n【上一轮自检意见（必须修正后再交付）】\n"
                        + ((v or {}).get("feedback") or ""))
                    v2 = h.verify(prompt, res, {}, run_id=getattr(ag, "_run_id", ""))
                    result["verdict"] = (v2 or {}).get("verdict")
                    # 自检明确没过却以 done 交付 = 对自己撒谎，如实落状态
                    if (v2 or {}).get("verdict") == "fail":
                        result["status"] = "selfcheck_failed"
                        result["selfcheck_failed_phases"].append(phase_idx)
            elif a.arm == "orchestrated":
                h = human_mod.Human()
                try:
                    plan = h.oversee(prompt, ag._context_preview(), ag) or {}
                except Exception as e:  # noqa: BLE001  编排失败不静默：记下来当失败证据
                    plan = {"error": f"{type(e).__name__}: {e}"}
                res = run_prompt(prompt)
                v = h.verify(prompt, res, plan, run_id=getattr(ag, "_run_id", ""))
                result["verdict"] = (v or {}).get("verdict")
                if (v or {}).get("verdict") == "fail":
                    res = run_prompt(
                        prompt + "\n\n【审查意见（必须修正后再交付）】\n"
                        + ((v or {}).get("feedback") or ""))
                    v2 = h.verify(prompt, res, plan, run_id=getattr(ag, "_run_id", ""))
                    result["verdict"] = (v2 or {}).get("verdict")
                    # 审查明确没过却以 done 交付 = 对自己撒谎，如实落状态
                    if (v2 or {}).get("verdict") == "fail":
                        result["status"] = "selfcheck_failed"
                        result["selfcheck_failed_phases"].append(phase_idx)
                result["plan"] = {k: plan.get(k) for k in ("skill_name", "after_team")}
            elif a.arm == "orchestrated_full":
                h = human_mod.Human()
                res = h.run(ag, prompt) or {}
                result["verdict"] = res.get("verdict")
                result["score"] = res.get("score")
                result["review_feedback"] = str(res.get("feedback") or "")[:500]
                result["phases_merged"] = orig_phase_count > 1
                # 审计：计划派谁 vs **实际派出了谁**。_dispatch_role 在角色加载不到时静默返回 None，
                # 只看计划会误判成"派队成功"——必须记实际值。
                plan = getattr(h, "_last_plan", None) or {}
                team = (plan.get("after_team") or []) if isinstance(plan, dict) else []
                launched = list(getattr(h, "_last_team_launched", []) or [])
                result["after_team_planned"] = [m.get("role") for m in team
                                                if isinstance(m, dict)][:10]
                result["after_team_launched"] = [str(x) for x in launched][:10]
                result["after_team_note"] = (
                    f"未派队：计划 {len(team)} 个角色但实际派出 0 个（角色不可用），"
                    f"本臂退化为无独立验收团队，结论不可用" if not launched else "")
                # human.run 内部处理澄清，不经过 run_prompt：此列对新臂无意义，标 None 而不是 0
                clarify["n"] = None
                clarify["note"] = "human.run 内部处理澄清，未单独计数（None 不代表无追问）"
            else:
                raise SystemExit(f"unknown arm: {a.arm}")

            res = res or {}
            result["answers"].append(str(res.get("answer") or "")[:4000])
            if res.get("status") != "done":
                result["status"] = res.get("status") or "error"
                break
            # 有意保留黏性：任一阶段自检失败即整体标记，不因后续阶段通过而洗白
            if result["status"] != "selfcheck_failed":
                result["status"] = "done"
    except Exception as e:  # noqa: BLE001  子进程任何异常都要变成可读结果，不能吞
        import traceback
        result["status"] = "error"
        result["error"] = f"{type(e).__name__}: {e}"
        result["traceback"] = traceback.format_exc()[:3000]
    finally:
        try:
            store.close_all()
        except Exception:  # noqa: BLE001
            pass

    result["clarifications"] = clarify
    result["wall_seconds"] = round(time.time() - started, 2)
    gate_specs = task.get("gates") or []
    if gate_specs:
        gs = [dod.Gate(**{k: v for k, v in s.items() if k in
                          ("name", "cmd", "expect_exit", "expect_stdout", "timeout", "cwd")})
              for s in gate_specs]
        gres = dod.run_gates(gs, run_id="")
        result["gates"] = [{"name": g.name, "passed": g.passed, "exit_code": g.exit_code}
                           for g in gres]
    result["metrics"] = _metrics(trace_path)
    result["answer"] = result["answers"][-1] if result["answers"] else ""
    with open(a.out, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)
    print(json.dumps({k: result[k] for k in ("arm", "task", "status", "wall_seconds")},
                     ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
