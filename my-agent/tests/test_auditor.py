"""S11-C：独立审计者只采外部事实，不读被审查方的自我汇报。全部不联网。"""
import json
import time
import types

import pytest

import auditor
import handoff
import human as human_mod
import sessions
import store


@pytest.fixture(autouse=True)
def fresh(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_STATE_DB", str(tmp_path / "state.db"))
    monkeypatch.setattr(sessions, "ROOT", str(tmp_path / "sessions"))
    store.close_all()
    yield
    store.close_all()


def _resp(text):
    return types.SimpleNamespace(
        choices=[types.SimpleNamespace(message=types.SimpleNamespace(content=text))],
        usage=types.SimpleNamespace(prompt_tokens=10, completion_tokens=5))


class FakeClient:
    def __init__(self, text):
        self.text = text
        self.seen = None
        self.chat = types.SimpleNamespace(completions=types.SimpleNamespace(create=self._create))

    def _create(self, **kw):
        self.seen = kw["messages"]
        return _resp(self.text)


def test_auditor_never_reads_handoff(monkeypatch, tmp_path):
    """审计者不读汇报板：模块里没有 handoff，且把 recent_text 换成炸药也不报错。"""
    assert "handoff" not in auditor.__dict__

    def _boom(*a, **k):
        raise AssertionError("审计者不该读 handoff")

    monkeypatch.setattr(handoff, "recent_text", _boom)
    ev = auditor.collect_evidence("", project_dir=str(tmp_path), answer="")
    assert ev.changed_files == []


def test_changed_files_with_real_sha(tmp_path):
    """真实写一个文件后，changed_files 含它且 sha 与实际内容一致。"""
    import hashlib
    f = tmp_path / "out.txt"
    f.write_text("hello", encoding="utf-8")
    snap = auditor.snapshot(str(tmp_path), since=time.time() - 60)
    assert "out.txt" in snap
    assert snap["out.txt"] == hashlib.sha256(b"hello").hexdigest()


def test_baseline_unknown_is_reported(tmp_path):
    """没有 run_id → 基线未知，必须如实记 unknown，不许猜。"""
    ev = auditor.collect_evidence("", project_dir=str(tmp_path), answer="")
    assert ev.changed_files == []
    assert any("基线未知" in u for u in ev.unknown)
    assert "unknown" in ev.text


def test_tool_outcomes_counted(tmp_path):
    """往 store 插 done/failed 记录，计数与失败明细要对。"""
    rid = "run_test_1"
    store.run_create(rid, "s", "t")
    for i, (status, payload) in enumerate([
        ("done", {"ok": True, "code": "ok", "error": "", "data": "x"}),
        ("failed", {"ok": False, "code": "exit_code", "error": "命令退出码 2", "data": "boom"}),
    ]):
        tcid = store.tool_call_start(rid, "step1", "run_command", "{}", "h%d" % i,
                                     side_effect="project_write", idempotency_key="k%d" % i)
        store.tool_call_finish(tcid, status, json.dumps(payload, ensure_ascii=False))
    ev = auditor.collect_evidence(rid, project_dir=str(tmp_path), answer="")
    assert ev.tool_outcomes.get("done") == 1
    assert ev.tool_outcomes.get("failed") == 1
    assert ev.failed_tools and ev.failed_tools[0][0] == "run_command"
    assert any("exit_code" in c[1] for c in ev.commands) or ev.commands


def test_claimed_but_missing_file_is_flagged(tmp_path):
    """agent 称产出 report.md 但文件不存在 → 必须列进「陈述与事实不符」。"""
    ev = auditor.collect_evidence("", project_dir=str(tmp_path),
                                  answer="我已生成 report.md 与 main.py")
    assert any("report.md" in m for m in ev.mismatches)
    assert "陈述与事实不符" in ev.text


def test_verify_prompt_does_not_trust_self_reports(monkeypatch, tmp_path):
    """验收提示词：不再含「其他成员近期汇报」，且 agent 陈述被标为不是事实。"""
    h = human_mod.Human()
    h.client = FakeClient('{"accepted": true, "score": 90, "feedback": ""}')
    monkeypatch.setattr(h, "_look_at_results", lambda *a, **k: ("", []))
    v = h.verify("做点东西", {"status": "done", "answer": "产物已生成：out.html"}, {},
                 run_id="", gate_evidence="[gate] PASS")
    assert v["verdict"] in ("pass", "fail", "unverified")
    prompt = "\n".join(m["content"] for m in h.client.seen)
    assert "其他成员近期汇报" not in prompt
    assert "自我陈述（不是事实" in prompt
    assert "审计者采集的外部事实" in prompt
    assert "完成门禁结果" in prompt
