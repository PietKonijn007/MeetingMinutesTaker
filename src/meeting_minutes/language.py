"""Per-meeting transcription language: persistence and model resolution.

The language a user picks when they start a recording has to survive until the
pipeline transcribes the audio, which may happen in a different process (the
API worker, ``mm retranscribe``) and after a restart. It is stored in the
per-meeting notes sidecar (``data/notes/<meeting_id>.json``) under the
``language`` key, next to the other recording-time choices (speakers, title).

This module also decides *which Whisper model* may transcribe a language:
``distil-*`` and ``*.en`` checkpoints only know English, so asking them to
transcribe French produces confident-looking English gibberish. Those models
are swapped for a multilingual one whenever the language is anything other
than explicit English.
"""

from __future__ import annotations

import json
import logging
import threading
from pathlib import Path

logger = logging.getLogger(__name__)

# Held while a sidecar is read, changed and written: during a recording the
# form and the speaker taps are saved at the same time.
SIDECAR_LOCK = threading.RLock()

# Multilingual model used when the configured model cannot handle the language.
DEFAULT_MULTILINGUAL_MODEL = "large-v3"

# Language-detection confidence below which a transcript is flagged for review.
LOW_CONFIDENCE_THRESHOLD = 0.7


def normalize_language(code: str | None) -> str | None:
    """Return a lower-case ISO code, or ``None`` for auto-detect.

    ``None``, ``""``, ``"auto"`` and ``"und"`` all mean "let Whisper detect".
    Region suffixes are dropped (``"fr-FR"`` -> ``"fr"``).
    """
    if code is None:
        return None
    value = str(code).strip().lower().replace("_", "-")
    if value in ("", "auto", "und", "detect"):
        return None
    return value.split("-")[0]


def is_english_only(model_name: str) -> bool:
    """True for checkpoints that cannot transcribe non-English audio."""
    name = (model_name or "").lower()
    return name.startswith("distil-") or name.endswith(".en") or ".en-" in name


def resolve_model(
    model_name: str,
    language: str | None,
    multilingual_model: str = DEFAULT_MULTILINGUAL_MODEL,
) -> str:
    """Pick the model to load for ``language``.

    English-only models are kept only when the language is explicitly English.
    With auto-detect they are swapped too: auto-detect on an English-only model
    always "detects" English, which is exactly the failure this guards against.
    """
    lang = normalize_language(language)
    if is_english_only(model_name) and lang != "en":
        logger.info(
            "Model %s is English-only; using %s for language=%s",
            model_name, multilingual_model, lang or "auto",
        )
        return multilingual_model
    return model_name


def _sidecar_path(data_dir: Path, meeting_id: str) -> Path:
    return Path(data_dir).expanduser() / "notes" / f"{meeting_id}.json"


def read_sidecar(data_dir: Path, meeting_id: str) -> dict:
    path = _sidecar_path(data_dir, meeting_id)
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def update_sidecar(data_dir: Path, meeting_id: str, **fields) -> dict:
    """Merge ``fields`` into the notes sidecar (never clobbers other keys)."""
    path = _sidecar_path(data_dir, meeting_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    with SIDECAR_LOCK:
        data = read_sidecar(data_dir, meeting_id)
        data.update(fields)
        path.write_text(json.dumps(data, indent=2), encoding="utf-8")
    return data


def get_meeting_language(data_dir: Path, meeting_id: str) -> str | None:
    """Language chosen for this meeting, or ``None`` if none was chosen."""
    return normalize_language(read_sidecar(data_dir, meeting_id).get("language"))


def set_meeting_language(data_dir: Path, meeting_id: str, language: str | None) -> None:
    """Persist the language choice (``None`` clears it back to config default)."""
    update_sidecar(data_dir, meeting_id, language=normalize_language(language))


def effective_language(
    explicit: str | None,
    data_dir: Path,
    meeting_id: str,
    config_language: str | None,
) -> str | None:
    """Resolve precedence: explicit argument > meeting's own choice > global config.

    A meeting recorded from the Record page always has a choice saved, and
    "auto-detect" (stored as null) is a choice too: it is not overridden by the
    global config. The config value applies only to meetings with nothing
    saved, such as recordings made before per-meeting language existed.
    """
    if normalize_language(explicit):
        return normalize_language(explicit)
    sidecar = read_sidecar(data_dir, meeting_id)
    if "language" in sidecar:
        return normalize_language(sidecar["language"])
    return normalize_language(config_language)


LANGUAGE_NAMES = {
    "en": "English", "nl": "Dutch", "fr": "French", "de": "German",
    "es": "Spanish", "it": "Italian", "pt": "Portuguese", "ja": "Japanese",
    "zh": "Chinese", "ko": "Korean", "ru": "Russian", "ar": "Arabic",
    "hi": "Hindi", "sv": "Swedish", "da": "Danish", "no": "Norwegian",
    "fi": "Finnish", "pl": "Polish", "tr": "Turkish", "uk": "Ukrainian",
}


def minutes_language(
    configured: str | None,
    sidecar_value: str | None = None,
    transcript_language: str | None = None,
) -> str | None:
    """Code of the language to write minutes in, or None to leave it open.

    Precedence: the meeting's own ``output_language`` > the config value.
    ``"transcript"`` means "same language as the meeting".
    """
    choice = (sidecar_value or configured or "").strip().lower()
    if choice == "transcript":
        choice = transcript_language or ""
    return normalize_language(choice)


def language_name(code: str) -> str:
    return LANGUAGE_NAMES.get(code, code)


def minutes_language_instruction(
    configured: str | None,
    sidecar_value: str | None,
    transcript_language: str | None,
) -> str:
    """Prompt addendum telling the LLM which language to write minutes in."""
    code = minutes_language(configured, sidecar_value, transcript_language)
    if code is None:
        return ""
    name = language_name(code)
    return (
        f"\n\n## Output Language\n"
        f"Write all minutes content in {name}, whatever language the meeting "
        f"was held in: the title, TL;DR, summary, notes, decisions, action "
        f"items, risks, topics, organizer notes and email draft. Translate "
        f"quotes as well. Keep JSON keys, field names and "
        f"enumerated values exactly as specified in the schema, and keep "
        f"product names, acronyms and proper nouns in their original form. "
        f"The transcript may be in a different language or switch between "
        f"languages; translate faithfully and do not invent content."
    )
