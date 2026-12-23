"""S6 验收：恢复与幂等。

三处"强杀"都用**真子进程 + `os._exit`** 模拟（不是进程内伪造），保证测的是真实崩溃语义：

1. ``begin_tool`` 之后、执行之前被杀（``kill -9`` 等价）→ 只读可重放，写操作进入对账；
2. 执行完、`finish_tool` 更新状态之前被杀 → 文件只写一次（用计数文件数执行次数）；
3. 外部动作（点击/输入）发出后被杀 → 状态 ``unknown``，永不自动重试。

配套断言：run 落 ``unknown`` 而不是 ``done``；启动恢复会写汇报；取消真的杀掉子进程。
"""
import os
import subprocess
import sys
import textwrap
import time
import types

import pytest

import agent as agent_mod
import config
import contracts
import runtime
import store
import tracing

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # my-agent

CHILD = '''
import os, sys

import runtime

mode = sys.argv[1]
run_id = "run_" + mode
runtime.new_run("s6", "崩溃模拟：" + mode, run_id=run_id)
step = runtime.new_step(run_id, idx=1)


def mark(name):
    with open(os.path.join(os.environ["CRASH_DIR"], name), "a", encoding="utf-8") as f:
        f.write("1\\n")


if mode == "before_read":
    # 只落 running、还没执行就被强杀
    runtime.begin_tool(run_id, step, "read_file", {"path": "AGENTS.md"})
    os._exit(9)

if mode == "after_write":
    args = {"path": "out.txt", "content": "hello-s6"}
    runtime.begin_tool(run_id, step, "write_file", args)
    mark("executed.txt")            # 每真正执行一次，计数文件多一行
    import system_tools
    r = system_tools.write_file(**args)
    assert r.ok, r
    os._exit(9)                     # 执行完、更新状态之前被强杀

if mode == "external":
    runtime.begin_tool(run_id, step, "cu_click", {"x": 10, "y": 20})
    mark("clicked.txt")             # 外部动作已经发出，结果不明
    os._exit(9)

raise SystemExit("unknown mode")
'''


@pytest.fixture()
def crash_dir(tmp_path, monkeypatch):
    """每个用例独立 state.db + 独立项目目录，互不污染。"""
    monkeypatch.setenv("AGENT_STATE_DB", str(tmp_path / "state.db"))
    monkeypatch.setattr(config, "PROJECT_DIR", str(tmp_path))
    monkeypatch.setattr(config, "STATE_DB_PATH", str(tmp_path / "state.db"))
    store.close_all()
    (tmp_path / "AGENTS.md").write_text("# 测试项目记忆\n", encoding="utf-8")
    try:
        yield tmp_path
    finally:
        store.close_all()


def _crash(tmp_path, mode):
    """起一个子进程执行 mode 场景并强杀自己，返回 CompletedProcess（returncode=9）。"""
    script = tmp_path / f"child_{mode}.py"
    script.write_text(textwrap.dedent(CHILD), encoding="utf-8")
    env = os.environ.copy()
    env.update({
        "AGENT_STATE_DB": str(tmp_path / "state.db"),
        "AGENT_PROJECT_DIR": str(tmp_path),
        "CRASH_DIR": str(tmp_path),
        "PYTHONPATH": HERE,
    })
    return subprocess.run([sys.executable, str(script), mode], cwd=HERE, env=env,
                          capture_output=True, text=True, timeout=180)


def _lines(path):
    if not path.exists():
        return 0
    return len([ln for ln in path.read_text(encoding="utf-8").splitlines() if ln.strip()])


def _one_tool_call(run_id):
    rows = store._query("SELECT * FROM tool_calls WHERE run_id=? ORDER BY started_at", (run_id,))
    assert len(rows) == 1, rows
    return dict(rows[0])


# --------------------------------------------------------------------------- #
# 崩溃点 1：执行前被杀
# --------------------------------------------------------------------------- #
def test_crash_before_execute_read_is_replayable(crash_dir):
    r = _crash(crash_dir, "before_read")
    assert r.returncode == 9, r.stderr

    tc = _one_tool_call("run_before_read")
    assert tc["status"] == "running"          # 崩溃留下的痕迹：running
    assert tc["side_effect"] == "read"

    recs = runtime.recover_on_startup()
    rec = next(x for x in recs if x["run_id"] == "run_before_read")
    assert rec["requires_confirmation"] is False
    assert rec["items"][0]["action"] == "replay"        # 只读 → 可安全重放
    assert rec["items"][0]["side_effect"] == "read"

    tc = _one_tool_call("run_before_read")
    assert tc["status"] == "unknown"                      # 不再是 running
    assert store.run_get("run_before_read")["status"] == "unknown"   # 不假装 done

    # 恢复要留痕（汇报板可见），不是静悄悄改状态
    recent = [h["summary"] for h in store.handoffs_recent(20)]
    assert any("中断" in s for s in recent)


def test_crash_before_execute_write_needs_reconcile(crash_dir):
    """写操作在执行前被杀：目标文件不存在 → 判断不了 → 必须人工确认。"""
    r = _crash(crash_dir, "before_read")      # 复用只读场景，再手工造一个写场景
    assert r.returncode == 9

    run_id = "run_before_write"
    runtime.new_run("s6", "写文件前被杀", run_id=run_id)
    step = runtime.new_step(run_id, idx=1)
    runtime.begin_tool(run_id, step, "write_file", {"path": "never.txt", "content": "x"})

    runtime.recover_on_startup()
    tc = _one_tool_call(run_id)
    d = runtime.reconcile(tc)
    assert d["action"] == "unknown" and d["requires_confirmation"] is True
    # 走处置流程：绝不自动执行
    calls = []
    out = runtime.apply_reconcile(tc, lambda tool, args: calls.append((tool, args)))
    assert out["executed"] is False and calls == []
    assert not (crash_dir / "never.txt").exists()


# --------------------------------------------------------------------------- #
# 崩溃点 2：执行完、更新前被杀 → 副作用最多一次
# --------------------------------------------------------------------------- #
def test_crash_after_execute_does_not_write_twice(crash_dir):
    r = _crash(crash_dir, "after_write")
    assert r.returncode == 9, r.stderr

    out = crash_dir / "out.txt"
    assert out.read_text(encoding="utf-8") == "hello-s6"   # 文件确实写了
    assert _lines(crash_dir / "executed.txt") == 1         # 而且只写了一次

    tc = _one_tool_call("run_after_write")
    assert tc["status"] == "running"                       # 状态还没来得及更新

    runtime.recover_on_startup()
    tc = _one_tool_call("run_after_write")
    assert tc["status"] == "unknown"

    d = runtime.reconcile(tc)
    assert d["action"] == "already_applied"                # sha256 对账：已是目标内容
    assert d["requires_confirmation"] is False

    # 处置流程必须跳过：再执行一次就会变成写两次
    calls = []

    def executor(tool, args):
        calls.append(tool)
        with open(crash_dir / "executed.txt", "a", encoding="utf-8") as f:
            f.write("1\n")

    res = runtime.apply_reconcile(tc, executor)
    assert res["executed"] is False and res["action"] == "already_applied"
    assert calls == []
    assert _lines(crash_dir / "executed.txt") == 1         # 副作用仍然只有一次
    assert store.run_get("run_after_write")["status"] == "unknown"


# --------------------------------------------------------------------------- #
# 崩溃点 3：外部动作 → 永不自动重试
# --------------------------------------------------------------------------- #
def test_crash_during_external_action_is_unknown_never_retried(crash_dir):
    r = _crash(crash_dir, "external")
    assert r.returncode == 9, r.stderr
    assert _lines(crash_dir / "clicked.txt") == 1

    recs = runtime.recover_on_startup()
    rec = next(x for x in recs if x["run_id"] == "run_external")
    assert rec["requires_confirmation"] is True
    assert rec["items"][0]["action"] == "unknown"

    tc = _one_tool_call("run_external")
    assert tc["status"] == "unknown"
    assert tc["side_effect"] == "external"

    calls = []
    res = runtime.apply_reconcile(tc, lambda tool, args: calls.append(tool))
    assert res["executed"] is False and calls == []        # 一次都不重试

    # resume 报告被阻塞，不允许"接着跑"
    info = runtime.resume_run("run_external")
    assert info["ok"] is True and info["can_resume"] is False
    assert info["blocked"][0]["tool"] == "cu_click"


# --------------------------------------------------------------------------- #
# 先记录再执行（真实代码路径，不是模拟）
# --------------------------------------------------------------------------- #
def test_tool_call_is_recorded_before_execution(crash_dir, monkeypatch):
    ag = agent_mod.CognitiveAgent(session="s6_order")
    ag._difficulty = "simple"
    ag._run_id = "run_order"
    runtime.new_run("s6_order", "顺序测试", run_id="run_order")
    tracing.bind("run_order", "run_order:s1")

    seen = {}

    def inner(name, args):
        # 执行此刻必须已经能看到自己的 running 记录
        seen["running"] = len(store.tool_calls_by_status("run_order", "running"))
        return contracts.success("已写入", side_effect="project_write")

    monkeypatch.setattr(ag, "_execute_tool_inner", inner)
    text = ag._execute_tool("write_file", {"path": "x.txt", "content": "y"})
    assert "已写入" in text
    assert seen["running"] == 1
    assert store.tool_calls_by_status("run_order", "running") == []
    done = store.tool_calls_by_status("run_order", "done")
    assert len(done) == 1 and done[0]["tool"] == "write_file"
    assert done[0]["idempotency_key"]      # 幂等键落库了


def test_record_failure_blocks_write_but_not_read(crash_dir, monkeypatch):
    """状态库写不进去时：写操作宁可不做，只读操作照常。"""
    ag = agent_mod.CognitiveAgent(session="s6_guard")
    ag._run_id = "run_guard"
    runtime.new_run("s6_guard", "状态库故障", run_id="run_guard")
    tracing.bind("run_guard", "run_guard:s1")

    called = []
    monkeypatch.setattr(ag, "_execute_tool_inner",
                        lambda name, args: called.append(name) or contracts.success("ok"))

    def boom(*a, **kw):
        raise RuntimeError("database is locked")

    monkeypatch.setattr(runtime, "begin_tool", boom)
    out = ag._execute_tool("write_file", {"path": "a.txt", "content": "b"})
    assert called == []                       # 写操作没执行
    assert "record_failed" in out

    out = ag._execute_tool("read_file", {"path": "a.txt"})
    assert called == ["read_file"]            # 只读照常
    assert "ok" in out


# --------------------------------------------------------------------------- #
# 取消：真的杀掉子进程，run 标 stopped 而不是 failed
# --------------------------------------------------------------------------- #
def test_cancel_kills_process_and_marks_stopped(crash_dir):
    runtime.new_run("s6_cancel", "取消测试", run_id="run_cancel")
    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    runtime.register_process("run_cancel", proc)

    out = runtime.cancel_run("run_cancel", close_browsers=False)
    assert out["processes_killed"] == [True]
    assert proc.poll() is not None                # 确认退出，不是只发信号
    assert store.run_get("run_cancel")["status"] == "stopped"   # stopped 不是 failed


def test_spawn_process_timeout_really_kills(crash_dir):
    t0 = time.time()
    with pytest.raises(subprocess.TimeoutExpired):
        runtime.spawn_process([sys.executable, "-c", "import time; time.sleep(60)"],
                              timeout=1, shell=False)
    assert time.time() - t0 < 20                  # terminate→kill 生效，没有被拖死


def test_agent_stop_marks_run_stopped(crash_dir):
    ag = agent_mod.CognitiveAgent(session="s6_stop")
    ag._run_id = "run_agent_stop"
    runtime.new_run("s6_stop", "停止测试", run_id="run_agent_stop")
    ag.stop()
    assert ag._stop.is_set()
    assert store.run_get("run_agent_stop")["status"] == "stopped"


# --------------------------------------------------------------------------- #
# 正常收尾：成功的 run 必须落 done，不能留 running（否则每次重启都误报中断）
# --------------------------------------------------------------------------- #
class _FakeClient:
    def __init__(self):
        self.chat = types.SimpleNamespace(
            completions=types.SimpleNamespace(create=self._create))

    def _create(self, **kw):
        if not kw.get("stream"):
            return types.SimpleNamespace(
                choices=[types.SimpleNamespace(message=types.SimpleNamespace(content="结论有据"))],
                usage=None)
        return iter([types.SimpleNamespace(
            choices=[types.SimpleNamespace(
                delta=types.SimpleNamespace(content="跑完了", tool_calls=None))],
            usage=None)])


def test_successful_run_closes_as_done(crash_dir, monkeypatch):
    ag = agent_mod.CognitiveAgent(session="s6_ok")
    ag.client = _FakeClient()
    ag.think_model = ag.flash_model = "fake-model"
    ag._difficulty = "simple"

    res = ag._run({"goal": "g", "expanded_prompt": "", "steps": []})
    assert res["status"] == "done"
    assert store.run_get(ag._run_id)["status"] == "done"
    steps = store._query("SELECT status FROM steps WHERE run_id=?", (ag._run_id,))
    assert steps and all(s["status"] == "done" for s in steps)
    assert store.tool_calls_by_status(ag._run_id, "running") == []


def test_failed_run_closes_as_failed(crash_dir, monkeypatch):
    ag = agent_mod.CognitiveAgent(session="s6_fail")
    ag._run_id = "run_fail"
    runtime.new_run("s6_fail", "会失败的任务", run_id="run_fail")

    def boom(plan):
        raise RuntimeError("炸了")

    monkeypatch.setattr(ag, "_run_inner", boom)
    with pytest.raises(RuntimeError):
        ag._run({"goal": "g", "steps": []})
    assert store.run_get("run_fail")["status"] == "failed"   # 不留 running 假象


# --------------------------------------------------------------------------- #
# 启动恢复对 agent 可见（UI 才能把"结果不明"显示出来）
# --------------------------------------------------------------------------- #
def test_startup_recovery_reaches_agent(crash_dir, monkeypatch):
    assert _crash(crash_dir, "external").returncode == 9
    monkeypatch.setattr(agent_mod, "_RECOVERED", False)
    monkeypatch.setattr(config, "DEEPSEEK_API_KEY", "sk-test")
    ag = agent_mod.CognitiveAgent(session="s6_agent")
    notes = ag.recovery_notes
    assert notes and any(n["run_id"] == "run_external" for n in notes)
    rec = next(n for n in notes if n["run_id"] == "run_external")
    assert rec["requires_confirmation"] is True
