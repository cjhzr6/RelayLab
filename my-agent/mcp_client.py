"""MCP（Model Context Protocol）客户端：连接外部 MCP 服务器，把它们的工具暴露给 agent。

支持两种传输：
- stdio：本地子进程（command + args），JSON-RPC 换行分隔
- http：streamable HTTP（POST JSON-RPC，自动维护 session id）

配置从 mcp_servers.json 读取（格式同 Claude Code 的 .mcp.json）：
{ "mcpServers": { "名字": { "command": "...", "args": [...], "env": {...} } } }
"""
import json
import os
import subprocess
import threading
import urllib.request

import config
import contracts


class StdioMCP:
    def __init__(self, name, command, args=None, env=None):
        self.name = name
        full_env = dict(os.environ)
        full_env.update(env or {})
        try:
            self.proc = subprocess.Popen(
                [command] + list(args or []),
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=True, env=full_env, bufsize=1,
            )
        except FileNotFoundError:
            raise RuntimeError(f"找不到命令 {command}（请先安装该 MCP 服务器）")
        self._id = 0
        self._lock = threading.Lock()
        self.tools = []
        self._initialize()

    def _request(self, method, params=None):
        with self._lock:
            self._id += 1
            mid = self._id
            self.proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": mid, "method": method, "params": params or {}}) + "\n")
            self.proc.stdin.flush()
            while True:
                line = self.proc.stdout.readline()
                if not line:
                    raise RuntimeError("MCP 服务器关闭了连接")
                try:
                    data = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if data.get("id") == mid:
                    return data

    def _notify(self, method, params=None):
        """发送通知（无 id，服务器不响应）。"""
        with self._lock:
            self.proc.stdin.write(json.dumps({"jsonrpc": "2.0", "method": method, "params": params or {}}) + "\n")
            self.proc.stdin.flush()

    def _initialize(self):
        self._request("initialize", {
            "protocolVersion": "2024-11-05",
            "capabilities": {},
            "clientInfo": {"name": "hello-agents-agent", "version": "1.0"},
        })
        self._notify("notifications/initialized", {})
        resp = self._request("tools/list", {})
        self.tools = (resp.get("result") or {}).get("tools", [])

    def call(self, name, args):
        resp = self._request("tools/call", {"name": name, "arguments": args or {}})
        return _extract_text(resp)


class HttpMCP:
    def __init__(self, name, url, headers=None):
        self.name = name
        self.url = url
        self.headers = headers or {}
        self._id = 0
        self._session = None
        self.tools = []
        self._initialize()

    def _request(self, method, params=None):
        self._id += 1
        msg = json.dumps({"jsonrpc": "2.0", "id": self._id, "method": method, "params": params or {}})
        hdrs = {"Content-Type": "application/json", **self.headers}
        if self._session:
            hdrs["Mcp-Session-Id"] = self._session
        req = urllib.request.Request(self.url, data=msg.encode(), headers=hdrs, method="POST")
        with urllib.request.urlopen(req, timeout=30) as resp:
            if resp.headers.get("Mcp-Session-Id"):
                self._session = resp.headers["Mcp-Session-Id"]
            return json.loads(resp.read())

    def _notify(self, method, params=None):
        msg = json.dumps({"jsonrpc": "2.0", "method": method, "params": params or {}})
        hdrs = {"Content-Type": "application/json", **self.headers}
        if self._session:
            hdrs["Mcp-Session-Id"] = self._session
        req = urllib.request.Request(self.url, data=msg.encode(), headers=hdrs, method="POST")
        urllib.request.urlopen(req, timeout=30)  # 通知无响应，忽略返回

    def _initialize(self):
        self._request("initialize", {
            "protocolVersion": "2024-11-05",
            "capabilities": {},
            "clientInfo": {"name": "hello-agents-agent", "version": "1.0"},
        })
        self._notify("notifications/initialized", {})
        resp = self._request("tools/list", {})
        self.tools = (resp.get("result") or {}).get("tools", [])

    def call(self, name, args):
        resp = self._request("tools/call", {"name": name, "arguments": args or {}})
        return _extract_text(resp)


def _extract_text(resp):
    """JSON-RPC 响应 → ToolResult。

    顶层 ``error`` 绝不能吞成 "[]"：必须返回 ok=False / code="mcp_error"，
    否则模型会把"调用失败"当成"调用成功但没有内容"。
    """
    if not isinstance(resp, dict):
        return contracts.failure("mcp_bad_response", f"MCP 响应不是 JSON 对象：{str(resp)[:200]}",
                                 side_effect="external")
    if resp.get("error"):
        err = resp["error"]
        msg = err.get("message") if isinstance(err, dict) else str(err)
        code = err.get("code") if isinstance(err, dict) else ""
        return contracts.failure("mcp_error", f"MCP 服务器返回错误（code={code}）：{msg}",
                                 side_effect="external")
    result = resp.get("result") or {}
    content = result.get("content") or []
    texts = [c.get("text", "") for c in content if isinstance(c, dict) and c.get("type") == "text"]
    if not texts and content:
        texts = [json.dumps(content, ensure_ascii=False)]
    body = "\n".join(texts)
    if result.get("isError"):
        return contracts.failure("mcp_error", body or "MCP 工具执行失败（isError=true）",
                                 side_effect="external")
    return contracts.success(body, side_effect="external")


def _to_openai_tool(server_name, tool):
    raw = tool.get("name", "")
    return {
        "type": "function",
        "function": {
            "name": f"mcp__{server_name}__{raw}",
            "description": f"[MCP:{server_name}] {tool.get('description', '')}",
            "parameters": tool.get("inputSchema") or {"type": "object", "properties": {}},
        },
    }


class MCPManager:
    """加载 mcp_servers.json，连接所有服务器，聚合它们的工具。"""

    def __init__(self, config_path=None):
        self.config_path = config_path or config.MCP_CONFIG_PATH
        self.servers = {}
        self.tools = []
        self._dispatch = {}
        self._load()

    def _load(self):
        if not os.path.isfile(self.config_path):
            return
        try:
            with open(self.config_path, "r", encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, json.JSONDecodeError):
            return
        for name, cfg in (data.get("mcpServers") or {}).items():
            if not isinstance(cfg, dict):
                continue
            try:
                if cfg.get("url"):
                    srv = HttpMCP(name, cfg["url"], cfg.get("headers"))
                elif cfg.get("command"):
                    srv = StdioMCP(name, cfg["command"], cfg.get("args"), cfg.get("env"))
                else:
                    continue
            except Exception as e:  # noqa: BLE001
                print(f"[MCP] 连接服务器「{name}」失败：{e}")
                continue
            self.servers[name] = srv
            for t in srv.tools:
                decl = _to_openai_tool(name, t)
                self.tools.append(decl)
                self._dispatch[decl["function"]["name"]] = (name, t.get("name", ""))

    def call(self, tool_name, args):
        server_name, raw = self._dispatch.get(tool_name, (None, None))
        if server_name is None:
            return contracts.failure("mcp_tool_missing", f"MCP 工具不存在：{tool_name}",
                                     side_effect="external")
        srv = self.servers.get(server_name)
        if srv is None:
            return contracts.failure("mcp_server_down", f"MCP 服务器未连接：{server_name}",
                                     side_effect="external")
        try:
            return contracts.as_tool_result(srv.call(raw, args), side_effect="external")
        except Exception as e:  # noqa: BLE001
            return contracts.failure("mcp_call_error", f"MCP 调用出错：{e}", retryable=True,
                                     side_effect="external")
