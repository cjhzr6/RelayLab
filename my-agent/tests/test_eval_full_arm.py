"""orchestrated_full 臂的测试：默认臂不变、源码分支存在、结果字段齐全。不联网、不打真模型。"""
import json
import os
from pathlib import Path

import evals.run as R
import evals.trial as T


def test_full_arm_not_in_default_arms():
    """新臂不在默认 ARMS 里（默认评测成本不涨 1/3）。"""
    assert R.ARMS == ("single", "single_selfcheck", "orchestrated")


def test_full_arm_in_desc():
    """ARM_DESC 里有新臂的说明。"""
    assert "orchestrated_full" in R.ARM_DESC


def test_trial_source_has_branch_before_fallback():
    """trial.py 源码里有 orchestrated_full 分支，且在 raise SystemExit 兜底之前。"""
    src = (Path(T.__file__)).read_text(encoding="utf-8")
    branch = src.index('elif a.arm == "orchestrated_full":')
    fallback = src.index("raise SystemExit(f\"unknown arm:")
    assert branch < fallback
    assert "_last_plan" in src and "after_team_planned" in src


def test_full_arm_writes_verdict_and_team_evidence(tmp_path, monkeypatch):
    """用假 Human/CognitiveAgent 跑 main()，断言结果文件带 verdict/score/after_team_planned。"""
    import agent as agent_mod
    import human as human_mod

    class FakeAgent:
        def __init__(self, *a, **k):
            self._run_id = "test"

        def set_approval_mode(self, *a, **k):
            pass

    class FakeHuman:
        _last_plan = {"after_team": [{"role": "code-reviewer"}, {"role": "tester"}]}
        _last_team_launched = ["subagent_code-reviewer", "subagent_tester"]

        def run(self, ag, task):
            return {"status": "done", "answer": "x", "verdict": "pass",
                    "score": 90, "feedback": ""}

    monkeypatch.setattr(agent_mod, "CognitiveAgent", FakeAgent)
    monkeypatch.setattr(human_mod, "Human", FakeHuman)

    ws = tmp_path / "ws"
    ws.mkdir()
    task_path = ws / "task.json"
    task_path.write_text(json.dumps({"id": "fake-001", "prompt": "do it"}), encoding="utf-8")
    out_path = ws / "result.json"

    # trial.main 会改写全局 env（_force_env），跑完还原，避免污染其他测试
    env_backup = dict(os.environ)
    try:
        rc = T.main(["--arm", "orchestrated_full", "--task", str(task_path),
                     "--ws", str(ws), "--out", str(out_path)])
    finally:
        os.environ.clear()
        os.environ.update(env_backup)

    assert rc == 0
    result = json.loads(out_path.read_text(encoding="utf-8"))
    assert result["status"] == "done"
    assert result["verdict"] == "pass"
    assert result["score"] == 90
    assert result["after_team_planned"] == ["code-reviewer", "tester"]
    assert result["after_team_launched"] == ["subagent_code-reviewer", "subagent_tester"]
    assert result["after_team_note"] == ""


def test_full_arm_flags_silent_team_degradation(tmp_path, monkeypatch):
    """计划有角色但一个都没派出去（角色加载不到）→ 必须显式标退化，不能装作派队成功。"""
    import agent as agent_mod
    import human as human_mod

    class FakeAgent:
        def __init__(self, *a, **k):
            self._run_id = "test"

        def set_approval_mode(self, *a, **k):
            pass

    class FakeHuman:
        _last_plan = {"after_team": [{"role": "code-reviewer"}]}
        _last_team_launched = []          # 计划 1 个，实际派出 0 个

        def run(self, ag, task):
            return {"status": "done", "answer": "x", "verdict": "pass",
                    "score": 90, "feedback": ""}

    monkeypatch.setattr(agent_mod, "CognitiveAgent", FakeAgent)
    monkeypatch.setattr(human_mod, "Human", FakeHuman)

    ws = tmp_path / "ws2"
    ws.mkdir()
    task_path = ws / "task.json"
    task_path.write_text(json.dumps({"id": "fake-002", "prompt": "do it"}), encoding="utf-8")
    out_path = ws / "result.json"

    env_backup = dict(os.environ)
    try:
        T.main(["--arm", "orchestrated_full", "--task", str(task_path),
                "--ws", str(ws), "--out", str(out_path)])
    finally:
        os.environ.clear()
        os.environ.update(env_backup)

    result = json.loads(out_path.read_text(encoding="utf-8"))
    assert result["after_team_planned"] == ["code-reviewer"]
    assert result["after_team_launched"] == []
    assert "退化为无独立验收团队" in result["after_team_note"]
    assert result["clarifications"]["n"] is None
