"""S2：ToolResult 契约验收——失败必须可判定，成功路径文本与旧版一致。"""
import subprocess
from pathlib import Path

import config
import contracts
import mcp_client
import runtime
import system_tools
import tools


def test_dangerous_command_is_failure():
    r = system_tools.run_command("rm -rf /")
    assert isinstance(r, contracts.ToolResult)
    assert r.ok is False and r.code == "dangerous_command"
    assert r.side_effect == "project_write"
    text = contracts.to_model_text(r)
    assert text.startswith("[ok=false code=dangerous_command]")
    assert "已拦截危险命令" in text


def test_missing_file_is_failure(tmp_path):
    r = system_tools.read_file("绝对不存在的文件.txt")
    assert r.ok is False and r.code == "file_not_found"
    assert contracts.to_model_text(r).startswith("[ok=false code=file_not_found]")


def test_run_command_timeout_and_nonzero(monkeypatch):
    """S6 起命令走 runtime.spawn_process（可取消的子进程），这里换成假实现验契约。"""
    def boom(*a, **kw):
        raise subprocess.TimeoutExpired(cmd="x", timeout=60)

    monkeypatch.setattr(runtime, "spawn_process", boom)
    r = system_tools.run_command("sleep 999")
    assert r.ok is False and r.code == "timeout" and r.retryable is True

    monkeypatch.setattr(runtime, "spawn_process", lambda *a, **kw: (2, "部分输出", "错误信息"))
    r = system_tools.run_command("flaky")
    assert r.ok is False and r.code == "exit_code"
    text = contracts.to_model_text(r)
    assert "退出码 2" in text and "部分输出" in text


def test_mcp_error_is_not_swallowed():
    resp = {"jsonrpc": "2.0", "id": 1, "error": {"code": -32601, "message": "Method not found"}}
    r = mcp_client._extract_text(resp)
    assert r.ok is False and r.code == "mcp_error"
    assert "Method not found" in contracts.to_model_text(r)
    assert contracts.to_model_text(r) != "[]"

    empty = mcp_client._extract_text({"jsonrpc": "2.0", "id": 2, "result": {"content": []}})
    assert empty.ok is True  # 空结果是成功，但错误不是

    is_err = mcp_client._extract_text(
        {"result": {"isError": True, "content": [{"type": "text", "text": "权限不足"}]}})
    assert is_err.ok is False and "权限不足" in is_err.error


def test_mcp_manager_unknown_tool():
    mgr = mcp_client.MCPManager(config_path="不存在的配置.json")
    r = mgr.call("mcp__nope__x", {})
    assert r.ok is False and r.code == "mcp_tool_missing"


def test_success_text_is_backward_compatible():
    # calculator 成功文本与旧版一致
    assert contracts.to_model_text(tools.calculator("(3+4)*2")) == "14"

    root = Path(config.PROJECT_DIR)
    # read_file 成功文本就是文件内容本身
    f = root / "x.txt"
    f.write_text("hello 契约", encoding="utf-8")
    assert contracts.to_model_text(system_tools.read_file("x.txt")) == "hello 契约"

    # write_file 成功文本格式不变
    r = system_tools.write_file("y.txt", "abc")
    assert contracts.to_model_text(r) == "已写入 y.txt（3 字符）"
    assert r.side_effect == "project_write"


def test_edit_file_failure_codes():
    f = Path(config.PROJECT_DIR) / "e.txt"
    f.write_text("aa aa", encoding="utf-8")
    r = system_tools.edit_file("e.txt", "zzz", "q")
    assert r.ok is False and r.code == "no_match"
    r = system_tools.edit_file("e.txt", "aa", "q")
    assert r.ok is False and r.code == "ambiguous_match"
    assert f.read_text(encoding="utf-8") == "aa aa"  # 失败不得改动文件


def test_tool_result_normalisation():
    assert contracts.as_tool_result("普通字符串").ok is True
    assert contracts.to_model_text("普通字符串") == "普通字符串"
    bad = contracts.ToolResult(ok=True, side_effect="乱写")
    assert bad.side_effect == "none"  # 非法副作用级别收敛为 none
