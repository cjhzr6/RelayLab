"""Hooks：生命周期钩子（PostToolUse / Stop），从 hooks.json 配置 shell 命令。

命令里可用环境变量：AGENT_TOOL（工具名）、AGENT_RESULT（执行结果，截断到 500 字符）。
"""
import json
import os
import subprocess

import config


def _load():
    if not os.path.isfile(config.HOOKS_PATH):
        return {}
    try:
        with open(config.HOOKS_PATH, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, json.JSONDecodeError):
        return {}


def _run(cmd, extra_env):
    if not cmd:
        return
    try:
        env = dict(os.environ)
        env.update(extra_env)
        subprocess.run(cmd, shell=True, timeout=30, cwd=config.PROJECT_DIR, env=env,
                       capture_output=True)
    except Exception:
        pass


def run_post_tool(tool, args, result):
    for h in (_load().get("PostToolUse") or []):
        if h.get("matcher") in (tool, "*"):
            _run(h.get("command"), {"AGENT_TOOL": tool, "AGENT_RESULT": str(result)[:500]})


def run_stop(result):
    for h in (_load().get("Stop") or []):
        _run(h.get("command"), {"AGENT_RESULT": str(result)[:500]})
