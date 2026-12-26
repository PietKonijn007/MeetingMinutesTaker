"""Configuration loading and validation for Meeting Minutes Taker."""

from __future__ import annotations

import os
from pathlib import Path

import yaml
from pydantic import BaseModel, Field, ValidationError, field_validator, model_validator


class RecordingConfig(BaseModel):
    audio_device: str = "auto"
    sample_rate: int = 16000
    format: str = "flac"
    # Stop and process a recording after this much silence; 0 = never. A warning
    # comes 2 minutes earlier. (Replaces ``auto_stop_silence_minutes``, which
    # never worked; its old value is ignored on purpose, because the default of
    # 5 minutes would cut off meetings during a break.)
    stop_after_silence_minutes: int = Field(default=15, ge=0)


class TranscriptionConfig(BaseModel):
    primary_engine: str = "whisper"  # whisper | whisper-cpp
    whisper_model: str = "medium"   # tiny, base, small, medium, large-v3, distil-*
    language: str = "auto"
    custom_vocabulary: str | None = None
    # Skip silence before decoding (Silero VAD). Prevents Whisper from looping
    # on silent/noisy stretches of long recordings, and is ~2-3x faster.
    vad_filter: bool = True
    # Feeding each segment's text into the next helps continuity but lets one
    # hallucinated phrase repeat for minutes. Off by default for that reason.
    condition_on_previous_text: bool = False
    # Model used instead of an English-only one (distil-*, *.en) whenever the
    # meeting's language is not explicitly English. See meeting_minutes.language.
    multilingual_model: str = "large-v3"  # or "large-v3-turbo": faster, but needs a download


class PyannoteAIConfig(BaseModel):
    """Settings for the pyannoteAI hosted API backend (engine: pyannote-ai).

    pyannoteAI is the commercial offering from the authors of pyannote.audio.
    Two relevant tiers:

    * ``community-1`` — same open-weights model as the local community-1 path
      but hosted (~€0.04/hr at the time of writing). Useful for users who
      don't want to install torch/pyannote locally.
    * ``precision-2`` — proprietary flagship with the best published DER
      (12.9 AMI / 14.7 DIHARD3 in their Apr-2026 numbers). ~€0.11/hr.
    """

    tier: str = "community-1"
    # Env var name holding the API key — keeps the key out of the YAML so
    # the config can be committed without leaking credentials.
    api_key_env: str = "PYANNOTEAI_API_KEY"
    # Wall-clock cap on the post-upload polling loop. A 2-hour meeting on
    # Precision-2 typically finishes in 2–10 min; the wide default absorbs
    # queue time during the API's busy hours.
    poll_timeout_seconds: int = 1800
    poll_interval_seconds: int = 4


class PyannoteMLXConfig(BaseModel):
    """Settings for the MLX-accelerated local backend (engine: pyannote-mlx).

    This backend keeps pyannote's segmentation and clustering on PyTorch but
    swaps the embedding stage — the measured ~95% of total runtime — for an
    MLX-native WeSpeaker forward pass. Only meaningful on Apple Silicon;
    on CUDA hosts the standard pyannote backend is already faster.
    """

    # MLX repo holding the weights. Default is the community port of the
    # exact WeSpeaker ResNet-34 pyannote uses, so no accuracy change.
    embedding_model: str = "mlx-community/wespeaker-voxceleb-resnet34-LM"


class DiarizationConfig(BaseModel):
    enabled: bool = True
    # Backend selector. ``pyannote`` runs the local PyTorch pipeline (default,
    # no extra setup). ``pyannote-ai`` calls the hosted pyannoteAI API.
    # ``pyannote-mlx`` uses Apple Silicon MLX for the embedding stage.
    engine: str = "pyannote"
    # When the active backend is a remote one (``pyannote-ai``) and the call
    # fails — no internet, auth error, API 5xx, timeout, malformed response —
    # automatically run the local PyTorch pipeline so the meeting still gets
    # diarized. Set to False if you'd rather see the failure than silently
    # fall back to a slower path.
    fallback_to_local: bool = True
    # HuggingFace repo for the local pyannote pipeline. ``community-1`` is
    # the 2025 successor to ``3.1`` — same API, ~10% better DER, CC-BY-4.0
    # commercial-friendly license. Override to
    # ``pyannote/speaker-diarization-3.1`` for the legacy model.
    model: str = "pyannote/speaker-diarization-community-1"
    # pyannote's pretrained config defaults both batch sizes to 32. We keep
    # the override knobs even though tuning these didn't move the needle on
    # MPS in our measurements — they remain useful on CUDA and for users
    # with unusual memory constraints.
    embedding_batch_size: int = 32
    segmentation_batch_size: int = 32

    pyannote_ai: PyannoteAIConfig = PyannoteAIConfig()
    pyannote_mlx: PyannoteMLXConfig = PyannoteMLXConfig()


class OllamaConfig(BaseModel):
    base_url: str = "http://localhost:11434"
    timeout_seconds: int = 300  # Local models can be slow; generous timeout


class OpenAICompatibleLocalConfig(BaseModel):
    """Generic OpenAI-compatible local LLM server (LM Studio, vLLM, llama.cpp, etc.).

    Point ``base_url`` at your server's OpenAI-compatible chat-completions
    endpoint — typically the URL ending in ``/v1`` (e.g. LM Studio's default
    ``http://localhost:1234/v1``). Most local servers don't authenticate;
    leave ``api_key_env`` unset and the client sends a dummy key. If your
    server does require a key, set ``api_key_env`` to the name of the env
    var that holds it (the value never lives in YAML).
    """

    base_url: str = "http://localhost:1234/v1"
    api_key_env: str | None = None
    timeout_seconds: int = 300


class LLMConfig(BaseModel):
    primary_provider: str = "anthropic"  # anthropic | openai | openrouter | ollama | openai_compatible
    model: str = "claude-sonnet-4-6"
    fallback_provider: str | None = "openai"
    fallback_model: str | None = "gpt-4o"
    fallback_temperature: float | None = None
    fallback_max_output_tokens: int | None = None
    fallback_retry_attempts: int | None = None
    fallback_timeout_seconds: int | None = None
    temperature: float = 0.2
    # Claude 5 models always think, and thinking counts toward this limit, so
    # it has to leave room for the thinking as well as the minutes themselves.
    max_output_tokens: int = 32000
    # Anthropic effort level ("low" | "medium" | "high" | "xhigh" | "max"),
    # sent only to models that support it. None = the model's own default
    # (medium on Claude Opus 5.5 and Haiku 5.5, high on Sonnet 5.5).
    effort: str | None = None
    retry_attempts: int = 3
    timeout_seconds: int = 120
    ollama: OllamaConfig = OllamaConfig()
    openai_compatible: OpenAICompatibleLocalConfig = OpenAICompatibleLocalConfig()


class GenerationConfig(BaseModel):
    llm: LLMConfig = LLMConfig()
    templates_dir: str = "templates"
    # Vendor names injected into prompts (e.g. "AWS", "NetApp", "Snowflake").
    # Templates render a service-feedback section for each vendor listed here.
    # Leave empty to render a single generic "Vendor & Tooling Feedback" section
    # without provider-specific subheadings.
    vendors: list[str] = Field(default_factory=lambda: ["AWS", "NetApp"])
    # Length mode controls how verbose generated minutes are.
    # "concise"   — ~150-400 word detailed notes, TL;DR-first.
    # "standard"  — ~400-900 word detailed notes.
    # "verbose"   — ~900-1500 word detailed notes (old default).
    length_mode: str = "concise"
    # Whether to generate a follow-up email draft alongside the minutes.
    generate_email_draft: bool = True
    # Confidentiality inference: "auto" asks the LLM to classify
    # (public | internal | confidential | restricted); set to a fixed value to
    # override. Defaults to "auto".
    confidentiality_default: str = "auto"
    # If True, and a prior action item is acknowledged closed in a meeting,
    # mark it done in the DB during ingestion.
    close_acknowledged_actions: bool = True
    # Maximum number of previous meetings whose open action items get injected
    # into the prompt for acknowledgement-based closure. Keeps prompts small.
    prior_actions_lookback_meetings: int = 5
    # Language of the minutes and attachment summaries, whatever language the
    # meeting was in. One language keeps all minutes comparable, and English is
    # what the local search model understands. An ISO code ("en", "fr") or
    # "transcript" for the meeting's own language. A meeting can override it
    # via "output_language" in its notes sidecar.
    output_language: str = "en"

    @field_validator("output_language", mode="before")
    @classmethod
    def _default_language(cls, value):
        # Configs saved by older versions contain null, which meant "not set".
        return value or "en"


class StorageConfig(BaseModel):
    database: str = "sqlite"
    # Absolute or tilde-prefixed path. Relative paths still work for
    # backwards compatibility (resolved against the project root by
    # `resolve_db_path`), but new installs default to a per-user absolute
    # location so the running service finds the same DB regardless of cwd.
    sqlite_path: str = "~/MeetingMinutesTaker/db/meetings.db"


class PipelineConfig(BaseModel):
    mode: str = "automatic"  # automatic | semi_automatic | manual
    # Wait before each automatic retry of a failed stage. The number of entries
    # is the number of retries; an empty list turns automatic retries off.
    retry_delays_minutes: list[float] = Field(default_factory=lambda: [1, 5, 15])
    # How often the server looks for stuck or waiting work. The idle interval
    # applies when nothing is unfinished.
    supervisor_interval_seconds: int = Field(default=120, ge=5)
    supervisor_idle_interval_seconds: int = Field(default=900, ge=5)
    # Stop and retry a transcription after this long without progress.
    stall_minutes: int = Field(default=10, ge=1)
    # Transcribe in a separate process, so a hang or crash can't affect the
    # server. Off: a hung transcription is reported but can't be stopped.
    isolate_transcription: bool = True
    # macOS: no idle sleep while a meeting is processed (lid close still sleeps).
    prevent_sleep: bool = True
    # Pick up meetings left unfinished in the last N days that were never
    # queued (e.g. interrupted before an upgrade). 0 turns this off.
    adopt_unfinished_days: int = 7


class BackupConfig(BaseModel):
    enabled: bool = True
    backup_dir: str = "backups"
    interval_hours: int = 1  # min time between auto-backups
    # A folder that a sync client uploads (OneDrive, Google Drive, iCloud
    # Drive, Dropbox). When set, every backup also keeps a full copy there:
    # database snapshots, recordings, transcripts, minutes, notes, attachments,
    # settings and templates. Empty = off. See offsite_backup.py.
    offsite_dir: str = ""
    # Recordings are by far the largest part; turn off to keep them local only.
    offsite_include_audio: bool = True


class ObsidianConfig(BaseModel):
    enabled: bool = False
    vault_path: str = ""  # e.g., "~/Documents/Obsidian Vault"


class EncryptionKeyError(RuntimeError):
    """Encryption is on, but there is no key it can work with."""


class SecurityConfig(BaseModel):
    encryption_enabled: bool = False
    # Set MM_ENCRYPTION_KEY (in .env) instead: config.yaml is tracked by git.
    # Still read from here for existing installs. Use active_encryption_key()
    # when writing files, so a missing key is an error and not plain text.
    encryption_key: str = ""
    # API key for authenticating REST requests. When empty (default), no
    # authentication is required — existing installations keep working.
    # Set via MM_API_KEY env var or this field to require an X-Api-Key header.
    api_key: str = ""

    @model_validator(mode="after")
    def _apply_env_keys(self) -> "SecurityConfig":
        env_key = os.environ.get("MM_ENCRYPTION_KEY", "").strip()
        if env_key:
            self.encryption_key = env_key
        env_api_key = os.environ.get("MM_API_KEY", "").strip()
        if env_api_key:
            self.api_key = env_api_key
        return self

    def active_encryption_key(self) -> str:
        """The key to encrypt new files with, or "" when encryption is off.

        Raises EncryptionKeyError when encryption is on without a usable key.
        """
        if not self.encryption_enabled:
            return ""
        if not is_encryption_key(self.encryption_key):
            problem = "is not valid" if self.encryption_key else "is missing"
            raise EncryptionKeyError(
                f"Encryption is on, but the encryption key {problem}. Set it under "
                "Settings → Security or as MM_ENCRYPTION_KEY in .env, or turn "
                "encryption off."
            )
        return self.encryption_key


def is_encryption_key(value: str) -> bool:
    """Whether ``value`` is a key that Fernet accepts."""
    from cryptography.fernet import Fernet

    try:
        Fernet(value.encode())
    except ValueError:
        return False
    return True


class McpConfig(BaseModel):
    """What AI assistants connected through ``mm mcp`` may do."""

    # True: they can read and search, but not add or change anything.
    read_only: bool = False


class APIConfig(BaseModel):
    host: str = "127.0.0.1"
    port: int = 8080
    # 0 = disabled (default, backward compatible). Set to e.g. 120 to cap
    # each client IP to 120 API requests per minute.
    rate_limit_rpm: int = 0
    cors_origins: list[str] = [
        "http://localhost:8080",
        "http://127.0.0.1:8080",
        "http://localhost:3000",
        "http://127.0.0.1:3000",
    ]
    # Extra host names the server may be reached under, e.g. "mymac.local".
    # localhost, IP addresses and the hosts in cors_origins always work;
    # any other name is refused, which stops a website from pointing its own
    # domain at this machine. ["*"] accepts every name.
    allowed_hosts: list[str] = []


class RetentionConfig(BaseModel):
    audio_days: int = 90          # -1 = keep forever
    transcript_days: int = -1     # -1 = keep forever
    minutes_days: int = -1        # -1 = keep forever
    backup_days: int = 30         # -1 = keep forever


class DiskConfig(BaseModel):
    """Disk-space preflight + mid-recording watchdog (DSK-1)."""

    # Assumed recording length when the caller hasn't provided one.
    default_planned_minutes: int = 60
    # FLAC typically compresses speech to ~50% of raw PCM. We over-estimate
    # (0.6) so preflight reserves more headroom than it strictly needs.
    flac_compression_factor: float = 0.6
    # Watchdog poll interval while recording.
    watchdog_interval_seconds: int = 30
    # Trigger graceful stop when free < factor * remaining_estimate.
    watchdog_graceful_stop_factor: float = 0.5


class PerformanceConfig(BaseModel):
    """Hardware acceleration and performance tuning settings."""

    # Enable PYTORCH_ENABLE_MPS_FALLBACK: lets Metal GPU silently fall back to CPU
    # for ops not yet supported on MPS (instead of crashing). Recommended on
    # Apple Silicon — ~5-10x faster diarization than pure CPU. No effect on
    # non-Apple-Silicon hardware.
    pytorch_mps_fallback: bool = True


class NotificationsConfig(BaseModel):
    """Desktop notifications on pipeline events (NOT-1).

    ``enabled`` defaults to ``True`` on macOS (where ``pync`` ships desktop
    notifications via the Notification Center) and ``False`` elsewhere —
    pync is macOS-only. ``sound`` toggles the default notification sound.
    ``click_url_base`` is prepended to the meeting id when a user clicks
    the notification; defaults to the local ``mm serve`` host.
    """

    enabled: bool | None = None  # resolved in model_validator
    sound: bool = True
    click_url_base: str = "http://localhost:8080/meeting"

    @model_validator(mode="after")
    def _default_enabled(self) -> "NotificationsConfig":
        if self.enabled is None:
            import sys

            self.enabled = sys.platform == "darwin"
        return self


class BriefFocusConfig(BaseModel):
    """BRF-2 focus-area retrieval settings."""

    max_items: int = 10
    top_k: int = 5
    # When the best embedding similarity for a focus item is below this
    # score, the finding emits "No relevant history found." and skips the
    # LLM synthesis call entirely.
    min_score: float = 0.55


class BriefTalkingPointsConfig(BaseModel):
    """BRF-2 LLM talking-points generator settings."""

    # ``None`` (default) means "follow ``summarize_with_llm``". Set to
    # True/False to override.
    enabled: bool | None = None
    max: int = 5
    require_citation: bool = True


class BriefExportConfig(BaseModel):
    output_dir: str = "data/briefs"


class BriefCacheConfig(BaseModel):
    max_age_minutes: int = 240


class BriefConfig(BaseModel):
    """Pre-meeting briefing page settings (BRF-1 + BRF-2)."""

    # When True, the briefing endpoint runs a single two-sentence LLM
    # synthesis over the aggregated sections and attaches it as
    # ``summary``. Off by default — default briefings are purely DB-sourced.
    summarize_with_llm: bool = False

    # ---- BRF-2 ----
    lookback_days: int = 90
    topic_rag_top_k: int = 8
    # ``inherit`` reuses the System-2 LLM provider configured in
    # ``generation.llm``. Other values (claude / openai / openrouter / ollama)
    # are reserved for a future per-feature provider override; v1 only
    # honors ``inherit``.
    llm_provider: str = "inherit"
    focus: BriefFocusConfig = BriefFocusConfig()
    talking_points: BriefTalkingPointsConfig = BriefTalkingPointsConfig()
    export: BriefExportConfig = BriefExportConfig()
    cache: BriefCacheConfig = BriefCacheConfig()

    def talking_points_enabled(self) -> bool:
        """Resolve the tri-state ``talking_points.enabled`` flag.

        ``None`` follows ``summarize_with_llm``; explicit booleans win.
        """
        if self.talking_points.enabled is None:
            return self.summarize_with_llm
        return bool(self.talking_points.enabled)


class UserConfig(BaseModel):
    """Identity of the person using this tool.

    Set via Settings → Your Identity or in config.yaml.  When ``person_id``
    is set, the name is resolved from the persons table at runtime; the
    ``name`` field acts as a manual fallback.
    """

    person_id: str = ""
    name: str = ""
    role: str = ""


class CopilotConfig(BaseModel):
    """1:1 Copilot settings — person-centric meeting prep for leaders."""

    your_name: str = ""
    lookback_days: int = 90
    sentiment_shift_threshold: int = 2
    talk_ratio_alert: float = 0.65
    llm_talking_points: bool = False


class ExportConfig(BaseModel):
    """Export settings (EXP-1)."""

    # Optional output directory override for the CLI; relative paths
    # resolve against ``data_dir`` when the CLI builds a default path.
    default_out_dir: str = "data/exports"


class AttachmentsConfig(BaseModel):
    """Per-meeting attachments (spec/09-attachments.md).

    Files / links / images attached to a meeting get extracted, summarized
    by the LLM, and injected into minutes generation. This config gates the
    upload boundary; downstream behavior (worker, summarizer, pipeline
    injection) ships in subsequent batches.
    """

    enabled: bool = True
    max_file_size_mb: int = 50
    # MIME allowlist enforced at upload. The type is read from the file's
    # content (attachments/sniff.py), not from what the client declares.
    allowed_mime_types: list[str] = Field(
        default_factory=lambda: [
            "application/pdf",
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            "application/vnd.openxmlformats-officedocument.presentationml.presentation",
            "image/png",
            "image/jpeg",
            "image/heic",
        ]
    )
    # How long minutes generation waits for in-flight summaries before
    # proceeding without them. Wired up when pipeline injection lands.
    summary_wait_seconds: int = 60


def resolve_db_path(sqlite_path: str) -> Path:
    """Resolve the sqlite_path config value to an absolute Path.

    Rules:
    - Absolute paths (starts with /) and ~ are used as-is.
    - Relative paths are resolved against the **project root** (the directory
      containing pyproject.toml), NOT the current working directory. This
      ensures the CLI (run from any directory) and launchd-spawned `mm serve`
      (run from the project root) both hit the same DB file.
    """
    p = Path(sqlite_path).expanduser()
    if not p.is_absolute():
        # project_root = parent of src/meeting_minutes/
        project_root = Path(__file__).resolve().parent.parent.parent
        p = project_root / p
    return p


class AppConfig(BaseModel):
    user: UserConfig = UserConfig()
    data_dir: str = "~/MeetingMinutesTaker/data"
    log_level: str = "INFO"
    pipeline: PipelineConfig = PipelineConfig()
    recording: RecordingConfig = RecordingConfig()
    transcription: TranscriptionConfig = TranscriptionConfig()
    diarization: DiarizationConfig = DiarizationConfig()
    generation: GenerationConfig = GenerationConfig()
    storage: StorageConfig = StorageConfig()
    backup: BackupConfig = BackupConfig()
    obsidian: ObsidianConfig = ObsidianConfig()
    api: APIConfig = APIConfig()
    retention: RetentionConfig = RetentionConfig()
    # A factory: a shared default would be made on import, before .env is read,
    # and miss the keys when config.yaml has no security section.
    security: SecurityConfig = Field(default_factory=SecurityConfig)
    mcp: McpConfig = McpConfig()
    performance: PerformanceConfig = PerformanceConfig()
    disk: DiskConfig = DiskConfig()
    notifications: NotificationsConfig = NotificationsConfig()
    brief: BriefConfig = BriefConfig()
    copilot: CopilotConfig = CopilotConfig()
    export: ExportConfig = ExportConfig()
    attachments: AttachmentsConfig = AttachmentsConfig()

    def model_post_init(self, __context) -> None:
        """Apply performance settings to process env vars (affects torch, etc.)."""
        import os
        import sys
        from pathlib import Path as _Path

        if self.user.name and not self.copilot.your_name:
            self.copilot.your_name = self.user.name

        if self.performance.pytorch_mps_fallback:
            os.environ["PYTORCH_ENABLE_MPS_FALLBACK"] = "1"
        else:
            os.environ.pop("PYTORCH_ENABLE_MPS_FALLBACK", None)

        # EXP-1: WeasyPrint's ctypes.util.find_library() can't locate the
        # Homebrew-installed pango/cairo/gdk-pixbuf/libffi without
        # DYLD_FALLBACK_LIBRARY_PATH pointing at the brew prefix. Set it
        # here so it's in place before anyone imports weasyprint (which is
        # deferred to first PDF export). Runs for every entry point that
        # loads config — mm serve, mm export, mm doctor, mm repair, etc.
        # Apple Silicon puts brew at /opt/homebrew, Intel at /usr/local.
        if sys.platform == "darwin":
            for brew_lib in ("/opt/homebrew/lib", "/usr/local/lib"):
                if _Path(brew_lib).is_dir():
                    existing = os.environ.get("DYLD_FALLBACK_LIBRARY_PATH", "")
                    if brew_lib not in existing.split(":"):
                        os.environ["DYLD_FALLBACK_LIBRARY_PATH"] = (
                            f"{brew_lib}:{existing}" if existing else brew_lib
                        )
                    break


class ConfigLoader:
    """Load and validate YAML configuration."""

    @staticmethod
    def load(config_path: Path) -> AppConfig:
        """Load YAML config, apply defaults, validate required fields."""
        if not config_path.exists():
            # Return defaults if config file doesn't exist
            return AppConfig()

        with open(config_path, "r", encoding="utf-8") as f:
            raw = yaml.safe_load(f) or {}

        try:
            return AppConfig(**raw)
        except ValidationError as exc:
            raise ValueError(f"Invalid configuration in {config_path}: {exc}") from exc

    @staticmethod
    def load_default() -> AppConfig:
        """Load from default locations.

        Order of precedence:
          1. ``$CWD/config/config.yaml`` — preserved for the launchd service
             and for users running commands from the project root.
          2. Walk up from CWD to find a parent that contains
             ``config/config.yaml`` — handles invoking ``mm`` from a
             subdirectory (e.g. ``data/recordings/``).
          3. ``~/.meeting-minutes/config.yaml`` — per-user override.

        Falls through to ``AppConfig()`` defaults when none exist.
        """
        path = ConfigLoader.default_path()
        return ConfigLoader.load(path) if path is not None else AppConfig()

    @staticmethod
    def default_path() -> Path | None:
        """The config file ``load_default`` reads, or None when there is none."""
        # Walk up from cwd rather than deriving from __file__, which
        # follows symlinks and breaks in editable installs / git worktrees.
        cwd = Path.cwd().resolve()
        candidates: list[Path] = [cwd / "config" / "config.yaml"]
        for ancestor in cwd.parents:
            candidate = ancestor / "config" / "config.yaml"
            if candidate.exists():
                candidates.append(candidate)
                break
        candidates.append(Path.home() / ".meeting-minutes" / "config.yaml")
        for path in candidates:
            if path.exists():
                return path
        return None
