"""Render a diarized transcript the way the LLM should read it.

``full_text`` is the bare transcription without speakers. Who said what only
exists on the segments, so the prompt is built from those.
"""

from __future__ import annotations

from meeting_minutes.models import TranscriptSegment

# Start a new line within a long turn, so timestamps stay close to the words.
MAX_TURN_SECONDS = 60.0

# Added to the system prompt whenever the transcript carries speaker labels.
LABELLED_TRANSCRIPT_GUIDE = """

## Reading the transcript
Each line starts with the speaker, usually preceded by a timestamp: `[12:34] Name: words`.
- Use the speaker to decide who made a commitment, decision or statement. "I will" means the person speaking, unless they are quoting someone.
- Labels come from automatic speaker detection and are sometimes wrong. When the words clearly contradict the label, trust the words.
- A label such as `SPEAKER_01` is a person who has not been identified. Use their name if the conversation makes it clear; otherwise keep the label exactly as written. Never guess a name.
- Timestamps count from the start of the recording. They are not clock times, so do not copy them into the minutes."""


def _clock(seconds: float) -> str:
    minutes, secs = divmod(int(seconds), 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours}:{minutes:02d}:{secs:02d}" if hours else f"{minutes:02d}:{secs:02d}"


def render_labelled_transcript(segments: list[TranscriptSegment]) -> str | None:
    """Return ``[mm:ss] Speaker: text`` lines, or None without speaker labels.

    Consecutive segments from one speaker share a line. Timestamps are left
    out when the source has none (e.g. most uploaded transcripts).
    """
    spoken = [s for s in segments if s.text.strip()]
    if not any(s.speaker for s in spoken):
        return None
    timed = any(s.start > 0 for s in spoken)

    turns: list[tuple[float, str, list[str]]] = []
    for seg in spoken:
        speaker = seg.speaker or "Unknown speaker"
        if (
            turns
            and turns[-1][1] == speaker
            and seg.start - turns[-1][0] < MAX_TURN_SECONDS
        ):
            turns[-1][2].append(seg.text.strip())
        else:
            turns.append((seg.start, speaker, [seg.text.strip()]))

    return "\n".join(
        f"{f'[{_clock(start)}] ' if timed else ''}{speaker}: {' '.join(parts)}"
        for start, speaker, parts in turns
    )
