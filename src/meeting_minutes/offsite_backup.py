"""Full backup to a folder that a sync client uploads.

``backup.py`` snapshots the database next to the live one, which does not help
when the disk dies. This module keeps a second copy of everything needed to
rebuild the install in ``backup.offsite_dir``, a folder inside OneDrive, Google
Drive, iCloud Drive or Dropbox:

    <offsite_dir>/
        db/meetings_YYYYMMDD_HHMMSS.db   database snapshots, rotated
        data/<folder>/...                recordings, transcripts, minutes, ...
        config/config.yaml               settings, with secrets blanked
        templates/...                    minutes templates
        manifest.json                    written last: what the copy holds

Rules that keep it safe inside a synced folder:

* The live database is never placed there, only finished, verified snapshots.
  Sync clients corrupt a SQLite file that is being written.
* Every file is written under a ``.tmp`` name and then renamed, so a
  half-written file is never uploaded.
* A file leaves the copy only when the app removed it on purpose: retention
  aged it out, or its meeting was deleted. A file that merely went missing
  locally stays, and nothing is removed while the database looks emptied.
* API keys and the encryption key are not copied. Keep those elsewhere.
"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterator

from meeting_minutes.backup import (
    BackupError,
    backup_database,
    newest_backup,
    open_sqlite,
    restore_backup,
    rotate_backups,
    snapshot_due,
)
from meeting_minutes.config import AppConfig, ConfigLoader, resolve_db_path

MANIFEST = "manifest.json"
# system1.safety_copy.SUFFIX, repeated here because importing system1 loads
# the audio stack. A recording in progress is appended to this file.
LIVE_RECORDING_SUFFIX = ".recording.wav"
# Sub-folders of data_dir that cannot be recreated, with the retention setting
# that ages each one out (None = kept forever). Exports and briefs are derived.
DATA_FOLDERS: dict[str, str | None] = {
    "minutes": "minutes_days",
    "transcripts": "transcript_days",
    "notes": None,
    "external_notes": None,
    "attachments": None,
    "recordings": "audio_days",
}
_SECRETS = ("encryption_key", "api_key")
# Below this many meetings a drop by half is ordinary housekeeping.
_MIN_BASELINE = 4
_HEADROOM_BYTES = 200 * 1024 * 1024
_MANIFEST_REFRESH = timedelta(hours=24)

_lock = threading.Lock()


class OffsiteError(BackupError):
    """The off-site copy could not be written or read."""


@dataclass
class SyncReport:
    folder: Path
    snapshot: str | None = None  # database snapshot written by this run
    copied: int = 0
    copied_bytes: int = 0
    removed: int = 0
    meetings: int = 0
    warning: str = ""


@dataclass
class RestoreReport:
    snapshot: str
    restored: int = 0
    kept: int = 0  # already present locally and left alone


# ---------------------------------------------------------------------------
# Where
# ---------------------------------------------------------------------------


def offsite_dir(config: AppConfig) -> Path:
    """The configured folder, or OffsiteError when it cannot be used."""
    raw = (config.backup.offsite_dir or "").strip()
    if not raw:
        raise OffsiteError("No off-site backup folder is set (backup.offsite_dir).")
    folder = Path(raw).expanduser()
    if not folder.is_absolute():
        raise OffsiteError(
            f"backup.offsite_dir must be an absolute path or start with ~ (got {raw!r})."
        )
    if not folder.parent.is_dir():
        # Creating the whole path would hide a sync client that is not
        # installed or not signed in: the backup would "work" and never upload.
        raise OffsiteError(
            f"{folder.parent} does not exist. Is the sync client "
            "(OneDrive, Google Drive, iCloud Drive) set up on this computer?"
        )
    data_dir = Path(config.data_dir).expanduser().resolve()
    mirror = (folder / "data").resolve()
    if mirror == data_dir or data_dir in mirror.parents or mirror in data_dir.parents:
        raise OffsiteError("backup.offsite_dir must not overlap the data folder.")
    return folder


def _templates_dir(config: AppConfig) -> Path:
    path = Path(config.generation.templates_dir).expanduser()
    if not path.is_absolute():  # same rule as pipeline.py
        path = Path(__file__).resolve().parent.parent.parent / path
    return path


def _folders(config: AppConfig) -> list[str]:
    return [
        name for name in DATA_FOLDERS
        if name != "recordings" or config.backup.offsite_include_audio
    ]


# ---------------------------------------------------------------------------
# File helpers
# ---------------------------------------------------------------------------


def _files(root: Path) -> Iterator[Path]:
    """Paths, relative to ``root``, of the finished files below it."""
    if not root.is_dir():
        return
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if not d.startswith(".")]
        for name in filenames:
            # Dot files, files still being written, and a running recording.
            if name.startswith(".") or name.endswith((".tmp", LIVE_RECORDING_SUFFIX)):
                continue
            yield (Path(dirpath) / name).relative_to(root)


def _same(src: Path, dst: Path) -> bool:
    """True when ``dst`` already holds ``src``.

    Size plus "not older", with slack: not every synced file system keeps
    file times to the second, and a strict comparison would re-upload
    everything on every run.
    """
    try:
        copy = dst.stat()
    except FileNotFoundError:
        return False
    original = src.stat()
    return original.st_size == copy.st_size and copy.st_mtime >= original.st_mtime - 2


def _copy(src: Path, dst: Path) -> int:
    """Copy ``src`` to ``dst`` under a temporary name. Returns the size."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    partial = dst.with_name(dst.name + ".tmp")
    try:
        shutil.copy2(src, partial)
        size = partial.stat().st_size
        os.replace(partial, dst)
        return size
    finally:
        partial.unlink(missing_ok=True)


def _write_text(path: Path, text: str) -> bool:
    """Write ``text`` unless the file already holds it. True when written."""
    try:
        if path.read_text(encoding="utf-8") == text:
            return False
    except (OSError, UnicodeDecodeError):
        pass
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_name(path.name + ".tmp")
    try:
        partial.write_text(text, encoding="utf-8")
        os.replace(partial, path)
    finally:
        partial.unlink(missing_ok=True)
    return True


def _require_space(folder: Path, needed: int) -> None:
    try:
        free = shutil.disk_usage(folder).free
    except OSError:
        return
    if needed + _HEADROOM_BYTES > free:
        raise OffsiteError(
            f"Not enough free space for the off-site backup: "
            f"{needed / 1e6:.0f} MB to copy, {free / 1e6:.0f} MB free."
        )


# ---------------------------------------------------------------------------
# Backup
# ---------------------------------------------------------------------------


def sync(
    config: AppConfig, *, force_snapshot: bool = False, accept_smaller: bool = False
) -> SyncReport:
    """Bring the off-site copy up to date. Only new and changed files are copied."""
    folder = offsite_dir(config)
    with _lock:  # the pipeline and the scheduled backup may overlap
        return _sync(config, folder, force_snapshot, accept_smaller)


def _sync(
    config: AppConfig, folder: Path, force_snapshot: bool, accept_smaller: bool
) -> SyncReport:
    folder.mkdir(exist_ok=True)
    report = SyncReport(folder=folder)
    data_dir = Path(config.data_dir).expanduser()
    mirror = folder / "data"

    # Files first: they are the bulk, and they are what the database can be
    # rebuilt from if the database itself turns out to be damaged.
    pending: list[tuple[Path, Path, int]] = []
    for name in _folders(config):
        for rel in _files(data_dir / name):
            src, dst = data_dir / name / rel, mirror / name / rel
            try:
                if not _same(src, dst):
                    pending.append((src, dst, src.stat().st_size))
            except FileNotFoundError:
                continue
    _require_space(folder, sum(size for _, _, size in pending))
    for src, dst, _ in pending:
        try:
            report.copied_bytes += _copy(src, dst)
        except FileNotFoundError:
            continue  # removed meanwhile, e.g. by retention
        report.copied += 1
    report.copied += _copy_settings(config, folder)

    db_path = resolve_db_path(config.storage.sqlite_path)
    report.meetings = _count_meetings(db_path)
    previous = read_manifest(folder) or {}
    baseline = int(previous.get("baseline_meetings") or previous.get("meetings") or 0)
    shrunk = (
        not accept_smaller
        and baseline >= _MIN_BASELINE
        and report.meetings * 2 < baseline
    )

    snapshots = folder / "db"
    if force_snapshot or snapshot_due(db_path, snapshots, config.backup.interval_hours):
        key = config.security.encryption_key if config.security.encryption_enabled else ""
        report.snapshot = backup_database(db_path, snapshots, encryption_key=key).name

    if shrunk:
        # The app may be pointed at a new, empty database. Until someone says
        # that is intended, the copy must not lose what it still has.
        report.warning = (
            f"The database holds {report.meetings} meeting(s), but the last off-site "
            f"backup had {baseline}. Nothing was removed from the off-site copy. "
            "If this is expected, run: mm backup --accept-smaller"
        )
    else:
        baseline = report.meetings
        if data_dir.is_dir():
            report.removed = _prune(config, data_dir, mirror)
        rotate_backups(snapshots)

    _write_manifest(folder, previous, report.meetings, baseline)
    return report


def _count_meetings(db_path: Path) -> int:
    try:
        conn = open_sqlite(db_path, "ro")
        try:
            return conn.execute("SELECT COUNT(*) FROM meetings").fetchone()[0]
        finally:
            conn.close()
    except sqlite3.Error as exc:
        raise OffsiteError(f"Could not read {db_path}: {exc}") from exc


def _copy_settings(config: AppConfig, folder: Path) -> int:
    """Copy config.yaml (without secrets), custom models and templates."""
    import yaml

    written = 0
    source = ConfigLoader.default_path()
    if source is not None:
        settings = yaml.safe_load(source.read_text(encoding="utf-8")) or {}
        security = settings.get("security")
        if isinstance(security, dict):
            for key in _SECRETS:
                if security.get(key):
                    security[key] = ""
        text = yaml.safe_dump(settings, default_flow_style=False, sort_keys=False)
        written += _write_text(folder / "config" / "config.yaml", text)
        models = source.with_name("custom_models.json")
        if models.is_file() and not _same(models, folder / "config" / models.name):
            _copy(models, folder / "config" / models.name)
            written += 1

    templates = _templates_dir(config)
    for rel in _files(templates):
        if not _same(templates / rel, folder / "templates" / rel):
            _copy(templates / rel, folder / "templates" / rel)
            written += 1
    return written


def _prune(config: AppConfig, data_dir: Path, mirror: Path) -> int:
    """Drop copies of files that retention has removed locally."""
    removed = 0
    now = time.time()
    for name, setting in DATA_FOLDERS.items():
        days = getattr(config.retention, setting) if setting else -1
        if days <= 0:
            continue
        cutoff = now - days * 86400
        for rel in list(_files(mirror / name)):
            copy = mirror / name / rel
            if not (data_dir / name / rel).exists() and copy.stat().st_mtime < cutoff:
                copy.unlink()
                removed += 1
    return removed


def forget_meeting(config: AppConfig, meeting_id: str) -> int:
    """Remove a deleted meeting's files from the off-site copy.

    Database snapshots taken before the deletion still contain the meeting
    until they rotate out, the same as the local ones.
    """
    if not (config.backup.offsite_dir or "").strip():
        return 0
    mirror = offsite_dir(config) / "data"
    prefixes = (meeting_id + ".", meeting_id + "_")
    removed = 0
    for name in DATA_FOLDERS:
        for rel in list(_files(mirror / name)):
            if any(part == meeting_id or part.startswith(prefixes) for part in rel.parts):
                (mirror / name / rel).unlink(missing_ok=True)
                removed += 1
        shutil.rmtree(mirror / name / meeting_id, ignore_errors=True)
    return removed


# ---------------------------------------------------------------------------
# Manifest and status
# ---------------------------------------------------------------------------


def _write_manifest(folder: Path, previous: dict, meetings: int, baseline: int) -> None:
    newest = newest_backup(folder / "db")
    now = datetime.now(timezone.utc)
    manifest = {
        "version": 1,
        "created_at": now.isoformat(),
        "snapshot": newest.name if newest else None,
        "meetings": meetings,
        # Meetings at the last backup that was not flagged as "emptied".
        "baseline_meetings": baseline,
        "files": {
            name: sum(1 for _ in _files(folder / "data" / name)) for name in DATA_FOLDERS
        },
    }
    # The scheduled backup runs every few minutes. When nothing changed, the
    # date is refreshed once a day only, so the sync client is left in peace
    # and "last backup" still shows that backups are running.
    try:
        age = now - datetime.fromisoformat(previous["created_at"])
        unchanged = {**previous, "created_at": manifest["created_at"]} == manifest
        if unchanged and age < _MANIFEST_REFRESH:
            return
    except (KeyError, TypeError, ValueError):
        pass
    _write_text(folder / MANIFEST, json.dumps(manifest, indent=2) + "\n")


def read_manifest(folder: Path) -> dict | None:
    try:
        manifest = json.loads((folder / MANIFEST).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return manifest if isinstance(manifest, dict) else None


def status(config: AppConfig) -> dict:
    """What the Settings page and ``mm backup list`` show about the copy."""
    raw = (config.backup.offsite_dir or "").strip()
    if not raw:
        return {"configured": False}
    try:
        folder = offsite_dir(config)
    except OffsiteError as exc:
        return {"configured": True, "folder": raw, "error": str(exc)}
    manifest = read_manifest(folder) or {}
    return {
        "configured": True,
        "folder": str(folder),
        "last_backup": manifest.get("created_at"),
        "snapshot": manifest.get("snapshot"),
        "meetings": manifest.get("meetings"),
        "files": manifest.get("files") or {},
    }


# ---------------------------------------------------------------------------
# Restore
# ---------------------------------------------------------------------------


def _source(config: AppConfig, source: str | Path | None) -> Path:
    folder = Path(source).expanduser() if source else offsite_dir(config)
    if not (folder / "db").is_dir():
        raise OffsiteError(f"No backup found in {folder} (it has no db folder).")
    return folder


def restore_settings(config: AppConfig, source: str | Path | None = None) -> bool:
    """Put config.yaml, custom models and templates back from the copy.

    The current config is kept as ``config.yaml.pre_restore``. Secrets are not
    part of the copy, so the ones this install already has are kept.
    Returns False when the copy holds no settings or there is no config file
    to replace.
    """
    import yaml

    folder = _source(config, source)
    saved = folder / "config" / "config.yaml"
    target = ConfigLoader.default_path()
    if target is None or not saved.is_file():
        return False

    restored = yaml.safe_load(saved.read_text(encoding="utf-8")) or {}
    current = yaml.safe_load(target.read_text(encoding="utf-8")) or {}
    current_security = current.get("security")
    if isinstance(current_security, dict):
        for key in _SECRETS:
            if current_security.get(key):
                restored.setdefault("security", {})[key] = current_security[key]

    shutil.copy2(target, target.with_name(target.name + ".pre_restore"))
    _write_text(target, yaml.safe_dump(restored, default_flow_style=False, sort_keys=False))

    models = folder / "config" / "custom_models.json"
    if models.is_file():
        _copy(models, target.with_name(models.name))
    templates = _templates_dir(ConfigLoader.load(target))
    for rel in _files(folder / "templates"):
        if not _same(folder / "templates" / rel, templates / rel):
            _copy(folder / "templates" / rel, templates / rel)
    return True


def restore(
    config: AppConfig,
    source: str | Path | None = None,
    *,
    snapshot: str | None = None,
    overwrite: bool = False,
) -> RestoreReport:
    """Restore the database and the data files from the off-site copy.

    The database comes from ``snapshot`` (a file name in ``db/``) or the
    newest one; the current database is kept as ``<name>.pre_restore``. Files
    that already exist locally are left alone unless ``overwrite`` is set.
    Stop the server first.
    """
    folder = _source(config, source)
    chosen = folder / "db" / snapshot if snapshot else newest_backup(folder / "db")
    if chosen is None or not chosen.is_file():
        raise OffsiteError(f"No database snapshot found in {folder / 'db'}.")

    db_path = resolve_db_path(config.storage.sqlite_path)
    restore_backup(chosen, db_path, encryption_key=config.security.encryption_key)

    report = RestoreReport(snapshot=chosen.name)
    data_dir = Path(config.data_dir).expanduser()
    for name in DATA_FOLDERS:
        for rel in _files(folder / "data" / name):
            src, dst = folder / "data" / name / rel, data_dir / name / rel
            if dst.exists() and (not overwrite or _same(src, dst)):
                report.kept += 1
                continue
            _copy(src, dst)
            report.restored += 1
    return report
