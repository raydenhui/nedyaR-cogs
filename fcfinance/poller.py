from __future__ import annotations

from typing import Sequence

from .models import LedgerEntry, ledger_entry_key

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
