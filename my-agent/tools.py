"""外部工具（无状态）：计算器、时间、代码执行、网页搜索。

全部返回 contracts.ToolResult；成功路径的文本与旧版一致。
"""
import ast
import operator
import os
import subprocess
import sys
import tempfile
from datetime import datetime

import contracts
import runtime


# ---------- 安全的数学表达式求值 ----------
_ALLOWED_BINOPS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.Pow: operator.pow,
    ast.Mod: operator.mod,
    ast.FloorDiv: operator.floordiv,
}
_ALLOWED_UNARYOPS = {ast.USub: operator.neg, ast.UAdd: operator.pos}


def _safe_eval(node):
    if isinstance(node, ast.Expression):
        return _safe_eval(node.body)
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
        return node.value
    if isinstance(node, ast.BinOp) and type(node.op) in _ALLOWED_BINOPS:
        return _ALLOWED_BINOPS[type(node.op)](_safe_eval(node.left), _safe_eval(node.right))
    if isinstance(node, ast.UnaryOp) and type(node.op) in _ALLOWED_UNARYOPS:
        return _ALLOWED_UNARYOPS[type(node.op)](_safe_eval(node.operand))
    raise ValueError("表达式含不支持的内容（仅允许数字与 + - * / // % **）")


def calculator(expression: str):
    try:
        tree = ast.parse(expression, mode="eval")
        value = _safe_eval(tree)
    except (SyntaxError, ValueError, ZeroDivisionError, TypeError) as e:
        return contracts.failure("bad_expression", f"表达式无法计算：{e}", side_effect="none")
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return contracts.success(str(value), side_effect="none")


def get_current_time():
    return contracts.success(datetime.now().strftime("%Y-%m-%d %H:%M:%S (%A)"), side_effect="none")


def run_python(code: str):
    fd, path = tempfile.mkstemp(suffix=".py", prefix="agent_exec_")
    os.close(fd)
    try:
        with open(path, "w", encoding="utf-8") as f:
            f.write(code)
        code, stdout, stderr = runtime.spawn_process(
            [sys.executable, path], cwd=os.path.dirname(path), timeout=30, shell=False)
        parts = []
        if (stdout or "").strip():
            parts.append(stdout.strip())
        if (stderr or "").strip():
            parts.append("[stderr]\n" + stderr.strip())
        out = "\n".join(parts) if parts else "(代码执行完毕，无输出)"
        if code != 0:
            return contracts.failure("exit_code", f"Python 退出码 {code}",
                                     side_effect="project_write", data=out)
        return contracts.success(out, side_effect="project_write")
    except subprocess.TimeoutExpired:
        return contracts.failure("timeout", "执行超时（超过 30 秒）", retryable=True,
                                 side_effect="project_write")
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass


def web_search(query: str, max_results: int = 5):
    try:
        from duckduckgo_search import DDGS
    except ImportError:
        return contracts.failure("missing_dependency",
                                 "未安装 duckduckgo-search，无法搜索。请运行 pip install duckduckgo-search",
                                 side_effect="external")
    try:
        results = DDGS().text(query, max_results=max_results)
        if not results:
            return contracts.success("未找到相关结果。", side_effect="external")
        lines = []
        for r in results:
            title = r.get("title", "无标题")
            href = r.get("href", "")
            body = (r.get("body") or "")[:200]
            lines.append(f"- {title}\n  {body}\n  {href}")
        return contracts.success("\n".join(lines), side_effect="external")
    except Exception as e:  # noqa: BLE001
        return contracts.failure("search_error", f"搜索失败：{e}", retryable=True,
                                 side_effect="external")


# ---------- 工具声明（OpenAI function calling 格式） ----------
EXTERNAL_TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "calculator",
            "description": "计算数学表达式，支持 + - * / // % ** 与括号。",
            "parameters": {
                "type": "object",
                "properties": {"expression": {"type": "string", "description": "数学表达式，如 '(3+4)*2'"}},
                "required": ["expression"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_current_time",
            "description": "获取当前日期和时间。",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "run_python",
            "description": "执行一段 Python 代码并返回标准输出。适合计算、数据处理。",
            "parameters": {
                "type": "object",
                "properties": {"code": {"type": "string", "description": "要执行的 Python 代码"}},
                "required": ["code"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "web_search",
            "description": "搜索互联网，返回相关结果摘要。需要实时信息时使用。",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "搜索关键词"},
                    "max_results": {"type": "integer", "description": "返回结果数量，默认 5"},
                },
                "required": ["query"],
            },
        },
    },
]

_HANDLERS = {
    "calculator": calculator,
    "get_current_time": get_current_time,
    "run_python": run_python,
    "web_search": web_search,
}


def execute_external(name: str, arguments: dict):
    handler = _HANDLERS.get(name)
    if handler is None:
        return contracts.failure("unknown_tool", f"未知外部工具：{name}")
    try:
        return contracts.as_tool_result(handler(**(arguments or {})))
    except TypeError as e:
        return contracts.failure("bad_arguments", f"参数不合法：{e}")
    except Exception as e:  # noqa: BLE001
        return contracts.failure("exception", f"工具执行出错：{e}")
