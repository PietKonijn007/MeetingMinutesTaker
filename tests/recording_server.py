"""The real API server with a fake microphone and pipeline. Args: port."""

import sys
import threading
import time
import types

import numpy as np


class InputStream:
    def __init__(self, samplerate, channels, callback, **kwargs):
        self._run = True

        def feed():
            tone = 0.3 * np.sin(np.arange(1600) * 0.2).astype("float32").reshape(-1, 1)
            while self._run:
                callback(np.repeat(tone, channels, axis=1), 1600, None, None)
                time.sleep(0.01)  # ten times real time

        self._thread = threading.Thread(target=feed, daemon=True)

    def start(self):
        self._thread.start()

    def stop(self):
        self._run = False
        self._thread.join()

    def close(self):
        pass


device = {"name": "fake", "default_samplerate": 16000, "max_input_channels": 1, "max_output_channels": 0}
sys.modules["sounddevice"] = types.SimpleNamespace(
    InputStream=InputStream, query_devices=lambda *a, **k: device
)

from meeting_minutes.api.routes import recording  # noqa: E402


async def fake_pipeline(meeting_id, from_stage, first_run, config):
    with open("processed.txt", "a") as f:
        f.write(meeting_id + "\n")


recording.run_pipeline_job = fake_pipeline

import uvicorn  # noqa: E402

uvicorn.run("meeting_minutes.api.main:app", port=int(sys.argv[1]), log_level="warning")
