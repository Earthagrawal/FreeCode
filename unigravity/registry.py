"""Single-source-of-truth MCP Tool Registry (schema + handler together)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

from unigravity.errors import ToolExecutionError

ToolHandler = Callable[[dict[str, Any], Any], str]


@dataclass(frozen=True)
class RegisteredTool:
    name: str
    description: str
    input_schema: dict[str, Any]
    handler: ToolHandler

    def to_mcp_schema(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "inputSchema": self.input_schema,
        }


class ToolRegistry:
    """Explicit registry of MCP tools (PyInstaller-safe, no dynamic discovery)."""

    def __init__(self) -> None:
        self._tools: dict[str, RegisteredTool] = {}

    def tool(
        self,
        name: str,
        description: str,
        input_schema: dict[str, Any],
    ) -> Callable[[ToolHandler], ToolHandler]:
        def _decorator(fn: ToolHandler) -> ToolHandler:
            if name in self._tools:
                raise ValueError(f"Duplicate tool registration: {name}")
            self._tools[name] = RegisteredTool(
                name=name,
                description=description,
                input_schema=input_schema,
                handler=fn,
            )
            return fn

        return _decorator

    def list_schemas(self) -> list[dict[str, Any]]:
        return [t.to_mcp_schema() for t in self._tools.values()]

    def names(self) -> list[str]:
        return list(self._tools.keys())

    def __len__(self) -> int:
        return len(self._tools)

    def call(self, name: str, args: dict[str, Any], ctx: Any) -> str:
        entry = self._tools.get(name)
        if entry is None:
            raise ToolExecutionError(f"Unknown tool: {name}")
        return entry.handler(args, ctx)
