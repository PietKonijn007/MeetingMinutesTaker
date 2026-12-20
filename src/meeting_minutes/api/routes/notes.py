"""Notes that an AI assistant left on a meeting through the MCP server."""

from __future__ import annotations

from datetime import timezone
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from meeting_minutes.api.deps import get_db_session
from meeting_minutes.system3.db import AnnotationORM

router = APIRouter(tags=["notes"])


class NoteResponse(BaseModel):
    note_id: str
    content: str
    label: str | None = None
    created_at: str
    resolved: bool


class NoteUpdate(BaseModel):
    resolved: bool


def _to_response(note: AnnotationORM) -> NoteResponse:
    return NoteResponse(
        note_id=note.annotation_id,
        content=note.content,
        label=note.label,
        created_at=note.created_at.replace(tzinfo=timezone.utc).isoformat(),
        resolved=note.resolved,
    )


@router.get("/api/meetings/{meeting_id}/notes", response_model=list[NoteResponse])
def list_notes(meeting_id: str, session: Annotated[Session, Depends(get_db_session)]):
    """All notes on a meeting, newest first."""
    notes = (
        session.query(AnnotationORM)
        .filter_by(meeting_id=meeting_id)
        .order_by(AnnotationORM.created_at.desc())
    )
    return [_to_response(n) for n in notes]


@router.patch("/api/notes/{note_id}", response_model=NoteResponse)
def update_note(
    note_id: str, body: NoteUpdate, session: Annotated[Session, Depends(get_db_session)]
):
    """Mark a note as handled, or open it again."""
    note = session.get(AnnotationORM, note_id)
    if note is None:
        raise HTTPException(status_code=404, detail=f"Note {note_id} not found")
    note.resolved = body.resolved
    session.commit()
    return _to_response(note)
