"""SQLite database backups: snapshot, verify, rotate, restore.

Snapshots land in ``backup.backup_dir`` on the same disk as the database.
``offsite_backup.py`` keeps a second, complete copy in a cloud-synced folder.
``run_backup`` does both and is what every caller should use.
"""

from __future__ import annotations

import logging
import os
import re
import shutil
import sqlite3
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Callable
from urllib.parse import quote

if TYPE_CHECKING:
    from meeting_minutes.config import AppConfig
    from meeting_minutes.offsite_backup import SyncReport

logger = logging.getLogger(__name__)

# Snapshots made by backup_database with the default prefix. Other files in the
# backup folder (pre_init_*, pre_migration_*) are one-off safety copies.
_SNAPSHOT_NAME = re.compile(r"meetings_(\d{8}_\d{6})\.db")


class BackupError(RuntimeError):
    """A backup could not be made, or is not usable."""


def open_sqlite(path: Path, mode: str) -> sqlite3.Connection:
    # A URI so the file is never created by accident; quoted because sync
    # folders have names like "OneDrive - Company" and "My Drive".
    return sqlite3.connect(f"file:{quote(str(path))}?mode={mode}", uri=True)


def check_integrity(path: Path) -> None:
    """Raise BackupError unless ``path`` is an intact SQLite database."""
    try:
        conn = open_sqlite(path, "ro")
        try:
            row = conn.execute("PRAGMA integrity_check").fetchone()
        finally:
            conn.close()
    except sqlite3.Error as exc:
        raise BackupError(f"{path.name} is not a readable database: {exc}") from exc
    if not row or row[0] != "ok":
        raise BackupError(
            f"{path.name} failed the integrity check: {row[0] if row else 'no result'}"
        )


def backup_database(
    db_path: str | Path,
    backup_dir: str | Path = "backups",
    prefix: str = "meetings",
    encryption_key: str = "",
) -> Path:
    """Create a timestamped, verified backup of the SQLite database.

    Uses SQLite's backup API for a consistent snapshot even while the database
    is being written to. The snapshot is checked before it gets its final
    name, so a file in ``backup_dir`` is always complete and intact. When
    *encryption_key* is provided, it is Fernet-encrypted after the check.
    """
    db_path = Path(db_path)
    backup_dir = Path(backup_dir)
    backup_dir.mkdir(parents=True, exist_ok=True)
    try:
        backup_dir.chmod(0o700)
    except OSError:
        pass

    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    backup_file = backup_dir / f"{prefix}_{timestamp}.db"
    partial = backup_file.with_name(backup_file.name + ".tmp")

    try:
        try:
            source = open_sqlite(db_path, "rw")
            dest = sqlite3.connect(str(partial))
            try:
                source.backup(dest)
            finally:
                dest.close()
                source.close()
        except sqlite3.Error as exc:
            raise BackupError(f"Could not snapshot {db_path}: {exc}") from exc
        check_integrity(partial)

        if encryption_key:
            from meeting_minutes.encryption import encrypt_file

            try:
                encrypt_file(partial, encryption_key)
            except Exception as exc:
                # Never leave a readable copy where an encrypted one was asked for.
                raise BackupError(f"Could not encrypt the backup: {exc}") from exc

        try:
            partial.chmod(0o600)
        except OSError:
            pass
        os.replace(partial, backup_file)
    finally:
        partial.unlink(missing_ok=True)

    return backup_file


def newest_backup(backup_dir: str | Path) -> Path | None:
    """The most recent regular snapshot in ``backup_dir``, going by its name.

    The name rather than the file time, because a sync client may not keep
    file times when it downloads a backup onto a new machine.
    """
    snapshots = [
        p for p in Path(backup_dir).glob("meetings_*.db") if _SNAPSHOT_NAME.fullmatch(p.name)
    ]
    return max(snapshots, key=lambda p: p.name, default=None)


def snapshot_due(db_path: Path, backup_dir: str | Path, interval_hours: float) -> bool:
    """True when the database changed since the last snapshot, at least
    ``interval_hours`` ago."""
    newest = newest_backup(backup_dir)
    if newest is None:
        return True
    stamp = _SNAPSHOT_NAME.fullmatch(newest.name).group(1)
    taken = datetime.strptime(stamp, "%Y%m%d_%H%M%S").timestamp()
    return (
        time.time() - taken >= interval_hours * 3600
        and db_path.stat().st_mtime > taken
    )


def rotate_backups(
    backup_dir: str | Path,
    keep_hourly: int = 24,
    keep_daily: int = 7,
    keep_weekly: int = 4,
) -> int:
    """Rotate old backups, keeping specified counts.

    Returns number of backups deleted.
    """
    backup_dir = Path(backup_dir)
    if not backup_dir.exists():
        return 0

    backups = sorted(backup_dir.glob("meetings_*.db"), reverse=True)
    if not backups:
        return 0

    # Keep the most recent `keep_hourly` backups unconditionally
    keep = set(backups[:keep_hourly])

    # Keep one per day for the last `keep_daily` days
    days_seen: set[str] = set()
    for b in backups:
        day = b.stem.split("_")[1][:8]  # YYYYMMDD
        if day not in days_seen and len(days_seen) < keep_daily:
            keep.add(b)
            days_seen.add(day)

    # Keep one per week for the last `keep_weekly` weeks
    weeks_seen: set[str] = set()
    for b in backups:
        try:
            dt = datetime.strptime(b.stem.split("_", 1)[1][:8], "%Y%m%d")
            week = dt.strftime("%Y-W%W")
            if week not in weeks_seen and len(weeks_seen) < keep_weekly:
                keep.add(b)
                weeks_seen.add(week)
        except (ValueError, IndexError):
            continue

    # Delete everything not in the keep set
    deleted = 0
    for b in backups:
        if b not in keep:
            b.unlink()
            deleted += 1

    return deleted


def list_backups(backup_dir: str | Path = "backups") -> list[dict]:
    """List all available backups with metadata."""
    backup_dir = Path(backup_dir)
    if not backup_dir.exists():
        return []

    result = []
    for b in sorted(backup_dir.glob("meetings_*.db"), reverse=True):
        size_mb = b.stat().st_size / (1024 * 1024)
        result.append(
            {
                "filename": b.name,
                "path": str(b),
                "size_mb": round(size_mb, 2),
                "created": datetime.fromtimestamp(b.stat().st_mtime).isoformat(),
            }
        )
    return result


def restore_backup(
    backup_file: str | Path,
    db_path: str | Path,
    encryption_key: str = "",
) -> None:
    """Restore a database from a backup file.

    The backup is checked before the current database is touched, and the
    current database is kept as ``<name>.pre_restore``. A Fernet-encrypted
    backup is decrypted with *encryption_key* first.
    """
    from meeting_minutes.config import EncryptionKeyError
    from meeting_minutes.encryption import decrypt_file, is_encrypted

    backup_file = Path(backup_file)
    db_path = Path(db_path)

    if not backup_file.exists():
        raise FileNotFoundError(f"Backup not found: {backup_file}")
    db_path.parent.mkdir(parents=True, exist_ok=True)

    source_path = backup_file
    decrypted: Path | None = None
    if is_encrypted(backup_file):
        if not encryption_key:
            raise BackupError(
                f"{backup_file.name} is encrypted. Set the encryption key "
                "(MM_ENCRYPTION_KEY) and try again."
            )
        # Next to the live database, never next to the backup: the backup may
        # sit in a cloud folder, where a readable copy would be uploaded.
        decrypted = db_path.with_name(db_path.name + ".restore.tmp")
        try:
            decrypted.write_bytes(decrypt_file(backup_file, encryption_key))
        except EncryptionKeyError as exc:
            raise BackupError(str(exc)) from exc
        source_path = decrypted

    try:
        check_integrity(source_path)

        if db_path.exists():
            shutil.copy2(str(db_path), str(db_path.with_suffix(".db.pre_restore")))

        source = sqlite3.connect(str(source_path))
        dest = sqlite3.connect(str(db_path))
        try:
            source.backup(dest)
        finally:
            dest.close()
            source.close()
    finally:
        if decrypted is not None:
            decrypted.unlink(missing_ok=True)


# ---------------------------------------------------------------------------
# One entry point for "back up now"
# ---------------------------------------------------------------------------


@dataclass
class BackupReport:
    snapshot: Path | None = None  # local snapshot made by this run, if any
    rotated: int = 0
    offsite: "SyncReport | None" = None
    offsite_error: str = ""


def run_backup(
    config: "AppConfig", *, force: bool = False, accept_smaller: bool = False
) -> BackupReport:
    """Snapshot the database if due, then refresh the off-site copy if one is set.

    ``force`` takes the snapshots even when nothing changed. A failing off-site
    copy does not undo the local snapshot: it is reported in ``offsite_error``.
    """
    from meeting_minutes.config import EncryptionKeyError, resolve_db_path

    try:
        key = config.security.active_encryption_key()
    except EncryptionKeyError as exc:
        raise BackupError(f"No backup was made. {exc}") from exc

    db_path = resolve_db_path(config.storage.sqlite_path)
    if not db_path.exists():
        raise BackupError(f"Database not found: {db_path}")

    report = BackupReport()
    backup_dir = Path(config.backup.backup_dir).expanduser()
    if force or snapshot_due(db_path, backup_dir, config.backup.interval_hours):
        report.snapshot = backup_database(db_path, backup_dir, encryption_key=key)
        report.rotated = rotate_backups(backup_dir)

    if (config.backup.offsite_dir or "").strip():
        from meeting_minutes import offsite_backup

        try:
            report.offsite = offsite_backup.sync(
                config, force_snapshot=force, accept_smaller=accept_smaller
            )
        except (BackupError, OSError) as exc:
            report.offsite_error = str(exc)
    return report


async def backup_loop(
    load_config: Callable[[], "AppConfig"],
    is_busy: Callable[[], bool] = lambda: False,
    check_seconds: float = 900.0,
) -> None:
    """Keep the backups current while the server runs.

    Without this a backup only happens when a meeting finishes processing, so
    edits made in the UI in between (reviewed action items, renamed speakers)
    would not be covered. Cheap when nothing changed.
    """
    import asyncio

    while True:
        await asyncio.sleep(check_seconds)
        try:
            config = load_config()
            if not config.backup.enabled or is_busy():
                continue
            report = await asyncio.to_thread(run_backup, config)
            if report.offsite_error:
                logger.warning("Off-site backup failed: %s", report.offsite_error)
            elif report.offsite and report.offsite.warning:
                logger.warning("Off-site backup: %s", report.offsite.warning)
        except Exception:  # noqa: BLE001 - the loop must survive a bad run
            logger.exception("Scheduled backup failed")
