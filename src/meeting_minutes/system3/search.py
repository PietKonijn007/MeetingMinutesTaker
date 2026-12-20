"""Full-text search engine using SQLite FTS5."""

from __future__ import annotations

import logging
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from sqlalchemy import text
from sqlalchemy.orm import Session

from meeting_minutes.models import SearchQuery, SearchResult, SearchResults
from meeting_minutes.system3.db import MeetingORM

_LOG = logging.getLogger(__name__)


def _gather_attachment_text_for_fts(data_dir: Path, meeting_id: str) -> str:
    """Concatenate per-attachment extracted text for FTS indexing.

    Reads every sidecar under ``data/attachments/{meeting_id}/`` and
    returns ``"### {title}\\n\\n{extracted_body}"`` blocks joined by
    blank lines. Best-effort: a malformed sidecar is logged and
    skipped, never blocks indexing.

    Returns the LLM summary too — it lives in the same sidecar — but
    not as a separate block since the summary is also already in the
    rendered minutes (via the post-appended ``## Attachments`` section).
    The duplication is fine for FTS; the user's keyword query just
    matches both occurrences.
    """
    folder = data_dir / "attachments" / meeting_id
    if not folder.exists():
        return ""

    # Lazy import: search.py is imported by the API layer at startup,
    # but the attachments module pulls in pypdf / Pillow that aren't
    # always desirable to load there (slower cold start, optional dep
    # cascades). Defer until we actually need to read sidecars.
    from meeting_minutes.attachments.sidecar import parse_attachment_sidecar

    blocks: list[str] = []
    for sidecar_path in sorted(folder.glob("*.md")):
        try:
            parsed = parse_attachment_sidecar(sidecar_path)
        except Exception as exc:  # noqa: BLE001
            _LOG.warning("Could not parse sidecar %s for FTS: %s", sidecar_path, exc)
            continue
        title = parsed.frontmatter.get("title", "Untitled attachment")
        body = parsed.extracted.strip()
        if not body:
            continue
        blocks.append(f"### {title}\n\n{body}")
    return "\n\n".join(blocks)


_QUERY_TERM = re.compile(r'"([^"]*)"|(\S+)')


def to_match_expression(user_text: str) -> str | None:
    """Turn what a person typed into a valid FTS5 query, or None if empty.

    Every word is quoted, so punctuation that FTS5 treats as syntax
    ("follow-up", "Jon's", "AT&T", "budget:") is searched for instead. All
    words must match. Also supported: ``"exact phrase"``, ``word*`` (starts
    with), and the capitalised operators ``AND``, ``OR`` and ``NOT``.
    """
    required: list[list[str]] = []  # every group must match, by any of its terms
    excluded: list[str] = []
    operator = None
    for found in _QUERY_TERM.finditer(user_text.replace("\0", " ")):
        phrase, word = found.groups()
        if word in ("AND", "OR", "NOT") and required:
            operator = word
            continue
        term = phrase if phrase is not None else word.replace('"', " ")
        if not re.search(r"[^\W_]", term):
            continue
        quoted = f'"{term}"'
        if word is not None and word.endswith("*"):
            quoted += "*"
        if operator == "NOT":
            excluded.append(quoted)
        elif operator == "OR":
            required[-1].append(quoted)
        else:
            required.append([quoted])
        operator = None
    if not required:
        return None
    expression = " AND ".join(f"({' OR '.join(group)})" for group in required)
    for term in excluded:
        expression = f"({expression}) NOT {term}"
    return expression


class SearchEngine:
    """FTS5-based search with filter parsing."""

    TYPE_RE = re.compile(r"\btype:(\w+)\b")
    AFTER_RE = re.compile(r"\bafter:(\d{4}-\d{2}-\d{2})\b")
    BEFORE_RE = re.compile(r"\bbefore:(\d{4}-\d{2}-\d{2})\b")

    def __init__(self, db_session: Session) -> None:
        self._session = db_session

    def parse_query(self, raw_query: str) -> SearchQuery:
        """Parse structured filters from raw query string."""
        fts_query = raw_query

        meeting_type = None
        after_date = None
        before_date = None

        # Extract type: filter
        m = self.TYPE_RE.search(fts_query)
        if m:
            meeting_type = m.group(1)
            fts_query = self.TYPE_RE.sub("", fts_query).strip()

        # Extract after: filter
        m = self.AFTER_RE.search(fts_query)
        if m:
            try:
                after_date = datetime.fromisoformat(m.group(1))
            except ValueError:
                pass
            fts_query = self.AFTER_RE.sub("", fts_query).strip()

        # Extract before: filter
        m = self.BEFORE_RE.search(fts_query)
        if m:
            try:
                before_date = datetime.fromisoformat(m.group(1))
            except ValueError:
                pass
            fts_query = self.BEFORE_RE.sub("", fts_query).strip()

        return SearchQuery(
            raw_query=raw_query,
            fts_query=fts_query.strip(),
            meeting_type=meeting_type,
            after_date=after_date,
            before_date=before_date,
        )

    def search(self, query: SearchQuery) -> SearchResults:
        """Search with filters: best match first, or newest first without text."""
        conditions: list[str] = []
        params: dict = {}
        source = "meetings m"
        newest_first = "m.date DESC, m.created_at DESC, m.meeting_id"  # see storage.NEWEST_FIRST
        rank, snippet, order = "0.0", "''", newest_first

        if query.fts_query.strip():
            match = to_match_expression(query.fts_query)
            if match is None:
                # Only punctuation: nothing can match, and it isn't "show all".
                return SearchResults(results=[], total_count=0, query=query)
            source = "meetings_fts JOIN meetings m ON m.meeting_id = meetings_fts.meeting_id"
            conditions.append("meetings_fts MATCH :match")
            params["match"] = match
            # Lower bm25 is better. Ranking happens before LIMIT, so the best
            # match is on the first page however old it is.
            rank, order = "meetings_fts.rank", f"meetings_fts.rank, {newest_first}"
            # -1: take the excerpt from whichever column matched.
            snippet = "snippet(meetings_fts, -1, '<b>', '</b>', '...', 20)"

        if query.meeting_type:
            conditions.append("m.meeting_type = :meeting_type")
            params["meeting_type"] = query.meeting_type
        if query.after_date:
            conditions.append("m.date >= :after_date")
            params["after_date"] = query.after_date
        if query.before_date:
            conditions.append("m.date <= :before_date")
            params["before_date"] = query.before_date

        where = " AND ".join(conditions) or "1=1"
        total_count = self._session.execute(
            text(f"SELECT COUNT(*) FROM {source} WHERE {where}"), params
        ).scalar() or 0
        rows = self._session.execute(
            text(
                f"SELECT m.meeting_id, m.title, m.date, m.meeting_type, "
                f"{rank} AS score, {snippet} AS excerpt "
                f"FROM {source} WHERE {where} ORDER BY {order} LIMIT :limit OFFSET :offset"
            ),
            {**params, "limit": query.limit, "offset": query.offset},
        ).fetchall()

        results: list[SearchResult] = []
        for meeting_id, title, date_val, meeting_type, score, excerpt in rows:
            if isinstance(date_val, str):
                try:
                    date_val = datetime.fromisoformat(date_val)
                except ValueError:
                    date_val = None
            results.append(
                SearchResult(
                    meeting_id=meeting_id,
                    title=title or "",
                    date=date_val or datetime.now(timezone.utc),
                    meeting_type=meeting_type or "other",
                    snippet=excerpt or "",
                    rank=float(score or 0.0),
                )
            )
        return SearchResults(results=results, total_count=int(total_count), query=query)

    def reindex_meeting(
        self,
        meeting_id: str,
        *,
        data_dir: Path | None = None,
    ) -> None:
        """Reindex a meeting in the FTS table.

        Attachment extracted text is concatenated into the ``minutes_text``
        column so keyword search hits the body of attached PDFs / DOCX /
        OCR'd images, not just the LLM's summary of them. We don't add a
        new FTS column — that would require a schema migration to drop
        and recreate the virtual table — and the visible search snippet
        is fine carrying attachment content (it tells the user where
        the match came from).

        ``data_dir`` is optional: when omitted, attachment indexing is
        skipped (used by tests that don't care about attachments).
        Production callers go through :class:`MinutesIngester` which
        passes ``data_dir`` explicitly.
        """
        meeting = self._session.get(MeetingORM, meeting_id)
        if meeting is None:
            return

        transcript_text = ""
        if meeting.transcript:
            transcript_text = meeting.transcript.full_text or ""

        minutes_text = ""
        if meeting.minutes:
            minutes_text = meeting.minutes.markdown_content or ""

        if data_dir is not None:
            attachment_text = _gather_attachment_text_for_fts(data_dir, meeting_id)
            if attachment_text:
                minutes_text = (
                    f"{minutes_text}\n\n--- ATTACHMENT BODIES ---\n\n"
                    f"{attachment_text}"
                )

        self._session.execute(
            text("DELETE FROM meetings_fts WHERE meeting_id = :mid"),
            {"mid": meeting_id},
        )
        self._session.execute(
            text(
                "INSERT INTO meetings_fts(meeting_id, title, transcript_text, minutes_text) "
                "VALUES (:mid, :title, :tt, :mt)"
            ),
            {
                "mid": meeting_id,
                "title": meeting.title or "",
                "tt": transcript_text,
                "mt": minutes_text,
            },
        )
        self._session.commit()

    def remove_from_index(self, meeting_id: str) -> None:
        """Remove a meeting from FTS index."""
        self._session.execute(
            text("DELETE FROM meetings_fts WHERE meeting_id = :mid"),
            {"mid": meeting_id},
        )
        self._session.commit()
