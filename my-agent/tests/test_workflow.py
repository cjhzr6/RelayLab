"""S9：LangGraph 单流程试点的验收测试。

三处强杀都走**真子进程**（子进程里 ``os._exit(9)``），不是进程内伪造异常——
这样丢的是真的内存状态和真的检查点，才叫"崩溃恢复"。

隔离：每个用例一套临时目录（工作流检查点库 / 应用状态库 / 项目目录），不碰真实数据。
"""
import json
import os
import subprocess
import sys
import textwrap

import pytest

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

CHILD = textwrap.dedent('''
    """子进程执行器：start / resume / status 三个动作，结果写成 RESULT=<json>。"""
    import json
    import os
    import sys

    from workflows import engine

    phase = sys.argv[1]
    run_id = sys.argv[2] if len(sys.argv) > 2 else ""
    decision = sys.argv[3] if len(sys.argv) > 3 else ""

    def emit(obj):
        print("RESULT=" + json.dumps(obj, ensure_ascii=False, default=str))

    if phase == "start":
        rid = engine.start({"doc": os.environ.get("WF_DOC", "AGENTS.md"),
                            "out": os.environ.get("WF_OUT", "reports/out.md"),
                            "title": "测试报告"}, run_id=run_id or None)
        st = engine.status(rid)
        emit({"run_id": rid, "next": st["next"], "awaiting": st["awaiting"],
              "interrupt": st["interrupt"], "done": st["done"],
              "values": {k: st["values"].get(k) for k in ("draft_sha256", "approval")}})
    elif phase == "resume":
        emit(engine.resume(run_id, decision or None))
    elif phase == "status":
        st = engine.status(run_id)
        emit({"run_id": run_id, "next": st["next"], "awaiting": st["awaiting"],
              "interrupt": st["interrupt"], "done": st["done"],
              "approval": st["values"].get("approval"),
              "written": st["values"].get("written")})
    else:
        raise SystemExit("unknown phase: " + phase)
''')


class WF:
    """在临时目录里跑子进程的小夹具。"""

    def __init__(self, tmp_path):
        self.tmp = tmp_path
        self.proj = tmp_path / "proj"
        self.proj.mkdir(parents=True, exist_ok=True)
        (self.proj / "AGENTS.md").write_text(
            "# 项目约定\n\n- 只做测试用\n- 不碰真实数据\n", encoding="utf-8")
        self.script = tmp_path / "wf_child.py"
        self.script.write_text(CHILD, encoding="utf-8")
        self.counter = tmp_path / "counter.txt"
        self.db = tmp_path / "wf.db"
        self.app_db = tmp_path / "app.db"

    def env(self, crash=None):
        e = dict(os.environ)
        e.update({
            "PYTHONPATH": HERE,
            "AGENT_PROJECT_DIR": str(self.proj),
            "AGENT_WORKFLOW_DB": str(self.db),
            "AGENT_STATE_DB": str(self.app_db),
            "WF_COUNTER": str(self.counter),
            "WF_OUT": "reports/out.md",
            "PYTHONIOENCODING": "utf-8",
        })
        e.pop("WF_CRASH_AT", None)
        if crash:
            e["WF_CRASH_AT"] = crash
        return e

    def run(self, phase, run_id="", decision="", crash=None):
        proc = subprocess.run(
            [sys.executable, str(self.script), phase, run_id, decision],
            cwd=HERE, env=self.env(crash), capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=120,
        )
        return proc

    @staticmethod
    def parse(proc):
        for line in (proc.stdout or "").splitlines():
            if line.startswith("RESULT="):
                return json.loads(line[len("RESULT="):])
        raise AssertionError(
            f"子进程没有返回结果（rc={proc.returncode}）\n"
            f"stdout={proc.stdout}\nstderr={proc.stderr}")

    def count(self):
        if not self.counter.exists():
            return 0
        return self.counter.read_text(encoding="utf-8").count("write")

    def out_file(self):
        return self.proj / "reports" / "out.md"


@pytest.fixture()
def wf(tmp_path):
    return WF(tmp_path)


# --------------------------------------------------------------------------- #
# 正向：批准 / 拒绝
# --------------------------------------------------------------------------- #
def test_reject_writes_nothing(wf):
    st = WF.parse(wf.run("start", "wf_reject"))
    assert st["awaiting"] is True, "首跑应当停在审批点"
    assert st["next"] == ["approve"]
    assert not wf.out_file().exists(), "审批前不允许产生文件"

    res = WF.parse(wf.run("resume", "wf_reject", "reject"))
    assert res["approval"] == "reject"
    assert res["written"] is False
    assert not wf.out_file().exists(), "拒绝后不允许产生文件"
    assert wf.count() == 0


def test_approve_writes_draft_with_same_sha(wf):
    st = WF.parse(wf.run("start", "wf_ok"))
    want = st["values"]["draft_sha256"]
    assert want and st["interrupt"]["content_sha256"] == want, "审批载荷里的 sha 必须等于草稿 sha"

    res = WF.parse(wf.run("resume", "wf_ok", "approve"))
    assert res["written"] is True
    assert res["written_sha256"] == want
    assert wf.count() == 1
    import hashlib
    got = hashlib.sha256(wf.out_file().read_bytes()).hexdigest()
    assert got == want, "落盘内容与草稿 sha256 必须一致"


def test_second_approve_does_not_rewrite(wf):
    WF.parse(wf.run("start", "wf_twice"))
    WF.parse(wf.run("resume", "wf_twice", "approve"))
    res = WF.parse(wf.run("resume", "wf_twice", "approve"))
    assert res["status"] == "done" and res.get("note"), "已结束的 run 不应重复执行"
    assert wf.count() == 1, "重复批准不能写第二次"


# --------------------------------------------------------------------------- #
# 崩溃点①：审批前被杀
# --------------------------------------------------------------------------- #
def test_crash_before_approval_reenters_approval(wf):
    proc = wf.run("start", "wf_c1", crash="before_approve")
    assert proc.returncode == 9, f"应当被硬杀（rc={proc.returncode}）\n{proc.stderr}"

    st = WF.parse(wf.run("status", "wf_c1"))
    assert st["next"] == ["approve"], "重启后应当停在待审批节点"
    assert st["awaiting"] is False, "此时还没进入审批（interrupt 尚未记录）"

    res = WF.parse(wf.run("resume", "wf_c1"))
    assert res["status"] == "awaiting_approval", "继续执行应当重新进入审批"
    st2 = WF.parse(wf.run("status", "wf_c1"))
    assert st2["awaiting"] is True and st2["interrupt"]["action"] == "write_file"
    assert not wf.out_file().exists(), "只重新问一次，不允许偷偷写"

    res2 = WF.parse(wf.run("resume", "wf_c1", "approve"))
    assert res2["written"] is True and wf.count() == 1


# --------------------------------------------------------------------------- #
# 崩溃点②：批准后、写入前被杀
# --------------------------------------------------------------------------- #
def test_crash_after_approval_writes_once(wf):
    WF.parse(wf.run("start", "wf_c2"))
    proc = wf.run("resume", "wf_c2", "approve", crash="after_approve")
    assert proc.returncode == 9
    assert not wf.out_file().exists(), "写到一半被杀，文件不应该出现"
    assert wf.count() == 0

    # 恢复：审批没有被"偷用"，系统会重新征求批准（比静默写入更保守）
    res = WF.parse(wf.run("resume", "wf_c2"))
    assert res["status"] == "awaiting_approval"
    assert not wf.out_file().exists()

    res2 = WF.parse(wf.run("resume", "wf_c2", "approve"))
    assert res2["written"] is True and wf.count() == 1, "恢复后只允许写一次"
    res3 = WF.parse(wf.run("resume", "wf_c2", "approve"))
    assert wf.count() == 1, "再次恢复不能写第二次"
    assert res3["status"] == "done"


# --------------------------------------------------------------------------- #
# 崩溃点③：写入后、完成前被杀
# --------------------------------------------------------------------------- #
def test_crash_after_write_does_not_duplicate(wf):
    WF.parse(wf.run("start", "wf_c3"))
    proc = wf.run("resume", "wf_c3", "approve", crash="after_write")
    assert proc.returncode == 9
    assert wf.out_file().exists(), "写入已经发生"
    assert wf.count() == 1

    import hashlib
    before = hashlib.sha256(wf.out_file().read_bytes()).hexdigest()

    res = WF.parse(wf.run("resume", "wf_c3"))
    assert res["status"] == "done"
    assert res["written"] is False and res["skipped"] is True, "内容一致应当跳过写入"
    assert wf.count() == 1, "恢复不得重复写"
    after = hashlib.sha256(wf.out_file().read_bytes()).hexdigest()
    assert before == after == res["written_sha256"]


# --------------------------------------------------------------------------- #
# 隔离：主程序不依赖试点
# --------------------------------------------------------------------------- #
def test_core_does_not_import_workflows():
    src = (os.path.join(HERE, "agent.py"))
    with open(src, encoding="utf-8") as f:
        text = f.read()
    assert "workflows" not in text, "agent.py 不允许 import 试点模块"

    offenders = []
    for name in sorted(os.listdir(HERE)):
        if not name.endswith(".py"):
            continue
        with open(os.path.join(HERE, name), encoding="utf-8") as f:
            body = f.read()
        if "import workflows" in body or "from workflows" in body:
            offenders.append(name)
    assert offenders == [], f"核心模块不允许依赖试点：{offenders}"


def test_core_imports_without_workflows_directory(tmp_path, monkeypatch):
    """把 workflows/ 整个目录挪走，主程序模块仍然可以 import。"""
    import shutil
    target = tmp_path / "workflows"
    src = os.path.join(HERE, "workflows")
    shutil.copytree(src, target)
    code = ("import sys; sys.path.insert(0, %r);"
            "import agent, ctx, runtime, store, contracts; print('OK')" % HERE)
    proc = subprocess.run([sys.executable, "-c", code], cwd=HERE,
                          env=WF(tmp_path).env(), capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=120)
    assert proc.returncode == 0 and "OK" in proc.stdout, proc.stderr
