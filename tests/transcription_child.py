"""Real transcription child process with a fake speech engine.

Argument = behaviour: ok | hang | hang-diarize | crash | missing-key."""

import os
import signal
import sys
import time

from meeting_minutes import transcription_process
from meeting_minutes.models import TranscriptionResult, TranscriptSegment
from meeting_minutes.system1 import diarize, transcribe

mode = sys.argv[1]


class FakeEngine:
    progress_callback = None

    def transcribe(self, path, language=None):
        with open(path.with_suffix(".pid"), "a") as f:
            f.write(f"{os.getpid()}\n")
        print("library noise on stdout")
        os.system("echo native noise on stdout")
        self.progress_callback(30.0, 60.0)
        if mode == "hang":
            time.sleep(60)
        if mode == "crash":
            # Die abruptly like a native crash would. SIGKILL rather than
            # os.abort(): an abort makes macOS write a crash report and show
            # a "Python quit unexpectedly" dialog on every test run.
            os.kill(os.getpid(), signal.SIGKILL)
        if mode == "missing-key":
            raise PermissionError("model is gated")
        return TranscriptionResult(
            meeting_id="", full_text="Hello there.", language="en",
            segments=[TranscriptSegment(id=0, start=0, end=60, text="Hello there.", words=[])],
            transcription_engine="fake", transcription_model="fake", processing_time_seconds=1,
        )


class HangingDiarizer:
    def __init__(self, config):
        pass

    def diarize(self, *args, **kwargs):
        time.sleep(60)


transcribe.get_transcription_engine = lambda config: FakeEngine()
if mode == "hang-diarize":
    diarize.DiarizationEngine = HangingDiarizer
transcription_process._main()
