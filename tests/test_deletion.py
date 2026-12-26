"""Deleting a meeting removes everything about it, and nothing about others."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from cryptography.fernet import Fernet
from fastapi import FastAPI
from sqlalchemy import text
from starlette.testclient import TestClient
from typer.testing import CliRunner

from meeting_minutes import deletion, regen
from meeting_minutes.api.deps import get_config, get_db_session
from meeting_minutes.api.routes.meetings import router
from meeting_minutes.attachments import sidecar
from meeting_minutes.config import AppConfig
from meeting_minutes.deletion import MeetingDeletedError, MeetingWatch, delete_meeting
from meeting_minutes.encryption import replace_file_text
from meeting_minutes.obsidian import export_to_obsidian
from meeting_minutes.pipeline import PipelineOrchestrator
from meeting_minutes.system3.cli import app as cli
from meeting_minutes.system3.db import MeetingBriefORM, MeetingORM, get_session_factory

GONE, STAYS = "aaaa-1", "aaaa-10"  # one ID is the start of the other
NOW = datetime(2026, 12, 1, tzinfo=timezone.utc)


def files_of(mid: str) -> list[str]:
    return [
        f"recordings/{mid}.flac",
        f"recordings/{mid}_autosave.flac",
        f"recordings/.{mid}.flac.tmp",
        f"transcripts/{mid}.json",
        f"transcripts/backup/{mid}.20261201T100000Z.json",
        f"minutes/{mid}.md",
        f"notes/{mid}.json",
        f"external_notes/{mid}.md",
        f"attachments/{mid}/slides.pdf",
        f"attachments/{mid}/slides.md",
    ]


@pytest.fixture
def config(tmp_path):
    cfg = AppConfig(data_dir=str(tmp_path / "data"))
    cfg.storage.sqlite_path = str(tmp_path / "m.db")
    cfg.backup.enabled = False
    cfg.notifications.enabled = False
    cfg.obsidian.enabled = True
    cfg.obsidian.vault_path = str(tmp_path / "vault")
    return cfg


@pytest.fixture
def factory(config):
    return get_session_factory(f"sqlite:///{config.storage.sqlite_path}")


@pytest.fixture
def data(config, factory):
    """Two meetings on the same day with the same title."""
    root = Path(config.data_dir)
    with factory() as s:
        for mid in (GONE, STAYS):
            s.add(MeetingORM(meeting_id=mid, title="Weekly", date=NOW, meeting_type="other"))
            for name in files_of(mid):
                (root / name).parent.mkdir(parents=True, exist_ok=True)
                (root / name).write_text("{}")
            (root / f"minutes/{mid}.json").write_text(
                json.dumps({"metadata": {"title": "Weekly", "date": "2026-12-01"}})
            )
        s.commit()
    return root


def left(root: Path, mid: str) -> list[str]:
    return [str(p) for p in deletion.meeting_files(root, mid)]


def note(config, mid: str, title: str = "Weekly") -> Path:
    return export_to_obsidian(
        config.obsidian.vault_path, title, "2026-12-01", "other", [], "Text", meeting_id=mid
    )


def delete(config, factory, mid=GONE):
    with factory() as s:
        return delete_meeting(config, s, mid)


# --- what is removed ----------------------------------------------------------


def test_every_file_is_removed_and_other_meetings_are_untouched(config, factory, data):
    report = delete(config, factory)

    assert report.failed == []
    assert len(report.removed) == len(files_of(GONE)) + 1
    assert not [n for n in files_of(GONE) if (data / n).exists()]
    assert not (data / "attachments" / GONE).exists()
    assert all((data / n).exists() for n in files_of(STAYS))


def test_unknown_meeting_removes_nothing(config, factory, data):
    (data / "notes" / "unknown.json").write_text("{}")
    assert delete(config, factory, "unknown") is None
    assert (data / "notes" / "unknown.json").exists()


def test_database_rows_without_a_cascade_are_removed(config, factory, data):
    with factory() as s:
        for mid in (GONE, STAYS):
            s.execute(text(
                "INSERT INTO pipeline_stages (meeting_id, stage, status, attempt)"
                " VALUES (:m, 'ingest', 'succeeded', 1)"), {"m": mid})
            s.execute(text(
                "INSERT INTO meeting_series_members (series_id, meeting_id) VALUES ('s', :m)"
            ), {"m": mid})
            s.execute(text(
                "INSERT INTO topic_clusters_cache"
                " (cluster_id, chunk_id, meeting_id, topic_summary, rebuilt_at)"
                " VALUES (:m, 1, :m, 'secret', '2026-12-01')"), {"m": mid})
        s.commit()
    delete(config, factory)
    with factory() as s:
        for table in ("pipeline_stages", "meeting_series_members", "topic_clusters_cache"):
            assert s.execute(text(f"SELECT meeting_id FROM {table}")).scalars().all() == [STAYS]


def test_briefings_that_quote_the_meeting_are_removed(config, factory, data, tmp_path):
    with factory() as s:
        for name, sources in (("both", [GONE, STAYS]), ("other", [STAYS])):
            for suffix in (".md", ".json"):
                (tmp_path / (name + suffix)).write_text("quote")
            s.add(MeetingBriefORM(
                attendee_set_hash="h", focus_items_hash="h", generated_at=NOW,
                markdown_path=str(tmp_path / f"{name}.md"),
                json_path=str(tmp_path / f"{name}.json"),
                source_meeting_ids=json.dumps(sources),
            ))
        s.commit()
    delete(config, factory)
    assert not (tmp_path / "both.md").exists() and not (tmp_path / "both.json").exists()
    assert (tmp_path / "other.md").exists()
    with factory() as s:
        assert s.query(MeetingBriefORM).count() == 1


# --- Obsidian -----------------------------------------------------------------


def test_note_is_found_with_encrypted_minutes_and_exporting_off(config, factory, data):
    config.security.encryption_enabled = True
    config.security.encryption_key = Fernet.generate_key().decode()
    replace_file_text(data / f"minutes/{GONE}.json", "{}", config.security)
    ours = note(config, GONE, "An older title")
    config.obsidian.enabled = False
    delete(config, factory)
    assert not ours.exists()


def test_note_of_another_meeting_with_the_same_title_stays(config, factory, data):
    theirs = note(config, STAYS)
    delete(config, factory)
    assert theirs.exists()


def test_note_without_an_id_is_found_by_title(config, factory, data):
    old = note(config, "")
    delete(config, factory)
    assert not old.exists()


# --- failures are reported ----------------------------------------------------


def client(config, factory):
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_config] = lambda: config

    def session():
        with factory() as s:
            yield s

    app.dependency_overrides[get_db_session] = session
    return TestClient(app)


def test_api_says_what_could_not_be_deleted(config, factory, data):
    stuck = data / f"notes/{GONE}.json"
    unlink = Path.unlink

    def fail_for_stuck(self, *args, **kwargs):
        if self == stuck:
            raise PermissionError("locked")
        unlink(self, *args, **kwargs)

    with patch.object(Path, "unlink", fail_for_stuck):
        body = client(config, factory).delete(f"/api/meetings/{GONE}").json()
    assert body["not_deleted"] == [str(stuck)]
    assert left(data, GONE) == [str(stuck)]
    assert client(config, factory).delete(f"/api/meetings/{GONE}").status_code == 404


def test_command_line_removes_files_and_the_off_site_copy(config, factory, data, tmp_path):
    config.backup.offsite_dir = str(tmp_path / "cloud")
    from meeting_minutes.offsite_backup import offsite_dir

    copy = offsite_dir(config) / "data" / "notes" / f"{GONE}.json"
    copy.parent.mkdir(parents=True)
    copy.write_text("{}")
    with patch("meeting_minutes.system3.cli._load_config", return_value=config):
        result = CliRunner().invoke(cli, ["delete", GONE, "--yes"])
    assert result.exit_code == 0, result.output
    assert left(data, GONE) == [] and not copy.exists()


# --- deleted while a job is running -------------------------------------------


async def test_regenerating_does_not_bring_the_meeting_back(config, factory, data):
    async def deleted_meanwhile(self, mid):
        delete(config, factory)
        (data / f"minutes/{mid}.json").write_text("{}")

    ingest = AsyncMock()
    with patch.object(PipelineOrchestrator, "run_generation", deleted_meanwhile), \
         patch.object(PipelineOrchestrator, "run_ingestion", ingest):
        await regen.run_background_regen(config, GONE)
    ingest.assert_not_called()
    assert left(data, GONE) == []


async def test_reprocess_on_the_command_line_leaves_no_minutes_behind(config, factory, data):
    async def deleted_meanwhile(self, mid):
        delete(config, factory)
        (data / f"minutes/{mid}.json").write_text("{}")

    with patch.object(PipelineOrchestrator, "run_generation", deleted_meanwhile):
        with pytest.raises(MeetingDeletedError):
            await PipelineOrchestrator(config).reprocess(GONE)
    assert left(data, GONE) == []


async def test_pipeline_leaves_no_transcript_behind(config, factory, data):
    async def deleted_meanwhile(self, mid, *args, **kwargs):
        delete(config, factory)
        (data / f"transcripts/{mid}.json").write_text("{}")

    with patch.object(PipelineOrchestrator, "run_transcription", deleted_meanwhile):
        with pytest.raises(Exception, match="No longer processing"):
            await PipelineOrchestrator(config).run_full_pipeline(GONE)
    assert left(data, GONE) == []


def test_files_from_before_the_job_are_kept(config, factory, data):
    """The meeting row is gone, but nobody deleted the meeting: a restored backup."""
    import os

    for path in deletion.meeting_files(data, GONE):
        os.utime(path, (1, 1))
    watch = MeetingWatch(config, GONE)
    with factory() as s:
        s.execute(text("DELETE FROM meetings WHERE meeting_id = :m"), {"m": GONE})
        s.commit()
    with pytest.raises(MeetingDeletedError):
        watch.check()
    watch.clean_up()
    assert len(left(data, GONE)) == len(files_of(GONE)) + 1


def test_meeting_not_in_the_database_yet_is_not_deleted(config, factory, data):
    (data / "recordings" / "new.flac").write_text("x")
    assert MeetingWatch(config, "new").clean_up() is False
    assert (data / "recordings" / "new.flac").exists()


def test_summary_does_not_recreate_a_deleted_attachment(tmp_path):
    path = tmp_path / "gone" / "a.md"
    sidecar.update_summary(path, summary="s", summary_status="ready")
    assert not path.parent.exists()
