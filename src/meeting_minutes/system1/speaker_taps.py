"""Who was talking when, tapped by the user during the recording.

The Record page shows the names of the people in the meeting as buttons. A
tap says "this person is talking now" and is kept in the notes sidecar as
``speaker_taps: [{"at": seconds, "name": "Alice"}]``, where ``at`` is the
position in the recorded audio. After diarization, each tap is a vote for the
voice that was speaking around that moment.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from pathlib import Path

from meeting_minutes.invite import same_person
from meeting_minutes.language import SIDECAR_LOCK, read_sidecar, update_sidecar
from meeting_minutes.models import DiarizationResult

# Measured on six real recordings, tapping 1 to 3 s after someone starts: this
# window named the right voice 96% of the time and never a wrong one. Looking
# back further catches the previous speaker.
SECONDS_BEFORE = 1.5
SECONDS_AFTER = 1.5
MIN_SPEECH = 0.5  # seconds of speech needed around a tap
MIN_SHARE = 0.6  # of that speech, by one voice; below it nobody can tell
SURE_SHARE = 0.9


def add_tap(data_dir: Path, meeting_id: str, name: str, at: float) -> list[dict]:
    with SIDECAR_LOCK:
        taps = list(read_sidecar(data_dir, meeting_id).get("speaker_taps") or [])
        taps.append({"at": round(at, 2), "name": name})
        update_sidecar(data_dir, meeting_id, speaker_taps=taps)
    return taps


def undo_tap(data_dir: Path, meeting_id: str) -> list[dict]:
    with SIDECAR_LOCK:
        taps = list(read_sidecar(data_dir, meeting_id).get("speaker_taps") or [])[:-1]
        update_sidecar(data_dir, meeting_id, speaker_taps=taps)
    return taps


def match_taps(diarization: DiarizationResult, taps: list[dict]) -> tuple[dict[str, str], set[str]]:
    """``({voice: name}, sure)``: the voices the taps give a name.

    A voice gets a name when most of its taps agree. A name goes to the voice
    it was tapped for most, and to another one only after two taps there:
    diarization can split a person in two, but a single tap may be mistimed.
    ``sure`` holds the voices whose taps all agree, with either two taps or
    one while nobody else was talking; those are safe to learn from.
    """
    votes: dict[str, Counter] = defaultdict(Counter)
    clear: set[tuple[str, str]] = set()
    for tap in taps:
        start, end = tap["at"] - SECONDS_BEFORE, tap["at"] + SECONDS_AFTER
        speech: Counter = Counter()
        for seg in diarization.segments:
            overlap = min(seg.end, end) - max(seg.start, start)
            if overlap > 0:
                speech[seg.speaker] += overlap
        if not speech:
            continue
        voice, seconds = speech.most_common(1)[0]
        share = seconds / sum(speech.values())
        if seconds < MIN_SPEECH or share < MIN_SHARE:
            continue
        votes[voice][tap["name"]] += 1
        if share >= SURE_SHARE:
            clear.add((voice, tap["name"]))

    most_for: dict[str, int] = {}
    for counts in votes.values():
        for name, n in counts.items():
            most_for[name] = max(most_for.get(name, 0), n)

    names: dict[str, str] = {}
    sure: set[str] = set()
    for voice, counts in votes.items():
        name, n = counts.most_common(1)[0]
        if n * 2 <= sum(counts.values()) or (n < most_for[name] and n < 2):
            continue
        names[voice] = name
        if len(counts) == 1 and (n >= 2 or (voice, name) in clear):
            sure.add(voice)
    return names, sure


def name_speakers(diarization: DiarizationResult, notes: dict) -> tuple[dict[str, str], set[str]]:
    """Give the voices in ``diarization`` the names the user provided.

    Taps come first. The names typed in "Who's in the meeting?" then go to the
    voices that are left, in the order they first speak. Changes the segments
    in place; returns ``({voice: name}, voices to learn from)``.
    """
    typed = notes.get("speakers") or []
    if isinstance(typed, str):
        typed = typed.split(",")
    typed = [n.strip() for n in typed if n and n.strip()]

    names, sure = match_taps(diarization, notes.get("speaker_taps") or [])
    voice_order = []
    for seg in sorted(diarization.segments, key=lambda s: s.start):
        if seg.speaker not in voice_order:
            voice_order.append(seg.speaker)
    left = [n for n in typed if not any(same_person(n, used) for used in names.values())]
    names |= dict(zip([v for v in voice_order if v not in names], left))

    for seg in diarization.segments:
        seg.speaker = names.get(seg.speaker, seg.speaker)
    return names, sure
