"""FastAPI application factory for Unigravity (strictly decoupled from desktop/OS shell)."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from typing import Any, Callable

from fastapi import BackgroundTasks, FastAPI, Request
from fastapi.responses import JSONResponse

from unigravity.mcp import handle_mcp_message
from unigravity.server.db import count_mcp_call, init_db, is_valid_access_token
from unigravity.server.memory import open_workspace_session, session_status
from unigravity.server.project_tools import REGISTRY as TOOL_REGISTRY, project_dispatch
from unigravity.server.oauth import build_oauth_router
from unigravity.server.routes import build_control_router
from unigravity.server.security import get_base_url
from unigravity.server.workbench import router as workbench_router, webview_host

# No global mutable folder or write authority. Local callers use the same scoped dispatch.
TOOL_CONTEXT = None
TOOLS = TOOL_REGISTRY.list_schemas()


async def run_tool(app: FastAPI, name: str, args: dict[str, Any]) -> dict:
    payload = {"method": "tools/call", "params": {"name": name, "arguments": args}}
    return await project_dispatch(app.state, payload, app.state.selection)


def create_app(
    web_panel_manager: Any,
    terminate_fn: Callable[[], None],
) -> FastAPI:
    init_db()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        await open_workspace_session(app)
        try:
            yield
        finally:
            web_panel_manager.flush()

    application = FastAPI(title="Unigravity Local MCP Server", lifespan=lifespan)
    application.router.routes.insert(0, webview_host)
    application.state.memory_lock = asyncio.Lock()
    application.state.memory_tips = []
    application.state.web_panel = web_panel_manager
    application.state.selection = ""
    application.state.memory_root = None
    application.state.buffers = {}
    application.state.memory_session = {"available": False, "reason": "Not started"}
    application.add_api_route("/api/memory/session", session_status, methods=["GET"], include_in_schema=False)
    application.include_router(build_control_router(web_panel_manager, terminate_fn))
    application.include_router(workbench_router)
    application.include_router(build_oauth_router())

    async def check_memory_tip():
        milestone = await asyncio.to_thread(count_mcp_call)
        if milestone:
            application.state.memory_tips.append(milestone)

    @application.post("/mcp")
    @application.get("/mcp")
    async def mcp_endpoint(request: Request, background: BackgroundTasks) -> JSONResponse:
        auth = request.headers.get("authorization", "")
        token = auth.removeprefix("Bearer ").strip()
        if not is_valid_access_token(token):
            base = get_base_url(request)
            return JSONResponse(
                status_code=401,
                content={"error": "unauthorized"},
                headers={
                    "WWW-Authenticate": f'Bearer resource_metadata="{base}/.well-known/oauth-protected-resource/mcp"'
                },
            )
        if request.method == "GET":
            return JSONResponse({"status": "mcp-ready"})

        generation = application.state.selection
        payload = await request.json()
        if not isinstance(payload, dict) or not isinstance(payload.get("params", {}), dict):
            return JSONResponse({"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid request"}})
        if payload.get("method") == "tools/call":
            response = await project_dispatch(application.state, payload, generation)
            background.add_task(check_memory_tip)
        else:
            response = handle_mcp_message(payload, TOOL_REGISTRY, TOOL_CONTEXT)
        return JSONResponse(response)

    return application
