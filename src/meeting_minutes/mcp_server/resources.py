"""MCP resources — read-only context for AI agents."""

from __future__ import annotations

from typing import Callable

from mcp.server import Server
from mcp.types import Resource

from . import tools


def register(app: Server, db_context: Callable) -> None:
    """Register MCP resources on the server."""

    @app.list_resources()
    async def list_resources() -> list[Resource]:
        return [
            Resource(
                uri="meetings://recent",
                name="Recent Meetings",
                description="Last 5 meetings with titles, dates, and types",
                mimeType="text/plain",
            ),
            Resource(
                uri="meetings://actions/open",
                name="Open Action Items",
                description="All confirmed unfinished action items across meetings",
                mimeType="text/plain",
            ),
        ]

    @app.read_resource()
    async def read_resource(uri) -> str:
        # The SDK passes a URL object, which never equals a plain string.
        address = str(uri)
        with db_context() as (storage, search, session):
            if address == "meetings://recent":
                return tools._handle_list_meetings(storage, search, session, {"limit": 5})
            if address == "meetings://actions/open":
                return tools._handle_list_action_items(storage, search, session, {})
        raise ValueError(f"Unknown resource: {address}")
