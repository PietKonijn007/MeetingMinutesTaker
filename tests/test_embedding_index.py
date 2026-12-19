"""The semantic index follows the minutes (issue #58)."""

from __future__ import annotations

import json
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import text

from meeting_minutes import embeddings
from meeting_minutes.config import AppConfig
from meeting_minutes.embeddings import EmbeddingEngine
from meeting_minutes.health import check_all, repair
from meeting_minutes.pipeline import PipelineOrchestrator
from meeting_minutes.pipeline_state import Stage, Status, get_stages
from meeting_minutes.system3.db import EmbeddingChunkORM, MeetingORM, get_session_factory
from meeting_minutes.system3.storage import StorageEngine

WORDS = ["apple", "budget", "cloud", "design", "energy", "finance"]


def fake_embed(self, texts):
    """One dimension per known word, so nearest = same word."""
    return [[1.0 if i < len(WORDS) and WORDS[i] in t else 0.0 for i in range(384)] for t in texts]


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(EmbeddingEngine, "embed_texts", fake_embed)
    monkeypatch.setattr(EmbeddingEngine, "embed_query", lambda self, q: fake_embed(self, [q])[0])
    config = AppConfig(data_dir=str(tmp_path))
    config.storage.sqlite_path = str(tmp_path / "m.db")
    (tmp_path / "minutes").mkdir()
    session = get_session_factory(f"sqlite:///{tmp_path / 'm.db'}")()
    try:
        session.execute(text("SELECT vec_version()"))
    except Exception:
        pytest.skip("sqlite-vec not available")
    for mid in ("m1", "m2"):
        session.add(MeetingORM(meeting_id=mid, title=mid))
    session.commit()
    yield config, session, tmp_path
    session.close()


def index(env, mid, *risks):
    config, session, root = env
    (root / "minutes" / f"{mid}.json").write_text(
        json.dumps({"risks_and_concerns": [{"description": r} for r in risks]})
    )
    return EmbeddingEngine(config).index_meeting(mid, session, root)


def ids(session, table):
    return sorted(r[0] for r in session.execute(text(f"SELECT chunk_id FROM {table}")))


def nearest(env, word):
    return EmbeddingEngine(env[0]).search(word, env[1], limit=1)[0]["text"]


def test_reindexing_replaces_the_old_entries(env):
    session = env[1]
    index(env, "m1", "apple", "budget", "cloud")
    index(env, "m2", "design")
    for _ in range(3):
        index(env, "m1", "energy", "finance")
        index(env, "m2", "design", "apple")
    assert ids(session, "embedding_chunks") == ids(session, "embedding_vectors")
    assert session.query(EmbeddingChunkORM).count() == 4
    for word in ("energy", "finance", "design", "apple"):
        assert nearest(env, word) == word


def test_vector_left_by_an_older_version_is_replaced(env):
    session = env[1]
    index(env, "m1", "apple")
    session.query(EmbeddingChunkORM).delete()  # what the old code did
    session.commit()
    index(env, "m1", "budget")
    assert ids(session, "embedding_chunks") == ids(session, "embedding_vectors")
    assert nearest(env, "budget") == "budget"
    vector = session.execute(
        text("SELECT chunk_id FROM embedding_vectors WHERE embedding MATCH vec_f32(:v) AND k = 1 "),
        {"v": json.dumps(fake_embed(None, ["budget"])[0])},
    ).fetchone()
    assert vector is not None


def test_failed_embedding_keeps_the_old_index(env, monkeypatch):
    index(env, "m1", "apple")

    def fail(self, texts):
        raise RuntimeError("model missing")

    monkeypatch.setattr(EmbeddingEngine, "embed_texts", fail)
    with pytest.raises(RuntimeError):
        index(env, "m1", "budget")
    assert nearest(env, "apple") == "apple"


def test_deleting_a_meeting_removes_it_from_the_index(env):
    session = env[1]
    index(env, "m1", "apple")
    index(env, "m2", "budget")
    StorageEngine(session).delete_meeting("m1")
    assert [c.text for c in session.query(EmbeddingChunkORM)] == ["budget"]
    assert ids(session, "embedding_chunks") == ids(session, "embedding_vectors")


def index_check(env):
    return next(c for c in check_all(env[1], env[0]).checks if c.name == "embedding_vectors")


def test_repair_cleans_up_leftovers_and_reindexes(env):
    config, session, _ = env
    index(env, "m1", "apple", "budget")
    index(env, "m2", "cloud")
    assert index_check(env).status == "ok"

    # A stray vector, a deleted meeting, and a chunk with the wrong vector.
    vector = {"v": json.dumps([0.5] * 384)}
    session.execute(text("INSERT INTO embedding_vectors VALUES (999, vec_f32(:v))"), vector)
    session.query(MeetingORM).filter_by(meeting_id="m2").delete()
    wrong = session.query(EmbeddingChunkORM).filter_by(text="apple").one().chunk_id
    session.execute(text("DELETE FROM embedding_vectors WHERE chunk_id = :c"), {"c": wrong})
    session.execute(text("INSERT INTO embedding_vectors VALUES (:c, vec_f32(:v))"), {"c": wrong, **vector})
    session.commit()

    assert index_check(env).status == "fail"
    repair(check_all(session, config), session, config, dry_run=True, only="embedding_vectors")
    assert 999 in ids(session, "embedding_vectors")
    repair(check_all(session, config), session, config, only="embedding_vectors")
    assert index_check(env).status == "ok"
    assert sorted(c.text for c in session.query(EmbeddingChunkORM)) == ["apple", "budget"]
    assert nearest(env, "apple") == "apple"


async def test_regenerating_refreshes_the_index(env):
    config, session, root = env
    index(env, "m1", "apple")
    orchestrator = PipelineOrchestrator(config)

    async def regenerate(mid):
        (root / "minutes" / f"{mid}.json").write_text(
            json.dumps({"risks_and_concerns": [{"description": "budget"}]})
        )

    orchestrator.run_generation = regenerate
    orchestrator.run_ingestion = AsyncMock()
    await orchestrator.reprocess("m1")
    session.expire_all()
    assert [c.text for c in session.query(EmbeddingChunkORM)] == ["budget"]
    assert {s.stage: s.status for s in get_stages(session, "m1")}[Stage.EMBED] == Status.SUCCEEDED


async def test_regeneration_survives_an_index_failure(env, monkeypatch):
    orchestrator = PipelineOrchestrator(env[0])
    orchestrator.run_generation = AsyncMock()
    orchestrator.run_ingestion = AsyncMock()

    def fail(*args):
        raise RuntimeError("model missing")

    monkeypatch.setattr(embeddings.EmbeddingEngine, "index_meeting", fail)
    await orchestrator.reprocess("m1")


# -- search filters and confirmed actions ---------------------------------------


def search(env, word, **kwargs):
    return [r["text"] for r in EmbeddingEngine(env[0]).search(word, env[1], **kwargs)]


def test_filters_apply_before_ranking(env):
    """A match must be found however many closer passages the filter removes."""
    session = env[1]
    index(env, "m1", *["budget"] * 150)
    index(env, "m2", "cloud for Ann")
    session.query(EmbeddingChunkORM).filter_by(meeting_id="m1").update(
        {"meeting_date": "2025-01-01T09:00:00", "meeting_type": "standup"}
    )
    session.query(EmbeddingChunkORM).filter_by(meeting_id="m2").update(
        {"meeting_date": "2026-03-01T09:00:00", "meeting_type": "planning"}
    )
    session.commit()
    hit = ["cloud for Ann"]
    assert search(env, "budget", limit=1, after_date="2026-01-01") == hit
    assert search(env, "budget", limit=1, person="ann") == hit
    assert search(env, "budget", limit=1, meeting_type="planning") == hit
    assert search(env, "budget", limit=1, after_date="2026-03-01", before_date="2026-03-01") == hit
    assert search(env, "budget", before_date="2024-01-01") == []
    assert search(env, "budget", person="100%") == []
    assert len(search(env, "budget", limit=5)) == 5


def test_person_can_include_meetings_they_attended(env):
    from meeting_minutes.system3.db import PersonORM

    session = env[1]
    index(env, "m1", "budget")
    index(env, "m2", "cloud")
    meeting = session.get(MeetingORM, "m2")
    meeting.attendees.append(PersonORM(person_id="p", name="Jon Porter"))
    session.commit()
    assert search(env, "budget", person="jon") == []
    assert search(env, "budget", person="jon", include_attended=True) == ["cloud"]


def test_deleted_meetings_are_never_returned(env):
    index(env, "m1", "apple")
    env[1].query(MeetingORM).filter_by(meeting_id="m1").delete()
    env[1].commit()
    assert search(env, "apple") == []


def test_confirmed_actions_follow_every_review(env):
    from meeting_minutes.system3.db import ActionItemORM

    session = env[1]
    index(env, "m1", "apple")  # m2 is never indexed
    for aid, mid in (("a", "m1"), ("b", "m1"), ("c", "m2")):
        session.add(ActionItemORM(
            action_item_id=aid, meeting_id=mid, description="plan budget", owner="Ann",
            proposal_state="confirmed" if aid != "b" else "proposed",
        ))
    session.commit()
    actions = {"chunk_types": ["action_item"]}
    assert search(env, "budget", **actions) == ["[Action for Ann] plan budget"]
    before = ids(session, "embedding_chunks")
    assert EmbeddingEngine(env[0]).sync_confirmed_actions(session) == 0
    assert ids(session, "embedding_chunks") == before

    session.get(ActionItemORM, "b").proposal_state = "confirmed"
    session.commit()
    assert len(search(env, "budget", **actions)) == 2
    session.get(ActionItemORM, "a").description = "plan design"
    session.get(ActionItemORM, "b").proposal_state = "rejected"
    session.commit()
    assert search(env, "design", **actions) == ["[Action for Ann] plan design"]
    assert ids(session, "embedding_chunks") == ids(session, "embedding_vectors")


def test_search_still_works_when_actions_cannot_be_synced(env, monkeypatch):
    index(env, "m1", "apple")

    def fail(self, session):
        raise RuntimeError("database is locked")

    monkeypatch.setattr(EmbeddingEngine, "sync_confirmed_actions", fail)
    assert search(env, "apple") == ["apple"]


def test_keyword_fallback_respects_filters(env, monkeypatch):
    index(env, "m1", "apple")
    index(env, "m2", "apple pie")
    monkeypatch.setattr(EmbeddingEngine, "embed_query", lambda self, q: [0.0])  # wrong size
    assert search(env, "apple", person="pie") == ["apple pie"]
