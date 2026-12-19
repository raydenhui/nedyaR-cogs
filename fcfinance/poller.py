from __future__ import annotations

from typing import Sequence

from .models import LedgerEntry, PendingSubmissionItem, SubmarineSlot, ledger_entry_key

MAX_SEEN_KEYS = 1000
SUBMARINE_BATCH_WINDOW_SECONDS = 600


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


def diff_returning_submarine_batches(
    slots: Sequence[SubmarineSlot],
    now_unix: int,
    seen_sub_keys: Sequence[str],
    initialized: bool,
    *,
    batch_window_seconds: int = SUBMARINE_BATCH_WINDOW_SECONDS,
) -> tuple[list[list[SubmarineSlot]], list[str]]:
    """Group unseen returning submarine voyages completing within ``batch_window_seconds``.

    Each batch is emitted only after its last submarine completes (``return_time_unix <= now_unix``).
    Pending future clusters remain unseen so they alert together once the final vessel returns.
    """
    if not initialized:
        ready_keys = [
            f"{slot.slot}:{slot.return_time_unix}"
            for slot in slots
            if 0 < slot.return_time_unix <= now_unix
        ]
        return [], ready_keys[-MAX_SEEN_KEYS:]

    window = max(0, int(batch_window_seconds))
    seen_set = set(seen_sub_keys)
    candidates: list[tuple[SubmarineSlot, str]] = []
    for slot in slots:
        if slot.return_time_unix <= 0:
            continue
        key = f"{slot.slot}:{slot.return_time_unix}"
        if key not in seen_set:
            candidates.append((slot, key))

    candidates.sort(key=lambda pair: (pair[0].return_time_unix, pair[0].slot))
    clusters: list[list[tuple[SubmarineSlot, str]]] = []
    for pair in candidates:
        if (
            clusters
            and (pair[0].return_time_unix - clusters[-1][-1][0].return_time_unix) <= window
        ):
            clusters[-1].append(pair)
        else:
            clusters.append([pair])

    batches: list[list[SubmarineSlot]] = []
    updated = list(seen_sub_keys)
    for cluster in clusters:
        if cluster[-1][0].return_time_unix > now_unix:
            continue
        ordered = sorted(cluster, key=lambda pair: pair[0].slot)
        batches.append([slot for slot, _ in ordered])
        for _, key in ordered:
            if key not in seen_set:
                seen_set.add(key)
                updated.append(key)

    return batches, updated[-MAX_SEEN_KEYS:]


def diff_returning_submarines(
    slots: Sequence[SubmarineSlot],
    now_unix: int,
    seen_sub_keys: Sequence[str],
    initialized: bool,
    *,
    batch_window_seconds: int = SUBMARINE_BATCH_WINDOW_SECONDS,
) -> tuple[list[SubmarineSlot], list[str]]:
    """Return newly ready submarine slots once per voyage, flattened from completion batches."""
    batches, updated = diff_returning_submarine_batches(
        slots,
        now_unix,
        seen_sub_keys,
        initialized,
        batch_window_seconds=batch_window_seconds,
    )
    return [slot for batch in batches for slot in batch], updated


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
