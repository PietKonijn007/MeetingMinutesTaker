"""Keep the Mac from idle-sleeping while a meeting is processed.

Closing the lid still sleeps the machine; the pipeline supervisor resumes the
work afterwards. A no-op on other platforms.
"""

from __future__ import annotations

import logging
import os
import subprocess
import sys
from contextlib import contextmanager

logger = logging.getLogger("meeting_minutes.pipeline")


@contextmanager
def keep_awake(enabled: bool = True):
    proc = None
    if enabled and sys.platform == "darwin":
        try:
            # -i: no idle sleep (the display may still turn off).
            # -w: ends with this process, even if it is killed.
            proc = subprocess.Popen(
                ["/usr/bin/caffeinate", "-i", "-w", str(os.getpid())],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except OSError as exc:
            logger.warning("Could not prevent sleep during processing: %s", exc)
    try:
        yield
    finally:
        if proc is not None:
            proc.terminate()
            proc.wait()
