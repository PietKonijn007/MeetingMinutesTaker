"""The stderr filter must not swallow what is written just before exit."""

from __future__ import annotations

import subprocess
import sys


def test_error_written_right_before_exit_is_shown():
    code = (
        "import sys, meeting_minutes\n"
        "sys.stderr.write('Off-site backup failed: folder missing\\n')\n"
        "raise SystemExit(1)\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, timeout=60
    )
    assert result.returncode == 1
    assert "Off-site backup failed: folder missing" in result.stderr
