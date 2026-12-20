"""Tokens that let the browser fetch one file without the API key.

With an API key set, every ``/api/*`` request needs the ``X-Api-Key`` header.
The audio player and download links are fetched by the browser itself, which
cannot add it. The page asks for a token instead (that request does carry the
key) and puts it in the file's address.

A token works for one path and for a short time. Unlike the WebSocket tokens
it can be used more than once, because a player asks for the same file again
whenever the user jumps to another moment. The signing secret is new at every
start, so a restart ends all tokens; the player then asks for a new one.
"""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import time

TTL_SECONDS = 600

_secret = secrets.token_bytes(32)

# Only these addresses can get a token; the rest of the API always needs the key.
_FILE_PATH = re.compile(r"/api/(?:meetings/[\w-]+/audio|attachments/[\w-]+/raw)", re.ASCII)


def is_file_path(path: str) -> bool:
    return _FILE_PATH.fullmatch(path) is not None


def issue_file_token(path: str) -> str:
    """A token for ``path``, which must satisfy :func:`is_file_path`."""
    if not is_file_path(path):
        raise ValueError(f"Not a file address: {path}")
    expires = int(time.time()) + TTL_SECONDS
    return f"{expires}.{_sign(path, expires)}"


def is_valid_file_token(path: str, token: str | None) -> bool:
    expires, _, signature = (token or "").partition(".")
    if not is_file_path(path) or not (expires.isascii() and expires.isdigit()):
        return False
    # Compared as bytes: compare_digest refuses text that isn't ASCII.
    expected = _sign(path, int(expires)).encode()
    return hmac.compare_digest(signature.encode(), expected) and int(expires) > time.time()


def _sign(path: str, expires: int) -> str:
    return hmac.new(_secret, f"{expires}:{path}".encode(), hashlib.sha256).hexdigest()
