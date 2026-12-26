"""A key that can't open a file is an error, and never damages the file."""

from __future__ import annotations

import asyncio
import json

import pytest
from cryptography.fernet import Fernet

from meeting_minutes import encryption
from meeting_minutes.action_review import resync_action_items_artifacts
from meeting_minutes.api.routes.meetings import _sync_meeting_title_files
from meeting_minutes.backup import BackupError, restore_backup
from meeting_minutes.config import AppConfig, ConfigLoader, EncryptionKeyError
from meeting_minutes.doctor import check_encryption_key
from meeting_minutes.encryption import decrypt_file, decrypt_file_text, is_encrypted
from meeting_minutes.external_notes import append_section_to_local_files
from meeting_minutes.pipeline import PipelineOrchestrator
from meeting_minutes.pipeline_jobs import is_permanent_error
from meeting_minutes.system2.ingest import TranscriptIngester
from meeting_minutes.system3.db import get_session_factory

RIGHT, WRONG = (Fernet.generate_key().decode() for _ in range(2))
MARKDOWN = "# Old title\n\n## Summary\n\nHello\n"


@pytest.fixture(autouse=True)
def no_key_in_environment(monkeypatch):
    monkeypatch.delenv("MM_ENCRYPTION_KEY", raising=False)


@pytest.fixture
def config(tmp_path):
    """Encryption is on, and the files of meeting m-1 are encrypted with RIGHT."""
    config = AppConfig(
        data_dir=str(tmp_path), security={"encryption_enabled": True, "encryption_key": RIGHT}
    )
    for folder in ("minutes", "transcripts"):
        (tmp_path / folder).mkdir()
        path = tmp_path / folder / "m-1.json"
        path.write_text(json.dumps({"metadata": {"title": "Old title"}}))
        encryption.encrypt_file(path, RIGHT)
    (tmp_path / "minutes" / "m-1.md").write_text(MARKDOWN)
    encryption.encrypt_file(tmp_path / "minutes" / "m-1.md", RIGHT)
    return config


@pytest.fixture
def session():
    with get_session_factory("sqlite:///:memory:")() as session:
        yield session


def review_actions(config, tmp_path, session):
    resync_action_items_artifacts(session=session, config=config, meeting_id="m-1")


def rename(config, tmp_path, session):
    _sync_meeting_title_files("m-1", "New title", "Old title", config)


def add_notes(config, tmp_path, session):
    append_section_to_local_files(tmp_path, "m-1", "Pasted notes", config.security)


EDITS = pytest.mark.parametrize("edit", [review_actions, rename, add_notes])


@EDITS
@pytest.mark.parametrize("enabled", [True, False], ids=["on", "off"])
@pytest.mark.parametrize("key", [WRONG, ""], ids=["wrong", "missing"])
def test_files_that_cannot_be_opened_stay_as_they_are(
    config, tmp_path, session, edit, enabled, key
):
    config.security.encryption_enabled = enabled
    config.security.encryption_key = key
    before = {f: f.read_bytes() for f in (tmp_path / "minutes").iterdir()}
    try:
        edit(config, tmp_path, session)
    except EncryptionKeyError:
        pass  # Reviewing and renaming go on without the files; adding notes stops.
    assert {f: f.read_bytes() for f in (tmp_path / "minutes").iterdir()} == before


@EDITS
@pytest.mark.parametrize("enabled", [True, False], ids=["on", "off"])
def test_edited_files_stay_encrypted_and_readable(config, tmp_path, session, edit, enabled):
    config.security.encryption_enabled = enabled
    edit(config, tmp_path, session)
    for name in ("m-1.md", "m-1.json"):
        assert is_encrypted(tmp_path / "minutes" / name)
    text = decrypt_file_text(tmp_path / "minutes" / "m-1.md", RIGHT)
    assert "Hello" in text and "gAAAAA" not in text
    json.loads(decrypt_file_text(tmp_path / "minutes" / "m-1.json", RIGHT))


def test_a_failed_write_keeps_the_old_file(config, tmp_path, monkeypatch):
    path = tmp_path / "minutes" / "m-1.md"
    before = path.read_bytes()

    def fail(*_):
        raise OSError("disk full")

    monkeypatch.setattr(encryption.os, "replace", fail)
    with pytest.raises(OSError):
        encryption.replace_file_text(path, "new", config.security)
    assert path.read_bytes() == before
    assert not list(path.parent.glob("*.tmp"))


@pytest.mark.parametrize(
    "key, words", [(WRONG, "another key"), ("not-a-key", "another key"), ("", "no encryption key")]
)
def test_the_error_says_what_is_wrong(config, tmp_path, key, words):
    with pytest.raises(EncryptionKeyError, match=words) as error:
        decrypt_file(tmp_path / "minutes" / "m-1.json", key)
    assert is_permanent_error(error.value)  # Shown straight away, not retried.


def test_files_from_before_encryption_are_still_read(tmp_path):
    path = tmp_path / "old.md"
    path.write_text(MARKDOWN)
    assert decrypt_file_text(path, RIGHT) == MARKDOWN


def test_making_minutes_stops_with_that_error(config, tmp_path, monkeypatch):
    config.security.encryption_key = WRONG
    monkeypatch.setattr(ConfigLoader, "load_default", staticmethod(lambda: config))
    with pytest.raises(EncryptionKeyError):
        TranscriptIngester().ingest(tmp_path / "transcripts" / "m-1.json")


@pytest.mark.parametrize("key", [WRONG, ""], ids=["wrong", "missing"])
def test_regenerating_keeps_the_old_minutes(config, tmp_path, key):
    config.security.encryption_key = key
    before = {f: f.read_bytes() for f in (tmp_path / "minutes").iterdir()}
    with pytest.raises(EncryptionKeyError):
        asyncio.run(PipelineOrchestrator(config).reprocess("m-1"))
    assert {f: f.read_bytes() for f in (tmp_path / "minutes").iterdir()} == before


def test_external_notes_change_both_files_or_neither(config, tmp_path):
    md = tmp_path / "minutes" / "m-1.md"
    md.write_text(MARKDOWN)  # Readable, unlike the JSON.
    config.security.encryption_key = WRONG
    with pytest.raises(EncryptionKeyError):
        append_section_to_local_files(tmp_path, "m-1", "Pasted notes", config.security)
    assert md.read_text() == MARKDOWN


def test_init_encrypts_its_backup(config, tmp_path, monkeypatch):
    from typer.testing import CliRunner

    from meeting_minutes.system3 import cli

    config.storage.sqlite_path = str(tmp_path / "live.db")
    config.backup.backup_dir = str(tmp_path / "backups")
    get_session_factory(f"sqlite:///{config.storage.sqlite_path}")
    monkeypatch.setattr(cli, "_load_config", lambda *_: config)
    monkeypatch.chdir(tmp_path)
    CliRunner().invoke(cli.app, ["init"])
    (backup,) = (tmp_path / "backups").glob("pre_init_*.db")
    assert is_encrypted(backup)


def test_restoring_a_backup_says_so(tmp_path):
    backup = tmp_path / "meetings.db"
    backup.write_bytes(b"data")
    encryption.encrypt_file(backup, RIGHT)
    with pytest.raises(BackupError, match="another key"):
        restore_backup(backup, tmp_path / "live.db", encryption_key=WRONG)
    assert not (tmp_path / "live.db").exists()


def test_doctor_reports_it(config):
    assert check_encryption_key(config).status == "ok"
    config.security.encryption_key = WRONG
    result = check_encryption_key(config)
    assert result.status == "fail" and "another key" in result.detail
