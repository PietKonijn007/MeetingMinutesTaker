"""Pipeline orchestrator — coordinates Systems 1, 2, and 3."""

from __future__ import annotations

import asyncio
import os
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

from meeting_minutes.config import AppConfig, resolve_db_path
from meeting_minutes.deletion import MeetingWatch
from meeting_minutes.logging import get_logger
from meeting_minutes.pipeline_state import (
    Stage,
    Status,
    get_stages,
    mark_failed,
    mark_running,
    mark_succeeded,
    next_stage as _state_next_stage,
)
from meeting_minutes.transcription_process import TranscriptionStalledError

_IDENTIFYING_SPEAKERS = "identifying speakers"


def resolve_user_name(config: AppConfig) -> str:
    """Resolve the effective user name: DB person lookup → config fallback."""
    if config.user.person_id:
        try:
            from meeting_minutes.system3.db import PersonORM, get_session_factory

            db_path = resolve_db_path(config.storage.sqlite_path)
            if db_path.exists():
                sf = get_session_factory(f"sqlite:///{db_path}")
                session = sf()
                try:
                    person = session.get(PersonORM, config.user.person_id)
                    if person:
                        return person.name
                finally:
                    session.close()
        except Exception:
            pass
    return config.user.name


def _console(msg: str, style: str = "") -> None:
    """Print a formatted status line to console."""
    try:
        from rich.console import Console
        _c = Console(stderr=True)
        _c.print(msg, style=style, highlight=False)
    except ImportError:
        print(msg)


CUSTOM_MODELS_PATH = Path(__file__).parent.parent.parent / "config" / "custom_models.json"

# Built-in models that don't need to be tracked as custom
_BUILTIN_MODELS: dict[str, set[str]] = {
    "anthropic": {"claude-opus-4-6", "claude-sonnet-4-6", "claude-haiku-4-5-20251001"},
    "openai": {"gpt-4o", "gpt-4o-mini"},
    "openrouter": {
        "anthropic/claude-sonnet-4", "anthropic/claude-haiku-4",
        "google/gemini-2.5-pro-preview", "google/gemini-2.5-flash-preview",
        "openai/gpt-4o", "openai/gpt-4o-mini",
        "meta-llama/llama-4-maverick", "deepseek/deepseek-r1",
        "mistralai/mistral-medium-3",
    },
    "ollama": set(),
    "openai_compatible": set(),
}


def _record_successful_model(provider: str, model: str) -> None:
    """Record a successfully used model to config/custom_models.json if it's not built-in."""
    import json as _json

    if model in _BUILTIN_MODELS.get(provider, set()):
        return

    try:
        data: dict[str, list[str]] = {}
        if CUSTOM_MODELS_PATH.exists():
            data = _json.loads(CUSTOM_MODELS_PATH.read_text())

        provider_models = data.setdefault(provider, [])
        if model not in provider_models:
            provider_models.append(model)
            CUSTOM_MODELS_PATH.parent.mkdir(parents=True, exist_ok=True)
            CUSTOM_MODELS_PATH.write_text(_json.dumps(data, indent=2) + "\n")
    except Exception:
        pass  # Non-critical — don't break pipeline for model tracking


def _clock(seconds: float) -> str:
    minutes, secs = divmod(int(seconds), 60)
    return f"{minutes}:{secs:02d}"


def _audio_seconds(path: Path) -> float:
    try:
        import soundfile as sf

        return float(sf.info(str(path)).duration)
    except Exception:  # noqa: BLE001 - only used to size a timeout
        return 0.0


class PipelineOrchestrator:
    """Coordinate recording → transcription → generation → ingestion."""

    def __init__(self, config: AppConfig) -> None:
        self._config = config
        self._logger = get_logger("pipeline")
        self._data_dir = Path(config.data_dir).expanduser()
        self._recordings_dir = self._data_dir / "recordings"
        self._transcripts_dir = self._data_dir / "transcripts"
        self._minutes_dir = self._data_dir / "minutes"
        self._failed_stage = "pipeline"
        # Set in the transcription child process to send progress to the parent.
        self.progress_sink = None
        self._lease = None  # JobLease while this orchestrator runs a pipeline

    # -----------------------------------------------------------------------
    # Pipeline state helpers (PIP-1)
    # -----------------------------------------------------------------------

    def _state_session(self):
        """Open a short-lived SQLAlchemy session for pipeline_stages writes."""
        from meeting_minutes.system3.db import get_session_factory

        db_path = resolve_db_path(self._config.storage.sqlite_path)
        db_path.parent.mkdir(parents=True, exist_ok=True)
        session_factory = get_session_factory(f"sqlite:///{db_path}")
        return session_factory()

    def _stage_states(self, meeting_id: str):
        session = self._state_session()
        try:
            return get_stages(session, meeting_id)
        finally:
            session.close()

    @contextmanager
    def _job_lease(self, meeting_id: str):
        """Hold the exclusive right to process ``meeting_id`` and record the
        outcome: done, retry later, or failed for good (which notifies)."""
        from meeting_minutes.keep_awake import keep_awake
        from meeting_minutes.pipeline_jobs import JobLease, JobStatus
        from meeting_minutes.system3.db import get_session_factory

        db_path = resolve_db_path(self._config.storage.sqlite_path)
        db_path.parent.mkdir(parents=True, exist_ok=True)
        lease = JobLease(
            get_session_factory(f"sqlite:///{db_path}"),
            meeting_id,
            self._config.pipeline.retry_delays_minutes,
        )
        lease.acquire()
        self._lease = lease
        watch = MeetingWatch(self._config, meeting_id)
        try:
            with keep_awake(self._config.pipeline.prevent_sleep):
                yield
        except Exception as exc:
            status = lease.finish(exc)
            if status == JobStatus.RETRY_WAIT:
                self._logger.warning("Meeting %s will be retried: %s", meeting_id, exc)
            elif status == JobStatus.FAILED:
                self._notify_failed(meeting_id, self._failed_stage, str(exc))
            raise
        except BaseException:
            # Shutdown or Ctrl-C: leave the work for the next run.
            lease.release()
            raise
        else:
            lease.finish()
        finally:
            lease.stop()
            self._lease = None
            watch.clean_up()

    def _report_progress(self, note: str, stall_after_seconds: float | None = None) -> None:
        from meeting_minutes.pipeline_jobs import DEFAULT_STALL_SECONDS

        limit = stall_after_seconds or DEFAULT_STALL_SECONDS
        if self.progress_sink is not None:
            self.progress_sink(note, limit)
        elif self._lease is not None:
            self._lease.report_progress(note, int(limit))

    # -----------------------------------------------------------------------
    # SPK-1: speaker identity
    # -----------------------------------------------------------------------

    def _name_speakers(self, meeting_id: str, diarization_result) -> tuple[dict[str, str], set[str]]:
        """Apply the names the user gave while recording (see ``speaker_taps``)."""
        from meeting_minutes.language import read_sidecar
        from meeting_minutes.system1.speaker_taps import name_speakers

        return name_speakers(diarization_result, read_sidecar(self._data_dir, meeting_id))

    def _spk1_process(
        self, *, meeting_id: str, voices: list, sure: set[str] = frozenset(),
    ) -> dict[str, dict]:
        """Match a meeting's voices against the people whose voice is known.

        Returns a ``{label: suggestion_dict}`` map suitable for the transcript
        writer. ``voices`` comes from ``speaker_identity.meeting_voices``; it
        is empty when diarization produced no embeddings. The voices in ``sure``
        were clearly pointed out by the user, so they are learned right away.
        """
        from meeting_minutes.system1 import speaker_identity as si
        from meeting_minutes.system3.db import get_session_factory

        if not voices:
            return {}

        db_path = resolve_db_path(self._config.storage.sqlite_path)
        db_path.parent.mkdir(parents=True, exist_ok=True)
        session_factory = get_session_factory(f"sqlite:///{db_path}")
        session = session_factory()

        suggestions_by_label: dict[str, dict] = {}
        try:
            eligible = {v.cluster_id: si.voice_vector(v) for v in voices}
            label_of = {v.cluster_id: v.label for v in voices}
            matches = si.match_clusters(session, eligible)

            for cluster_id, vec in eligible.items():
                match = matches.get(cluster_id)
                if match and match.person_id is not None:
                    # Persist an *unconfirmed* sample under the suggested
                    # person; naming the speaker confirms it.
                    try:
                        si.write_sample(
                            session,
                            person_id=match.person_id,
                            meeting_id=meeting_id,
                            cluster_id=cluster_id,
                            embedding=vec,
                            confirmed=False,
                        )
                    except Exception as w_exc:
                        self._logger.warning(
                            "Could not write unconfirmed sample for cluster %s: %s",
                            cluster_id, w_exc,
                        )

                if match is not None:
                    suggestions_by_label[label_of[cluster_id]] = {
                        "suggested_person_id": match.person_id,
                        "suggested_name": match.person_name,
                        "suggestion_score": round(match.score, 4),
                        "suggestion_tier": match.tier,
                    }

            for voice in voices:
                if voice.cluster_id in sure:
                    person_id, _ = si.find_or_create_person(session, voice.label)
                    si.learn_voice(session, meeting_id, voice, person_id)

            if suggestions_by_label:
                n_high = sum(1 for s in suggestions_by_label.values() if s["suggestion_tier"] == "high")
                n_med = sum(1 for s in suggestions_by_label.values() if s["suggestion_tier"] == "medium")
                if n_high or n_med:
                    _console(
                        f"  ✓ Speaker suggestions: {n_high} high-confidence, {n_med} medium-confidence",
                        "green",
                    )
        finally:
            session.close()

        return suggestions_by_label

    @contextmanager
    def _track_stage(self, meeting_id: str, stage: Stage):
        """Wrap a stage: mark running, mark succeeded on clean return, mark
        failed on exception (and re-raise).

        Caller can set ``ctx.artifact_path`` on the yielded object to store
        the artifact path on the succeeded row.
        """

        class _Ctx:
            artifact_path: str | None = None

        ctx = _Ctx()
        if self._lease is not None:
            self._lease.ensure_owned()
            self._report_progress(stage.value)
        session = self._state_session()
        try:
            mark_running(session, meeting_id, stage)
        finally:
            session.close()

        try:
            yield ctx
        except Exception as exc:
            session = self._state_session()
            try:
                mark_failed(session, meeting_id, stage, str(exc))
            finally:
                session.close()
            # The lease decides whether this is retried or reported to the user.
            self._failed_stage = stage.value
            raise
        else:
            session = self._state_session()
            try:
                mark_succeeded(session, meeting_id, stage, artifact_path=ctx.artifact_path)
            finally:
                session.close()

    # -----------------------------------------------------------------------
    # NOT-1: desktop notification helpers
    # -----------------------------------------------------------------------

    def _meeting_summary_for_notification(self, meeting_id: str) -> tuple[str, str | None, int | None]:
        """Return ``(title, duration, open_action_count)`` for a meeting, best-effort.

        All values degrade to short placeholders if the DB row is missing.
        """
        from meeting_minutes.system3.db import ActionItemORM, MeetingORM, get_session_factory

        db_path = resolve_db_path(self._config.storage.sqlite_path)
        session_factory = get_session_factory(f"sqlite:///{db_path}")
        session = session_factory()
        try:
            m = session.get(MeetingORM, meeting_id)
            if m is None:
                return (f"Meeting {meeting_id[:8]}", None, None)
            action_count = (
                session.query(ActionItemORM)
                .filter(ActionItemORM.meeting_id == meeting_id)
                .count()
            )
            return (m.title or f"Meeting {meeting_id[:8]}", m.duration, action_count)
        finally:
            session.close()

    def _notify_complete(self, meeting_id: str) -> None:
        """Fire a pipeline-complete desktop notification. Never raises."""
        try:
            from meeting_minutes.notifications import notify_pipeline_complete

            title, duration, action_count = self._meeting_summary_for_notification(meeting_id)
            notify_pipeline_complete(
                meeting_id,
                title,
                duration=duration,
                action_count=action_count,
                config=self._config.notifications,
            )
        except Exception as exc:  # pragma: no cover - defensive
            self._logger.debug("Completion notification failed: %s", exc)

    def _notify_failed(self, meeting_id: str, stage: str, error: str) -> None:
        """Fire a pipeline-failed desktop notification. Never raises."""
        try:
            from meeting_minutes.notifications import notify_pipeline_failed

            # The meeting may not yet exist in the DB (e.g. ingest failed
            # on the first run), so fall back to the id short form.
            try:
                title, _, _ = self._meeting_summary_for_notification(meeting_id)
            except Exception:
                title = f"Meeting {meeting_id[:8]}"
            notify_pipeline_failed(
                meeting_id,
                title,
                stage=stage,
                error=error,
                config=self._config.notifications,
            )
        except Exception as exc:  # pragma: no cover - defensive
            self._logger.debug("Failure notification failed: %s", exc)

    # -----------------------------------------------------------------------
    # Retry helper
    # -----------------------------------------------------------------------

    async def _retry_async(self, func, *args, max_retries=2, base_delay=5, step_name=""):
        """Retry an async function with exponential backoff."""
        for attempt in range(max_retries + 1):
            try:
                return await func(*args)
            except (PermissionError, ImportError, TranscriptionStalledError) as exc:
                self._logger.error("Step '%s' failed (non-retryable): %s", step_name, exc)
                raise
            except RuntimeError as exc:
                if "ermission" in str(exc):
                    self._logger.error("Step '%s' failed (non-retryable): %s", step_name, exc)
                    raise
                if attempt < max_retries:
                    delay = base_delay * (2 ** attempt)
                    self._logger.warning("Step '%s' failed (attempt %d/%d): %s — retrying in %ds",
                                         step_name, attempt + 1, max_retries + 1, exc, delay)
                    _console(f"  ⚠ {step_name} failed (attempt {attempt + 1}): {exc} — retrying in {delay}s", "yellow")
                    await asyncio.sleep(delay)
                else:
                    self._logger.error("Step '%s' failed after %d attempts: %s", step_name, max_retries + 1, exc)
                    raise
            except Exception as exc:
                if attempt < max_retries:
                    delay = base_delay * (2 ** attempt)
                    self._logger.warning("Step '%s' failed (attempt %d/%d): %s — retrying in %ds",
                                         step_name, attempt + 1, max_retries + 1, exc, delay)
                    _console(f"  ⚠ {step_name} failed (attempt {attempt + 1}): {exc} — retrying in {delay}s", "yellow")
                    await asyncio.sleep(delay)
                else:
                    self._logger.error("Step '%s' failed after %d attempts: %s", step_name, max_retries + 1, exc)
                    raise

    # -----------------------------------------------------------------------
    # Public API
    # -----------------------------------------------------------------------

    async def run_full_pipeline(self, meeting_id: str | None = None) -> str:
        """Run the full pipeline: record → transcribe → generate → ingest."""
        if meeting_id is None:
            meeting_id = str(uuid.uuid4())

        with self._job_lease(meeting_id):
            return await self._run_full_pipeline(meeting_id)

    async def _run_full_pipeline(self, meeting_id: str) -> str:
        pipeline_start = time.time()
        self._logger.info("Pipeline start — meeting %s", meeting_id)
        _console(f"\n{'='*60}", "bold")
        _console(f"  PIPELINE START — Meeting {meeting_id[:12]}...", "bold green")
        _console(f"{'='*60}\n")

        _console("[1/3] Transcription...", "bold cyan")
        self._logger.info("[1/3] Transcription for %s", meeting_id)
        with self._track_stage(meeting_id, Stage.TRANSCRIBE) as ctx:
            transcript_path = await self._retry_async(
                self.run_transcription, meeting_id,
                max_retries=2, base_delay=5, step_name="Transcription",
            )
            ctx.artifact_path = str(transcript_path)
        # Diarization runs inside run_transcription; record its state here.
        with self._track_stage(meeting_id, Stage.DIARIZE) as ctx:
            ctx.artifact_path = str(transcript_path)

        _console("\n[2/3] Minutes generation...", "bold cyan")
        self._logger.info("[2/3] Minutes generation for %s", meeting_id)
        with self._track_stage(meeting_id, Stage.GENERATE) as ctx:
            minutes_path = await self._retry_async(
                self.run_generation, meeting_id,
                max_retries=3, base_delay=3, step_name="Generation",
            )
            ctx.artifact_path = str(minutes_path)

        _console("\n[3/3] Database ingestion...", "bold cyan")
        self._logger.info("[3/3] Database ingestion for %s", meeting_id)
        with self._track_stage(meeting_id, Stage.INGEST):
            await self._retry_async(
                self.run_ingestion, meeting_id,
                max_retries=1, base_delay=2, step_name="Ingestion",
            )

        # REC-1: best-effort recurring-meeting detection. Same pattern as
        # SPK-1 — failures must not break the pipeline.
        try:
            self._detect_series()
        except Exception as exc:
            self._logger.warning("REC-1 series detection failed: %s", exc)

        # Embed for semantic search (best-effort, non-blocking).
        _console("  Indexing for semantic search...", "dim")
        try:
            with self._track_stage(meeting_id, Stage.EMBED):
                await asyncio.get_event_loop().run_in_executor(
                    None, self._embed_meeting, meeting_id
                )
        except Exception as exc:
            self._logger.warning("Embedding failed for %s: %s — semantic search may be incomplete", meeting_id, exc)
            _console(f"  ⚠ Embedding failed: {exc}", "yellow")

        # Post-processing: backup and Obsidian export.
        await asyncio.get_running_loop().run_in_executor(None, self._maybe_backup)
        try:
            with self._track_stage(meeting_id, Stage.EXPORT):
                self._export_to_obsidian_from_file(meeting_id)
        except Exception as exc:
            self._logger.warning("Obsidian export failed for %s: %s", meeting_id, exc)

        # Retention cleanup
        from meeting_minutes.retention import enforce_retention
        enforce_retention(self._config)

        elapsed = time.time() - pipeline_start
        self._logger.info("Pipeline complete — %s — %.1fs total", meeting_id, elapsed)
        _console(f"\n{'='*60}", "bold")
        _console(f"  PIPELINE COMPLETE — {elapsed:.1f}s total", "bold green")
        _console(f"  Meeting ID: {meeting_id}", "dim")
        _console(f"{'='*60}\n")

        # NOT-1: fire a "meeting ready" desktop notification. Defensive —
        # notifications must never break the pipeline.
        self._notify_complete(meeting_id)

        return meeting_id

    async def run_transcription(
        self,
        meeting_id: str,
        language: str | None = None,
        model: str | None = None,
    ) -> Path:
        """Run System 1: transcribe audio → produce transcript JSON.

        Language precedence: ``language`` argument > the language chosen for
        this meeting (notes sidecar, set when recording started) > the global
        ``transcription.language`` config. ``model`` overrides the configured
        Whisper model for this run only.

        Normally runs in a child process (``pipeline.isolate_transcription``).
        """
        # Before the work, not after it: without a key nothing may be written.
        self._config.security.active_encryption_key()
        transcript_path = self._transcripts_dir / f"{meeting_id}.json"
        if transcript_path.exists() or not self._config.pipeline.isolate_transcription:
            return await self.transcribe_here(meeting_id, language, model)

        from meeting_minutes import transcription_process

        def on_progress(note: str, limit: float) -> None:
            # The child is stopped at ``limit``; leave room for that before the
            # supervisor calls the job stuck.
            self._report_progress(note, limit + 300)

        try:
            return await transcription_process.run(
                self._config, meeting_id, language, model, on_progress
            )
        except TranscriptionStalledError as exc:
            if exc.note != _IDENTIFYING_SPEAKERS:
                raise
            # As when diarization fails: minutes without speaker names beat no
            # minutes. ``mm rediarize`` can add them later.
            self._logger.warning("%s — transcribing again without speakers", exc)
            _console("  ⚠ Speaker identification hung — continuing without", "yellow")
            config = self._config.model_copy(deep=True)
            config.diarization.enabled = False
            return await transcription_process.run(
                config, meeting_id, language, model, on_progress
            )

    async def transcribe_here(
        self, meeting_id: str, language: str | None = None, model: str | None = None
    ) -> Path:
        """Transcribe and diarize in this process. See ``run_transcription``."""
        from meeting_minutes.language import (
            LOW_CONFIDENCE_THRESHOLD,
            effective_language,
            resolve_model,
        )
        from meeting_minutes.system1.output import TranscriptJSONWriter
        from meeting_minutes.system1.transcribe import get_transcription_engine
        from meeting_minutes.system1.diarize import DiarizationEngine

        self._transcripts_dir.mkdir(parents=True, exist_ok=True)

        # Check if transcript already exists
        transcript_path = self._transcripts_dir / f"{meeting_id}.json"
        if transcript_path.exists():
            _console(f"  ✓ Transcript already exists: {transcript_path.name}", "dim")
            return transcript_path

        # Look for audio file
        audio_path = self._recordings_dir / f"{meeting_id}.flac"
        if not audio_path.exists():
            for ext in (".wav", ".mp3", ".m4a", ".ogg"):
                candidate = self._recordings_dir / f"{meeting_id}{ext}"
                if candidate.exists():
                    audio_path = candidate
                    break
            else:
                raise FileNotFoundError(
                    f"No audio file found for meeting {meeting_id} in {self._recordings_dir}"
                )

        # Audio file info
        audio_size_mb = audio_path.stat().st_size / (1024 * 1024)
        _console(f"  Audio file: {audio_path.name} ({audio_size_mb:.1f} MB)")

        # Transcribe
        t_config = self._config.transcription
        if model:
            t_config = t_config.model_copy(update={"whisper_model": model})
        engine = get_transcription_engine(t_config)
        lang = effective_language(
            language, self._data_dir, meeting_id, t_config.language
        )
        model_name = resolve_model(
            t_config.whisper_model, lang, t_config.multilingual_model
        )
        engine_name = t_config.primary_engine
        _console(
            f"  Engine: {engine_name} | Model: {model_name} | "
            f"Language: {lang or 'auto-detect'}"
        )
        if model_name != t_config.whisper_model:
            _console(
                f"  (configured model {t_config.whisper_model} is English-only; "
                f"using {model_name})", "dim",
            )
        _console(f"  Transcribing...", "yellow")

        stall_seconds = self._config.pipeline.stall_minutes * 60
        # Loading a model and diarization can't report progress. Allow plenty
        # of time, more for long recordings, so slow hardware isn't cut off.
        unmeasured_limit = max(3600.0, 3 * _audio_seconds(audio_path))
        self._report_progress("loading speech model", unmeasured_limit)

        def _on_progress(done: float, total: float | None) -> None:
            of = f" of {_clock(total)}" if total else ""
            self._report_progress(f"transcribed {_clock(done)}{of}", stall_seconds)

        engine.progress_callback = _on_progress

        t0 = time.time()
        result = await asyncio.get_event_loop().run_in_executor(
            None, lambda: engine.transcribe(audio_path, language=lang)
        )
        result.meeting_id = meeting_id
        t_transcribe = time.time() - t0

        num_segments = len(result.segments)
        duration = result.segments[-1].end if result.segments else 0.0
        total_words = sum(len(s.text.split()) for s in result.segments)
        self._logger.info("Transcription done in %.1fs — segments=%d words=%d duration=%.0fs", t_transcribe, num_segments, total_words, duration)
        _console(f"  ✓ Transcription done in {t_transcribe:.1f}s", "green")
        _console(f"    Segments: {num_segments} | Words: {total_words} | Audio duration: {duration:.0f}s")
        _console(f"    Language: {result.language} ({result.language_source})")
        if (
            result.language_source == "auto"
            and result.language_probability is not None
            and result.language_probability < LOW_CONFIDENCE_THRESHOLD
        ):
            self._logger.warning(
                "Low language-detection confidence for %s: %s (p=%.2f). "
                "Re-run with: mm retranscribe %s --language <code>",
                meeting_id, result.language, result.language_probability, meeting_id,
            )
            _console(
                f"    ⚠ Low confidence ({result.language_probability:.2f}) — if wrong, "
                f"run: mm retranscribe {meeting_id[:8]} --language <code>", "yellow",
            )
        if result.segments:
            preview = result.segments[0].text[:100]
            _console(f"    First segment: \"{preview}...\"", "dim")

        # Diarize
        diarization_result = None
        speaker_suggestions: dict[str, dict] = {}
        voices: list = []
        typed_names: dict[str, str] = {}
        sure: set[str] = set()
        diarize_engine: DiarizationEngine | None = None
        if self._config.diarization.enabled:
            _console(f"  Speaker diarization...", "yellow")
            self._report_progress(_IDENTIFYING_SPEAKERS, unmeasured_limit)
            self._logger.info("Speaker diarization starting (engine=%s)", self._config.diarization.engine)
            if not os.environ.get("HF_TOKEN"):
                self._logger.warning("HF_TOKEN environment variable not set — diarization will likely fail. Get a token at huggingface.co/settings/tokens and accept the license at huggingface.co/pyannote/speaker-diarization-3.1")
            diarize_engine = DiarizationEngine(self._config.diarization)
            # Read the speaker-count hint from the notes sidecar, if any.
            # ``speakers`` is a list of names typed at recording time;
            # ``speakers_complete`` says whether that list is exhaustive.
            #   complete  → num_speakers=N (exact)
            #   not       → min_speakers=N (lower bound, pyannote infers ceiling)
            # Either way we anchor pyannote to a realistic count, which is
            # the single biggest precision lever for transcripts where
            # speakers are similar-voiced or short-talking.
            diarize_kwargs: dict = {}
            try:
                import json as _json
                _notes_file = self._data_dir / "notes" / f"{meeting_id}.json"
                if _notes_file.exists():
                    _notes = _json.loads(_notes_file.read_text())
                    _names = _notes.get("speakers") or []
                    if isinstance(_names, str):
                        _names = [n.strip() for n in _names.split(",") if n.strip()]
                    _count = len([n for n in _names if n])
                    if _count > 0:
                        if _notes.get("speakers_complete", True):
                            diarize_kwargs["num_speakers"] = _count
                            _console(f"  Speaker hint: exactly {_count} speaker(s) (from sidecar)", "cyan")
                        else:
                            diarize_kwargs["min_speakers"] = _count
                            _console(f"  Speaker hint: at least {_count} speaker(s) (from sidecar)", "cyan")
            except Exception as exc:
                self._logger.warning("Could not read speaker-count hint: %s", exc)

            try:
                t0 = time.time()
                # ``run_in_executor`` doesn't accept kwargs directly — bind
                # them with ``functools.partial`` so they reach diarize().
                import functools as _functools
                _diarize_call = _functools.partial(
                    diarize_engine.diarize, audio_path, **diarize_kwargs,
                )
                diarization_result = await asyncio.get_event_loop().run_in_executor(
                    None, _diarize_call,
                )
                diarization_result.meeting_id = meeting_id
                t_diarize = time.time() - t0
                n_speakers = len(set(s.speaker for s in diarization_result.segments))
                n_segments = len(diarization_result.segments)
                if n_segments == 0:
                    self._logger.warning("Diarization returned 0 segments in %.1fs — speaker labels will be missing. Check HF_TOKEN and pyannote license acceptance.", t_diarize)
                    _console(f"  ⚠ Diarization returned 0 segments in {t_diarize:.1f}s — check HF_TOKEN", "yellow")
                else:
                    self._logger.info("Diarization done in %.1fs — segments=%d speakers=%d", t_diarize, n_segments, n_speakers)
                    _console(f"  ✓ Diarization done in {t_diarize:.1f}s — {n_speakers} speaker(s) detected", "green")

                    try:
                        typed_names, sure = self._name_speakers(meeting_id, diarization_result)
                        if typed_names:
                            self._logger.info("Mapped speakers: %s", typed_names)
                            _console(f"  ✓ Mapped speakers: {', '.join(f'{k}→{v}' for k,v in typed_names.items())}", "green")
                    except Exception as exc:
                        self._logger.warning("Could not apply user speaker names: %s", exc)

                # SPK-1: speaker centroid matching + unconfirmed sample persistence.
                try:
                    from meeting_minutes.system1.speaker_identity import meeting_voices

                    voices = meeting_voices(
                        diarize_engine.last_cluster_embeddings, diarization_result.segments, typed_names,
                    )
                    speaker_suggestions = self._spk1_process(meeting_id=meeting_id, voices=voices, sure=sure)
                except Exception as spk_exc:
                    self._logger.warning("SPK-1 processing failed: %s — continuing without suggestions", spk_exc)
                    _console(f"  ⚠ Speaker identity step skipped: {spk_exc}", "dim")
            except Exception as exc:
                self._logger.warning("Diarization failed: %s — continuing without", exc)
                _console(f"  ⚠ Diarization failed: {exc} — continuing without", "yellow")
        else:
            self._logger.info("Diarization disabled in config — skipping")
            _console(f"  Diarization: disabled", "dim")

        # Write transcript JSON
        from meeting_minutes.models import AudioRecordingResult
        from datetime import datetime, timedelta, timezone

        # The audio is written when recording stops. Using that instead of "now"
        # keeps the right date when processing is resumed hours or days later.
        recorded_until = datetime.fromtimestamp(audio_path.stat().st_mtime, timezone.utc)
        recording_result = AudioRecordingResult(
            meeting_id=meeting_id,
            audio_file=str(audio_path),
            start_time=recorded_until - timedelta(seconds=duration),
            end_time=recorded_until,
            duration_seconds=duration,
            sample_rate=self._config.recording.sample_rate,
            recording_device=self._config.recording.audio_device,
        )

        writer = TranscriptJSONWriter()
        transcript_path = writer.write(
            meeting_id=meeting_id,
            recording=recording_result,
            transcription=result,
            diarization=diarization_result,
            output_dir=self._transcripts_dir,
            speaker_suggestions=speaker_suggestions,
            voices=voices,
        )

        _console(f"  ✓ Transcript saved: {transcript_path.name}", "green")

        # Encrypt transcript if configured
        if encryption_key := self._config.security.active_encryption_key():
            from meeting_minutes.encryption import encrypt_file
            encrypt_file(transcript_path, encryption_key)
            _console(f"  🔒 Transcript encrypted", "dim")

        return transcript_path

    async def run_generation(self, meeting_id: str) -> Path:
        """Run System 2: transcript → minutes."""
        from meeting_minutes.models import MeetingContext
        from meeting_minutes.system2.ingest import TranscriptIngester
        from meeting_minutes.system2.llm_client import LLMClient
        from meeting_minutes.system2.output import MinutesJSONWriter
        from meeting_minutes.system2.parser import MinutesParser
        from meeting_minutes.system2.prompts import PromptTemplateEngine
        from meeting_minutes.system2.quality import QualityChecker
        from meeting_minutes.system2.router import PromptRouter

        encryption_key = self._config.security.active_encryption_key()
        self._minutes_dir.mkdir(parents=True, exist_ok=True)

        transcript_path = self._transcripts_dir / f"{meeting_id}.json"
        if not transcript_path.exists():
            raise FileNotFoundError(
                f"Transcript not found for meeting {meeting_id}: {transcript_path}"
            )

        # Ingest transcript
        _console(f"  Loading transcript: {transcript_path.name}")
        ingester = TranscriptIngester()
        transcript_data = ingester.ingest(transcript_path)
        tj = transcript_data.transcript_json
        _console(f"    Speakers: {len(tj.speakers)} | Transcript length: {len(transcript_data.full_text):,} chars")

        # Load user notes, speaker names, instructions, and any user-picked
        # meeting-type override. Read BEFORE routing so the override can
        # short-circuit the LLM classifier.
        import json as _json
        user_notes = ""
        user_speakers = []
        user_instructions = ""
        user_meeting_type: str | None = None
        user_title: str | None = None
        external_notes = ""
        notes_file = self._data_dir / "notes" / f"{meeting_id}.json"
        if notes_file.exists():
            try:
                notes_data = _json.loads(notes_file.read_text())
                user_notes = notes_data.get("notes", "")
                user_speakers = notes_data.get("speakers", [])
                user_instructions = notes_data.get("instructions", "")
                raw_type = (notes_data.get("meeting_type") or "").strip()
                user_meeting_type = raw_type or None
                raw_title = (notes_data.get("title") or "").strip()
                user_title = raw_title or None
                # Post-hoc external notes pasted from a meeting app. Folded
                # into user_notes below so the existing "Organizer's Meeting
                # Notes" injection rail carries them to the LLM.
                external_notes = notes_data.get("external_notes", "") or ""
                if user_notes:
                    _console(f"  User notes: {len(user_notes)} chars")
                if external_notes:
                    _console(f"  External app notes: {len(external_notes)} chars")
                if user_speakers:
                    _console(f"  Speaker names provided: {', '.join(user_speakers)}")
                if user_instructions:
                    _console(f"  Custom instructions: {user_instructions[:100]}...")
                if user_meeting_type:
                    _console(f"  User-picked meeting type: {user_meeting_type}", "cyan")
                if user_title:
                    _console(f"  User-picked title: {user_title}", "cyan")
            except Exception:
                pass

        # Merge external notes into user_notes with a clear header so the
        # LLM can distinguish them from the organizer's own notes. They ride
        # the same prompt-injection path (see "Organizer's Meeting Notes"
        # section below) but are labelled separately in the prompt body.
        if external_notes:
            if user_notes:
                user_notes = (
                    f"{user_notes}\n\n"
                    f"--- Notes exported from the meeting app ---\n"
                    f"{external_notes}"
                )
            else:
                user_notes = (
                    f"--- Notes exported from the meeting app ---\n"
                    f"{external_notes}"
                )

        # Attachments (spec/09): wait briefly for any in-flight summaries,
        # then build a labelled context block to splice into the prompt.
        # Pending or errored summaries are silently skipped — they'll be
        # picked up on the next regeneration once they land.
        from meeting_minutes.attachments import pipeline_integration as _att
        attachment_context = ""
        attachment_entries: list[_att.AttachmentEntry] = []
        if getattr(self._config, "attachments", None) and self._config.attachments.enabled:
            try:
                attachment_entries = await _att.wait_for_pending(
                    self._data_dir,
                    meeting_id,
                    timeout_s=self._config.attachments.summary_wait_seconds,
                )
                attachment_context = _att.render_llm_context_block(attachment_entries)
                ready = sum(
                    1 for e in attachment_entries if e.summary_status == "ready"
                )
                if attachment_entries:
                    _console(
                        f"  Attachments: {len(attachment_entries)} found, "
                        f"{ready} summaries ready",
                        "cyan" if ready else "yellow",
                    )
            except Exception as exc:  # noqa: BLE001
                self._logger.warning(
                    "Attachment context gather failed for %s: %s — proceeding without",
                    meeting_id,
                    exc,
                )

        # Attachment-aware speaker rename (spec/09 phase 2): if any
        # SPEAKER_xx labels are still generic and we have at least one
        # ready attachment summary, ask the LLM to map labels using the
        # attachments as supplementary evidence. Best-effort — failures
        # log and let generation proceed with the original labels.
        from meeting_minutes.invite import (
            candidate_names,
            merge_attendees,
            render_rename_context,
        )
        from meeting_minutes.language import read_sidecar as _read_invite_sidecar

        _invite_sidecar = _read_invite_sidecar(self._data_dir, meeting_id)
        invite_rename_context = render_rename_context(_invite_sidecar)
        if invite_rename_context or (attachment_entries and any(
            e.summary_status == "ready" and e.summary.strip()
            for e in attachment_entries
        )):
            try:
                from meeting_minutes.api.routes.meetings import apply_speaker_mapping
                from meeting_minutes.system2.speaker_rename import (
                    build_transcript_sample,
                    infer_speaker_names,
                )

                segments = tj.transcript.get("segments", []) or []
                all_labels = [
                    s.label for s in (tj.speakers or []) if getattr(s, "label", None)
                ]
                generic = [l for l in all_labels if l.startswith("SPEAKER_")]
                if generic:
                    recorder = resolve_user_name(self._config)
                    sample = build_transcript_sample(
                        segments,
                        names=candidate_names(_invite_sidecar) + ([recorder] if recorder else []),
                    )
                    # gen_config isn't bound yet at this point — the
                    # template-routing block sets it lower down — so go
                    # straight at the underlying config.
                    rename_llm = LLMClient(self._config.generation.llm)
                    rename_context = (
                        _att.render_for_speaker_rename(attachment_entries)
                        if attachment_entries else ""
                    )
                    mapping = await infer_speaker_names(
                        llm=rename_llm,
                        current_labels=generic,
                        transcript_sample=sample,
                        external_notes="",
                        attachment_context=rename_context,
                        roster=invite_rename_context,
                        recorder_name=recorder,
                    )
                    if mapping:
                        apply_speaker_mapping(self._data_dir, meeting_id, mapping)
                        # Reload transcript with the renamed labels in
                        # place so the rest of generation sees them.
                        transcript_data = ingester.ingest(transcript_path)
                        tj = transcript_data.transcript_json
                        # Read before the rename: may still hold the old labels.
                        user_speakers = [mapping.get(n, n) for n in user_speakers]
                        _console(
                            f"  Speaker rename from invite/attachments: "
                            f"{len(mapping)} label(s) mapped — {mapping}",
                            "cyan",
                        )
                    else:
                        _console(
                            "  Speaker rename from invite/attachments: no label could be "
                            "matched to a name — name the speakers by hand",
                            "yellow",
                        )
            except Exception as exc:  # noqa: BLE001
                self._logger.warning(
                    "Attachment-aware speaker rename failed for %s: %s",
                    meeting_id,
                    exc,
                )

        # Route to template
        gen_config = self._config.generation
        templates_dir = Path(gen_config.templates_dir)
        if not templates_dir.is_absolute():
            templates_dir = Path(__file__).parent.parent.parent / gen_config.templates_dir

        router = PromptRouter(gen_config, templates_dir)

        # If the user picked a type during recording, honor it and skip
        # auto-classification entirely. Otherwise fall through to the
        # confidence-gated LLM classifier.
        if user_meeting_type:
            tj.meeting_type = user_meeting_type
            tj.meeting_type_confidence = 1.0
            _console(
                f"  Meeting type: {user_meeting_type} (user-selected — skipping auto-classify)",
                "cyan",
            )
        elif tj.meeting_type_confidence < router.CONFIDENCE_THRESHOLD:
            _console(f"  Classifying meeting type with LLM (was: {tj.meeting_type}, confidence: {tj.meeting_type_confidence:.2f})...")
            try:
                # Extract calendar title if available
                calendar_title = ""
                if hasattr(tj, "calendar") and tj.calendar:
                    calendar_title = getattr(tj.calendar, "title", "") or ""
                if not calendar_title:
                    from meeting_minutes.invite import invite_title
                    from meeting_minutes.language import read_sidecar as _rs

                    calendar_title = invite_title(_rs(self._data_dir, meeting_id))

                classified_type, classified_conf, reasoning = await router.classify_with_llm(
                    transcript_excerpt=transcript_data.prompt_text[:4000],
                    num_speakers=len(tj.speakers),
                    calendar_title=calendar_title,
                    num_attendees=len(tj.speakers),
                )
                _console(f"  ✓ LLM classified: {classified_type} (confidence: {classified_conf:.2f})")
                _console(f"    Reasoning: {reasoning}", "dim")

                # Use the LLM classification
                tj.meeting_type = classified_type
                tj.meeting_type_confidence = classified_conf
            except Exception as e:
                _console(f"  ⚠ LLM classification failed: {e}", "yellow")
        else:
            _console(f"    Meeting type: {tj.meeting_type} (confidence: {tj.meeting_type_confidence:.2f})")

        template = router.select_template(
            tj.meeting_type,
            tj.meeting_type_confidence,
            user_override=user_meeting_type,
        )
        _console(f"  Template selected: {template.name}")

        # Build context — prefer user-provided speaker names over diarized labels
        attendees = user_speakers if user_speakers else [s.name or s.label for s in tj.speakers]
        # People on a pasted participant list were there, also when no voice
        # could be matched to them.
        attendees = merge_attendees(attendees, _invite_sidecar)
        effective_user_name = resolve_user_name(self._config)
        context = MeetingContext(
            meeting_id=meeting_id,
            title=user_title or f"Meeting {meeting_id[:8]}",
            date=tj.metadata.timestamp_start.strftime("%Y-%m-%d"),
            duration=f"{int(tj.metadata.duration_seconds // 60)} minutes",
            attendees=attendees,
            meeting_type=tj.meeting_type,
            organizer=effective_user_name or None,
        )
        _console(f"  Context: {context.date} | {context.duration} | {len(attendees)} attendees")

        # Prior-action carryover (ACT-1): pull still-open items from recent
        # meetings that share attendees so the LLM can detect acknowledged
        # closures in this meeting. Best-effort — a DB hiccup here must not
        # block generation.
        prior_actions_payload: list[dict] = []
        if gen_config.close_acknowledged_actions and attendees:
            try:
                from meeting_minutes.system3.db import get_session_factory
                from meeting_minutes.system3.storage import StorageEngine as _StorageEngine

                db_path = resolve_db_path(self._config.storage.sqlite_path)
                if db_path.exists():
                    session_factory = get_session_factory(f"sqlite:///{db_path}")
                    _session = session_factory()
                    try:
                        _storage = _StorageEngine(_session)
                        items = _storage.get_open_action_items_for_attendees(
                            attendee_names=attendees,
                            lookback_meetings=gen_config.prior_actions_lookback_meetings,
                            exclude_meeting_id=meeting_id,
                        )
                        for it in items:
                            m_title = it.meeting.title if it.meeting else None
                            prior_actions_payload.append({
                                "id": it.action_item_id,
                                "description": it.description,
                                "owner": it.owner,
                                "due_date": it.due_date,
                                "meeting_title": m_title,
                            })
                    finally:
                        _session.close()
                    if prior_actions_payload:
                        _console(
                            f"  Prior open actions carried forward: {len(prior_actions_payload)}",
                            "dim",
                        )
            except Exception as _exc:
                self._logger.debug("Prior-action carryover skipped: %s", _exc)

        # Render prompt and generate — inject user notes if available
        prompt_engine = PromptTemplateEngine(templates_dir)
        provider = gen_config.llm.primary_provider
        model = gen_config.llm.model
        llm_client = LLMClient(gen_config.llm)

        # Enhance transcript with user notes
        enhanced_transcript = transcript_data.prompt_text
        if user_notes:
            enhanced_transcript = (
                f"{transcript_data.prompt_text}\n\n"
                f"---\n"
                f"## Organizer's Meeting Notes\n"
                f"The following notes were taken by the meeting organizer during the meeting. "
                f"These notes reflect the organizer's priorities and observations. "
                f"IMPORTANT: Include these notes as a dedicated section called "
                f"'Organizer Notes' in the meeting minutes output. "
                f"Also use them to enhance other sections — they capture context "
                f"that may not be obvious from the transcript alone.\n\n"
                f"{user_notes}"
            )
            _console(f"  Enhanced transcript with user notes ({len(user_notes)} chars)")

        # Invite details the organizer pasted (no calendar access needed).
        from meeting_minutes.invite import render_prompt_block

        invite_block = render_prompt_block(_read_invite_sidecar(self._data_dir, meeting_id))
        if invite_block:
            enhanced_transcript = f"{enhanced_transcript}\n\n---\n{invite_block}"
            _console("  Enhanced transcript with the pasted meeting invite", "cyan")

        # Splice attachment summaries onto the prompt with a clear header so
        # the LLM treats them as ground truth (see render_llm_context_block).
        if attachment_context:
            enhanced_transcript = (
                f"{enhanced_transcript}\n\n"
                f"---\n"
                f"{attachment_context}"
            )
            _console(
                f"  Enhanced transcript with attachment context ({len(attachment_context)} chars)",
                "cyan",
            )

        from meeting_minutes.language import read_sidecar as _read_sidecar

        _sidecar_for_lang = _read_sidecar(self._data_dir, meeting_id)

        from meeting_minutes.system2.prompt_transcript import LABELLED_TRANSCRIPT_GUIDE

        # Build custom system prompt additions from user instructions
        custom_system_addendum = (
            LABELLED_TRANSCRIPT_GUIDE if transcript_data.labelled_text else ""
        )
        if user_instructions:
            custom_system_addendum += (
                f"\n\n## Additional Instructions from the Meeting Organizer\n"
                f"The meeting organizer has provided these specific instructions. "
                f"Follow them carefully in addition to your standard analysis:\n\n"
                f"{user_instructions}"
            )

        # Minutes language (config / per-meeting override / "same as transcript").
        from meeting_minutes.language import minutes_language_instruction

        custom_system_addendum += minutes_language_instruction(
            gen_config.output_language,
            (_sidecar_for_lang.get("output_language") if _sidecar_for_lang else None),
            (tj.metadata.language if getattr(tj, "metadata", None) else None),
        )

        custom_system_addendum += self._reviewed_actions_guide(meeting_id)

        # Build extra template vars: vendor list, length mode, prior actions, user identity.
        extra_vars = {
            "vendors": list(gen_config.vendors or []),
            "length_mode": gen_config.length_mode or "concise",
            "prior_actions": prior_actions_payload,
            "user_name": effective_user_name,
            "user_role": self._config.user.role,
        }

        # Try structured generation first
        try:
            _console(f"  Trying structured generation (tool_use)...", "yellow")
            system_prompt, user_prompt = prompt_engine.render_structured(
                template, context, enhanced_transcript, extra_vars=extra_vars,
            )
            if custom_system_addendum:
                system_prompt += custom_system_addendum
            _console(f"  Prompt rendered: {len(user_prompt):,} chars")

            from meeting_minutes.system2.llm_client import ContextWindowExceededError
            try:
                await llm_client.check_context_fits(user_prompt, system_prompt)
            except ContextWindowExceededError as ctx_err:
                _console(f"  ⚠ {ctx_err}", "red")
                raise

            _console(f"  Calling LLM: {provider} / {model}...", "yellow")

            t0 = time.time()
            llm_response = await llm_client.generate_structured(user_prompt, system_prompt)
            t_llm = time.time() - t0

            self._logger.info("LLM structured response in %.1fs — provider=%s model=%s tokens_in=%d tokens_out=%d cost=$%.4f",
                              t_llm, llm_response.provider, llm_response.model,
                              llm_response.input_tokens, llm_response.output_tokens, llm_response.cost_usd)
            _console(f"  ✓ LLM response received in {t_llm:.1f}s", "green")
            _console(f"    Provider: {llm_response.provider} | Model: {llm_response.model}")
            _console(f"    Tokens: {llm_response.input_tokens:,} in + {llm_response.output_tokens:,} out")
            _console(f"    Cost: ${llm_response.cost_usd:.4f}")

            # Parse structured response
            from meeting_minutes.models import StructuredMinutesResponse
            from meeting_minutes.system2.parser import StructuredMinutesAdapter

            if not isinstance(llm_response.structured_data, dict):
                raise RuntimeError(
                    f"{llm_response.provider}/{llm_response.model} returned no structured data"
                )
            structured = StructuredMinutesResponse(**llm_response.structured_data)
            adapter = StructuredMinutesAdapter()
            parsed_minutes = adapter.adapt(structured, context)

            # Use LLM-generated title only if the user didn't provide one
            if parsed_minutes.title and not user_title:
                context.title = parsed_minutes.title

            # N11: Meeting type refinement — check if LLM suggests a different type.
            # Only accept suggestions that match a known MeetingType enum value;
            # the LLM often returns free-form phrases like "Campaign Kickoff /
            # Marketing Planning" which would otherwise be stored as a raw string
            # and render as "Other" (since no badge color matches it).
            # Skipped entirely when the user picked a type during recording —
            # their choice is authoritative.
            if user_meeting_type:
                pass  # user-selected type is authoritative; ignore LLM suggestion
            elif hasattr(structured, 'meeting_type_suggestion') and structured.meeting_type_suggestion:
                from meeting_minutes.models import MeetingType
                _valid_types = {t.value for t in MeetingType}
                raw_suggestion = structured.meeting_type_suggestion.strip()
                # Normalize: lowercase, take first token before any separator
                normalized = raw_suggestion.lower().split("/")[0].split("(")[0].strip().replace(" ", "_")
                if normalized in _valid_types and normalized != tj.meeting_type and normalized != "other":
                    self._logger.info(
                        "Meeting type refinement: classified as '%s' but content suggests '%s' (normalized to '%s')",
                        tj.meeting_type, raw_suggestion, normalized,
                    )
                    _console(
                        f"  ℹ Type refinement: classified as '{tj.meeting_type}' but content suggests '{normalized}'",
                        "dim",
                    )
                    context.meeting_type = normalized
                elif raw_suggestion and normalized not in _valid_types:
                    # LLM returned a free-form suggestion — log it but don't use it
                    self._logger.info(
                        "Meeting type refinement: LLM suggested '%s' (keeping '%s' — not a known type)",
                        raw_suggestion, tj.meeting_type,
                    )
                    _console(
                        f"  ℹ LLM suggested free-form type '{raw_suggestion}' — keeping '{tj.meeting_type}'",
                        "dim",
                    )

            _console(f"  ✓ Structured generation succeeded", "green")
            _console(f"    Title: {parsed_minutes.title}")
            _console(f"    Sentiment: {parsed_minutes.sentiment}")
            _console(f"    Discussion points: {len(parsed_minutes.discussion_points)}")
            _console(f"    Decisions: {len(parsed_minutes.decisions)}")
            _console(f"    Action items: {len(parsed_minutes.action_items)}")
            _console(f"    Risks: {len(parsed_minutes.risks_and_concerns)}")
            _console(f"    Follow-ups: {len(parsed_minutes.follow_ups)}")
            _console(f"    Parking lot: {len(parsed_minutes.parking_lot)}")

        except ContextWindowExceededError:
            raise
        except Exception as structured_exc:
            self._logger.warning("Structured generation failed: %s — falling back to text+regex", structured_exc)
            _console(f"  ⚠ Structured generation failed: {structured_exc}", "yellow")
            _console(f"  Falling back to text+regex path...", "yellow")

            # Fall back to old text+regex path
            full_prompt = prompt_engine.render(
                template, context, enhanced_transcript, extra_vars=extra_vars,
            )
            _console(f"  Prompt rendered: {len(full_prompt):,} chars")

            fallback_system = template.system_prompt
            if custom_system_addendum:
                fallback_system += custom_system_addendum

            await llm_client.check_context_fits(full_prompt, fallback_system)

            _console(f"  Calling LLM: {provider} / {model}...", "yellow")

            t0 = time.time()
            llm_response = await llm_client.generate(full_prompt, system_prompt=fallback_system)
            t_llm = time.time() - t0

            _console(f"  ✓ LLM response received in {t_llm:.1f}s", "green")
            _console(f"    Provider: {llm_response.provider} | Model: {llm_response.model}")
            _console(f"    Tokens: {llm_response.input_tokens:,} in + {llm_response.output_tokens:,} out")
            _console(f"    Cost: ${llm_response.cost_usd:.4f}")
            _console(f"    Response length: {len(llm_response.text):,} chars")

            # Parse response
            _console(f"  Parsing LLM response...")
            parser = MinutesParser()
            parsed_minutes = parser.parse(llm_response.text, context)

            if parsed_minutes.title and not user_title:
                context.title = parsed_minutes.title

        _console(f"    Title: {context.title}")
        _console(f"    Summary: {len(parsed_minutes.summary)} chars")
        _console(f"    Sections: {len(parsed_minutes.sections)}")
        _console(f"    Action items: {len(parsed_minutes.action_items)}")
        _console(f"    Decisions: {len(parsed_minutes.decisions)}")
        _console(f"    Key topics: {parsed_minutes.key_topics}")

        # Quality check
        _console(f"  Running quality checks...")
        quality_checker = QualityChecker()
        quality_report = quality_checker.check(parsed_minutes, transcript_data)

        coverage_ok = quality_report.speaker_coverage >= 0.8
        ratio_ok = 0.05 <= quality_report.length_ratio <= 0.5
        hallucination_ok = len(quality_report.hallucination_flags) == 0

        for check_name, passed, detail in [
            ("Speaker coverage", coverage_ok, f"{quality_report.speaker_coverage:.0%}"),
            ("Length ratio", ratio_ok, f"{quality_report.length_ratio:.0%}"),
            ("Hallucination check", hallucination_ok, f"{len(quality_report.hallucination_flags)} flags"),
        ]:
            icon = "✓" if passed else "⚠"
            color = "green" if passed else "yellow"
            _console(f"    {icon} {check_name} ({detail})", color)
        if quality_report.hallucination_flags:
            for flag in quality_report.hallucination_flags[:5]:
                _console(f"      → {flag}", "dim")
        if quality_report.issues:
            for issue in quality_report.issues[:5]:
                _console(f"      → {issue.message}", "dim")
        _console(f"    Overall: {'PASS' if quality_report.passed else 'NEEDS REVIEW'} (score: {quality_report.score:.2f})")

        # Write output
        writer = MinutesJSONWriter()
        meeting_ctx_dict = {
            "title": context.title,
            "date": context.date,
            "duration": context.duration,
            "attendees": context.attendees,
            "organizer": context.organizer,
            "meeting_type": context.meeting_type,
        }
        json_path, md_path = writer.write(
            minutes=parsed_minutes,
            quality_report=quality_report,
            llm_response=llm_response,
            output_dir=self._minutes_dir,
            meeting_context=meeting_ctx_dict,
        )

        _console(f"  ✓ Minutes saved: {json_path.name}", "green")
        _console(f"  ✓ Markdown saved: {md_path.name}", "green")

        # Post-append the verbatim ## Attachments section so readers can
        # cross-check against source material. We write it before
        # ingestion runs so the DB picks it up via the JSON's
        # minutes_markdown field — no separate DB-update needed here.
        if attachment_entries:
            try:
                _att.append_attachments_section_to_files(
                    self._data_dir,
                    meeting_id,
                    attachment_entries,
                )
                rendered = sum(
                    1 for e in attachment_entries
                    if e.summary_status == "ready" and e.summary.strip()
                )
                _console(
                    f"  ✓ Appended ## Attachments section ({rendered}/{len(attachment_entries)} with summaries)",
                    "green",
                )
            except Exception as exc:  # noqa: BLE001
                self._logger.warning(
                    "Failed to append ## Attachments section for %s: %s",
                    meeting_id,
                    exc,
                )

        # Record successful model usage for custom model persistence
        _record_successful_model(llm_response.provider, llm_response.model)

        # Encrypt minutes files if configured
        if encryption_key:
            from meeting_minutes.encryption import encrypt_file
            encrypt_file(json_path, encryption_key)
            encrypt_file(md_path, encryption_key)
            _console(f"  🔒 Minutes encrypted", "dim")

        return json_path

    def _reviewed_actions_guide(self, meeting_id: str) -> str:
        """Prompt text about action items reviewed before this regeneration."""
        from meeting_minutes.system3.action_merge import reviewed_items, reviewed_items_guide

        try:
            session = self._state_session()
            try:
                return reviewed_items_guide(reviewed_items(session, meeting_id))
            finally:
                session.close()
        except Exception as exc:  # noqa: BLE001 - only improves matching
            self._logger.warning("Could not read reviewed actions: %s", exc)
            return ""

    async def run_ingestion(self, meeting_id: str) -> None:
        """Run System 3: ingest minutes into database."""
        from meeting_minutes.system3.db import get_session_factory
        from meeting_minutes.system3.ingest import MinutesIngester
        from meeting_minutes.system3.search import SearchEngine
        from meeting_minutes.system3.storage import StorageEngine

        minutes_path = self._minutes_dir / f"{meeting_id}.json"
        if not minutes_path.exists():
            raise FileNotFoundError(
                f"Minutes not found for meeting {meeting_id}: {minutes_path}"
            )

        _console(f"  Ingesting into database...")
        db_path = resolve_db_path(self._config.storage.sqlite_path)
        db_path.parent.mkdir(parents=True, exist_ok=True)
        session_factory = get_session_factory(f"sqlite:///{db_path}")
        session = session_factory()

        storage = StorageEngine(session)
        search = SearchEngine(session)
        ingester = MinutesIngester(storage, search)

        t0 = time.time()
        ingester.ingest(minutes_path)
        t_ingest = time.time() - t0

        self._logger.info("Ingested into database in %.1fs — db=%s", t_ingest, db_path)
        _console(f"  ✓ Ingested into database in {t_ingest:.1f}s", "green")
        _console(f"    DB: {db_path}")
        _console(f"    Full-text search index updated")

        # Reviewed action items outlive a regeneration; put them back into the
        # new minutes files (JSON, Markdown, Obsidian) as well.
        from meeting_minutes.action_review import resync_action_items_artifacts
        from meeting_minutes.system3.action_merge import reviewed_items

        try:
            kept = len(reviewed_items(session, meeting_id))
            if kept:
                resync_action_items_artifacts(
                    session=session, config=self._config, meeting_id=meeting_id
                )
                # The resync indexes the Markdown only; add attachments again.
                search.reindex_meeting(meeting_id, data_dir=self._data_dir)
                _console(f"  ✓ Kept {kept} reviewed action item(s)", "green")
        except Exception as _exc:
            self._logger.warning("Could not restore reviewed actions in the files: %s", _exc)

        # Apply prior-action closures from the generated minutes.
        try:
            self._apply_prior_action_updates(meeting_id, storage)
        except Exception as _exc:
            self._logger.warning("Prior-action closure step failed: %s", _exc)
        finally:
            session.close()

    def _apply_prior_action_updates(self, meeting_id: str, storage) -> None:
        """Close / re-status prior open action items acknowledged in this meeting.

        Reads the freshly written minutes JSON, looks at
        ``structured_data.prior_action_updates``, and calls
        ``StorageEngine.update_action_item_status`` for each. Logs each
        transition. Does not create new items — only mutates existing ones.
        """
        import json as _json

        gen_config = self._config.generation
        if not getattr(gen_config, "close_acknowledged_actions", True):
            return

        minutes_path = self._minutes_dir / f"{meeting_id}.json"
        if not minutes_path.exists():
            return

        try:
            with open(minutes_path, "r", encoding="utf-8") as f:
                data = _json.load(f)
        except Exception:
            return

        structured = data.get("structured_data") or {}
        updates = structured.get("prior_action_updates") or []
        if not updates:
            return

        allowed = {"done", "in_progress", "cancelled"}
        applied = 0
        for u in updates:
            action_id = u.get("action_item_id")
            new_status = u.get("new_status")
            if not action_id or new_status not in allowed:
                continue
            ok = storage.update_action_item_status(action_id, new_status)
            if ok:
                applied += 1
                self._logger.info(
                    "Prior action %s → %s (from meeting %s)",
                    action_id, new_status, meeting_id[:8],
                )
        if applied:
            _console(
                f"  ✓ Closed/updated {applied} prior action item(s) based on this meeting",
                "green",
            )

    async def rediarize(
        self,
        meeting_id: str,
        regenerate: bool = True,
        *,
        num_speakers: int | None = None,
        min_speakers: int | None = None,
        max_speakers: int | None = None,
    ) -> None:
        """Re-run ONLY speaker diarization on existing audio, merge into existing transcript.

        Skips re-transcription (slow). Useful when diarization was broken at the
        time of original recording (missing HF_TOKEN, missing torchcodec, etc.)
        and you want to add speaker labels without re-running the full pipeline.

        If regenerate=True, also re-runs minutes generation and ingestion so the
        new speaker labels propagate through the database.

        ``num_speakers`` / ``min_speakers`` / ``max_speakers``, when given,
        override any speaker-count hint discovered in the notes sidecar.
        ``num_speakers`` is the strongest hint — pyannote's clustering uses
        it directly and skips its auto-detect heuristic, which is both
        faster and usually more accurate.
        """
        import json as _json
        from datetime import datetime, timezone

        from meeting_minutes.system1.diarize import DiarizationEngine
        from meeting_minutes.models import TranscriptSegment

        _console(f"\n{'='*60}", "bold")
        _console(f"  REDIARIZE — Meeting {meeting_id[:12]}...", "bold yellow")
        _console(f"{'='*60}\n")

        # Locate existing transcript JSON
        transcript_path = self._transcripts_dir / f"{meeting_id}.json"
        if not transcript_path.exists():
            raise FileNotFoundError(f"Transcript not found: {transcript_path}")

        # Locate audio file
        audio_path = self._recordings_dir / f"{meeting_id}.flac"
        if not audio_path.exists():
            for ext in (".wav", ".mp3", ".m4a", ".ogg"):
                candidate = self._recordings_dir / f"{meeting_id}{ext}"
                if candidate.exists():
                    audio_path = candidate
                    break
            else:
                raise FileNotFoundError(
                    f"No audio file found for meeting {meeting_id}. "
                    f"Cannot re-diarize without source audio."
                )

        if not self._config.diarization.enabled:
            _console("  [yellow]Diarization is disabled in config — enable it first.[/yellow]")
            return

        if not os.environ.get("HF_TOKEN"):
            _console("  [yellow]HF_TOKEN not set — diarization will fail.[/yellow]")
            return

        # Run diarization. Read the same speaker-count hint from the notes
        # sidecar that the recording pipeline uses — by the time the user
        # triggers a rediarize they've usually seen the transcript and have
        # an even better idea of the real count than they did at recording.
        _console(f"  Audio: {audio_path.name} ({audio_path.stat().st_size / (1024*1024):.1f} MB)")
        _console(f"  Running speaker diarization (this can take 30s-3min)...")
        diarize_engine = DiarizationEngine(self._config.diarization)

        diarize_kwargs: dict = {}
        # Sidecar-derived hint (default). Overridden below by any explicit
        # CLI args so users can correct a wrong sidecar without editing it.
        try:
            import json as _json
            _notes_file = self._data_dir / "notes" / f"{meeting_id}.json"
            if _notes_file.exists():
                _notes = _json.loads(_notes_file.read_text())
                _names = _notes.get("speakers") or []
                if isinstance(_names, str):
                    _names = [n.strip() for n in _names.split(",") if n.strip()]
                _count = len([n for n in _names if n])
                if _count > 0:
                    if _notes.get("speakers_complete", True):
                        diarize_kwargs["num_speakers"] = _count
                        _console(f"  Speaker hint: exactly {_count} speaker(s) (from sidecar)")
                    else:
                        diarize_kwargs["min_speakers"] = _count
                        _console(f"  Speaker hint: at least {_count} speaker(s) (from sidecar)")
        except Exception as exc:
            self._logger.warning("Could not read speaker-count hint for rediarize: %s", exc)

        # Explicit CLI overrides — strongest signal, last write wins.
        if num_speakers is not None and num_speakers > 0:
            diarize_kwargs.pop("min_speakers", None)
            diarize_kwargs.pop("max_speakers", None)
            diarize_kwargs["num_speakers"] = int(num_speakers)
            _console(f"  Speaker hint: exactly {num_speakers} speaker(s) (CLI override)")
        if min_speakers is not None and min_speakers > 0 and num_speakers is None:
            diarize_kwargs["min_speakers"] = int(min_speakers)
            _console(f"  Speaker hint: at least {min_speakers} speaker(s) (CLI override)")
        if max_speakers is not None and max_speakers > 0 and num_speakers is None:
            diarize_kwargs["max_speakers"] = int(max_speakers)
            _console(f"  Speaker hint: at most {max_speakers} speaker(s) (CLI override)")

        import functools as _functools
        _diarize_call = _functools.partial(
            diarize_engine.diarize, audio_path, **diarize_kwargs,
        )
        t0 = time.time()
        diarization_result = await asyncio.get_event_loop().run_in_executor(
            None, _diarize_call,
        )
        diarization_result.meeting_id = meeting_id
        t_diarize = time.time() - t0
        n_speakers = len(set(s.speaker for s in diarization_result.segments))
        n_segments = len(diarization_result.segments)

        if n_segments == 0:
            _console(f"  [red]✗ Diarization returned 0 segments in {t_diarize:.1f}s[/red]")
            _console(f"  [dim]Check server.err for the underlying error.[/dim]")
            return

        _console(f"  [green]✓[/green] Diarization done in {t_diarize:.1f}s — {n_speakers} speakers, {n_segments} segments")

        # Apply user-provided speaker names (in order of first-speaking)
        typed_names: dict[str, str] = {}
        sure: set[str] = set()
        try:
            typed_names, sure = self._name_speakers(meeting_id, diarization_result)
            if typed_names:
                _console(f"  [green]✓[/green] Mapped speakers: {', '.join(f'{k}→{v}' for k,v in typed_names.items())}")
        except Exception as exc:
            _console(f"  [yellow]Could not apply user speaker names: {exc}[/yellow]")

        # SPK-1: recompute suggestions on re-diarization.
        spk1_suggestions: dict[str, dict] = {}
        voices: list = []
        try:
            from meeting_minutes.system1.speaker_identity import meeting_voices

            voices = meeting_voices(
                diarize_engine.last_cluster_embeddings, diarization_result.segments, typed_names,
            )
            spk1_suggestions = self._spk1_process(meeting_id=meeting_id, voices=voices, sure=sure)
        except Exception as spk_exc:
            self._logger.warning("SPK-1 processing failed during rediarize: %s", spk_exc)

        # Load existing transcript JSON
        with open(transcript_path, "r", encoding="utf-8") as f:
            transcript_data = _json.load(f)

        # Merge speakers into existing segments
        old_segments = transcript_data.get("transcript", {}).get("segments", [])
        segment_objs = [TranscriptSegment(**s) for s in old_segments]
        merged = DiarizationEngine.merge_transcript_with_diarization(
            segment_objs, diarization_result
        )

        # Build new speaker list — attach SPK-1 suggestions if present.
        seen_labels: set[str] = set()
        new_speakers = []
        for d_seg in diarization_result.segments:
            if d_seg.speaker not in seen_labels:
                seen_labels.add(d_seg.speaker)
                sugg = spk1_suggestions.get(d_seg.speaker, {}) if spk1_suggestions else {}
                new_speakers.append({
                    "label": d_seg.speaker,
                    "name": None,
                    "email": None,
                    "confidence": 0.0,
                    "suggested_person_id": sugg.get("suggested_person_id"),
                    "suggested_name": sugg.get("suggested_name"),
                    "suggestion_score": float(sugg.get("suggestion_score", 0.0)),
                    "suggestion_tier": sugg.get("suggestion_tier"),
                })

        # Update the transcript JSON in place
        transcript_data["speakers"] = new_speakers
        transcript_data["voices"] = [v.model_dump() for v in voices]
        transcript_data["transcript"]["segments"] = [s.model_dump() for s in merged]
        transcript_data["processing"] = transcript_data.get("processing", {})
        transcript_data["processing"]["rediarized_at"] = datetime.now(timezone.utc).isoformat()

        with open(transcript_path, "w", encoding="utf-8") as f:
            _json.dump(transcript_data, f, indent=2, default=str)
        _console(f"  [green]✓[/green] Transcript updated with speaker labels: {transcript_path.name}")

        if regenerate:
            _console(f"\n  [bold]Re-running minutes generation with new speaker labels...[/bold]")
            await self.reprocess(meeting_id)

    async def resume_from(
        self,
        meeting_id: str,
        from_stage: Stage | None = None,
    ) -> None:
        """Resume the pipeline from the first non-succeeded stage (or explicit ``from_stage``).

        Stages already in ``succeeded`` are skipped. Runs forward through
        INGEST / EMBED / EXPORT. CAPTURE is a no-op here (audio is either on
        disk or it isn't). TRANSCRIBE+DIARIZE are covered by run_transcription.
        """
        with self._job_lease(meeting_id):
            await self._resume_from(meeting_id, from_stage)

    async def _resume_from(self, meeting_id: str, from_stage: Stage | None) -> None:
        if from_stage is None:
            session = self._state_session()
            try:
                from_stage = _state_next_stage(session, meeting_id)
            finally:
                session.close()
        if from_stage is None:
            _console(f"  All stages already succeeded for {meeting_id[:12]}", "dim")
            return

        # Snapshot current stage states to decide what to skip.
        states = {s.stage: s for s in self._stage_states(meeting_id)}

        _console(f"\n{'='*60}", "bold")
        _console(f"  RESUME — Meeting {meeting_id[:12]} from {from_stage.value}", "bold yellow")
        _console(f"{'='*60}\n")

        order = Stage.ordered()
        start_idx = order.index(from_stage)
        newly_ingested = False

        for stage in order[start_idx:]:
            state = states.get(stage)
            if state and state.status == Status.SUCCEEDED:
                _console(f"  ✓ Skipping {stage.value} (already succeeded)", "dim")
                continue

            if stage == Stage.CAPTURE:
                # Audio capture can't be resumed programmatically; mark skipped
                # so downstream stages aren't blocked by a missing row.
                _console(f"  Skipping CAPTURE stage (manual step)", "dim")
                continue
            if stage in (Stage.TRANSCRIBE, Stage.DIARIZE):
                with self._track_stage(meeting_id, Stage.TRANSCRIBE) as ctx:
                    path = await self.run_transcription(meeting_id)
                    ctx.artifact_path = str(path)
                with self._track_stage(meeting_id, Stage.DIARIZE) as ctx:
                    ctx.artifact_path = str(path)
                # One call covers both stages; don't run it again for DIARIZE.
                states.update({
                    s.stage: s for s in self._stage_states(meeting_id)
                })
                continue
            if stage == Stage.GENERATE:
                with self._track_stage(meeting_id, Stage.GENERATE) as ctx:
                    path = await self.run_generation(meeting_id)
                    ctx.artifact_path = str(path)
                continue
            if stage == Stage.INGEST:
                with self._track_stage(meeting_id, Stage.INGEST):
                    await self.run_ingestion(meeting_id)
                newly_ingested = True
                try:
                    self._detect_series()
                except Exception as exc:
                    self._logger.warning("REC-1 series detection failed: %s", exc)
                continue
            if stage == Stage.EMBED:
                try:
                    with self._track_stage(meeting_id, Stage.EMBED):
                        await asyncio.get_event_loop().run_in_executor(
                            None, self._embed_meeting, meeting_id
                        )
                except Exception as exc:
                    self._logger.warning("Embedding failed during resume for %s: %s", meeting_id, exc)
                continue
            if stage == Stage.EXPORT:
                try:
                    with self._track_stage(meeting_id, Stage.EXPORT):
                        self._export_to_obsidian_from_file(meeting_id)
                except Exception as exc:
                    self._logger.warning("Obsidian export failed during resume: %s", exc)
                continue

        _console(f"\n{'='*60}", "bold")
        _console(f"  RESUME COMPLETE — {meeting_id[:12]}", "bold green")
        _console(f"{'='*60}\n")

        if newly_ingested:
            await asyncio.get_running_loop().run_in_executor(None, self._maybe_backup)
            self._notify_complete(meeting_id)

    async def retranscribe(
        self,
        meeting_id: str,
        language: str | None = None,
        model: str | None = None,
        regenerate: bool = True,
    ) -> Path:
        """Throw away the transcript and transcribe the audio again.

        Use when the language was wrong or auto-detect guessed badly. The old
        transcript is kept under ``transcripts/backup/``. ``language`` is saved
        as the meeting's language so later re-runs keep using it. Diarization
        runs again as part of transcription; speaker names typed at recording
        time still apply because they live in the notes sidecar.

        With ``regenerate`` the minutes are rebuilt and re-ingested too.
        """
        from datetime import datetime, timezone

        from meeting_minutes.language import normalize_language, set_meeting_language

        _console(f"\n{'='*60}", "bold")
        _console(f"  RETRANSCRIBE — Meeting {meeting_id[:12]}...", "bold yellow")
        _console(f"{'='*60}\n")

        watch = MeetingWatch(self._config, meeting_id)
        transcript_path = self._transcripts_dir / f"{meeting_id}.json"
        backup_path: Path | None = None
        if transcript_path.exists():
            backup_dir = self._transcripts_dir / "backup"
            backup_dir.mkdir(parents=True, exist_ok=True)
            stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
            backup_path = backup_dir / f"{meeting_id}.{stamp}.json"
            transcript_path.rename(backup_path)
            _console(f"  Old transcript saved to {backup_path.name}", "dim")

        if language is not None:
            set_meeting_language(self._data_dir, meeting_id, language)

        try:
            path = await self.run_transcription(
                meeting_id, language=normalize_language(language), model=model
            )
        except Exception:
            # Don't leave the meeting without a transcript if this run failed.
            if backup_path is not None and not transcript_path.exists():
                backup_path.rename(transcript_path)
                _console("  Restored the previous transcript.", "yellow")
            raise

        watch.check()
        if backup_path is not None:
            self._carry_over_recording_metadata(backup_path, path)

        if regenerate:
            await self.reprocess(meeting_id)
            # Same as the UI path (regen.run_background_regen): keep the vault
            # copy in step with the regenerated minutes.
            self._export_to_obsidian_from_file(meeting_id)
        return path

    def _carry_over_recording_metadata(self, old_path: Path, new_path: Path) -> None:
        """Keep the original recording time/device on a re-transcribed meeting.

        ``run_transcription`` stamps the transcript with "now", which is right
        for a fresh recording but would move a re-transcribed meeting to the
        day it was re-run (the meeting date comes from ``timestamp_start``).
        """
        import json as _json

        keys = ("timestamp_start", "timestamp_end", "recording_device", "platform")
        try:
            old = _json.loads(old_path.read_text(encoding="utf-8"))
            new = _json.loads(new_path.read_text(encoding="utf-8"))
        except (OSError, ValueError, UnicodeDecodeError) as exc:
            # Encrypted transcripts can't be read here; the date then follows
            # the re-run, which is logged so it is not silent.
            self._logger.warning(
                "Could not carry recording metadata over to %s: %s", new_path.name, exc
            )
            return
        old_meta = old.get("metadata") or {}
        carried = {k: old_meta[k] for k in keys if old_meta.get(k) is not None}
        if not carried:
            return
        new.setdefault("metadata", {}).update(carried)
        new_path.write_text(_json.dumps(new, indent=2, default=str), encoding="utf-8")

    async def reprocess(self, meeting_id: str) -> None:
        """Re-run System 2 and System 3 for an existing meeting."""
        _console(f"\n{'='*60}", "bold")
        _console(f"  REPROCESS — Meeting {meeting_id[:12]}...", "bold yellow")
        _console(f"{'='*60}\n")

        # First make sure that new minutes can be made and saved: without the
        # right key the old ones would be gone and nothing would replace them.
        from meeting_minutes.encryption import decrypt_file

        self._config.security.active_encryption_key()
        transcript_path = self._transcripts_dir / f"{meeting_id}.json"
        if transcript_path.exists():
            decrypt_file(transcript_path, self._config.security.encryption_key)

        watch = MeetingWatch(self._config, meeting_id)

        # Delete old minutes if they exist
        minutes_path = self._minutes_dir / f"{meeting_id}.json"
        if minutes_path.exists():
            minutes_path.unlink()
            _console(f"  Deleted old minutes JSON")
        md_path = self._minutes_dir / f"{meeting_id}.md"
        if md_path.exists():
            md_path.unlink()
            _console(f"  Deleted old minutes Markdown")

        t0 = time.time()
        _console(f"\n[1/2] Re-generating minutes...", "bold cyan")
        await self.run_generation(meeting_id)
        # Saving the new minutes would bring a deleted meeting back.
        watch.check()
        _console(f"\n[2/2] Re-ingesting into database...", "bold cyan")
        await self.run_ingestion(meeting_id)

        # Chat and semantic search must answer from the new minutes too.
        try:
            with self._track_stage(meeting_id, Stage.EMBED):
                await asyncio.get_running_loop().run_in_executor(
                    None, self._embed_meeting, meeting_id
                )
        except Exception as exc:
            self._logger.warning("Could not refresh the chat index for %s: %s", meeting_id, exc)
            _console(f"  ⚠ Chat index not refreshed: {exc} — run: mm embed {meeting_id}", "yellow")

        elapsed = time.time() - t0
        _console(f"\n{'='*60}", "bold")
        _console(f"  REPROCESS COMPLETE — {elapsed:.1f}s", "bold green")
        _console(f"{'='*60}\n")

    def _embed_meeting(self, meeting_id: str) -> None:
        """Generate and store embeddings for a single meeting."""
        from meeting_minutes.embeddings import EmbeddingEngine
        from meeting_minutes.system3.db import get_session_factory

        db_path = resolve_db_path(self._config.storage.sqlite_path)
        session_factory = get_session_factory(f"sqlite:///{db_path}")
        session = session_factory()

        try:
            engine = EmbeddingEngine(self._config)
            count = engine.index_meeting(meeting_id, session, self._data_dir)
            if count > 0:
                self._logger.info("Indexed %d chunks for meeting %s", count, meeting_id)
                _console(f"  ✓ Indexed {count} chunks for semantic search", "green")
            else:
                _console(f"  ⚠ No chunks to index", "dim")
        except Exception as exc:
            self._logger.warning("Embedding failed: %s", exc)
            raise
        finally:
            session.close()

    def _detect_series(self) -> None:
        """Best-effort recurring-meeting detection after pipeline completion."""
        from meeting_minutes.system3.db import get_session_factory
        from meeting_minutes.system3.series import detect_and_upsert

        db_path = resolve_db_path(self._config.storage.sqlite_path)
        session_factory = get_session_factory(f"sqlite:///{db_path}")
        session = session_factory()
        try:
            summary = detect_and_upsert(session)
            if summary.created or summary.updated:
                self._logger.info(
                    "REC-1 detection: created=%d updated=%d unchanged=%d",
                    len(summary.created), len(summary.updated), len(summary.unchanged),
                )
        finally:
            session.close()

    def _maybe_backup(self) -> None:
        """Snapshot the database if due and refresh the off-site copy."""
        if not self._config.backup.enabled:
            return

        from meeting_minutes.backup import run_backup

        try:
            report = run_backup(self._config)
        except Exception as exc:
            self._logger.warning("Backup failed: %s", exc)
            _console(f"  \u26a0 Backup failed: {exc}", "yellow")
            return

        if report.snapshot:
            _console(f"  \u2713 Database backed up: {report.snapshot.name}", "green")
        if report.rotated:
            _console(f"    Rotated {report.rotated} old backup(s)", "dim")
        if report.offsite:
            _console(
                f"  \u2713 Off-site copy updated: {report.offsite.copied} file(s) copied",
                "green",
            )
            if report.offsite.warning:
                self._logger.warning("Off-site backup: %s", report.offsite.warning)
                _console(f"  \u26a0 {report.offsite.warning}", "yellow")
        if report.offsite_error:
            self._logger.warning("Off-site backup failed: %s", report.offsite_error)
            _console(f"  \u26a0 Off-site backup failed: {report.offsite_error}", "yellow")

    def _export_to_obsidian_from_file(self, meeting_id: str) -> None:
        """Export meeting minutes to Obsidian vault from the minutes JSON file."""
        if not self._config.obsidian.enabled or not self._config.obsidian.vault_path:
            return

        import json as _json

        from meeting_minutes.obsidian import export_to_obsidian

        vault_path = Path(self._config.obsidian.vault_path).expanduser()
        minutes_path = self._minutes_dir / f"{meeting_id}.json"
        md_path = self._minutes_dir / f"{meeting_id}.md"

        if not minutes_path.exists():
            return

        try:
            with open(minutes_path, "r", encoding="utf-8") as f:
                data = _json.load(f)

            metadata = data.get("metadata", {})
            md_content = ""
            if md_path.exists():
                md_content = md_path.read_text(encoding="utf-8")
            elif data.get("minutes_markdown"):
                md_content = data["minutes_markdown"]

            filepath = export_to_obsidian(
                vault_path=vault_path,
                title=metadata.get("title", f"Meeting {meeting_id[:8]}"),
                date=metadata.get("date", ""),
                meeting_type=data.get("meeting_type", "other"),
                attendees=metadata.get("attendees", []),
                minutes_markdown=md_content,
                summary=data.get("summary", ""),
                action_items=data.get("action_items", []),
                decisions=data.get("decisions", []),
                key_topics=data.get("key_topics", []),
                meeting_id=meeting_id,
            )
            _console(f"  \u2713 Exported to Obsidian: {filepath.name}", "green")
        except Exception as e:
            _console(f"  \u26a0 Obsidian export failed: {e}", "yellow")

