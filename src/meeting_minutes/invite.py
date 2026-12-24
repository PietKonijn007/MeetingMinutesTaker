"""Meeting-invite data pasted by the user (no calendar access needed).

The app can't read Outlook, so the user pastes what they can see instead:

- a screenshot of the invite, or of the Teams/Zoom participant list;
- text copied from the invite (the To/attendee field copies as
  ``Name <email>; Name <email>``, and the body copies as plain text).

:func:`extract_invite` turns any of these into one :class:`InviteData`.
Attendee lists are parsed in plain code; screenshots and free text go to one
Claude call with a JSON schema, so the result is always valid JSON.

Applied to a meeting, the data is stored in the notes sidecar under
``invite`` and ``participants`` and used four ways by the pipeline:
the invite title helps pick the meeting type, the names are candidates when
naming ``SPEAKER_xx`` labels, the people who joined become participants of
the meeting, and the invite details go into the minutes prompt as context.
The names are deliberately *not* written to the sidecar's
``speakers`` list: that list also sets how many speakers diarization looks
for, and an invite usually lists more people than actually speak.
"""

from __future__ import annotations

import base64
import json
import logging
import os
import re
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

from meeting_minutes.language import read_sidecar, update_sidecar

logger = logging.getLogger(__name__)

Kind = Literal["invite", "participants"]
DEFAULT_VISION_MODEL = "claude-haiku-5-5"
_IMAGE_TYPES = {"image/png", "image/jpeg", "image/gif", "image/webp"}
_MAX_IMAGE_BYTES = 5 * 1024 * 1024  # API limit per image


class InvitePerson(BaseModel):
    name: str
    email: str | None = None


class InviteData(BaseModel):
    kind: Kind = "invite"
    title: str | None = None
    start: str | None = None  # as shown, ISO 8601 when the date is visible
    end: str | None = None
    organizer: InvitePerson | None = None
    attendees: list[InvitePerson] = Field(default_factory=list)
    location: str | None = None
    agenda: str | None = None
    source: Literal["text", "image"] = "text"

    def names(self) -> list[str]:
        people = ([self.organizer] if self.organizer else []) + list(self.attendees)
        return _unique([p.name for p in people if p and p.name])


# --- plain-code parsing of attendee lists ------------------------------------

_EMAIL = r"[A-Za-z0-9._%+'-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"
_NAMED = re.compile(rf'"?([^"<>;,\n]+?(?:,\s*[^"<>;,\n]+?)?)"?\s*<({_EMAIL})>')
_BARE = re.compile(_EMAIL)


def normalize_name(name: str) -> str:
    """Tidy a display name; turn Outlook's ``Last, First`` into ``First Last``."""
    name = re.sub(r"\s+", " ", name.strip().strip('"').strip())
    name = re.sub(r"\s*\((?:external|guest|organi[sz]er|you)\)\s*$", "", name, flags=re.I)
    if name.count(",") == 1:
        last, first = (p.strip() for p in name.split(","))
        if first and last and " " not in last:
            name = f"{first} {last}"
    return name


def _name_from_email(email: str) -> str:
    local = email.split("@", 1)[0]
    parts = [p for p in re.split(r"[._-]+", local) if p and not p.isdigit()]
    return " ".join(p.capitalize() for p in parts) or email


def _unique(names: list[str]) -> list[str]:
    seen: set[str] = set()
    out = []
    for n in names:
        key = n.casefold()
        if n and key not in seen:
            seen.add(key)
            out.append(n)
    return out


def parse_attendee_list(text: str) -> list[InvitePerson] | None:
    """Parse ``Name <email>; ...`` or a list of addresses without an LLM.

    Returns None when the text is not essentially an attendee list (e.g. an
    invite body), so the caller can fall back to the LLM.
    """
    if not text or not text.strip():
        return None
    people: list[InvitePerson] = []
    seen: set[str] = set()
    for m in _NAMED.finditer(text):
        email = m.group(2).lower()
        if email not in seen:
            seen.add(email)
            people.append(InvitePerson(name=normalize_name(m.group(1)), email=email))
    rest = _NAMED.sub(" ", text)
    for m in _BARE.finditer(rest):
        email = m.group(0).lower()
        if email not in seen:
            seen.add(email)
            people.append(InvitePerson(name=_name_from_email(email), email=email))
    if not people:
        return None
    # Mostly addresses and separators means a list; otherwise it's prose.
    leftover = _BARE.sub(" ", _NAMED.sub(" ", text))
    leftover = re.sub(r"[;,\s\"'<>()]+", "", leftover)
    return people if len(leftover) <= 25 * len(people) else None


# --- Claude extraction for screenshots and free text --------------------------

_PERSON = {
    "type": "object",
    "properties": {"name": {"type": "string"}, "email": {"type": ["string", "null"]}},
    "required": ["name", "email"],
    "additionalProperties": False,
}
_SCHEMA = {
    "type": "object",
    "properties": {
        "title": {"type": ["string", "null"]},
        "start": {"type": ["string", "null"]},
        "end": {"type": ["string", "null"]},
        "organizer": {"anyOf": [_PERSON, {"type": "null"}]},
        "attendees": {"type": "array", "items": _PERSON},
        "location": {"type": ["string", "null"]},
        "agenda": {"type": ["string", "null"]},
    },
    "required": ["title", "start", "end", "organizer", "attendees", "location", "agenda"],
    "additionalProperties": False,
}

_SYSTEM = {
    "invite": (
        "You read meeting invitations (Outlook, Teams, Google Calendar) that a user pasted as a "
        "screenshot or text, and return the invite's details as JSON. Record only what is "
        "visible; use null for anything not shown, and never guess a name, email, date or time. "
        "Give start and end as ISO 8601 when the date is shown (local time, no time zone "
        "conversion), otherwise as written. List every invited person once in attendees, "
        "including optional attendees and the organizer, with the email when shown. "
        "agenda is the invite's own description text, keeping its line breaks and numbering: leave out join links, "
        "meeting IDs, passcodes, dial-in numbers and boilerplate such as 'Microsoft Teams "
        "meeting / Join on your computer'. location is a room or place, not a join link."
    ),
    "participants": (
        "You read a participant list from a video call (Teams, Zoom, Webex) that a user pasted "
        "as a screenshot or text, and return the people in it as JSON attendees. Include "
        "everyone listed as in the meeting, once each, with the name exactly as shown and the "
        "email only if shown. Leave out labels such as '(Guest)', 'Organizer' or 'Presenter'. "
        "Set every other field to null unless the meeting title is visible."
    ),
}


def _vision_model(config) -> str:
    llm = config.generation.llm
    if llm.primary_provider == "anthropic" and llm.model.startswith("claude-"):
        return llm.model
    return DEFAULT_VISION_MODEL


async def _call_claude(config, kind: Kind, *, text: str | None, image: bytes | None,
                       media_type: str | None) -> dict:
    from meeting_minutes.system2.llm_client import _accepts_effort

    if not os.environ.get("ANTHROPIC_API_KEY"):
        raise RuntimeError(
            "Reading a screenshot or invite text needs an Anthropic API key "
            "(ANTHROPIC_API_KEY). Pasting an attendee list works without one."
        )
    import anthropic

    content: list[dict] = []
    if image is not None:
        content.append({
            "type": "image",
            "source": {"type": "base64", "media_type": media_type,
                       "data": base64.standard_b64encode(image).decode("ascii")},
        })
    content.append({"type": "text", "text": (
        f"Pasted text:\n\n{text}" if text else
        ("Extract the invite." if kind == "invite" else "Extract the participants.")
    )})

    model = _vision_model(config)
    kwargs: dict = dict(
        model=model,
        max_tokens=8000,
        system=_SYSTEM[kind],
        messages=[{"role": "user", "content": content}],
        output_config={"format": {"type": "json_schema", "schema": _SCHEMA}},
    )
    if _accepts_effort(model):
        # Reading an invite is a lookup, not reasoning: keep it fast and cheap.
        kwargs["output_config"]["effort"] = "low"

    client = anthropic.AsyncAnthropic()
    response = await client.messages.create(**kwargs)
    if response.stop_reason == "refusal":
        raise RuntimeError("The model declined to read this content.")
    body = next((b.text for b in response.content if getattr(b, "type", "") == "text"), "")
    if not body:
        raise RuntimeError(f"No result from {model} (stop_reason={response.stop_reason}).")
    return json.loads(body)


async def extract_invite(
    config,
    *,
    kind: Kind = "invite",
    text: str | None = None,
    image: bytes | None = None,
    media_type: str | None = None,
) -> InviteData:
    """Turn a pasted screenshot or text into :class:`InviteData`."""
    text = (text or "").strip() or None
    if image is None and not text:
        raise ValueError("Paste a screenshot or some text from the invite.")
    if image is not None:
        if media_type not in _IMAGE_TYPES:
            raise ValueError(f"Unsupported image type {media_type!r}; paste a PNG or JPEG.")
        if len(image) > _MAX_IMAGE_BYTES:
            raise ValueError("Screenshot is larger than 5 MB; capture a smaller area.")

    if image is None:
        people = parse_attendee_list(text)
        if people is not None:
            return InviteData(kind=kind, attendees=people, source="text")

    raw = await _call_claude(config, kind, text=text, image=image, media_type=media_type)
    data = InviteData(kind=kind, source="image" if image is not None else "text", **raw)
    data.attendees = [
        InvitePerson(name=normalize_name(p.name), email=(p.email or None))
        for p in data.attendees if p.name.strip()
    ]
    if data.organizer and data.organizer.name.strip():
        data.organizer = InvitePerson(name=normalize_name(data.organizer.name),
                                      email=data.organizer.email or None)
    else:
        data.organizer = None
    return data


# --- storing on a meeting and using it -----------------------------------------


def apply_to_meeting(data_dir: Path, meeting_id: str, data: InviteData,
                     use_title: bool = True, replace: bool = False) -> dict:
    """Store invite or participant data in the meeting's sidecar.

    A participant list is kept separately from the invite, so pasting one
    never overwrites the other. New participants are added to the ones
    already stored (several screenshots of a long list), unless ``replace``
    is set: then the list becomes exactly ``data``'s names, which is how a
    stored list is corrected. The invite title becomes the meeting title
    only when ``use_title`` is set and the user hasn't typed a title.
    """
    sidecar = read_sidecar(data_dir, meeting_id)
    fields: dict = {}
    if data.kind == "participants":
        existing = [] if replace else list(sidecar.get("participants") or [])
        merged = _unique(existing + data.names())
        fields["participants"] = merged
    else:
        fields["invite"] = data.model_dump(exclude={"kind"})
        if use_title and data.title and not (sidecar.get("title") or "").strip():
            fields["title"] = data.title.strip()
    return update_sidecar(data_dir, meeting_id, **fields)


def candidate_names(sidecar: dict) -> list[str]:
    """Names to try when naming SPEAKER_xx labels: who joined first, then invitees."""
    invite = sidecar.get("invite") or {}
    invited = []
    if invite:
        try:
            invited = InviteData(**invite).names()
        except Exception:  # noqa: BLE001 - malformed sidecar data is ignored
            invited = []
    return _unique(list(sidecar.get("participants") or []) + invited)


_GENERIC_LABEL = re.compile(r"SPEAKER_\d+")


def same_person(a: str, b: str) -> bool:
    """Whether two names are the same person: equal, or a first name on its own
    ("Alice") next to a full one ("Alice Martin"). Mirrored in web/src/lib/roster.js."""
    x, y = a.casefold().split(), b.casefold().split()
    if not x or not y:
        return False
    return x == y or (min(len(x), len(y)) == 1 and x[0] == y[0])


def merge_attendees(known: list[str], sidecar: dict) -> list[str]:
    """The meeting's participants: ``known`` (typed names or transcript labels)
    plus the people on the pasted participant list.

    With such a list the people are known by name, so labels like
    ``SPEAKER_01`` are left out: each stands for someone already listed.
    People who were only invited are not added; they may not have joined.
    """
    joined = _unique(list(sidecar.get("participants") or []))
    if not joined:
        return list(known)
    people = [n for n in known if not _GENERIC_LABEL.fullmatch(n)]
    exact = {n.casefold() for n in people} & {n.casefold() for n in joined}
    # One "Alice" stands for one person, not for every Alice.
    unpaired = [n for n in people if n.casefold() not in exact]
    added = []
    for name in joined:
        if name.casefold() in exact:
            continue
        match = next((k for k in unpaired if same_person(name, k)), None)
        if match is None:
            added.append(name)
        else:
            unpaired.remove(match)
    return people + added


def render_rename_context(sidecar: dict) -> str:
    """Evidence block for the speaker-naming LLM call ('' when there is none)."""
    parts = []
    if sidecar.get("participants"):
        parts.append("## People who joined the call (from the participant list)\n"
                     + "\n".join(f"- {n}" for n in sidecar["participants"]))
    invite = sidecar.get("invite") or {}
    if invite:
        names = InviteData(**invite).names() if invite else []
        if names:
            parts.append("## People invited (from the meeting invite; not all may have joined)\n"
                         + "\n".join(f"- {n}" for n in names))
    return "\n\n".join(parts)


def invite_title(sidecar: dict) -> str:
    return ((sidecar.get("invite") or {}).get("title") or "").strip()


def render_prompt_block(sidecar: dict) -> str:
    """Context block for the minutes prompt ('' when there is no invite data)."""
    invite = sidecar.get("invite") or {}
    participants = sidecar.get("participants") or []
    if not invite and not participants:
        return ""
    lines = ["## Meeting Invite (pasted by the organizer from their calendar)",
             "Use this to get names, the meeting's purpose and its agenda right. "
             "The transcript is the record of what was actually said: report what was "
             "discussed from the transcript, not from the agenda."]
    if invite:
        data = InviteData(**invite)
        if data.title:
            lines.append(f"- Title: {data.title}")
        when = " – ".join(x for x in (data.start, data.end) if x)
        if when:
            lines.append(f"- Scheduled: {when}")
        if data.organizer:
            lines.append(f"- Organizer: {data.organizer.name}")
        if data.attendees:
            lines.append("- Invited: " + ", ".join(p.name for p in data.attendees))
        if data.location:
            lines.append(f"- Location: {data.location}")
        if data.agenda:
            lines.append(f"- Agenda / description:\n{data.agenda.strip()}")
    if participants:
        lines.append("- Joined the call: " + ", ".join(participants))
    return "\n".join(lines)
