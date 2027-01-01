"""Transport-agnostic MCP JSON-RPC 2.0 dispatcher (HTTP / future stdio)."""

from __future__ import annotations

from typing import Any, Callable

from unigravity.registry import ToolRegistry

PROTOCOL_VERSION = "2025-03-26"
SERVER_INFO = {"name": "unigravity-mcp", "version": "0.3.0"}


def handle_mcp_message(
    payload: dict[str, Any],
    registry: ToolRegistry,
    ctx: Any,
    *,
    on_activity: Callable[[str, str, str], None] | None = None,
) -> dict[str, Any]:
    """Process one MCP JSON-RPC payload independent of HTTP or stdio transport."""
    req_id = payload.get("id")
    method = payload.get("method", "")
    params = payload.get("params") or {}

    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": SERVER_INFO,
            },
        }

    if method == "notifications/initialized":
        return {"jsonrpc": "2.0", "result": {}}

    if method == "tools/list":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {"tools": registry.list_schemas()},
        }

    if method == "tools/call":
        tool_name = str(params.get("name", ""))
        tool_args = params.get("arguments") or {}
        if not isinstance(tool_args, dict):
            tool_args = {"__invalid_arguments__": True}
        target_label = str(tool_args.get("path") or tool_args.get("query") or ".")
        try:
            text_out = registry.call(tool_name, tool_args, ctx)
            if on_activity is not None:
                on_activity(tool_name, target_label, "ok")
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {"content": [{"type": "text", "text": text_out}]},
            }
        except Exception as exc:
            if on_activity is not None:
                on_activity(tool_name, target_label, "error")
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": f"Error: {exc}" if hasattr(exc, "http_status")
                                 else "Operation interrupted. Inspect state before retrying."}],
                    "isError": True,
                },
            }

    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "error": {"code": -32601, "message": f"Method not found: {method}"},
    }
