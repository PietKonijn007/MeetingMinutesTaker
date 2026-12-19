"""Refuse requests that reach this server through someone else's web page.

Listening on 127.0.0.1 keeps other machines out, but any page open in a
browser on this machine can still make that browser send requests here.
Two checks stop that:

* Host. The address a request was sent to must be this machine. A page that
  re-points its own domain at 127.0.0.1 (DNS rebinding) still sends its own
  name, so it is refused and never gets to read a response.
* Origin. A request that changes something, and every WebSocket handshake,
  must come from this app's own pages or from a configured origin. Browsers
  send such requests from other sites without asking first (a form post
  needs no CORS preflight), so CORS alone does not stop them.

Clients that are not browsers (curl, the CLI, scripts) send no Origin header
and are not affected by the second check.
"""

from __future__ import annotations

import ipaddress
import logging
from collections.abc import Iterable
from urllib.parse import urlsplit

from starlette.datastructures import Headers
from starlette.responses import JSONResponse
from starlette.status import WS_1008_POLICY_VIOLATION
from starlette.types import ASGIApp, Receive, Scope, Send

logger = logging.getLogger(__name__)

_CHANGING_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})


def hostname_of(host_header: str) -> str | None:
    """The host name in a ``Host`` header, without port, or None if unusable."""
    host = host_header.strip().lower()
    if host.startswith("["):  # IPv6 literal: [::1]:8080
        end = host.find("]")
        return host[1:end] if end > 0 else None
    name, colon, port = host.rpartition(":")
    if colon and port.isdigit():
        host = name
    return host.rstrip(".") or None


def _is_this_machine(name: str) -> bool:
    """True for names that cannot belong to another site.

    An IP address is safe to accept: DNS rebinding needs a *name* the attacker
    controls, and a page loaded from an IP address is that server's own page.
    """
    if name == "localhost" or name.endswith(".localhost"):
        return True
    try:
        ipaddress.ip_address(name)
    except ValueError:
        return False
    return True


class RequestGuardMiddleware:
    """See the module docstring. ``allowed_hosts`` may contain ``"*"`` to turn
    the Host check off (e.g. behind a reverse proxy that rewrites it)."""

    def __init__(
        self,
        app: ASGIApp,
        allowed_hosts: Iterable[str] = (),
        allowed_origins: Iterable[str] = (),
    ) -> None:
        self.app = app
        self._origins = {o.strip().lower().rstrip("/") for o in allowed_origins if o.strip()}
        hosts = {h.strip().lower().rstrip(".") for h in allowed_hosts if h.strip()}
        self._any_host = "*" in hosts
        # A configured origin is also a name this server is reached by.
        for origin in self._origins:
            if name := urlsplit(origin).hostname:
                hosts.add(name)
        self._hosts = hosts

    def _host_allowed(self, host_header: str) -> bool:
        if self._any_host:
            return True
        name = hostname_of(host_header)
        return name is not None and (_is_this_machine(name) or name in self._hosts)

    def _origin_allowed(self, headers: Headers) -> bool:
        origin = headers.get("origin")
        if origin is None:
            # No Origin: not a browser, or an old one. Browsers that leave it
            # out still say when a request comes from another site.
            return headers.get("sec-fetch-site", "").lower() != "cross-site"
        origin = origin.strip().lower().rstrip("/")
        if origin in self._origins:
            return True
        # The app's own pages: same host and port as the request itself.
        netloc = urlsplit(origin).netloc
        return bool(netloc) and netloc == headers.get("host", "").strip().lower()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return

        headers = Headers(scope=scope)
        path = scope.get("path", "")
        host = headers.get("host", "")

        if not self._host_allowed(host):
            logger.warning("Refused request for host %r: %s", host, path)
            await self._refuse(
                scope, receive, send, 400,
                f"Host {host!r} is not allowed. To reach the server under this "
                "name, add it to api.allowed_hosts in config.yaml.",
            )
            return

        changes_state = scope["type"] == "websocket" or scope["method"] in _CHANGING_METHODS
        if changes_state and not self._origin_allowed(headers):
            logger.warning(
                "Refused cross-site request from %r: %s", headers.get("origin"), path
            )
            await self._refuse(
                scope, receive, send, 403,
                "Cross-site request refused. To allow this origin, add it to "
                "api.cors_origins in config.yaml.",
            )
            return

        await self.app(scope, receive, send)

    @staticmethod
    async def _refuse(
        scope: Scope, receive: Receive, send: Send, status_code: int, detail: str
    ) -> None:
        if scope["type"] == "websocket":
            # Closing before accepting makes the server reject the handshake.
            await send({"type": "websocket.close", "code": WS_1008_POLICY_VIOLATION})
            return
        response = JSONResponse({"detail": detail}, status_code=status_code)
        await response(scope, receive, send)
