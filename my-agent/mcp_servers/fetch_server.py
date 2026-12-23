"""fetch MCP 服务器：抓取任意 URL 的网页内容，返回纯文本。

stdio 传输（换行分隔 JSON-RPC），协议 2024-11-05。
用法：配置到 mcp_servers.json 的 command="python" args=["mcp_servers/fetch_server.py"]。
"""
import json
import re
import sys
import urllib.request

TOOLS = [{
    "name": "fetch",
    "description": "抓取一个 URL 的网页内容，去掉标签后返回纯文本（最多 5000 字符）",
    "inputSchema": {
        "type": "object",
        "properties": {"url": {"type": "string", "description": "要抓取的完整 URL"}},
        "required": ["url"],
    },
}]


def fetch(url):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (hello-agents)"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        data = resp.read().decode("utf-8", errors="replace")
    text = re.sub(r"<script[\s\S]*?</script>", "", data, flags=re.I)
    text = re.sub(r"<style[\s\S]*?</style>", "", text, flags=re.I)
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text[:5000]


def main():
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            continue
        mid = msg.get("id")
        method = msg.get("method")
        params = msg.get("params") or {}
        if method == "initialize":
            resp = {"jsonrpc": "2.0", "id": mid, "result": {
                "protocolVersion": "2024-11-05", "capabilities": {"tools": {}},
                "serverInfo": {"name": "fetch", "version": "1.0"}}}
        elif method == "notifications/initialized":
            continue
        elif method == "tools/list":
            resp = {"jsonrpc": "2.0", "id": mid, "result": {"tools": TOOLS}}
        elif method == "tools/call":
            name = params.get("name")
            args = params.get("arguments") or {}
            try:
                if name == "fetch":
                    txt = fetch(args.get("url", ""))
                    result = {"content": [{"type": "text", "text": txt}]}
                else:
                    result = {"content": [{"type": "text", "text": "unknown tool"}]}
            except Exception as e:  # noqa: BLE001
                result = {"content": [{"type": "text", "text": "抓取失败：%s" % e}], "isError": True}
            resp = {"jsonrpc": "2.0", "id": mid, "result": result}
        else:
            resp = {"jsonrpc": "2.0", "id": mid, "result": {}}
        print(json.dumps(resp), flush=True)


if __name__ == "__main__":
    main()
