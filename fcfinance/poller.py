from __future__ import annotations

from typing import Sequence

from .models import LedgerEntry, PendingSubmissionItem, SubmarineSlot, ledger_entry_key

MAX_SEEN_KEYS = 1000


def diff_new_entries(
    entries: Sequence[LedgerEntry],
    seen_keys: Sequence[str],
    initialized: bool,
) -> tuple[list[LedgerEntry], list[str]]:
    """Return newly added ledger entries and updated bounded deduplication key history.

    When ``initialized`` is False, all current entries are marked seen and no
    notifications are emitted so turning on polling does not replay old rows.
    """
    ordered_keys = [ledger_entry_key(entry) for entry in entries]

    if not initialized:
        return [], ordered_keys[-MAX_SEEN_KEYS:]

    seen_set = set(seen_keys)
    new_entries: list[LedgerEntry] = []
    updated = list(seen_keys)

    for entry, key in zip(entries, ordered_keys):
        if key not in seen_set:
            new_entries.append(entry)
            seen_set.add(key)
            updated.append(key)

    return new_entries, updated[-MAX_SEEN_KEYS:]


def diff_returning_submarines(
    slots: Sequence[SubmarineSlot],
    now_unix: int,
    seen_sub_keys: Sequence[str],
    initialized: bool,
) -> tuple[list[SubmarineSlot], list[str]]:
    """Return newly ready submarine slots (0 < return_time_unix <= now_unix) once per voyage."""
    ready_pairs = [
        (slot, f"{slot.slot}:{slot.return_time_unix}")
        for slot in slots
        if slot.return_time_unix > 0 and slot.return_time_unix <= now_unix
    ]
    if not initialized:
        return [], [k for _, k in ready_pairs][-MAX_SEEN_KEYS:]

    seen_set = set(seen_sub_keys)
    returned: list[SubmarineSlot] = []
    updated = list(seen_sub_keys)
    for slot, key in ready_pairs:
        if key not in seen_set:
            returned.append(slot)
            seen_set.add(key)
            updated.append(key)
    return returned, updated[-MAX_SEEN_KEYS:]


def diff_new_submissions(
    submissions: Sequence[PendingSubmissionItem],
    seen_ids: Sequence[int],
    initialized: bool,
) -> tuple[list[PendingSubmissionItem], list[int]]:
    """Return newly seen pending member submissions for officer alerts."""
    pending = [s for s in submissions if s.status == "pending"]
    if not initialized:
        return [], [s.id for s in pending][-MAX_SEEN_KEYS:]

    seen_set = set(seen_ids)
    fresh: list[PendingSubmissionItem] = []
    updated = list(seen_ids)
    for s in pending:
        if s.id not in seen_set:
            fresh.append(s)
            seen_set.add(s.id)
            updated.append(s.id)
    return fresh, updated[-MAX_SEEN_KEYS:]
