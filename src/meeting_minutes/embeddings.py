"""Embedding engine for semantic search over meeting minutes.

Chunks meeting data (transcript, summary, action items, decisions,
discussion points) and stores vector embeddings in sqlite-vec for
hybrid FTS5 + semantic retrieval.
"""

from __future__ import annotations

import json
import logging
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from meeting_minutes.config import AppConfig

logger = logging.getLogger(__name__)

DEFAULT_MODEL = "BAAI/bge-small-en-v1.5"
EMBEDDING_DIM = 384
CHUNK_MAX_TOKENS = 400
CHUNK_OVERLAP_TOKENS = 50


def _delete_vectors(session, chunk_ids: list[int]) -> None:
    from sqlalchemy import text as sql_text

    if chunk_ids:
        session.execute(
            sql_text("DELETE FROM embedding_vectors WHERE chunk_id = :cid"),
            [{"cid": cid} for cid in chunk_ids],
        )


def delete_meeting_index(session, meeting_id: str) -> None:
    """Remove a meeting's chunks and vectors. The caller commits."""
    from meeting_minutes.system3.db import EmbeddingChunkORM

    owned = session.query(EmbeddingChunkORM).filter_by(meeting_id=meeting_id)
    chunk_ids = [row[0] for row in owned.with_entities(EmbeddingChunkORM.chunk_id)]
    # Vectors first: once the chunks are gone, nothing says whose they were.
    try:
        _delete_vectors(session, chunk_ids)
    except Exception as exc:  # noqa: BLE001 - sqlite-vec not available
        logger.warning("Could not delete vectors of meeting %s: %s", meeting_id, exc)
    owned.delete(synchronize_session=False)


def find_leftovers(session) -> tuple[list[int], list[str]]:
    """Index entries that belong to nothing: (vector ids without a chunk,
    meeting ids that have chunks but no longer exist)."""
    from sqlalchemy import text as sql_text

    # A plain scan plus a set: joins on a vec0 table look up row by row.
    chunk_ids = {row[0] for row in session.execute(sql_text("SELECT chunk_id FROM embedding_chunks"))}
    vectors = [
        row[0]
        for row in session.execute(sql_text("SELECT chunk_id FROM embedding_vectors"))
        if row[0] not in chunk_ids
    ]
    meetings = [
        row[0]
        for row in session.execute(sql_text(
            "SELECT DISTINCT meeting_id FROM embedding_chunks "
            "WHERE meeting_id NOT IN (SELECT meeting_id FROM meetings)"
        ))
    ]
    return vectors, meetings


def remove_leftovers(session) -> int:
    """Delete what :func:`find_leftovers` reports. Returns how many entries."""
    vectors, meetings = find_leftovers(session)
    _delete_vectors(session, vectors)
    for meeting_id in meetings:
        delete_meeting_index(session, meeting_id)
    session.commit()
    return len(vectors) + len(meetings)


class EmbeddingEngine:
    """Generate and store embeddings for meeting chunks."""

    def __init__(self, config: AppConfig) -> None:
        self._config = config
        self._model = None
        self._model_name = DEFAULT_MODEL

    def _load_model(self):
        if self._model is not None:
            return self._model

        try:
            from sentence_transformers import SentenceTransformer
        except ImportError as exc:
            raise RuntimeError(
                "sentence-transformers not installed. Run: pip install sentence-transformers"
            ) from exc

        logger.info("Loading embedding model: %s", self._model_name)
        t0 = time.time()
        self._model = SentenceTransformer(self._model_name)
        logger.info("Embedding model loaded in %.1fs", time.time() - t0)
        return self._model

    def embed_texts(self, texts: list[str]) -> list[list[float]]:
        """Embed a batch of texts. Returns list of float vectors."""
        if not texts:
            return []
        model = self._load_model()
        embeddings = model.encode(texts, normalize_embeddings=True, show_progress_bar=False)
        return [e.tolist() for e in embeddings]

    def embed_query(self, query: str) -> list[float]:
        """Embed a single search query."""
        model = self._load_model()
        embedding = model.encode(query, normalize_embeddings=True, show_progress_bar=False)
        return embedding.tolist()

    # ------------------------------------------------------------------
    # Chunking
    # ------------------------------------------------------------------

    def chunk_meeting(self, meeting_id: str, data_dir: Path) -> list[dict[str, Any]]:
        """Break a meeting into embeddable chunks from on-disk JSON files.

        Returns list of chunk dicts with keys:
            meeting_id, chunk_type, speaker, text, meeting_date, meeting_type, owner
        """
        chunks: list[dict[str, Any]] = []

        minutes_path = data_dir / "minutes" / f"{meeting_id}.json"
        transcript_path = data_dir / "transcripts" / f"{meeting_id}.json"

        meeting_date = None
        meeting_type = None

        # --- Minutes chunks ---
        if minutes_path.exists():
            try:
                mdata = json.loads(minutes_path.read_text())
                meeting_date = mdata.get("metadata", {}).get("date")
                meeting_type = mdata.get("meeting_type")

                # Summary
                summary = mdata.get("summary")
                if summary:
                    chunks.append({
                        "meeting_id": meeting_id,
                        "chunk_type": "summary",
                        "speaker": None,
                        "text": summary,
                        "meeting_date": meeting_date,
                        "meeting_type": meeting_type,
                        "owner": None,
                    })

                # Discussion points
                for dp in mdata.get("discussion_points", []) or []:
                    if isinstance(dp, dict) and dp.get("summary"):
                        topic = dp.get("topic", "")
                        text = f"{topic}: {dp['summary']}" if topic else dp["summary"]
                        chunks.append({
                            "meeting_id": meeting_id,
                            "chunk_type": "discussion_point",
                            "speaker": None,
                            "text": text,
                            "meeting_date": meeting_date,
                            "meeting_type": meeting_type,
                            "owner": None,
                        })

                # Action items — only embed confirmed ones so the chat
                # search doesn't surface unreviewed LLM proposals as facts.
                for ai in mdata.get("action_items", []) or []:
                    if not isinstance(ai, dict) or not ai.get("description"):
                        continue
                    if (ai.get("proposal_state") or "proposed") != "confirmed":
                        continue
                    owner = ai.get("owner")
                    text = ai["description"]
                    if owner:
                        text = f"[Action for {owner}] {text}"
                    chunks.append({
                        "meeting_id": meeting_id,
                        "chunk_type": "action_item",
                        "speaker": None,
                        "text": text,
                        "meeting_date": meeting_date,
                        "meeting_type": meeting_type,
                        "owner": owner,
                    })

                # Decisions
                for d in mdata.get("decisions", []) or []:
                    if isinstance(d, dict) and d.get("description"):
                        made_by = d.get("made_by")
                        text = d["description"]
                        rationale = d.get("rationale")
                        if rationale:
                            text += f" — Rationale: {rationale}"
                        if made_by:
                            text = f"[Decision by {made_by}] {text}"
                        chunks.append({
                            "meeting_id": meeting_id,
                            "chunk_type": "decision",
                            "speaker": None,
                            "text": text,
                            "meeting_date": meeting_date,
                            "meeting_type": meeting_type,
                            "owner": made_by,
                        })

                # Risks & concerns
                for rc in mdata.get("risks_and_concerns", []) or []:
                    if isinstance(rc, dict) and rc.get("description"):
                        chunks.append({
                            "meeting_id": meeting_id,
                            "chunk_type": "risk",
                            "speaker": rc.get("raised_by"),
                            "text": rc["description"],
                            "meeting_date": meeting_date,
                            "meeting_type": meeting_type,
                            "owner": rc.get("raised_by"),
                        })

                # Follow-ups
                for fu in mdata.get("follow_ups", []) or []:
                    if isinstance(fu, dict) and fu.get("description"):
                        chunks.append({
                            "meeting_id": meeting_id,
                            "chunk_type": "follow_up",
                            "speaker": None,
                            "text": fu["description"],
                            "meeting_date": meeting_date,
                            "meeting_type": meeting_type,
                            "owner": fu.get("owner"),
                        })

            except Exception as exc:
                logger.warning("Failed to chunk minutes for %s: %s", meeting_id, exc)

        # --- Transcript chunks (sliding window over segments) ---
        if transcript_path.exists():
            try:
                tdata = json.loads(transcript_path.read_text())
                segments = tdata.get("transcript", {}).get("segments", []) or []

                if not meeting_date:
                    meeting_date = tdata.get("metadata", {}).get("timestamp_start", "")[:10]

                current_chunk: list[str] = []
                current_speaker = None
                current_word_count = 0

                for seg in segments:
                    seg_text = seg.get("text", "").strip()
                    seg_speaker = seg.get("speaker")
                    if not seg_text:
                        continue

                    words = seg_text.split()
                    current_chunk.append(seg_text)
                    current_word_count += len(words)
                    if seg_speaker:
                        current_speaker = seg_speaker

                    if current_word_count >= CHUNK_MAX_TOKENS:
                        chunk_text = " ".join(current_chunk)
                        chunks.append({
                            "meeting_id": meeting_id,
                            "chunk_type": "transcript",
                            "speaker": current_speaker,
                            "text": chunk_text,
                            "meeting_date": meeting_date,
                            "meeting_type": meeting_type,
                            "owner": None,
                        })
                        # Keep overlap
                        overlap_words = " ".join(current_chunk).split()[-CHUNK_OVERLAP_TOKENS:]
                        current_chunk = [" ".join(overlap_words)]
                        current_word_count = len(overlap_words)

                # Flush remaining
                if current_chunk:
                    chunk_text = " ".join(current_chunk)
                    if len(chunk_text.split()) > 10:
                        chunks.append({
                            "meeting_id": meeting_id,
                            "chunk_type": "transcript",
                            "speaker": current_speaker,
                            "text": chunk_text,
                            "meeting_date": meeting_date,
                            "meeting_type": meeting_type,
                            "owner": None,
                        })

            except Exception as exc:
                logger.warning("Failed to chunk transcript for %s: %s", meeting_id, exc)

        # --- Attachment summary chunks ---
        # Each ready attachment contributes one chunk: its LLM-generated
        # summary, prefixed with the attachment title so chat citations
        # render meaningfully ("[Attachment: Q3 forecast deck] ..."). We
        # embed the SUMMARY, not the full extracted text — the summary
        # is the curated/grounded version, and OCR garbage in the raw
        # extract would pollute semantic search. Full extracted text is
        # already searchable via FTS5 (the keyword path).
        attachment_dir = data_dir / "attachments" / meeting_id
        if attachment_dir.exists():
            try:
                from meeting_minutes.attachments.sidecar import (
                    parse_attachment_sidecar,
                )

                for sidecar_path in sorted(attachment_dir.glob("*.md")):
                    parsed = parse_attachment_sidecar(sidecar_path)
                    fm = parsed.frontmatter
                    if fm.get("summary_status") != "ready":
                        continue
                    summary = parsed.summary.strip()
                    if not summary:
                        continue
                    title = fm.get("title", "Untitled attachment")
                    chunks.append({
                        "meeting_id": meeting_id,
                        "chunk_type": "attachment_summary",
                        "speaker": None,
                        "text": f"[Attachment: {title}] {summary}",
                        "meeting_date": meeting_date,
                        "meeting_type": meeting_type,
                        "owner": None,
                    })
            except Exception as exc:
                logger.warning("Failed to chunk attachments for %s: %s", meeting_id, exc)

        return chunks

    # ------------------------------------------------------------------
    # Index a single meeting
    # ------------------------------------------------------------------

    def index_meeting(self, meeting_id: str, session, data_dir: Path) -> int:
        """Chunk a meeting, embed, and store in the DB. Returns chunk count.

        Replaces what was indexed for this meeting before. The old entries stay
        until the new ones are ready, so a failure never leaves a gap.
        """
        from sqlalchemy import text as sql_text
        from meeting_minutes.system3.db import EmbeddingChunkORM

        chunks = self.chunk_meeting(meeting_id, data_dir)
        vectors = self.embed_texts([c["text"] for c in chunks])

        delete_meeting_index(session, meeting_id)
        if not chunks:
            session.commit()
            return 0

        now = datetime.now(timezone.utc)

        # Store chunks + vectors
        import struct
        vec_insert_ok = 0
        vec_insert_failed = 0
        last_vec_error: str | None = None

        for chunk_data, vector in zip(chunks, vectors):
            chunk_orm = EmbeddingChunkORM(
                meeting_id=chunk_data["meeting_id"],
                chunk_type=chunk_data["chunk_type"],
                speaker=chunk_data.get("speaker"),
                text=chunk_data["text"],
                meeting_date=chunk_data.get("meeting_date"),
                meeting_type=chunk_data.get("meeting_type"),
                owner=chunk_data.get("owner"),
                created_at=now,
            )
            session.add(chunk_orm)
            session.flush()  # Get the auto-generated chunk_id

            # Insert vector into sqlite-vec virtual table
            vec_bytes = struct.pack(f"{len(vector)}f", *vector)
            try:
                # SQLite reuses chunk ids. A vector left under this id by an
                # older version would block the insert and answer for this text.
                session.execute(
                    sql_text("DELETE FROM embedding_vectors WHERE chunk_id = :cid"),
                    {"cid": chunk_orm.chunk_id},
                )
                session.execute(sql_text(
                    "INSERT INTO embedding_vectors (chunk_id, embedding) VALUES (:cid, vec_f32(:vec))"
                ), {"cid": chunk_orm.chunk_id, "vec": vec_bytes})
                vec_insert_ok += 1
            except Exception as exc:
                vec_insert_failed += 1
                last_vec_error = str(exc)

        session.commit()

        if vec_insert_failed > 0:
            logger.error(
                "Vector insertion failed for %d/%d chunks in meeting %s. Last error: %s. "
                "Semantic search will be degraded for this meeting. Is sqlite-vec loaded? "
                "Try: .venv/bin/python -c 'import sqlite_vec; print(sqlite_vec.__file__)'",
                vec_insert_failed, len(chunks), meeting_id, last_vec_error,
            )
        else:
            logger.info("Indexed %d chunks (%d vectors) for meeting %s", len(chunks), vec_insert_ok, meeting_id)

        return len(chunks)

    # ------------------------------------------------------------------
    # Semantic search
    # ------------------------------------------------------------------

    def search(
        self,
        query: str,
        session,
        limit: int = 15,
        person: str | None = None,
        after_date: str | None = None,
        before_date: str | None = None,
        chunk_types: list[str] | None = None,
    ) -> list[dict[str, Any]]:
        """Semantic search over embedded chunks. Returns ranked results with metadata."""
        import struct
        from sqlalchemy import text as sql_text

        from meeting_minutes.system3.db import EmbeddingChunkORM

        query_vec = self.embed_query(query)
        vec_bytes = struct.pack(f"{len(query_vec)}f", *query_vec)

        # sqlite-vec KNN query: find nearest chunks
        # We fetch much more than limit to allow aggressive post-filtering
        fetch_limit = max(limit * 10, 100)

        chunk_ids: list[int] = []
        distances: dict[int, float] = {}
        used_vec_search = False

        try:
            rows = session.execute(sql_text(
                "SELECT chunk_id, distance FROM embedding_vectors "
                "WHERE embedding MATCH vec_f32(:qvec) AND k = :lim "
                "ORDER BY distance"
            ), {"qvec": vec_bytes, "lim": fetch_limit}).fetchall()
            chunk_ids = [r[0] for r in rows]
            distances = {r[0]: r[1] for r in rows}
            used_vec_search = True
        except Exception as exc:
            logger.error(
                "sqlite-vec search failed (extension not loaded or vectors not indexed?): %s — falling back to keyword search",
                exc,
            )

        # Fallback: if vector search returned nothing, do a LIKE keyword search
        if not chunk_ids:
            logger.warning(
                "Vector search returned no results (%s). Falling back to keyword search.",
                "vec search ok" if used_vec_search else "vec search failed",
            )
            # Simple keyword fallback: any chunk whose text contains words from the query
            keywords = [w for w in query.lower().split() if len(w) > 3]
            if keywords:
                q = session.query(EmbeddingChunkORM)
                from sqlalchemy import or_, func
                q = q.filter(or_(*[func.lower(EmbeddingChunkORM.text).contains(k) for k in keywords]))
                chunk_orms_fallback = q.limit(limit * 3).all()
                for c in chunk_orms_fallback:
                    chunk_ids.append(c.chunk_id)
                    distances[c.chunk_id] = 0.5  # arbitrary distance for fallback results

        if not chunk_ids:
            return []

        chunk_orms = session.query(EmbeddingChunkORM).filter(
            EmbeddingChunkORM.chunk_id.in_(chunk_ids)
        ).all()

        # Build results with filtering
        results = []
        for chunk in chunk_orms:
            # Apply metadata filters
            if person:
                p_lower = person.lower()
                text_match = p_lower in (chunk.text or "").lower()
                owner_match = p_lower in (chunk.owner or "").lower()
                speaker_match = p_lower in (chunk.speaker or "").lower()
                if not (text_match or owner_match or speaker_match):
                    continue
            if after_date and chunk.meeting_date and chunk.meeting_date < after_date:
                continue
            if before_date and chunk.meeting_date and chunk.meeting_date > before_date:
                continue
            if chunk_types and chunk.chunk_type not in chunk_types:
                continue

            results.append({
                "chunk_id": chunk.chunk_id,
                "meeting_id": chunk.meeting_id,
                "chunk_type": chunk.chunk_type,
                "speaker": chunk.speaker,
                "text": chunk.text,
                "meeting_date": chunk.meeting_date,
                "meeting_type": chunk.meeting_type,
                "owner": chunk.owner,
                "distance": distances.get(chunk.chunk_id, 999),
            })

        # Sort by distance (lower = closer match)
        results.sort(key=lambda r: r["distance"])
        return results[:limit]
