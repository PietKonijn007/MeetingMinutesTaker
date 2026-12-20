"""Pasted meeting-invite data: read it, attach it to a meeting, read it back.

The app has no calendar access. Instead the user pastes a screenshot of the
invite (or of the call's participant list), or text copied from the invite,
and these endpoints turn it into structured data (see meeting_minutes.invite).
"""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from pydantic import BaseModel

from meeting_minutes.api.deps import get_config, get_storage
from meeting_minutes.api.rate_limit import check_llm_limit
from meeting_minutes.config import AppConfig
from meeting_minutes.invite import InviteData, apply_to_meeting, extract_invite
from meeting_minutes.language import read_sidecar
from meeting_minutes.system3.storage import StorageEngine

router = APIRouter(tags=["invite"])


class InviteApplyRequest(BaseModel):
    invite: InviteData
    # Use the invite title as the meeting title when none was typed.
    use_title: bool = True
    # Rebuild the minutes with the new data (meeting page). Ignored while
    # the meeting has no transcript yet, e.g. during recording.
    regenerate: bool = False
    # Participants only: replace the stored list instead of adding to it.
    replace: bool = False


@router.post("/api/invite/parse", response_model=InviteData,
             dependencies=[Depends(check_llm_limit)])
async def parse_invite(
    config: Annotated[AppConfig, Depends(get_config)],
    kind: Annotated[Literal["invite", "participants"], Form()] = "invite",
    text: Annotated[str, Form()] = "",
    file: UploadFile | None = File(None),
):
    """Read a pasted screenshot or text. Saves nothing."""
    image = await file.read() if file is not None else None
    try:
        return await extract_invite(
            config, kind=kind, text=text, image=image,
            media_type=(file.content_type if file is not None else None),
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    except RuntimeError as exc:
        raise HTTPException(status_code=502, detail=str(exc))


@router.get("/api/meetings/{meeting_id}/invite")
def get_meeting_invite(meeting_id: str, config: Annotated[AppConfig, Depends(get_config)]):
    sidecar = read_sidecar(Path(config.data_dir).expanduser(), meeting_id)
    return {"invite": sidecar.get("invite"), "participants": sidecar.get("participants") or []}


@router.post("/api/meetings/{meeting_id}/invite")
async def apply_meeting_invite(
    meeting_id: str,
    body: InviteApplyRequest,
    config: Annotated[AppConfig, Depends(get_config)],
    storage: Annotated[StorageEngine, Depends(get_storage)],
):
    """Attach invite or participant data to a meeting, optionally regenerating."""
    from meeting_minutes import regen

    if storage.get_meeting(meeting_id) is None:
        raise HTTPException(status_code=404, detail=f"No meeting with ID {meeting_id}")
    data_dir = Path(config.data_dir).expanduser()

    has_transcript = (data_dir / "transcripts" / f"{meeting_id}.json").exists()
    will_regen = body.regenerate and has_transcript
    if will_regen and read_sidecar(data_dir, meeting_id).get("regen_status") == regen.STATUS_PROCESSING:
        raise HTTPException(status_code=409, detail="A regeneration is already in progress")

    sidecar = apply_to_meeting(data_dir, meeting_id, body.invite, use_title=body.use_title,
                               replace=body.replace)
    if will_regen:
        regen.set_status(data_dir, meeting_id, regen.STATUS_PROCESSING)
        regen.schedule_background_regen(config, meeting_id)

    return {
        "meeting_id": meeting_id,
        "invite": sidecar.get("invite"),
        "participants": sidecar.get("participants") or [],
        "title": sidecar.get("title"),
        "regen_status": regen.STATUS_PROCESSING if will_regen else None,
    }
