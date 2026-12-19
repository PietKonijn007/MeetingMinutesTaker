"""Subprocess for test_pipeline_recovery: a server-like process whose stages
are fakes that log each run. Args: work dir, stage to hang in ("" = none)."""

import asyncio
import json
import sys
from pathlib import Path

from meeting_minutes.config import AppConfig
from meeting_minutes.pipeline import PipelineOrchestrator
from meeting_minutes.pipeline_jobs import get_job
from meeting_minutes.pipeline_supervisor import PipelineSupervisor
from meeting_minutes.system3.db import get_session_factory

work, hang_in = Path(sys.argv[1]), sys.argv[2]
config = AppConfig(data_dir=str(work))
config.storage.sqlite_path = str(work / "m.db")
config.backup.enabled = False
config.notifications.enabled = False


def log(stage):
    with open(work / "log.txt", "a") as f:
        f.write(stage + "\n")


async def fake(stage):
    log(f"start {stage}")
    if stage == hang_in:
        await asyncio.sleep(60)
    log(f"done {stage}")
    return work / stage


async def run(meeting_id, from_stage, first_run, cfg):
    o = PipelineOrchestrator(cfg)
    o.run_transcription = lambda mid: fake("transcribe")
    o.run_generation = lambda mid: fake("generate")
    o.run_ingestion = lambda mid: fake("ingest")
    o._embed_meeting = lambda mid: None
    o._export_to_obsidian_from_file = lambda mid: None
    if first_run:
        await o.run_full_pipeline(meeting_id)
    else:
        await o.resume_from(meeting_id, from_stage)


async def main():
    factory = get_session_factory(f"sqlite:///{work / 'm.db'}")
    sup = PipelineSupervisor(factory, lambda: config, run, poll_seconds=0.1)
    sup.start()
    for _ in range(200):
        await asyncio.sleep(0.1)
        with factory() as s:
            if get_job(s, "m1").status == "succeeded":
                print(json.dumps({"ok": True}))
                break
    await sup.stop()


asyncio.run(main())
