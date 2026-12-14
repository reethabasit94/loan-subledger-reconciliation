"""Payment allocation across buckets in policy order; whatever is left is a prepayment or suspense."""

from __future__ import annotations

from decimal import Decimal

from .money import ZERO


def allocate(amount: Decimal, due: dict[str, Decimal], order: tuple[str, ...]) -> tuple[dict[str, Decimal], Decimal]:
    """Pay each bucket in ``order`` up to what is due. Returns (allocation per bucket, unallocated)."""
    left = amount
    out = {b: ZERO for b in due}
    for bucket in order:
        take = min(left, max(due.get(bucket, ZERO), ZERO))
        out[bucket] = take
        left -= take
        if left <= 0:
            break
    return out, left
