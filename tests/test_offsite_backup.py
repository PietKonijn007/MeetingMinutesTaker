"""Backups: verified snapshots, the off-site copy in a synced folder, restore."""

from __future__ import annotations

import json
import os
import sqlite3
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

import pytest
import yaml

from meeting_minutes import offsite_backup
from meeting_minutes.backup import (
    BackupError,
    backup_database,
    newest_backup,
    restore_backup,
    run_backup,
)
from meeting_minutes.config import AppConfig, ConfigLoader
from meeting_minutes.offsite_backup import OffsiteError
from meeting_minutes.retention import KEEP_NEWEST_BACKUPS, enforce_retention
from meeting_minutes.system3.db import MeetingORM, get_session_factory

DAY = 86400


def _add_meetings(config: AppConfig, count: int) -> list[str]:
    """Create ``count`` meetings: a database row plus the files of each."""
    db_path = Path(config.storage.sqlite_path)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    data = Path(config.data_dir)
    ids = [str(uuid.uuid4()) for _ in range(count)]
    with get_session_factory(f"sqlite:///{db_path}")() as session:
        for meeting_id in ids:
            session.add(MeetingORM(
                meeting_id=meeting_id, title="Weekly", status="final",
                created_at=datetime.now(timezone.utc),
            ))
        session.commit()
    for meeting_id in ids:
        for folder, name, content in [
            ("minutes", f"{meeting_id}.json", '{"minutes": true}'),
            ("minutes", f"{meeting_id}.md", "# Minutes"),
            ("transcripts", f"{meeting_id}.json", '{"transcript": true}'),
            ("notes", f"{meeting_id}.json", '{"speakers": []}'),
            ("recordings", f"{meeting_id}.flac", "FLAC" * 100),
            (f"attachments/{meeting_id}", "slides.md", "summary"),
        ]:
            path = data / folder / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content)
    return ids


def _count_meetings(db_path: Path) -> int:
    conn = sqlite3.connect(str(db_path))
    try:
        return conn.execute("SELECT COUNT(*) FROM meetings").fetchone()[0]
    finally:
        conn.close()


def _age(path: Path, days: float) -> None:
    stamp = time.time() - days * DAY
    os.utime(path, (stamp, stamp))


def _make_config(root: Path) -> AppConfig:
    config = AppConfig(data_dir=str(root / "data"))
    config.storage.sqlite_path = str(root / "db" / "meetings.db")
    config.backup.backup_dir = str(root / "backups")
    config.generation.templates_dir = str(root / "templates")
    return config


@pytest.fixture
def config(tmp_path, monkeypatch) -> AppConfig:
    """An install with six meetings and a "cloud" folder next to it."""
    config = _make_config(tmp_path)
    (tmp_path / "cloud").mkdir()
    config.backup.offsite_dir = str(tmp_path / "cloud" / "MeetingMinutes")

    (tmp_path / "templates").mkdir()
    (tmp_path / "templates" / "general.md.j2").write_text("{{ custom }}")
    config_file = tmp_path / "config" / "config.yaml"
    config_file.parent.mkdir()
    config_file.write_text(yaml.safe_dump({
        "data_dir": config.data_dir,
        "generation": {"templates_dir": config.generation.templates_dir},
        "security": {"encryption_key": "secret-key", "api_key": "secret-api-key"},
    }))
    monkeypatch.setattr(ConfigLoader, "default_path", staticmethod(lambda: config_file))

    _add_meetings(config, 6)
    return config


def _cloud(config: AppConfig) -> Path:
    return Path(config.backup.offsite_dir)


# ---------------------------------------------------------------------------
# Off-site copy
# ---------------------------------------------------------------------------


def test_sync_copies_everything_once(config):
    report = offsite_backup.sync(config)
    cloud = _cloud(config)

    assert report.meetings == 6
    assert _count_meetings(cloud / "db" / report.snapshot) == 6
    for folder, per_meeting in [
        ("minutes", 2), ("transcripts", 1), ("notes", 1), ("recordings", 1), ("attachments", 1),
    ]:
        assert len(list(offsite_backup._files(cloud / "data" / folder))) == 6 * per_meeting
    assert (cloud / "templates" / "general.md.j2").read_text() == "{{ custom }}"
    assert not list(cloud.rglob("*.tmp"))

    manifest = json.loads((cloud / "manifest.json").read_text())
    assert manifest["snapshot"] == report.snapshot
    assert manifest["meetings"] == 6
    assert manifest["files"]["minutes"] == 12

    # Nothing changed: nothing is copied and no second snapshot is taken.
    again = offsite_backup.sync(config)
    assert (again.copied, again.snapshot) == (0, None)


def test_changed_file_is_copied_again(config):
    offsite_backup.sync(config)
    minutes = next((Path(config.data_dir) / "minutes").glob("*.json"))
    minutes.write_text('{"minutes": "reviewed action items"}')

    report = offsite_backup.sync(config)

    assert report.copied == 1
    copy = _cloud(config) / "data" / "minutes" / minutes.name
    assert copy.read_text() == minutes.read_text()


def test_secrets_stay_out_of_the_copy(config):
    offsite_backup.sync(config)
    saved = yaml.safe_load((_cloud(config) / "config" / "config.yaml").read_text())
    assert saved["security"] == {"encryption_key": "", "api_key": ""}
    assert saved["data_dir"] == config.data_dir


def test_unfinished_files_are_not_copied(config):
    recordings = Path(config.data_dir) / "recordings"
    (recordings / "live.recording.wav").write_bytes(b"RIFF")
    (recordings / ".live.flac.tmp").write_bytes(b"x")
    (recordings / "half.json.tmp").write_bytes(b"x")

    offsite_backup.sync(config)

    names = {p.name for p in (_cloud(config) / "data" / "recordings").iterdir()}
    assert not {"live.recording.wav", ".live.flac.tmp", "half.json.tmp"} & names


def test_audio_can_stay_local(config):
    config.backup.offsite_include_audio = False
    offsite_backup.sync(config)
    assert not (_cloud(config) / "data" / "recordings").exists()
    assert (_cloud(config) / "data" / "transcripts").is_dir()


def test_copy_follows_retention_but_keeps_files_that_went_missing(config):
    config.retention.audio_days = 5
    recordings = sorted((Path(config.data_dir) / "recordings").glob("*.flac"))
    old, recent = recordings[0], recordings[1]
    _age(old, 10)
    offsite_backup.sync(config)

    old.unlink()  # what retention does after 5 days
    recent.unlink()  # too young for retention: an accident
    transcript = next((Path(config.data_dir) / "transcripts").glob("*.json"))
    transcript.unlink()  # transcripts are kept forever: also an accident
    report = offsite_backup.sync(config)

    mirror = _cloud(config) / "data"
    assert report.removed == 1
    assert not (mirror / "recordings" / old.name).exists()
    assert (mirror / "recordings" / recent.name).exists()
    assert (mirror / "transcripts" / transcript.name).exists()


def test_deleted_meeting_leaves_the_copy(config):
    offsite_backup.sync(config)
    mirror = _cloud(config) / "data"
    gone, stays = [p.stem for p in sorted((mirror / "recordings").glob("*.flac"))[:2]]

    removed = offsite_backup.forget_meeting(config, gone)

    assert removed == 6  # 2 minutes, transcript, notes, recording, attachment
    assert not [p for p in mirror.rglob("*") if gone in p.as_posix()]
    assert (mirror / "recordings" / f"{stays}.flac").exists()


def test_emptied_database_does_not_shrink_the_copy(config, tmp_path):
    config.retention.audio_days = 5
    recording = next((Path(config.data_dir) / "recordings").glob("*.flac"))
    _age(recording, 10)
    offsite_backup.sync(config)

    # The app gets pointed at a new, empty database and the audio is cleaned up.
    config.storage.sqlite_path = str(tmp_path / "datadb" / "meetings.db")
    _add_meetings(config, 0)
    recording.unlink()
    report = offsite_backup.sync(config, force_snapshot=True)

    cloud = _cloud(config)
    assert "6" in report.warning and "--accept-smaller" in report.warning
    assert (cloud / "data" / "recordings" / recording.name).exists()
    manifest = json.loads((cloud / "manifest.json").read_text())
    assert (manifest["meetings"], manifest["baseline_meetings"]) == (0, 6)
    # Still flagged on the next run: the baseline did not move.
    assert offsite_backup.sync(config).warning

    accepted = offsite_backup.sync(config, accept_smaller=True)
    assert accepted.warning == "" and accepted.removed == 1
    assert json.loads((cloud / "manifest.json").read_text())["baseline_meetings"] == 0


def test_unusable_folder_is_refused(config, tmp_path):
    config.backup.offsite_dir = str(tmp_path / "OneDrive-NotInstalled" / "Backup")
    with pytest.raises(OffsiteError, match="does not exist"):
        offsite_backup.sync(config)
    assert not (tmp_path / "OneDrive-NotInstalled").exists()

    config.backup.offsite_dir = str(tmp_path)  # its data/ is the live data folder
    with pytest.raises(OffsiteError, match="overlap"):
        offsite_backup.sync(config)

    config.backup.offsite_dir = "cloud/backup"
    with pytest.raises(OffsiteError, match="absolute"):
        offsite_backup.sync(config)


def test_status(config):
    assert offsite_backup.status(_make_config(Path("/nowhere"))) == {"configured": False}
    assert offsite_backup.status(config)["last_backup"] is None
    offsite_backup.sync(config)
    info = offsite_backup.status(config)
    assert info["meetings"] == 6 and info["files"]["recordings"] == 6

    config.backup.offsite_dir = "/nowhere/at/all"
    assert "does not exist" in offsite_backup.status(config)["error"]


# ---------------------------------------------------------------------------
# Restore from the off-site copy
# ---------------------------------------------------------------------------


def test_restore_onto_a_new_computer(config, tmp_path):
    offsite_backup.sync(config)
    fresh = _make_config(tmp_path / "new-mac")

    report = offsite_backup.restore(fresh, _cloud(config))

    assert _count_meetings(Path(fresh.storage.sqlite_path)) == 6
    assert report.restored == 6 * 6 and report.kept == 0
    original = sorted(p.name for p in (Path(config.data_dir) / "recordings").iterdir())
    restored = sorted(p.name for p in (Path(fresh.data_dir) / "recordings").iterdir())
    assert restored == original
    assert not list(Path(fresh.data_dir).rglob("*.tmp"))


def test_restore_leaves_local_files_alone_unless_told(config):
    offsite_backup.sync(config)
    minutes = next((Path(config.data_dir) / "minutes").glob("*.json"))
    minutes.write_text('{"minutes": "edited after the backup"}')
    lost = next((Path(config.data_dir) / "transcripts").glob("*.json"))
    lost.unlink()

    report = offsite_backup.restore(config)

    assert report.restored == 1 and lost.exists()
    assert "edited after the backup" in minutes.read_text()
    assert Path(config.storage.sqlite_path).with_suffix(".db.pre_restore").exists()

    offsite_backup.restore(config, overwrite=True)
    assert minutes.read_text() == '{"minutes": true}'


def test_restore_refuses_a_damaged_snapshot(config):
    report = offsite_backup.sync(config)
    (_cloud(config) / "db" / report.snapshot).write_bytes(b"not a database" * 100)
    db_path = Path(config.storage.sqlite_path)

    with pytest.raises(BackupError, match="not a readable database"):
        offsite_backup.restore(config)

    assert _count_meetings(db_path) == 6
    assert not db_path.with_suffix(".db.pre_restore").exists()


def test_restore_settings_keeps_this_installs_secrets(config, tmp_path):
    offsite_backup.sync(config)
    config_file = ConfigLoader.default_path()
    config_file.write_text(yaml.safe_dump({
        "data_dir": "/somewhere/else",
        "generation": {"templates_dir": config.generation.templates_dir},
        "security": {"api_key": "key-of-this-install"},
    }))
    (tmp_path / "templates" / "general.md.j2").write_text("factory default")

    assert offsite_backup.restore_settings(config) is True

    restored = yaml.safe_load(config_file.read_text())
    assert restored["data_dir"] == config.data_dir
    assert restored["security"] == {"encryption_key": "", "api_key": "key-of-this-install"}
    assert (tmp_path / "templates" / "general.md.j2").read_text() == "{{ custom }}"
    assert "/somewhere/else" in config_file.with_name("config.yaml.pre_restore").read_text()


def test_encrypted_snapshot_round_trip(config, tmp_path):
    from cryptography.fernet import Fernet

    from meeting_minutes.encryption import is_encrypted

    config.security.encryption_enabled = True
    config.security.encryption_key = Fernet.generate_key().decode()
    report = offsite_backup.sync(config)
    assert is_encrypted(_cloud(config) / "db" / report.snapshot)

    fresh = _make_config(tmp_path / "new-mac")
    with pytest.raises(BackupError, match="encrypted"):
        offsite_backup.restore(fresh, _cloud(config))

    fresh.security.encryption_key = config.security.encryption_key
    offsite_backup.restore(fresh, _cloud(config))
    assert _count_meetings(Path(fresh.storage.sqlite_path)) == 6
    # No readable copy of the database is left behind in the cloud folder.
    assert all(is_encrypted(p) for p in (_cloud(config) / "db").iterdir())


# ---------------------------------------------------------------------------
# Local snapshots
# ---------------------------------------------------------------------------


def test_damaged_database_is_not_backed_up(tmp_path):
    db_path = tmp_path / "meetings.db"
    db_path.write_bytes(b"SQLite format 3\x00" + b"garbage" * 500)

    with pytest.raises(BackupError):
        backup_database(db_path, tmp_path / "backups")

    assert list((tmp_path / "backups").iterdir()) == []


def test_missing_database_is_not_created_by_a_backup(tmp_path):
    with pytest.raises(BackupError):
        backup_database(tmp_path / "meetings.db", tmp_path / "backups")
    assert not (tmp_path / "meetings.db").exists()


def test_restore_backup_checks_before_it_overwrites(config, tmp_path):
    db_path = Path(config.storage.sqlite_path)
    bad = tmp_path / "meetings_20260101_000000.db"
    bad.write_bytes(b"\x00" * 4096)

    with pytest.raises(BackupError):
        restore_backup(bad, db_path)

    assert _count_meetings(db_path) == 6


def test_run_backup_snapshots_only_what_changed(config):
    first = run_backup(config)
    assert first.snapshot is not None and first.offsite.snapshot is not None

    second = run_backup(config)
    assert second.snapshot is None and second.offsite.snapshot is None

    forced = run_backup(config, force=True)
    assert forced.snapshot == newest_backup(config.backup.backup_dir)


def test_run_backup_reports_an_unreachable_folder(config, tmp_path):
    config.backup.offsite_dir = str(tmp_path / "signed-out" / "Backup")

    report = run_backup(config)

    assert report.snapshot is not None  # the local snapshot still happened
    assert report.offsite is None and "does not exist" in report.offsite_error


def test_newest_backup_ignores_one_off_copies(tmp_path):
    for name in [
        "meetings_20260430_154446.db",
        "meetings_20260501_112338.db",
        "meetings_pre_upgrade_20261219_184322.db",
        "pre_init_20270101_000000.db",
    ]:
        (tmp_path / name).write_bytes(b"")
    assert newest_backup(tmp_path).name == "meetings_20260501_112338.db"
    assert newest_backup(tmp_path / "missing") is None


def test_retention_keeps_the_newest_backups(config):
    backups = Path(config.backup.backup_dir)
    backups.mkdir()
    config.retention.backup_days = 30
    config.retention.audio_days = -1
    for index in range(5):
        path = backups / f"meetings_2026050{index + 1}_120000.db"
        path.write_bytes(b"x")
        _age(path, 200 - index)  # every one of them is past the limit

    deleted = enforce_retention(config)

    assert deleted["backups"] == 5 - KEEP_NEWEST_BACKUPS
    assert sorted(p.name for p in backups.iterdir()) == [
        "meetings_20260503_120000.db",
        "meetings_20260504_120000.db",
        "meetings_20260505_120000.db",
    ]


def test_idle_backups_do_not_rewrite_the_manifest(config):
    offsite_backup.sync(config)
    manifest = _cloud(config) / "manifest.json"
    first = manifest.read_text()

    offsite_backup.sync(config)
    assert manifest.read_text() == first

    # A day later the date is refreshed, as proof that backups still run.
    stale = json.loads(first)
    stale["created_at"] = "2026-01-01T00:00:00+00:00"
    manifest.write_text(json.dumps(stale))
    offsite_backup.sync(config)
    assert json.loads(manifest.read_text())["created_at"] > "2026-01-02"
