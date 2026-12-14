"""The daily run: replay what changed, reconcile, record. One function per Airflow task.

Replaying every loan from origination every night is correct and wasteful. Each loan keeps a
checkpoint (its engine state at the last balance date). Tonight's run resumes from it, unless an
event arrived that takes effect on or before the checkpoint date (a backdated payment, an NSF
reversal of an older payment, a back-dated modification, a corrected re-send of an applied event).
Then that loan is replayed in full, and its postings and allocations are rewritten, so the outputs
are always what a full replay would produce.

"New" means *loaded* after the checkpoint (``extract_date``), not *recorded* after it: an extract
that arrives two days late carries events recorded before the checkpoint that it never saw.
"""

from __future__ import annotations

import time
from collections import defaultdict
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import duckdb

from . import ledger as L
from .engine import Balances, LoanState, Result, needs_full_replay, replay
from .events import Event
from .money import D
from .recon import Reported, orphans, reconcile_control, reconcile_loan
from .terms import LoanTerms


def _terms(con: duckdb.DuckDBPyConnection) -> dict[str, LoanTerms]:
    cur = con.execute("SELECT * FROM loan_terms")
    cols = [c[0] for c in cur.description]
    return {r[0]: LoanTerms.from_row(dict(zip(cols, r, strict=False))) for r in cur.fetchall()}


def _events(con: duckdb.DuckDBPyConnection, known_at: date) -> tuple[dict[str, list[Event]], dict[tuple[str, str], date]]:
    """Events known on ``known_at`` per loan, and the extract each one was last loaded from."""
    cur = con.execute("SELECT * FROM events WHERE recorded_at <= ? ORDER BY loan_id", [known_at])
    cols = [c[0] for c in cur.description]
    out: dict[str, list[Event]] = defaultdict(list)
    loaded: dict[tuple[str, str], date] = {}
    for r in cur.fetchall():
        row = dict(zip(cols, r, strict=False))
        out[row["loan_id"]].append(Event.from_row(row))
        loaded[(row["loan_id"], row["event_id"])] = row["extract_date"]
    return out, loaded


def replay_all(con: duckdb.DuckDBPyConnection, as_of: date) -> dict[str, object]:
    """Bring every loan's expected balance to ``as_of``; resume from checkpoints where allowed."""
    terms, (events, loaded) = _terms(con), _events(con, as_of)
    # a backfill (as_of behind the newest extract) must not mark later extracts as seen: events in them
    # recorded after as_of were not applied. Capping at as_of is conservative: at worst a full replay.
    newest = con.execute("SELECT max(extract_date) FROM events").fetchone()[0]
    through = min(newest, as_of) if newest else None
    ckpts = {r[0]: (r[1], r[2], r[3]) for r in con.execute(
        "SELECT loan_id, balance_date, loaded_through, state_json FROM loan_checkpoints").fetchall()}
    full = resumed = 0
    con.execute("BEGIN")
    try:
        for loan_id, t in terms.items():
            evs = events.get(loan_id, [])
            ck = ckpts.get(loan_id)
            if ck and ck[0] < as_of:
                new = [e for e in evs if loaded[(loan_id, e.event_id)] > ck[1]]
                if not needs_full_replay(new, ck[0]):
                    res = replay(t, new, as_of, start=LoanState.from_json(ck[2]))
                    _write(con, loan_id, as_of, res, rewrite=False, through=through)
                    resumed += 1
                    continue
            res = replay(t, evs, as_of)
            _write(con, loan_id, as_of, res, rewrite=True, through=through)
            full += 1
        con.execute("COMMIT")
    except Exception:
        con.execute("ROLLBACK")
        raise
    return {"loans_replayed": full, "loans_resumed": resumed}


def _write(con: duckdb.DuckDBPyConnection, loan_id: str, as_of: date, res: Result, rewrite: bool, through: date | None) -> None:
    L.assert_balanced(res.postings)
    if rewrite:
        con.execute("DELETE FROM postings WHERE loan_id = ?", [loan_id])
        con.execute("DELETE FROM allocations WHERE loan_id = ?", [loan_id])
    if res.postings:
        con.executemany("INSERT INTO postings VALUES (?, ?, ?, ?, ?)",
                        [[p.loan_id, p.event_id, p.posted_on, p.account, p.amount] for p in res.postings])
    if res.allocations:
        con.executemany("INSERT OR REPLACE INTO allocations VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        [[a.loan_id, a.payment_id, a.effective_date, a.amount, a.fees, a.interest, a.principal, a.unapplied, a.recovery]
                         for a in res.allocations])
    b = res.balances
    con.execute("INSERT OR REPLACE INTO expected_balances VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                [loan_id, as_of, b.principal, b.interest, b.fees, b.suspense, b.dpd, b.status])
    con.execute("INSERT OR REPLACE INTO loan_checkpoints VALUES (?, ?, ?, ?, ?)",
                [loan_id, as_of, through, res.state.to_json(), datetime.now(UTC)])


def reconcile(con: duckdb.DuckDBPyConnection, as_of: date) -> dict[str, int]:
    terms, (events, _) = _terms(con), _events(con, as_of)
    exp = {r[0]: r for r in con.execute(
        "SELECT loan_id, principal, interest, fees, suspense, dpd, status FROM expected_balances WHERE as_of = ?", [as_of]).fetchall()}
    rep = {r[0]: Reported(r[0], as_of, D(r[1]), D(r[2]), D(r[3])) for r in con.execute(
        "SELECT loan_id, principal, interest, fees FROM servicer_balances WHERE as_of = ?", [as_of]).fetchall()}
    breaks: list = []
    for loan_id, t in terms.items():
        e = exp.get(loan_id)
        if e is None:
            continue
        expected = Balances(as_of, D(e[1]), D(e[2]), D(e[3]), D(e[4]), int(e[5]), e[6])
        breaks += reconcile_loan(t, events.get(loan_id, []), rep.get(loan_id), expected)
    breaks += orphans(rep.values(), set(terms))

    gl = {r[0]: D(r[1]) for r in con.execute("SELECT account, balance FROM gl_balances WHERE as_of = ?", [as_of]).fetchall()}
    cur = con.execute("SELECT * FROM gl_journals")
    cols = [c[0] for c in cur.description]
    control = reconcile_control(as_of, rep.values(), gl, [dict(zip(cols, r, strict=False)) for r in cur.fetchall()]) if gl else []

    prev = as_of - timedelta(days=1)
    first_seen = {(r[0], r[1]): r[2] for r in con.execute(
        "SELECT loan_id, component, first_seen FROM recon_breaks WHERE as_of = ?", [prev]).fetchall()}
    con.execute("BEGIN")
    con.execute("DELETE FROM recon_breaks WHERE as_of = ?", [as_of])
    con.execute("DELETE FROM control_breaks WHERE as_of = ?", [as_of])
    if breaks:
        con.executemany("INSERT INTO recon_breaks VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                        [[b.loan_id, b.as_of, b.component, b.expected, b.reported, b.diff, b.cause,
                          first_seen.get((b.loan_id, b.component), as_of)] for b in breaks])
    if control:
        con.executemany("INSERT INTO control_breaks VALUES (?, ?, ?, ?, ?, ?, ?)",
                        [[c.as_of, c.account, c.subledger_total, c.gl_balance, c.diff, c.cause, ",".join(c.journals)] for c in control])
    con.execute("COMMIT")
    return {"breaks": len(breaks), "unexplained": sum(b.cause == "unexplained" for b in breaks), "control_breaks": len(control)}


def run(con: duckdb.DuckDBPyConnection, as_of: date) -> dict[str, object]:
    started = datetime.now(UTC)
    t0 = time.perf_counter()
    stats: dict[str, object] = {**replay_all(con, as_of), **reconcile(con, as_of)}
    con.execute("INSERT OR REPLACE INTO recon_runs VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                [as_of, stats["loans_replayed"], stats["loans_resumed"], stats["breaks"], stats["unexplained"],
                 stats["control_breaks"], started, datetime.now(UTC)])
    stats["seconds"] = round(time.perf_counter() - t0, 2)
    return stats


def unexplained_amount(con: duckdb.DuckDBPyConnection, as_of: date) -> Decimal:
    r = con.execute("SELECT coalesce(sum(abs(diff)), 0) FROM recon_breaks WHERE as_of = ? AND cause = 'unexplained'", [as_of]).fetchone()
    return D(r[0])
