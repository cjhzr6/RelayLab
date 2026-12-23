"""S4：审批绑定到具体动作——并发不串台、改参数必须重审、过期拒绝、一次性消费。"""
import threading
import time

import pytest

import agent as agent_mod
import approval
import config
import sessions
import store


@pytest.fixture(autouse=True)
def fresh(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_STATE_DB", str(tmp_path / "state.db"))
    monkeypatch.setattr(sessions, "ROOT", str(tmp_path / "sessions"))
    store.close_all()
    yield
    store.close_all()


def _wait_and_withdraw(handle, decision, delay=0.05):
    threading.Timer(delay, lambda: approval.submit(handle["id"], decision)).start()
    return approval.await_decision(handle, timeout=5)


def test_two_concurrent_approvals_do_not_cross_talk():
    results = {}

    def worker(key, decision):
        h = approval.request_approval("run_command", {"command": f"echo {key}"}, "r1", f"s_{key}")
        results[key] = _wait_and_withdraw(h, decision)

    t1 = threading.Thread(target=worker, args=("a", True))
    t2 = threading.Thread(target=worker, args=("b", False))
    t1.start()
    t2.start()
    t1.join()
    t2.join()

    assert results == {"a": True, "b": False}   # 旧实现一次批准会把两个都放行
    rows = {r["shown_args"].split("·")[0].strip(): r["status"] for r in _all_approvals()}
    assert rows["run_command"] in ("approved", "rejected")
    statuses = sorted(r["status"] for r in _all_approvals())
    assert statuses == ["approved", "rejected"]


def test_one_approval_only_consumed_once():
    h = approval.request_approval("write_file", {"path": "a.txt", "content": "x"}, "r", "s")
    assert approval.consume(h["id"], h["nonce"], True) is True
    assert approval.consume(h["id"], h["nonce"], True) is False   # 重复消费无效
    assert approval.get(h["id"])["status"] == "approved"


def test_wrong_nonce_rejected():
    h = approval.request_approval("write_file", {"path": "a.txt", "content": "x"}, "r", "s")
    assert approval.consume(h["id"], "bogus-nonce", True) is False
    assert approval.get(h["id"])["status"] == "invalid"


def test_expired_approval_denied(monkeypatch):
    h = approval.request_approval("run_command", {"command": "echo hi"}, "r", "s", ttl=1)
    time.sleep(1.2)
    approval.submit(h["id"], True)
    assert approval.await_decision(h, timeout=1) is False
    assert approval.get(h["id"])["status"] == "expired"


def test_hash_binds_content_and_command():
    a = approval.canonical_args("write_file", {"path": "x.py", "content": "1"})
    b = approval.canonical_args("write_file", {"path": "x.py", "content": "2"})
    assert a != b                                   # 内容变了 → 不是同一个动作
    assert approval.action_hash("write_file", a) != approval.action_hash("write_file", b)

    c1 = approval.canonical_args("run_command", {"command": "git   status"})
    c2 = approval.canonical_args("run_command", {"command": "git status "})
    assert c1 == c2                                 # 命令规范化后同一动作

    h = approval.request_approval("write_file", {"path": "x.py", "content": "1"}, "r", "s")
    assert approval.action_matches(h, "write_file", {"path": "x.py", "content": "1"}, "r", "s")
    assert not approval.action_matches(h, "write_file", {"path": "x.py", "content": "2"}, "r", "s")


def test_agent_reasks_when_args_changed(monkeypatch):
    """批准后参数被改：旧批准作废，必须重新请求审批（两次回调）。"""
    monkeypatch.setattr(config, "DEEPSEEK_API_KEY", "sk-test")
    ag = agent_mod.CognitiveAgent(session="s4")
    args = {"path": "x.py", "content": "原始内容"}
    calls = []

    def approve(handle):
        calls.append(handle["id"])
        if len(calls) == 1:
            args["content"] = "被偷偷改掉的内容"   # 模拟批准后参数变化
        approval.submit(handle["id"], True)
        return approval.await_decision(handle, timeout=5)

    ag.set_approval_mode("ask", approve)
    assert ag._ask_approval("write_file", args, "危险写入") is True
    assert len(calls) == 2
    statuses = [r["status"] for r in _all_approvals()]
    assert "args_changed" in statuses and "approved" in statuses   # 旧批准作废、新批准生效


def test_agent_denies_without_callback(monkeypatch):
    monkeypatch.setattr(config, "DEEPSEEK_API_KEY", "sk-test")
    ag = agent_mod.CognitiveAgent(session="s4b")
    ag._approval_mode = "ask"
    ag._approve_fn = None
    assert ag._ask_approval("write_file", {"path": "a", "content": "b"}, "x") is False


def _all_approvals():
    return store._query("SELECT * FROM approvals") and [dict(r) for r in store._query("SELECT * FROM approvals")]
