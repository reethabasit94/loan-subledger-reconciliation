"""Servicing events and what is *effective* given what is *known*.

Every event has an ``effective_date`` (when it counts for interest) and a ``recorded_at`` date (when
the servicer learned of it). The two differ constantly: a payment received Friday and posted Monday,
an NSF return that arrives five days after the payment, a modification booked with a back date.

How a backdated event is applied is a policy:

* ``reapply`` (correct): the event takes effect on its effective date and everything after it is
  recomputed. A reversed payment is removed from history entirely, so the interest it saved is
  charged again.
* ``post_on_record`` (a common platform shortcut): the event takes effect the day it was recorded;
  a reversal adds back the reversed payment's allocation on the reversal date, so interest that
  accrued in between on the higher balance is never charged.

The recon engine replays both and uses the difference to explain breaks.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field, replace
from datetime import date
from decimal import Decimal

from .money import ZERO, D

KINDS = ("disbursement", "rate_reset", "modification", "fee", "waiver", "payment", "reversal", "charge_off")
# same effective date: terms change before money moves; charge-off last
_ORDER = {"disbursement": 0, "rate_reset": 1, "modification": 2, "fee": 3, "waiver": 4, "payment": 5, "reversal": 6, "charge_off": 7}
BACKDATING = ("reapply", "post_on_record")


@dataclass(frozen=True)
class Event:
    loan_id: str
    event_id: str
    kind: str
    effective_date: date
    recorded_at: date
    amount: Decimal = ZERO
    ref: str | None = None                 # reversal: the payment it reverses
    data: dict = field(default_factory=dict, compare=False, hash=False)

    def __post_init__(self) -> None:
        if self.kind not in KINDS:
            raise ValueError(f"{self.event_id}: unknown kind {self.kind!r}")
        if self.kind == "reversal" and not self.ref:
            raise ValueError(f"{self.event_id}: a reversal must reference a payment")
        if self.amount < 0:
            raise ValueError(f"{self.event_id}: amounts are positive; direction comes from kind")

    @classmethod
    def from_row(cls, row: dict) -> Event:
        data = row.get("data") or {}
        if isinstance(data, str):
            data = json.loads(data) if data.strip() else {}
        return cls(loan_id=str(row["loan_id"]), event_id=str(row["event_id"]), kind=row["kind"],
                   effective_date=_d(row["effective_date"]), recorded_at=_d(row["recorded_at"]),
                   amount=D(row.get("amount")), ref=row.get("ref") or None, data=data)


def effective_events(events: list[Event], known_at: date, backdating: str = "reapply") -> list[Event]:
    """The events to replay, in application order, as known on ``known_at``."""
    if backdating not in BACKDATING:
        raise ValueError(backdating)
    known = [e for e in events if e.recorded_at <= known_at]
    out: list[Event] = []
    if backdating == "reapply":
        reversed_ids = {e.ref for e in known if e.kind == "reversal"}
        out = [e for e in known if e.kind != "reversal" and not (e.kind == "payment" and e.event_id in reversed_ids)]
    else:
        out = [replace(e, effective_date=max(e.effective_date, e.recorded_at)) for e in known]
    return sorted(out, key=lambda e: (e.effective_date, _ORDER[e.kind], e.recorded_at, e.event_id))


def _d(x: object) -> date:
    return x if isinstance(x, date) else date.fromisoformat(str(x)[:10])
