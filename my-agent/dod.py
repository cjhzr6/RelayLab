"""完成门禁（Definition of Done）：用可命令验证的外部信号定义"完成"。

为什么需要：agent 说"我做完了"是最常见的失败模式。门禁命令的退出码才是事实。
门禁在**独立子进程**里跑（runtime.spawn_process），不经过 agent 的工具层——
审计者不能和被审计者共用执行通道。

安全：门禁命令只能来自用户/项目配置（AGENTS.md 或评测任务书），
**绝不能由模型自己生成后直接执行**。本模块不提供任何"由模型生成门禁"的入口。
"""
import os
import re
import shlex
import shutil
import sys
import time
from dataclasses import dataclass

import config
import runtime
import tracing


@dataclass
class Gate:
    name: str
    cmd: str                    # 在 cwd 下执行
    expect_exit: int = 0
    expect_stdout: str = ""     # regex；空 = 不检查
    timeout: int = 60
    cwd: str = ""               # 空 = config.PROJECT_DIR


@dataclass
class GateResult:
    name: str
    passed: bool | None         # None = 门禁本身跑不起来（unknown），**绝不算通过**
    exit_code: int | None
    evidence: str               # 给人看的证据文本，截断到 500 字符
    duration_ms: int


def _exe_of(cmd):
    """取命令的首个可执行 token（去引号），用于判断命令到底存不存在。"""
    try:
        toks = shlex.split(cmd, posix=False)
    except ValueError:
        toks = cmd.split()
    return toks[0].strip("\"'") if toks else ""


def _evidence(gate, code, out, err, cmd=None):
    """证据：命令 + 退出码 + stdout/stderr 尾部；整体在调用处截断到 500。

    cmd 传入替换后的命令（如 ${PY} → 当前解释器），保证证据显示实际执行的那条。
    """
    return (f"cmd={cmd if cmd is not None else gate.cmd}\n"
            f"exit={code}\n"
            f"stdout_tail={str(out or '')[-200:]}\n"
            f"stderr_tail={str(err or '')[-200:]}")


def run_gates(gates, run_id="") -> list[GateResult]:
    """逐条跑门禁；三态 passed=True/False/None。只用 runtime.spawn_process 起子进程。"""
    results = []
    for g in (gates or []):
        t0 = time.perf_counter()
        code, out, err = None, "", ""
        passed = None
        cmd = g.cmd.replace("${PY}", sys.executable)
        try:
            exe = _exe_of(cmd)
            if exe and ("/" in exe or "\\" in exe):
                runnable = os.path.isfile(exe)
            else:
                runnable = shutil.which(exe) is not None
            if not runnable:
                raise FileNotFoundError(f"门禁命令不可执行：{exe}")
            # 非法正则属于 unknown，不能当成"匹配失败"
            if g.expect_stdout:
                re.compile(g.expect_stdout)
            cwd = g.cwd or getattr(config, "PROJECT_DIR", "") or None
            code, out, err = runtime.spawn_process(
                cmd, cwd=cwd, timeout=g.timeout, run_id=run_id)
            out, err = out or "", err or ""
            stdout_ok = (not g.expect_stdout) or (re.search(g.expect_stdout, out) is not None)
            passed = (code == g.expect_exit and stdout_ok)
        except Exception as e:  # noqa: BLE001  跑不起来/超时/非法正则 → unknown，不是失败
            passed = None
            err = f"{type(e).__name__}: {e}" + (("\n" + err) if err else "")
        duration_ms = int(round((time.perf_counter() - t0) * 1000))
        evidence = _evidence(g, code, out, err, cmd=cmd)[:500]
        # tracing.record 的第一个形参就叫 name，不能再用 name= 传门禁名；
        # 用既有字段 tool 承载门禁名，span 仍是 dod_gate。
        tracing.record("dod_gate", tool=g.name, passed=passed,
                       exit_code=code, duration_ms=duration_ms)
        results.append(GateResult(name=g.name, passed=passed, exit_code=code,
                                  evidence=evidence, duration_ms=duration_ms))
    return results


def format_evidence(results) -> str:
    """把门禁结果拼成给人看的证据文本。"""
    lines = []
    for r in results:
        state = ("PASS" if r.passed is True else
                 ("FAIL" if r.passed is False else "UNKNOWN（门禁未生效，不算通过）"))
        lines.append(f"[{r.name}] {state}\n{r.evidence}")
    return "\n".join(lines)


def all_passed(results) -> bool:
    """有结果且每条都明确通过；空列表 = 没有门禁 ≠ 通过。"""
    return bool(results) and all(r.passed is True for r in results)


def has_failure(results) -> bool:
    """只有明确失败才叫失败；unknown 不算失败。"""
    return any(r.passed is False for r in results)
