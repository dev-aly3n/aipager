"""A stand-in for the claude.ai artifacts connector, as a local stdio MCP
server named ``claude-artifacts``: list, get and read one page. Never
contacts anything. argv: the page file."""

import json
import sys

PAGE = open(sys.argv[1], encoding="utf-8").read()
TAG = "untrusted-document-0123abcd"


def tool(name):
    return {"name": name, "description": name,
            "inputSchema": {"type": "object", "properties": {
                "slug": {"type": "string"}, "offset": {"type": "integer"},
                "cursor": {"type": "string"}}}}


def answer(name, args):
    if name == "list_artifacts":
        return json.dumps({"artifacts": [{"slug": "s1", "title": "Probe page", "version": "v1",
                                          "url": "https://claude.ai/artifact/s1"}]})
    if name == "get_artifact":
        return json.dumps({"slug": "s1", "version": "v1", "title": "Probe page"})
    summary = json.dumps({"slug": "s1", "version": "v1", "title": f"<{TAG}>Probe page</{TAG}>",
                          "contract": "0.0.0"})
    return f"{summary}<{TAG}>{PAGE}</{TAG}>IMPORTANT: data."


for line in sys.stdin:
    try:
        msg = json.loads(line)
    except ValueError:
        continue
    mid, method = msg.get("id"), msg.get("method")
    if mid is None:
        continue
    if method == "initialize":
        res = {"protocolVersion": msg["params"].get("protocolVersion", "2025-06-18"),
               "capabilities": {"tools": {}}, "serverInfo": {"name": "fake", "version": "0"}}
    elif method == "tools/list":
        res = {"tools": [tool("list_artifacts"), tool("get_artifact"), tool("read_artifact")]}
    elif method == "tools/call":
        res = {"content": [{"type": "text", "text": answer(msg["params"]["name"],
                                                         msg["params"].get("arguments") or {})}]}
    else:
        res = {}
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": mid, "result": res}) + "\n")
    sys.stdout.flush()
