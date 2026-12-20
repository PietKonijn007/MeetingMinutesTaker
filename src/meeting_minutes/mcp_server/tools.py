"""MCP tool implementations — thin wrappers around StorageEngine/SearchEngine."""

from __future__ import annotations

import asyncio
import logging
import uuid
from contextlib import contextmanager
from datetime import date, datetime, time, timezone
from typing import Any, Callable, Iterable

from mcp.server import Server
from mcp.types import TextContent, Tool, ToolAnnotations

from meeting_minutes.action_review import resync_action_items_artifacts
from meeting_minutes.config import ConfigLoader
from meeting_minutes.models import ActionItem
from meeting_minutes.system3.db import (
    ActionItemORM,
    AnnotationORM,
    DecisionORM,
    MeetingORM,
    MeetingSeriesORM,
    PersonORM,
)
from meeting_minutes.system3.storage import NEWEST_FIRST, MeetingFilters, matching_names

_LOG = logging.getLogger(__name__)


# MCP clients cap or drop large tool results (Claude Code: 25,000 tokens), so
# long answers are returned in parts that stay well below that.
PART_CHARS = 40_000

# Kinds of indexed passages, and how they are shown.
_PASSAGE_KINDS = {
    "summary": "summary",
    "discussion_point": "discussion",
    "decision": "decision",
    "action_item": "confirmed action",
    "risk": "risk",
    "follow_up": "follow-up",
    "transcript": "transcript",
    "attachment_summary": "attachment",
}

_PART_SCHEMA = {
    "type": "integer",
    "minimum": 1,
    "default": 1,
    "description": "Which part of a long answer to return (default 1)",
}


READ_ONLY_NOTE = (
    "The user has made the meetings read-only for AI assistants, so nothing can be added or changed. "
    "Only the user can change that: in the app under Settings, Security, or by connecting this server "
    "without --read-only."
)

_AFTER_SCHEMA = {"type": "string", "description": "Only meetings on or after this date (YYYY-MM-DD)"}
_BEFORE_SCHEMA = {"type": "string", "description": "Only meetings on or before this date (YYYY-MM-DD)"}

_STATUSES = ["open", "in_progress", "done", "cancelled"]
_FINISHED = ("done", "cancelled")
_STATUS_ICONS = {"open": "[ ]", "in_progress": "[~]", "done": "[x]", "cancelled": "[-]"}
_REVIEW_STATES = {"confirm": "confirmed", "reject": "rejected"}

_OWNER_SCHEMA = {"type": "string", "description": "Owner's full name (empty string for nobody)"}
_DUE_SCHEMA = {"type": "string", "description": "Due date YYYY-MM-DD (empty string for none)"}


# The tools that change nothing, and so the only ones in read-only mode. A new
# tool that is missing here is blocked there, instead of let through.
_READING_TOOLS = frozenset({
    "list_meetings", "get_meeting", "get_transcript", "search", "semantic_search",
    "list_action_items", "list_decisions", "list_notes", "list_series", "one_on_one_prep",
})


class ToolError(Exception):
    """A request that can't be done. The message tells the agent what to change,
    and the MCP library returns it marked as an error."""


def register(app: Server, db_context: Callable, is_read_only: Callable[[], bool]) -> None:
    """Register all MCP tools on the server instance."""

    @app.list_tools()
    async def list_tools() -> list[Tool]:
        tools = [
            Tool(
                name="list_meetings",
                description="List meetings in reverse chronological order with optional filters.",
                inputSchema={
                    "type": "object",
                    "properties": {
                        "limit": {"type": "integer", "description": "Max results (default 20)", "default": 20},
                        "offset": {"type": "integer", "description": "Pagination offset", "default": 0},
                        "meeting_type": {"type": "string", "description": "Filter by type (standup, one_on_one, team_meeting, etc.)"},
                        "person": {"type": "string", "description": "Only meetings this person attended (full or partial name)"},
                        "after": _AFTER_SCHEMA,
                        "before": _BEFORE_SCHEMA,
                    },
                },
            ),
            Tool(
                name="get_meeting",
                description=(
                    "Get full meeting details including minutes, attendees, action items, and decisions. "
                    "Very long answers come in parts; the answer says so."
                ),
                inputSchema={
                    "type": "object",
                    "properties": {
                        "meeting_id": {"type": "string", "description": "The meeting ID"},
                        "part": _PART_SCHEMA,
                    },
                    "required": ["meeting_id"],
                },
            ),
            Tool(
                name="search",
                description=(
                    "Full-text search across meetings, transcripts, and minutes. "
                    "Supports inline filters: type:<meeting_type> after:YYYY-MM-DD before:YYYY-MM-DD"
                ),
                inputSchema={
                    "type": "object",
                    "properties": {
                        "query": {"type": "string", "description": "Search query (natural language or with filters)"},
                        "limit": {"type": "integer", "description": "Max results (default 10)", "default": 10},
                    },
                    "required": ["query"],
                },
            ),
            Tool(
                name="semantic_search",
                description=(
                    "Find passages by meaning rather than exact words, across summaries, discussions, "
                    "decisions, confirmed actions, risks, follow-ups, attachments and transcripts. Best for "
                    "questions and topics; use `search` for names, numbers and exact terms. Always returns "
                    "the closest passages, even when none is really relevant, so judge the text itself. "
                    "Use get_meeting or get_transcript for the full context."
                ),
                inputSchema={
                    "type": "object",
                    "properties": {
                        "query": {"type": "string", "description": "A question or topic in natural language"},
                        "person": {"type": "string", "description": "Only meetings this person attended, or passages that mention them"},
                        "meeting_type": {"type": "string", "description": "Filter by type (standup, one_on_one, team_meeting, etc.)"},
                        "after": _AFTER_SCHEMA,
                        "before": _BEFORE_SCHEMA,
                        "kinds": {
                            "type": "array",
                            "items": {"type": "string", "enum": list(_PASSAGE_KINDS)},
                            "description": "Only these kinds of passage (default: all)",
                        },
                        "limit": {"type": "integer", "minimum": 1, "maximum": 30, "default": 8, "description": "Max passages (default 8)"},
                    },
                    "required": ["query"],
                },
            ),
            Tool(
                name="list_action_items",
                description=(
                    "List action items. By default the confirmed ones that are not finished yet. "
                    "Use proposal_state=proposed for the items that were extracted from a meeting and "
                    "still wait for the user's review. Very long answers come in parts; the answer says so."
                ),
                inputSchema={
                    "type": "object",
                    "properties": {
                        "status": {
                            "type": "string",
                            "enum": [*_STATUSES, "all"],
                            "description": "Filter by status (default: open and in progress, or all outside the confirmed items)",
                        },
                        "owner": {"type": "string", "description": "Filter by owner (full or partial name)"},
                        "proposal_state": {
                            "type": "string",
                            "enum": ["proposed", "confirmed", "rejected", "all"],
                            "default": "confirmed",
                            "description": "Filter by review state (default confirmed)",
                        },
                        "meeting_id": {"type": "string", "description": "Only items from this meeting"},
                        "overdue": {"type": "boolean", "default": False, "description": "Only unfinished items past their due date"},
                        "part": _PART_SCHEMA,
                    },
                },
            ),
            Tool(
                name="review_action_items",
                description=(
                    "Confirm or reject action items that were extracted from meetings, optionally "
                    "correcting them in the same step. Confirmed items enter the user's tracker, minutes "
                    "and exports; rejected ones stay out. The decision is the user's: show them the items "
                    "first and pass on only what they decided. Either every review is saved or none."
                ),
                inputSchema={
                    "type": "object",
                    "properties": {
                        "reviews": {
                            "type": "array",
                            "minItems": 1,
                            "items": {
                                "type": "object",
                                "properties": {
                                    "action_item_id": {"type": "string", "description": "The action item ID"},
                                    "decision": {"type": "string", "enum": list(_REVIEW_STATES)},
                                    "description": {"type": "string", "description": "Corrected wording"},
                                    "owner": _OWNER_SCHEMA,
                                    "due_date": _DUE_SCHEMA,
                                    "status": {"type": "string", "enum": _STATUSES, "description": "For example done, when it already is"},
                                },
                                "required": ["action_item_id", "decision"],
                                "additionalProperties": False,
                            },
                        },
                    },
                    "required": ["reviews"],
                },
            ),
            Tool(
                name="add_action_item",
                description=(
                    "Add an action item that the user asks for to a meeting. It is confirmed right away. "
                    "Check list_action_items for that meeting first (proposal_state=all): an item that is "
                    "already there should be confirmed with review_action_items instead."
                ),
                inputSchema={
                    "type": "object",
                    "properties": {
                        "meeting_id": {"type": "string", "description": "The meeting the action belongs to"},
                        "description": {"type": "string", "description": "What has to be done"},
                        "owner": _OWNER_SCHEMA,
                        "due_date": _DUE_SCHEMA,
                    },
                    "required": ["meeting_id", "description"],
                    "additionalProperties": False,
                },
            ),
            Tool(
                name="update_action_item",
                description=(
                    "Change an action item's status, wording, owner, or due date. "
                    "This does not confirm or reject it: use review_action_items for that."
                ),
                inputSchema={
                    "type": "object",
                    "properties": {
                        "action_item_id": {"type": "string", "description": "The action item ID"},
                        "status": {"type": "string", "enum": _STATUSES},
                        "description": {"type": "string", "description": "New wording"},
                        "owner": _OWNER_SCHEMA,
                        "due_date": _DUE_SCHEMA,
                    },
                    "required": ["action_item_id"],
                },
            ),
            Tool(
                name="get_transcript",
                description=(
                    "Get the full transcript of a meeting, with speakers and timestamps when known. "
                    "Long transcripts come in parts: the answer says how many there are. "
                    "Request every part before drawing conclusions about the whole meeting."
                ),
                inputSchema={
                    "type": "object",
                    "properties": {
                        "meeting_id": {"type": "string", "description": "The meeting ID"},
                        "part": _PART_SCHEMA,
                    },
                    "required": ["meeting_id"],
                },
            ),
            Tool(
                name="list_decisions",
                description="List decisions extracted from meetings, newest first.",
                inputSchema={
                    "type": "object",
                    "properties": {
                        "meeting_id": {"type": "string", "description": "Filter by meeting"},
                        "made_by": {"type": "string", "description": "Filter by decision-maker (full or partial name)"},
                        "after": _AFTER_SCHEMA,
                        "before": _BEFORE_SCHEMA,
                        "limit": {"type": "integer", "description": "Max results (default 20)", "default": 20},
                    },
                },
            ),
            Tool(
                name="post_note",
                description="Attach a note to a meeting for later review. The user sees it on the meeting's page.",
                inputSchema={
                    "type": "object",
                    "properties": {
                        "meeting_id": {"type": "string", "description": "The meeting to annotate"},
                        "content": {"type": "string", "description": "Note content (markdown)"},
                        "label": {
                            "type": "string",
                            "enum": ["question", "blocker", "followup", "observation"],
                            "description": "Optional label for the note",
                        },
                    },
                    "required": ["meeting_id", "content"],
                },
            ),
            Tool(
                name="list_notes",
                description="List annotations/notes for a meeting, optionally filtered by label or resolved state.",
                inputSchema={
                    "type": "object",
                    "properties": {
                        "meeting_id": {"type": "string", "description": "Filter by meeting"},
                        "label": {"type": "string", "description": "Filter by label"},
                        "include_resolved": {"type": "boolean", "description": "Include resolved notes (default false)", "default": False},
                        "part": _PART_SCHEMA,
                    },
                },
            ),
            Tool(
                name="resolve_note",
                description="Mark a note as handled, or open it again.",
                inputSchema={
                    "type": "object",
                    "properties": {
                        "note_id": {"type": "string", "description": "The note ID, as list_notes shows it"},
                        "resolved": {"type": "boolean", "default": True, "description": "false opens the note again"},
                    },
                    "required": ["note_id"],
                },
            ),
            Tool(
                name="list_series",
                description="List recurring meeting series with cadence and member count.",
                inputSchema={
                    "type": "object",
                    "properties": {
                        "limit": {"type": "integer", "description": "Max results (default 20)", "default": 20},
                    },
                },
            ),
            Tool(
                name="one_on_one_prep",
                description=(
                    "Generate a 1:1 prep dossier for a person — commitments, sentiment trajectory, "
                    "recurring unresolved topics, inbound commitments, talk patterns, and talking points."
                ),
                inputSchema={
                    "type": "object",
                    "properties": {
                        "person": {"type": "string", "description": "Person name or ID to prep for"},
                        "focus": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "Optional focus areas to research",
                        },
                    },
                    "required": ["person"],
                },
            ),
        ]
        for tool in tools:
            tool.annotations = ToolAnnotations(readOnlyHint=tool.name in _READING_TOOLS)
        return [t for t in tools if t.name in _READING_TOOLS] if is_read_only() else tools

    @app.call_tool()
    async def call_tool(name: str, arguments: dict[str, Any]) -> list[TextContent]:
        handler = _HANDLERS.get(name)
        if not handler:
            raise ToolError(f"Unknown tool: {name}")
        # Checked here too: a client can hold an older list of tools.
        if name not in _READING_TOOLS and is_read_only():
            raise ToolError(f"{name} is not available. {READ_ONLY_NOTE}")
        if name == "semantic_search":
            # Loading the model takes seconds; keep answering the client.
            try:
                await _load_embedding_engine()
            except Exception as exc:
                raise ToolError(f"semantic search is unavailable: {exc}") from exc
        with db_context() as (storage, search, session):
            return [TextContent(type="text", text=handler(storage, search, session, arguments))]

    _HANDLERS: dict[str, Callable] = {
        "list_meetings": _handle_list_meetings,
        "get_meeting": _handle_get_meeting,
        "search": _handle_search,
        "semantic_search": _handle_semantic_search,
        "list_action_items": _handle_list_action_items,
        "review_action_items": _handle_review_action_items,
        "add_action_item": _handle_add_action_item,
        "update_action_item": _handle_update_action_item,
        "get_transcript": _handle_get_transcript,
        "list_decisions": _handle_list_decisions,
        "post_note": _handle_post_note,
        "list_notes": _handle_list_notes,
        "resolve_note": _handle_resolve_note,
        "list_series": _handle_list_series,
        "one_on_one_prep": _handle_one_on_one_prep,
    }


# ---------------------------------------------------------------------------
# Handler implementations
# ---------------------------------------------------------------------------


def _day(args: dict, name: str) -> date | None:
    raw = (args.get(name) or "").strip()
    if not raw:
        return None
    try:
        return date.fromisoformat(raw)
    except ValueError:
        raise ToolError(f"Invalid '{name}' date: {raw}. Use YYYY-MM-DD.") from None


def _date_range(args: dict) -> tuple[datetime | None, datetime | None]:
    """From the start of ``after`` to the end of ``before``."""
    after, before = _day(args, "after"), _day(args, "before")
    return (
        datetime.combine(after, time.min) if after else None,
        datetime.combine(before, time.max) if before else None,
    )


def _names_like(names: Iterable[str | None], wanted: str) -> list[str]:
    """The stored names that ``wanted`` means, or an error that lists them all."""
    names = {name for name in names if name}
    found = matching_names(names, wanted)
    if not found:
        raise ToolError(f"No name matches '{wanted}'. Known names: {', '.join(sorted(names)) or 'none'}")
    return found


def _get_meeting(storage, meeting_id: str) -> MeetingORM:
    meeting = storage.get_meeting(meeting_id)
    if not meeting:
        raise ToolError(f"Meeting not found: {meeting_id}")
    return meeting


def _meeting_label(meeting: MeetingORM | None) -> str:
    if meeting is None:
        return "no meeting"
    day = meeting.date.strftime("%Y-%m-%d") if meeting.date else "no date"
    return f"{meeting.title or 'Untitled'} ({day}) `{meeting.meeting_id}`"


def _format_meeting_row(m: MeetingORM) -> str:
    date_str = m.date.strftime("%Y-%m-%d") if m.date else "no date"
    attendees = ", ".join(p.name for p in m.attendees) if m.attendees else "none"
    return (
        f"- **{m.title}** ({m.meeting_type}, {date_str})\n"
        f"  ID: `{m.meeting_id}` | Duration: {m.duration or '?'} | Attendees: {attendees}"
    )


def _handle_list_meetings(storage, search, session, args: dict) -> str:
    after, before = _date_range(args)
    if args.get("person"):
        _names_like((name for (name,) in session.query(PersonORM.name)), args["person"])
    filters = MeetingFilters(
        meeting_type=args.get("meeting_type"),
        after_date=after,
        before_date=before,
        attendee=args.get("person"),
    )
    meetings = storage.list_meetings(
        limit=args.get("limit", 20),
        offset=args.get("offset", 0),
        filters=filters,
    )
    if not meetings:
        return "No meetings found matching the filters."
    lines = [_format_meeting_row(m) for m in meetings]
    total = storage.count_meetings(filters)
    return f"Found {total} meetings (showing {len(meetings)}):\n\n" + "\n".join(lines)


def _handle_get_meeting(storage, search, session, args: dict) -> str:
    meeting = _get_meeting(storage, args["meeting_id"])

    parts = []
    date_str = meeting.date.strftime("%Y-%m-%d %H:%M") if meeting.date else "unknown"
    parts.append(f"# {meeting.title}\n")
    parts.append(f"**Type:** {meeting.meeting_type} | **Date:** {date_str} | **Duration:** {meeting.duration or '?'}")
    parts.append(f"**Organizer:** {meeting.organizer or 'unknown'}")
    parts.append(f"**Attendees:** {', '.join(p.name for p in meeting.attendees)}\n")

    if meeting.minutes:
        parts.append(f"## Summary\n{meeting.minutes.summary or 'No summary'}\n")
        if meeting.minutes.markdown_content:
            parts.append(f"## Minutes\n{meeting.minutes.markdown_content}\n")

    if meeting.action_items:
        parts.append("## Action Items")
        for ai in meeting.action_items:
            proposal = f" [{ai.proposal_state}]" if ai.proposal_state != "confirmed" else ""
            parts.append(_format_action(ai) + proposal)
            parts.append(f"  ID: `{ai.action_item_id}`")
        parts.append("")

    if meeting.decisions:
        parts.append("## Decisions")
        for d in meeting.decisions:
            by = f" (by {d.made_by})" if d.made_by else ""
            parts.append(f"- {d.description}{by}")
            if d.rationale:
                parts.append(f"  Rationale: {d.rationale}")
        parts.append("")

    return _in_parts("get_meeting", args, "\n".join(parts))


def _handle_search(storage, search, session, args: dict) -> str:
    query = search.parse_query(args["query"])
    if query.before_date:  # that whole day, also for meetings with a time
        query.before_date = datetime.combine(query.before_date, time.max)
    query.limit = args.get("limit", 10)
    results = search.search(query)

    if not results.results:
        return f"No results for: {args['query']}"

    lines = [f"Found {results.total_count} results (showing {len(results.results)}):\n"]
    for r in results.results:
        date_str = r.date.strftime("%Y-%m-%d") if r.date else "?"
        lines.append(f"- **{r.title}** ({r.meeting_type}, {date_str})")
        lines.append(f"  ID: `{r.meeting_id}`")
        if r.snippet:
            snippet_clean = r.snippet.replace("<b>", "**").replace("</b>", "**")
            lines.append(f"  {snippet_clean}")
    return "\n".join(lines)


_engine = None
_engine_lock = asyncio.Lock()


async def _load_embedding_engine():
    """Load the embedding model once, on first use."""
    global _engine
    async with _engine_lock:
        if _engine is None:
            from meeting_minutes.embeddings import EmbeddingEngine

            engine = EmbeddingEngine(ConfigLoader.load_default())
            await asyncio.to_thread(engine.embed_query, "warm up")
            _engine = engine
    return _engine


def _handle_semantic_search(storage, search, session, args: dict) -> str:
    query = (args.get("query") or "").strip()
    if not query:
        raise ToolError("Please give a question or topic to search for.")
    after, before = _day(args, "after"), _day(args, "before")

    results = _engine.search(
        query,
        session,
        limit=min(max(args.get("limit") or 8, 1), 30),
        person=args.get("person"),
        include_attended=True,
        after_date=after.isoformat() if after else None,
        before_date=before.isoformat() if before else None,
        meeting_type=args.get("meeting_type"),
        chunk_types=args.get("kinds"),
    )
    if not results:
        return (
            f"No passages found for: {query}. If filters were used, try fewer. "
            "Meetings must be indexed first (mm embed)."
        )

    lines = [f"{len(results)} closest passages, best first:\n"]
    for number, r in enumerate(results, start=1):
        meeting = storage.get_meeting(r["meeting_id"])
        title = (meeting.title if meeting else None) or "Untitled"
        day = (r["meeting_date"] or "no date")[:10]
        kind = _PASSAGE_KINDS.get(r["chunk_type"], r["chunk_type"])
        lines.append(f"{number}. **{title}** ({r['meeting_type'] or 'unknown type'}, {day}) — {kind}")
        lines.append(f"   Meeting ID: `{r['meeting_id']}`")
        lines.append(f"   {r['text']}\n")
    return "\n".join(lines)


def _is_overdue(item: ActionItemORM) -> bool:
    if item.status in _FINISHED:
        return False
    try:
        return date.fromisoformat(item.due_date or "") < date.today()
    except ValueError:  # none, or text from the minutes such as "next week"
        return False


def _format_action(item: ActionItemORM) -> str:
    owner = f" @{item.owner}" if item.owner else ""
    overdue = ", OVERDUE" if _is_overdue(item) else ""
    due = f" (due: {item.due_date}{overdue})" if item.due_date else ""
    return f"- {_STATUS_ICONS.get(item.status, '[ ]')} {item.description}{owner}{due}"


def _format_action_row(item: ActionItemORM) -> str:
    return (
        f"{_format_action(item)}\n"
        f"  ID: `{item.action_item_id}` | State: {item.proposal_state} | Meeting: {_meeting_label(item.meeting)}"
    )


def _handle_list_action_items(storage, search, session, args: dict) -> str:
    state = args.get("proposal_state") or "confirmed"
    status = args.get("status") or ("unfinished" if state == "confirmed" else "all")

    query = session.query(ActionItemORM).outerjoin(ActionItemORM.meeting)
    if args.get("meeting_id"):
        query = query.filter(MeetingORM.meeting_id == _get_meeting(storage, args["meeting_id"]).meeting_id)
    if args.get("owner"):
        owners = (name for (name,) in session.query(ActionItemORM.owner).distinct())
        query = query.filter(ActionItemORM.owner.in_(_names_like(owners, args["owner"])))
    everything = query.order_by(*NEWEST_FIRST).all()

    items = [i for i in everything if state in ("all", i.proposal_state)]
    if status == "unfinished":
        items = [i for i in items if i.status not in _FINISHED]
    elif status != "all":
        items = [i for i in items if (i.status or "open") == status]
    if args.get("overdue"):
        items = [i for i in items if _is_overdue(i)]

    lines = [f"Found {len(items)} action items:\n" if items else "No action items found."]
    lines += [_format_action_row(i) for i in items]
    waiting = sum(i.proposal_state == "proposed" for i in everything)
    if waiting and state not in ("proposed", "all"):
        lines.append(f"\n{waiting} more wait for review (proposal_state=proposed).")
    return _in_parts("list_action_items", args, "\n".join(lines))


def _owner_name(session, name: str) -> str | None:
    """The known person's full name when ``name`` is a clear part of it.

    The app links actions to people by their exact name, so "Sarah" would not
    show up on Sarah Chen's page.
    """
    name = name.strip()
    words = set(name.casefold().split())
    people = [person for (person,) in session.query(PersonORM.name) if person]
    matches = {person for person in people if words <= set(person.casefold().split())}
    return matches.pop() if words and len(matches) == 1 else name or None


def _action_fields(session, args: dict) -> dict[str, str | None]:
    """The checked new values for an action item; only the ones that were given."""
    fields: dict[str, str | None] = {}
    if args.get("status"):
        fields["status"] = args["status"]
    if args.get("description") is not None:
        fields["description"] = args["description"].strip()
        if not fields["description"]:
            raise ToolError("The description can't be empty.")
    if args.get("owner") is not None:
        fields["owner"] = _owner_name(session, args["owner"])
    if args.get("due_date") is not None:
        due = _day(args, "due_date")
        fields["due_date"] = due.isoformat() if due else None
    return fields


def _save_actions(session, items: list[ActionItemORM]) -> None:
    """Save, and bring the minutes, search index and Obsidian export up to date."""
    session.commit()
    config = ConfigLoader.load_default()
    for meeting_id in sorted({i.meeting_id for i in items if i.meeting_id}):
        try:
            resync_action_items_artifacts(session=session, config=config, meeting_id=meeting_id)
        except Exception as exc:  # noqa: BLE001 - the change itself is saved
            session.rollback()
            _LOG.warning("Could not update the minutes of %s: %s", meeting_id, exc)


def _handle_review_action_items(storage, search, session, args: dict) -> str:
    reviews = args["reviews"]
    ids = [r["action_item_id"] for r in reviews]
    if len(set(ids)) < len(ids):
        raise ToolError("Nothing was changed: list each action item only once.")
    found = {
        item.action_item_id: item
        for item in session.query(ActionItemORM).filter(ActionItemORM.action_item_id.in_(ids))
    }
    missing = [i for i in ids if i not in found]
    if missing:
        raise ToolError(f"Nothing was changed. Action items not found: {', '.join(missing)}")

    # Check everything before changing anything.
    changes = []
    for review in reviews:
        try:
            fields = _action_fields(session, review)
        except ToolError as exc:
            raise ToolError(f"Nothing was changed. {review['action_item_id']}: {exc}") from exc
        fields["proposal_state"] = _REVIEW_STATES[review["decision"]]
        changes.append((found[review["action_item_id"]], fields))
    for item, fields in changes:
        for name, value in fields.items():
            setattr(item, name, value)
    items = [item for item, _ in changes]
    _save_actions(session, items)

    waiting = session.query(ActionItemORM).filter_by(proposal_state="proposed").count()
    lines = [f"Saved {len(items)} reviews:\n", *(_format_action_row(i) for i in items)]
    lines.append(f"\n{waiting} action items still wait for review.")
    return "\n".join(lines)


def _handle_add_action_item(storage, search, session, args: dict) -> str:
    meeting = _get_meeting(storage, args["meeting_id"])
    fields = _action_fields(session, args)
    item = ActionItemORM(
        action_item_id=ActionItem(description=fields["description"]).id,
        meeting_id=meeting.meeting_id,
        status="open",
        proposal_state="confirmed",
        **fields,
    )
    session.add(item)
    _save_actions(session, [item])
    return f"Added:\n\n{_format_action_row(item)}"


def _handle_update_action_item(storage, search, session, args: dict) -> str:
    item = session.get(ActionItemORM, args["action_item_id"])
    if not item:
        raise ToolError(f"Action item not found: {args['action_item_id']}")
    fields = _action_fields(session, args)
    if not fields:
        raise ToolError("Nothing to change: give a status, description, owner or due_date.")
    for name, value in fields.items():
        setattr(item, name, value)
    _save_actions(session, [item])
    return f"Updated:\n\n{_format_action_row(item)}"


def _transcript_text(meeting: MeetingORM) -> str:
    """Transcript with speaker names when the file has them, else plain text."""
    from pathlib import Path

    from meeting_minutes.system2.ingest import TranscriptIngester

    stored = meeting.transcript.full_text or ""
    try:
        data_dir = Path(ConfigLoader.load_default().data_dir).expanduser()
        path = data_dir / "transcripts" / f"{meeting.meeting_id}.json"
        return TranscriptIngester().ingest(path).prompt_text or stored
    except Exception as exc:  # noqa: BLE001 - e.g. removed by retention
        _LOG.debug("Using stored transcript text for %s: %s", meeting.meeting_id, exc)
        return stored


def _split_text(text: str, size: int) -> list[str]:
    """Split into pieces of at most ``size`` characters without losing any
    words, preferably between lines, then sentences, then words."""
    pieces: list[str] = []
    rest = text.strip()
    while len(rest) > size:
        cut = size
        for separator in ("\n", ". ", " "):
            found = rest.rfind(separator, size // 2, size)
            if found != -1:
                cut = found + len(separator)
                break
        pieces.append(rest[:cut].rstrip())
        rest = rest[cut:].lstrip()
    pieces.append(rest)
    return pieces


def _in_parts(tool: str, args: dict, text: str, header: str = "") -> str:
    """Return ``text`` whole, or the requested part with a note on how to go on."""
    pages = _split_text(text, PART_CHARS)
    part = args.get("part") or 1
    if not 1 <= part <= len(pages):
        raise ToolError(f"Part {part} does not exist: there are {len(pages)} part(s).")
    if len(pages) == 1:
        return f"{header}\n\n{pages[0]}" if header else pages[0]
    if part < len(pages):
        note = f"More follows: call {tool} again with part={part + 1}."
    else:
        note = "This is the end."
    position = f"part {part} of {len(pages)}"
    return f"{header} [{position}]\n\n{pages[part - 1]}\n\n[End of {position}. {note}]".lstrip()


def _handle_get_transcript(storage, search, session, args: dict) -> str:
    meeting = _get_meeting(storage, args["meeting_id"])
    if not meeting.transcript:
        raise ToolError(f"No transcript available for meeting: {args['meeting_id']}")
    return _in_parts("get_transcript", args, _transcript_text(meeting), f"# Transcript: {meeting.title}")


def _handle_list_decisions(storage, search, session, args: dict) -> str:
    after, before = _date_range(args)
    query = session.query(DecisionORM).outerjoin(DecisionORM.meeting)
    if args.get("meeting_id"):
        query = query.filter(MeetingORM.meeting_id == _get_meeting(storage, args["meeting_id"]).meeting_id)
    if args.get("made_by"):
        makers = (name for (name,) in session.query(DecisionORM.made_by).distinct())
        query = query.filter(DecisionORM.made_by.in_(_names_like(makers, args["made_by"])))
    if after:
        query = query.filter(MeetingORM.date >= after)
    if before:
        query = query.filter(MeetingORM.date <= before)
    total = query.count()
    decisions = query.order_by(*NEWEST_FIRST).limit(args.get("limit", 20)).all()

    if not decisions:
        return "No decisions found."

    lines = [f"Found {total} decisions (showing {len(decisions)}):\n"]
    for d in decisions:
        by = f" (by {d.made_by})" if d.made_by else ""
        lines.append(f"- {d.description}{by}")
        lines.append(f"  Meeting: {_meeting_label(d.meeting)}")
        if d.rationale:
            lines.append(f"  Rationale: {d.rationale}")
    return "\n".join(lines)


def _handle_post_note(storage, search, session, args: dict) -> str:
    _get_meeting(storage, args["meeting_id"])

    note = AnnotationORM(
        annotation_id=str(uuid.uuid4()),
        meeting_id=args["meeting_id"],
        content=args["content"],
        label=args.get("label"),
        author="mcp",
        created_at=datetime.now(timezone.utc),
        resolved=False,
    )
    session.add(note)
    session.commit()
    label_str = f" [{note.label}]" if note.label else ""
    return f"Note `{note.annotation_id}` posted{label_str} on meeting `{note.meeting_id}`: {note.content[:100]}"


def _handle_resolve_note(storage, search, session, args: dict) -> str:
    note = session.get(AnnotationORM, args["note_id"])
    if not note:
        raise ToolError(f"Note not found: {args['note_id']}")
    note.resolved = args.get("resolved", True)
    session.commit()
    return f"Note `{note.annotation_id}` is {'resolved' if note.resolved else 'open again'}: {note.content[:100]}"


def _handle_list_notes(storage, search, session, args: dict) -> str:
    query = session.query(AnnotationORM)
    if args.get("meeting_id"):
        query = query.filter(AnnotationORM.meeting_id == args["meeting_id"])
    if args.get("label"):
        query = query.filter(AnnotationORM.label == args["label"])
    if not args.get("include_resolved", False):
        query = query.filter(AnnotationORM.resolved == False)  # noqa: E712
    notes = query.order_by(AnnotationORM.created_at.desc()).all()

    if not notes:
        return "No notes found."

    lines = [f"Found {len(notes)} notes:\n"]
    for n in notes:
        label = f" [{n.label}]" if n.label else ""
        resolved = " (resolved)" if n.resolved else ""
        date_str = n.created_at.strftime("%Y-%m-%d %H:%M") if n.created_at else ""
        lines.append(f"- {n.content}{label}{resolved}")
        lines.append(f"  ID: `{n.annotation_id}` | Meeting: `{n.meeting_id}` | {date_str}")
    return _in_parts("list_notes", args, "\n".join(lines))


def _handle_list_series(storage, search, session, args: dict) -> str:
    series_list = session.query(MeetingSeriesORM).limit(args.get("limit", 20)).all()
    if not series_list:
        return "No meeting series found."

    lines = [f"Found {len(series_list)} series:\n"]
    for s in series_list:
        member_count = len(s.members) if s.members else 0
        lines.append(f"- **{s.title}** ({s.meeting_type}, {s.cadence or 'irregular'})")
        lines.append(f"  ID: `{s.series_id}` | Meetings: {member_count}")
    return "\n".join(lines)


def _handle_one_on_one_prep(storage, search, session, args: dict) -> str:
    from pathlib import Path

    from meeting_minutes.copilot import CopilotConfig, CopilotEngine, format_dossier_markdown

    config = ConfigLoader.load_default()
    data_dir = Path(config.data_dir).expanduser()

    from meeting_minutes.pipeline import resolve_user_name

    engine_config = CopilotConfig(
        your_name=config.copilot.your_name or resolve_user_name(config),
        lookback_days=config.copilot.lookback_days,
        sentiment_shift_threshold=config.copilot.sentiment_shift_threshold,
        talk_ratio_alert=config.copilot.talk_ratio_alert,
        llm_talking_points=config.copilot.llm_talking_points,
    )

    engine = CopilotEngine(session, data_dir, engine_config)
    dossier = engine.generate(args["person"], focus=args.get("focus"))
    return format_dossier_markdown(dossier)
