"""Only files of the built web app are served to the browser."""

from __future__ import annotations

from pathlib import Path

import pytest

from meeting_minutes.api.static_files import resolve_static_file


@pytest.fixture
def web_root(tmp_path: Path) -> Path:
    root = tmp_path / "build"
    (root / "_app").mkdir(parents=True)
    (root / "index.html").write_text("<html></html>")
    (root / "robots.txt").write_text("User-agent: *")
    (root / "_app" / "start.js").write_text("// js")
    (tmp_path / "secret.txt").write_text("outside the web root")
    return root


def test_file_in_the_build_is_found(web_root):
    assert resolve_static_file(web_root, "robots.txt") == (web_root / "robots.txt").resolve()
    assert resolve_static_file(web_root, "_app/start.js") == (web_root / "_app" / "start.js").resolve()


def test_absolute_path_does_not_replace_the_root(web_root, tmp_path):
    """The URL ``//<path>`` arrives here as an absolute path."""
    assert resolve_static_file(web_root, str(tmp_path / "secret.txt")) is None
    assert resolve_static_file(web_root, "/etc/hosts") is None


@pytest.mark.parametrize("url_path", ["../secret.txt", "_app/../../secret.txt", "./../secret.txt"])
def test_parent_directories_are_out_of_reach(web_root, url_path):
    assert resolve_static_file(web_root, url_path) is None


def test_symlink_out_of_the_build_is_not_followed(web_root, tmp_path):
    (web_root / "link.txt").symlink_to(tmp_path / "secret.txt")
    assert resolve_static_file(web_root, "link.txt") is None


@pytest.mark.parametrize("url_path", ["", "_app", "missing.txt", "meeting/123", "bad\x00name"])
def test_anything_else_is_not_a_file(web_root, url_path):
    assert resolve_static_file(web_root, url_path) is None
