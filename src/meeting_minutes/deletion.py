"""Delete a meeting everywhere: database, files, Obsidian note, off-site copy.

The web UI and ``mm delete`` both use :func:`delete_meeting`, so neither can
leave something behind that the other removes. Database backups made before the
deletion still contain the meeting until they rotate out.
"""

from __future__ import annotations

import json
import os
import shutil
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from meeting_minutes.config import AppConfig, resolve_db_path
from meeting_minutes.logging import get_logger

logger = get_logger("deletion")

# Everything under data_dir that is kept per meeting. Exports are left alone:
# the user made those, and their names don't say which meeting they are from.
MEETING_FOLDERS = (
    "recordings",
    "transcripts",  # including transcripts/backup
    "minutes",
    "notes",
    "external_notes",
    "attachments",
)


class MeetingDeletedError(RuntimeError):
    """The meeting was deleted while it was being processed."""


@dataclass
class DeletionReport:
    removed: list[str] = field(default_factory=list)
    failed: list[str] = field(default_factory=list)

    def remove(self, path: Path) -> None:
        try:
            path.unlink()
        except FileNotFoundError:
            pass
        except OSError as exc:
            logger.warning("Could not delete %s: %s", path, exc)
            self.failed.append(str(path))
        else:
            self.removed.append(str(path))


def belongs_to(name: str, meeting_id: str) -> bool:
    """True for ``<id>``, ``<id>.json``, ``<id>_autosave.flac``, ``.<id>.flac.tmp``."""
    name = name.removeprefix(".")
    return name == meeting_id or name.startswith((meeting_id + ".", meeting_id + "_"))


def meeting_files(data_dir: Path, meeting_id: str) -> Iterator[Path]:
    """Every file under ``data_dir`` that belongs to the meeting."""
    for folder in MEETING_FOLDERS:
        root = data_dir / folder
        for dirpath, _, filenames in os.walk(root):
            inside = meeting_id in Path(dirpath).relative_to(root).parts
            for name in filenames:
                if inside or belongs_to(name, meeting_id):
                    yield Path(dirpath) / name


def _remove_files(data_dir: Path, meeting_id: str, report: DeletionReport) -> None:
    for path in list(meeting_files(data_dir, meeting_id)):
        report.remove(path)
    # Only empty folders are left, unless a file could not be deleted.
    shutil.rmtree(data_dir / "attachments" / meeting_id, ignore_errors=True)


def delete_meeting(
    config: AppConfig, session: Session, meeting_id: str
) -> DeletionReport | None:
    """Delete a meeting and all its data. None when there is no such meeting."""
    from meeting_minutes.system3.db import MeetingORM
    from meeting_minutes.system3.storage import StorageEngine

    if session.get(MeetingORM, meeting_id) is None:
        return None

    data_dir = Path(config.data_dir).expanduser()
    # Before the minutes are gone: an old note is only found by its title.
    notes = _obsidian_notes(config, data_dir, meeting_id)
    briefs = _forget_briefs(session, meeting_id)

    # Also saves the removal of the briefs. If it fails, no file is touched.
    if not StorageEngine(session).delete_meeting(meeting_id):
        return None

    report = DeletionReport()
    _remove_files(data_dir, meeting_id, report)
    for path in [*briefs, *notes]:
        report.remove(path)

    try:
        from meeting_minutes.offsite_backup import forget_meeting

        forget_meeting(config, meeting_id)
    except Exception as exc:  # noqa: BLE001 - the local delete already happened
        logger.warning("Could not remove the off-site copy of %s: %s", meeting_id, exc)
        report.failed.append(f"off-site copy: {exc}")

    logger.info("Deleted meeting %s and %d files", meeting_id, len(report.removed))
    return report


def _forget_briefs(session: Session, meeting_id: str) -> list[Path]:
    """Drop saved briefings that quote the meeting. Returns their files.

    A briefing is a cache: it is made again, without this meeting, on request.
    """
    from meeting_minutes.system3.db import MeetingBriefORM

    paths: list[Path] = []
    for row in session.query(MeetingBriefORM).filter(
        MeetingBriefORM.source_meeting_ids.contains(meeting_id, autoescape=True)
    ):
        if meeting_id not in json.loads(row.source_meeting_ids):
            continue
        session.query(MeetingBriefORM).filter_by(superseded_by=row.id).update(
            {"superseded_by": None}
        )
        session.delete(row)
        paths += [Path(row.markdown_path), Path(row.json_path)]
    return paths


def _obsidian_notes(config: AppConfig, data_dir: Path, meeting_id: str) -> list[Path]:
    """The meeting's notes in the vault, also when exporting is now off."""
    if not config.obsidian.vault_path:
        return []
    from meeting_minutes.obsidian import NOTES_FOLDER, note_meeting_id, note_path

    vault = Path(config.obsidian.vault_path).expanduser()
    # By the ID inside the note: the title may have changed, may be the same
    # as another meeting's, and can't be read from encrypted minutes.
    found = [
        path for path in (vault / NOTES_FOLDER).rglob("*.md")
        if note_meeting_id(path) == meeting_id
    ]
    if found:
        return found

    from meeting_minutes.encryption import decrypt_file_text

    try:
        text = decrypt_file_text(
            data_dir / "minutes" / f"{meeting_id}.json", config.security.encryption_key
        )
        metadata = json.loads(text)["metadata"]
        date = datetime.fromisoformat(metadata["date"].split("T")[0])
        path = note_path(vault, metadata["title"], date)
    except Exception:  # noqa: BLE001 - no readable minutes, so no title to look for
        return []
    # A note that names another meeting is not ours.
    return [path] if path.is_file() and note_meeting_id(path) is None else []


class MeetingWatch:
    """Notices that a meeting is deleted while a job is working on it.

    Only counts as deleted when the meeting existed at the start: the pipeline
    also handles recordings that are not in the database yet.
    """

    def __init__(self, config: AppConfig, meeting_id: str) -> None:
        self._config = config
        self._meeting_id = meeting_id
        self._started = time.time()
        self._existed = self._exists(if_unknown=False)

    def _exists(self, if_unknown: bool) -> bool:
        from meeting_minutes.system3.db import MeetingORM, get_session_factory

        db_path = resolve_db_path(self._config.storage.sqlite_path)
        if not db_path.exists():
            return if_unknown
        try:
            with get_session_factory(f"sqlite:///{db_path}")() as session:
                return session.get(MeetingORM, self._meeting_id) is not None
        except SQLAlchemyError as exc:
            logger.warning("Could not look up meeting %s: %s", self._meeting_id, exc)
            return if_unknown

    def deleted(self) -> bool:
        return self._existed and not self._exists(if_unknown=True)

    def check(self) -> None:
        """Clean up and raise when the meeting is gone, so it is not saved again."""
        if self.clean_up():
            raise MeetingDeletedError(f"Meeting {self._meeting_id} was deleted")

    def clean_up(self) -> bool:
        """Remove what the job wrote after the deletion. True when deleted.

        Older files are kept: if there are any, the meeting is missing for
        another reason, such as a restored database backup.
        """
        if not self.deleted():
            return False
        data_dir = Path(self._config.data_dir).expanduser()
        report = DeletionReport()
        for path in list(meeting_files(data_dir, self._meeting_id)):
            try:
                if path.stat().st_mtime >= self._started - 1:
                    report.remove(path)
            except FileNotFoundError:
                pass
        logger.info("Meeting %s was deleted while being processed", self._meeting_id)
        return True
