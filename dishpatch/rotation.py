"""Pure rotation logic, kept free of Discord and the database so it is easy to test."""
from collections.abc import Sequence


def next_in_rotation(roster: Sequence[int], last: int | None) -> int | None:
    """Return the roommate id that comes after `last` in a sorted roster.

    - Empty roster: nobody to dispatch, returns None.
    - No previous assignee: start at the front.
    - Previous assignee left the house: continue with the next id after theirs,
      so the order stays fair instead of jumping back to the start.
    """
    if not roster:
        return None
    ordered = sorted(roster)
    if last is None:
        return ordered[0]
    if last in ordered:
        return ordered[(ordered.index(last) + 1) % len(ordered)]
    for rid in ordered:
        if rid > last:
            return rid
    return ordered[0]
