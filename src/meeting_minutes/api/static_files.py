"""Find a file of the built web app for a requested URL path."""

from __future__ import annotations

from pathlib import Path


def resolve_static_file(root: Path, url_path: str) -> Path | None:
    """The file under ``root`` that ``url_path`` names, or None.

    Joining the two is not enough to stay inside ``root``: a path that starts
    with a slash (the URL ``//etc/hosts``) replaces ``root`` altogether, and
    ``..`` or a symlink can climb out of it. So the result is resolved first
    and must still lie under ``root``.
    """
    root = root.resolve()
    try:
        candidate = (root / url_path).resolve()
    except (OSError, ValueError):  # e.g. a NUL byte in the path
        return None
    if candidate.is_relative_to(root) and candidate.is_file():
        return candidate
    return None
