"""Security API routes."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from meeting_minutes.api.file_tokens import TTL_SECONDS, is_file_path, issue_file_token
from meeting_minutes.api.ws_tokens import issue_token

router = APIRouter(prefix="/api/security", tags=["security"])


@router.post("/generate-key")
async def generate_encryption_key():
    """Generate a new Fernet encryption key."""
    try:
        from cryptography.fernet import Fernet

        key = Fernet.generate_key().decode()
        return {"key": key}
    except ImportError:
        return {"key": "", "error": "cryptography package not installed"}


@router.post("/ws-token")
async def mint_ws_token():
    """Issue a short-lived one-time token for WebSocket handshake auth (H-1).

    The token must be passed as `?token=<value>` when opening a WebSocket
    connection. This REST endpoint is CORS-protected, so cross-origin pages
    cannot obtain tokens even though WebSockets themselves ignore CORS.
    """
    token, ttl = issue_token()
    return {"token": token, "expires_in": ttl}


class FileTokenRequest(BaseModel):
    path: str  # "/api/meetings/{id}/audio" or "/api/attachments/{id}/raw"


@router.post("/file-token")
async def mint_file_token(body: FileTokenRequest):
    """Address from which the browser can fetch one file without the API key."""
    if not is_file_path(body.path):
        raise HTTPException(status_code=400, detail="Not an audio or attachment address")
    return {"url": f"{body.path}?token={issue_file_token(body.path)}", "expires_in": TTL_SECONDS}
