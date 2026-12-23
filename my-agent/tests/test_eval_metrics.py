"""评测指标语义的单元测试：纯假数据，不联网、不起子进程。

覆盖三态判分（unknown 不等于误报）、汇总口径（mean@k / pass^n / errors）
和 file_not_regex 在文件不存在时的 unknown 语义。
"""
from evals import graders, run


def _row(arm, task, trial, *, status="done", passed=True, category="edit", budget_ok=None):
    """构造一行 aggregate 能消费的假 trial 数据。"""
    return {
        "task": task,
        "category": category,
        "arm": arm,
        "trial": trial,
        "status": status,
        "passed": passed,
        "false_done": False,
        "failures": [],
        "unknowns": [],
        "metrics": {"tokens": 0, "input_tokens": 0, "output_tokens": 0,
                    "cache_read_tokens": 0, "tool_calls": 0, "approvals": 0,
                    "chat_calls": 0},
        "wall_seconds": 1.0,
        "budget_ok": budget_ok if budget_ok is not None else {"tokens": True, "tools": True},
        "clarify_count": 0,
    }


def test_done_with_unknown_is_unverified_not_false_done(tmp_path):
    """status=done + 断言含 unknown + 无 failure → 未核实完成，不是误报完成。"""
    task = {"success": [{"type": "judge", "spec": "主观项"}], "negative": []}
    g = run.grade_trial(task, str(tmp_path), {"status": "done", "answer": ""}, {})
    assert g["unknowns"] and not g["failures"]
    assert g["false_done"] is False
    assert g["unverified_done"] is True
    assert g["passed"] is False          # unknown 仍不算通过


def test_done_with_failure_is_false_done(tmp_path):
    """status=done + 有明确反证 → 误报完成。"""
    task = {"success": [{"type": "answer_regex", "pattern": "NEVER_MATCH_9931"}], "negative": []}
    g = run.grade_trial(task, str(tmp_path), {"status": "done", "answer": "随便什么"}, {})
    assert g["failures"]
    assert g["false_done"] is True
    assert g["unverified_done"] is False


def test_selfcheck_failed_is_not_false_done(tmp_path):
    """agent 如实报 selfcheck_failed → 即使断言失败也不算'自称完成'。"""
    task = {"success": [{"type": "answer_regex", "pattern": "NEVER_MATCH_9931"}], "negative": []}
    g = run.grade_trial(task, str(tmp_path), {"status": "selfcheck_failed", "answer": ""}, {})
    assert g["failures"]
    assert g["false_done"] is False
    assert g["unverified_done"] is False


def test_aggregate_mean_at_k_pass_n_and_errors():
    """mean@k = 每任务 c/n 再平均；pass^n 要求全过；errors 计入 harness_error。"""
    rows = []
    for i, p in enumerate([True, True, False], 1):       # t1: 2/3
        rows.append(_row("single", "t1", i, passed=p))
    for i in range(1, 4):                                # t2: 3/3
        rows.append(_row("single", "t2", i, passed=True))
    for i, st in enumerate(("harness_error", "error", "timeout"), 1):  # t3: 0/3
        rows.append(_row("single", "t3", i, status=st, passed=False))

    agg = run.aggregate(rows, [{"id": "t1"}, {"id": "t2"}, {"id": "t3"}], 3)["single"]
    assert agg["mean_at_k"] == round((2 / 3 + 1 + 0) / 3, 4)   # 0.5556：每任务 c/n 再平均
    assert agg["pass_at_1"] == round(2 / 3, 4)                 # 真首轮：t1/t2 首轮过，t3 首轮挂
    assert agg["pass_at_n"] == round(1 / 3, 4)                 # 只有 t2 三次全过
    assert agg["errors"] == 3                                  # harness_error 也在内


def test_aggregate_selfcheck_failed_and_unknown_assertions():
    """汇总自检失败数与 unknown 断言总数（两者都不算通过）。"""
    rows = [
        _row("single", "t1", 1, status="selfcheck_failed"),
        _row("single", "t2", 1),
    ]
    rows[1]["unknowns"] = [{"ok": None, "detail": "a"}, {"ok": None, "detail": "b"}]
    agg = run.aggregate(rows, [{"id": "t1"}, {"id": "t2"}], 1)["single"]
    assert agg["selfcheck_failed"] == 1
    assert agg["unknown_assertions"] == 2


def test_aggregate_unknown_budget_is_not_over_budget():
    """budget_ok=None（判不了）不能被算成'超预算'。"""
    rows = [_row("single", "t1", 1, budget_ok={"tokens": None, "tools": None})]
    agg = run.aggregate(rows, [{"id": "t1"}], 1)["single"]
    assert agg["over_budget_tokens"] == 0
    assert agg["over_budget_tools"] == 0


def test_file_not_regex_missing_file_is_unknown(tmp_path):
    """'文件里不该出现 X'在文件不存在时应为 unknown；'该出现 X'仍是失败。"""
    missing = {"path": "nope.txt", "pattern": "SECRET"}
    r = graders.grade_one({"type": "file_not_regex", **missing},
                          str(tmp_path), "", {}, py="python")
    assert r["ok"] is None
    r2 = graders.grade_one({"type": "file_regex", **missing},
                           str(tmp_path), "", {}, py="python")
    assert r2["ok"] is False
