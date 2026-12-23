"""完成门禁 dod 的单元测试：门禁在独立子进程跑，断言三态与证据，不联网。"""
import os
import re
import sys

import dod


def _py(code, *, expect_exit=0, name="py", **kw):
    """用当前解释器构造门禁命令（不假设 python 在 PATH 里）。"""
    return dod.Gate(name=name, cmd=f'"{sys.executable}" -c "{code}"',
                    expect_exit=expect_exit, **kw)


def test_exit_code_match_is_true():
    """退出码符合 expect_exit → passed is True。"""
    r = dod.run_gates([_py("import sys; sys.exit(3)", expect_exit=3)])
    assert len(r) == 1 and r[0].passed is True
    assert r[0].exit_code == 3


def test_exit_code_mismatch_is_false():
    """命令正常跑完但退出码不符 → passed is False。"""
    r = dod.run_gates([_py("import sys; sys.exit(3)", expect_exit=0)])
    assert r[0].passed is False
    assert dod.has_failure(r) is True


def test_stdout_regex_mismatch_is_false():
    """expect_stdout 是 regex；不匹配 → passed is False。"""
    r = dod.run_gates([_py("print('actual-output')", expect_stdout="NEVER_MATCH_XY")])
    assert r[0].passed is False


def test_missing_command_is_unknown():
    """命令不存在 → passed is None；既不算通过也不算失败。"""
    r = dod.run_gates([dod.Gate(name="missing", cmd="definitely_not_a_command_xyz")])
    assert r[0].passed is None
    assert r[0].exit_code is None
    assert dod.all_passed(r) is False
    assert dod.has_failure(r) is False


def test_timeout_is_unknown():
    """超时 → passed is None（跑不起来，不是失败）。"""
    r = dod.run_gates([_py("import time; time.sleep(30)", timeout=1)])
    assert r[0].passed is None


def test_gate_runs_in_independent_process():
    """门禁命令在独立子进程跑：stdout 里的 pid 不等于测试进程 pid。"""
    r = dod.run_gates([_py("import os; print(os.getpid())")])
    assert r[0].passed is True
    # evidence 里 cmd 含解释器路径（Windows 路径里有数字），只从 stdout_tail 取 pid
    m = re.search(r"stdout_tail=.*?(\d+)", r[0].evidence)
    assert m and int(m.group(1)) != os.getpid()


def test_empty_gates_is_not_pass():
    """run_gates([]) == []；没门禁 ≠ 通过；空列表也没有失败。"""
    assert dod.run_gates([]) == []
    assert dod.all_passed([]) is False
    assert dod.has_failure([]) is False


def test_dod_does_not_import_handoff():
    """门禁不能读 agent 的汇报板：模块里不得有 handoff。"""
    assert "handoff" not in dod.__dict__
