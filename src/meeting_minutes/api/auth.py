"""API key authentication middleware (SEC-1).

When ``security.api_key`` is configured (via config YAML or ``MM_API_KEY``
env var), every ``/api/*`` request must include a matching ``X-Api-Key``
header. When the key is empty (the default), all requests pass through
so existing installations are unaffected.

Exemptions:
- ``GET /api/health`` — monitoring probes should work without credentials.
- Non-API paths (``/``, ``/_app/*``, static assets) are never gated.
- ``GET`` of one audio or attachment file with a token for that file
  (file_tokens.py), because the browser fetches those without the header.

WebSocket connections never reach ``dispatch``: ``BaseHTTPMiddleware`` passes
them straight through, and they authenticate with a one-time token instead
(ws_tokens.py). So no HTTP request is let through for looking like one. An
``Upgrade: websocket`` header on an ordinary request is just a header anyone
can add, and must not skip the key check.
"""

from __future__ import annotations

import hmac
import logging

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse

from meeting_minutes.api.file_tokens import is_valid_file_token

logger = logging.getLogger(__name__)

_EXEMPT_PREFIXES = (
    "/api/health",
)


class ApiKeyMiddleware(BaseHTTPMiddleware):
    """Reject ``/api/*`` requests that lack a valid API key."""

    def __init__(self, app, api_key: str = ""):
        super().__init__(app)
        self._api_key = api_key

    async def dispatch(self, request: Request, call_next):
        if not self._api_key:
            return await call_next(request)

        # The path that is routed on. ``request.url`` also contains the Host
        # header, so a crafted one could make it look like an exempt path.
        path = request.scope["path"]

        if not path.startswith("/api/"):
            return await call_next(request)

        for prefix in _EXEMPT_PREFIXES:
            if path.startswith(prefix):
                return await call_next(request)

        if request.method in ("GET", "HEAD") and is_valid_file_token(
            path, request.query_params.get("token")
        ):
            return await call_next(request)

        provided = request.headers.get("x-api-key", "")
        if not provided or not hmac.compare_digest(provided, self._api_key):
            logger.warning("Rejected unauthenticated request: %s %s", request.method, path)
            return JSONResponse(
                status_code=401,
                content={"detail": "Invalid or missing API key"},
            )

        return await call_next(request)
