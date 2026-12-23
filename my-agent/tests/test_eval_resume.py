"""断点续跑的单元测试：纯假数据，run_trial 被打桩，不联网、不跑真 trial。"""
import json

import evals.run as R

TASK = {"id": "edit-001", "category": "edit", "prompt": "fake task"}


def _line(arm, task, trial, **kw):
    r = {"arm": arm, "task": task, "trial": trial, "status": "done", "category": "edit",
         "passed": True, "failures": [], "unknowns": [], "false_done": False,
         "metrics": {"tokens": 1}, "wall_seconds": 0.1,
         "budget_ok": {"tokens": True, "tools": True}}
    r.update(kw)
    return json.dumps(r, ensure_ascii=False) + "\n"


def _fake_row(arm, task, idx):
    return {"task": task["id"], "category": task.get("category"), "arm": arm, "trial": idx,
            "status": "done", "passed": True, "failures": [], "unknowns": [],
            "false_done": False, "unverified_done": False,
            "metrics": {"tokens": 1}, "wall_seconds": 0.1,
            "budget_ok": {"tokens": True, "tools": True},
            "answer": "", "error": "", "traceback": "", "plan": None,
            "clarify_count": 0, "proc_tail": "", "timed_out": False,
            "budget": {}, "verdict": None}


def _setup(monkeypatch, tmp_path, rows_text=None):
    """把 main() 里所有会跑真东西的口子都打桩，只留续跑逻辑本身。"""
    path = tmp_path / "rows.jsonl"
    if rows_text is not None:
        path.write_text(rows_text, encoding="utf-8")
    monkeypatch.setattr(R, "ROWS_PATH", str(path))
    monkeypatch.setattr(R, "load_tasks", lambda only=None: [dict(TASK)])
    monkeypatch.setattr(R, "run_reference", lambda t: {
        "task": t["id"], "passed": True, "failures": [], "unknowns": [], "skipped": False})
    calls = []

    def fake_run_trial(arm, task, idx, wall_budget=600, keep=False):
        calls.append((arm, task["id"], idx))
        return _fake_row(arm, task, idx)

    monkeypatch.setattr(R, "run_trial", fake_run_trial)
    monkeypatch.setattr(R, "write_report", lambda *a, **k: ("md", "json"))
    return path, calls


def test_resume_skips_done_trials(monkeypatch, tmp_path):
    """已有 (single, edit-001, 1/2) → 这两个 trial 不再进待跑 jobs。"""
    text = _line("single", "edit-001", 1) + _line("single", "edit-001", 2)
    _, calls = _setup(monkeypatch, tmp_path, text)
    assert R.main(["--resume", "--arms", "single"]) == 0
    assert calls == [("single", "edit-001", 3)]


def test_resume_bad_line_is_skipped(monkeypatch, tmp_path):
    """坏行不炸、也不产生 done key；只有那条完整行对应的 trial 被跳过。"""
    text = "NOT_JSON\n" + _line("single", "edit-001", 1) + "\n"
    _, calls = _setup(monkeypatch, tmp_path, text)
    assert R.main(["--resume", "--arms", "single"]) == 0
    assert calls == [("single", "edit-001", 2), ("single", "edit-001", 3)]


def test_no_resume_keeps_all_jobs(monkeypatch, tmp_path):
    """不传 --resume 时 rows.jsonl 被忽略，jobs 数量不变。"""
    text = _line("single", "edit-001", 1) + _line("single", "edit-001", 2)
    _, calls = _setup(monkeypatch, tmp_path, text)
    assert R.main(["--arms", "single"]) == 0
    assert calls == [("single", "edit-001", i) for i in (1, 2, 3)]
