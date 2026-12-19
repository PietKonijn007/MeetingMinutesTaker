"""Keep the user's action-item decisions when minutes are regenerated.

Regeneration extracts action items from scratch. Items the user confirmed,
rejected, edited or progressed stay exactly as they are; a freshly extracted
item that is the same action is dropped instead of coming back as a proposal.
"""

from __future__ import annotations

import re

from sqlalchemy.orm import Session

from meeting_minutes.models import ActionItem, ActionItemProposalState, ActionItemStatus
from meeting_minutes.system3.db import ActionItemORM, ActionItemOriginORM

# Word overlap (Dice) needed to call two descriptions the same action. High on
# purpose: a missed match only shows an extra proposal, while a wrong match
# would silently hide a new action.
MATCH_THRESHOLD = 0.75
# With two different named owners, only near-identical wording counts.
MATCH_THRESHOLD_OTHER_OWNER = 0.95

_FILLER = frozenset(
    "a an and the to of for with on in at by from up it its this that will should must "
    "de het een en van voor met op te aan om zal moet".split()
)
_SPEAKER_LABEL = re.compile(r"^(SPEAKER_\d+|Unknown speaker)$", re.IGNORECASE)


def _words(text: str | None) -> set[str]:
    return set(re.findall(r"\w+", (text or "").lower())) - _FILLER


def _numbers(words: set[str]) -> set[str]:
    return {w for w in words if any(c.isdigit() for c in w)}


def similarity(a: str | None, b: str | None) -> float:
    first, second = _words(a), _words(b)
    # "Review Q3 budget" and "Review Q4 budget" are different actions.
    if not first or not second or _numbers(first) != _numbers(second):
        return 0.0
    return 2 * len(first & second) / (len(first) + len(second))


def _named(owner: str | None) -> str | None:
    name = (owner or "").strip().lower()
    return None if not name or _SPEAKER_LABEL.match(name) else name


def _origins(session: Session, meeting_id: str) -> dict[str, ActionItemOriginORM]:
    rows = session.query(ActionItemOriginORM).filter_by(meeting_id=meeting_id)
    return {row.action_item_id: row for row in rows}


def _is_reviewed(item: ActionItemORM, origin: ActionItemOriginORM | None) -> bool:
    if (item.proposal_state or "proposed") != ActionItemProposalState.PROPOSED.value:
        return True
    if (item.status or "open") != ActionItemStatus.OPEN.value:
        return True
    return origin is not None and (
        (item.description, item.owner, item.due_date)
        != (origin.description, origin.owner, origin.due_date)
    )


def reviewed_items(session: Session, meeting_id: str) -> list[ActionItemORM]:
    """Action items of a meeting that carry a decision made by the user."""
    origins = _origins(session, meeting_id)
    items = session.query(ActionItemORM).filter_by(meeting_id=meeting_id).all()
    return [i for i in items if _is_reviewed(i, origins.get(i.action_item_id))]


def _score(kept: ActionItemORM, origin: ActionItemOriginORM | None, new: ActionItem) -> float:
    """How surely ``new`` is the same action as ``kept``; 0 means it isn't."""
    if kept.action_item_id == new.id:
        return 3.0
    score = max(
        similarity(kept.description, new.description),
        similarity(origin.description, new.description) if origin else 0.0,
    )
    kept_owner, new_owner = _named(kept.owner), _named(new.owner)
    original_owner = _named(origin.owner) if origin else None
    same_owner = new_owner is not None and new_owner in (kept_owner, original_owner)
    other_owner = bool(kept_owner and new_owner and not same_owner)
    if score < (MATCH_THRESHOLD_OTHER_OWNER if other_owner else MATCH_THRESHOLD):
        return 0.0
    return score + (1.0 if same_owner else 0.0)


def replace_action_items(
    session: Session, meeting_id: str, extracted: list[ActionItem]
) -> int:
    """Store newly extracted items, keeping reviewed ones.

    Returns how many existing items were kept. The caller commits.
    """
    origins = _origins(session, meeting_id)
    existing = session.query(ActionItemORM).filter_by(meeting_id=meeting_id).all()
    kept = [i for i in existing if _is_reviewed(i, origins.get(i.action_item_id))]

    # Best matches first, each item used once.
    pairs = sorted(
        (
            (_score(k, origins.get(k.action_item_id), new), ki, ni)
            for ki, k in enumerate(kept)
            for ni, new in enumerate(extracted)
        ),
        key=lambda p: (-p[0], p[1], p[2]),
    )
    used_kept: set[int] = set()
    used_new: set[int] = set()
    for score, ki, ni in pairs:
        if score == 0.0:
            break
        if ki in used_kept or ni in used_new:
            continue
        used_kept.add(ki)
        used_new.add(ni)
        # The speaker may have been named since: that isn't a user decision.
        if kept[ki].owner and _SPEAKER_LABEL.match(kept[ki].owner) and _named(extracted[ni].owner):
            kept[ki].owner = extracted[ni].owner

    for item in existing:
        if item not in kept:
            session.delete(item)
            if item.action_item_id in origins:
                session.delete(origins[item.action_item_id])
    session.flush()

    for ni, new in enumerate(extracted):
        if ni in used_new:
            continue
        session.add(ActionItemORM(
            action_item_id=new.id,
            meeting_id=meeting_id,
            description=new.description,
            owner=new.owner,
            due_date=new.due_date,
            status=new.status.value,
            mentioned_at_seconds=new.mentioned_at_seconds,
            priority=new.priority,
            proposal_state=new.proposal_state.value,
        ))
        session.add(ActionItemOriginORM(
            action_item_id=new.id,
            meeting_id=meeting_id,
            description=new.description,
            owner=new.owner,
            due_date=new.due_date,
        ))
    return len(kept)


def reviewed_items_guide(items: list[ActionItemORM]) -> str:
    """System-prompt section that helps the LLM recognise reviewed actions."""
    if not items:
        return ""
    rejected = ActionItemProposalState.REJECTED.value
    accepted_lines = [f"- {i.description}" for i in items if i.proposal_state != rejected]
    rejected_lines = [f"- {i.description}" for i in items if i.proposal_state == rejected]
    parts = [
        "\n\n## Action items already reviewed\n"
        "These minutes are being regenerated, and the user has already reviewed some "
        "action items. Extract action items from the transcript as usual, with these exceptions."
    ]
    if accepted_lines:
        parts.append(
            "When an action is one of the following, use exactly this wording for it:\n"
            + "\n".join(accepted_lines)
        )
    if rejected_lines:
        parts.append(
            "The user rejected the following. Do not list them as action items:\n"
            + "\n".join(rejected_lines)
        )
    return "\n\n".join(parts)
