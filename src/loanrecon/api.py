"""Read API for the recon team (port 8650).

* ``GET /loans/{loan_id}/balance?as_of=&known_at=``  contract replay on demand, any effective/knowledge date
* ``GET /loans/{loan_id}/events``                     the event history the replay uses
* ``GET /loans/{loan_id}/explain?as_of=``             expected vs servicer, per component, with the cause
* ``GET /breaks?as_of=&cause=``                       the day's loan-level breaks (oldest first)
* ``GET /breaks/summary?as_of=``                      loans and amount per cause; control-account breaks
* ``GET /runs``                                       recent pipeline runs
"""

from __future__ import annotations

import os
from datetime import date

import duckdb
from fastapi import FastAPI, HTTPException, Query

from .engine import replay
from .money import D
from .pipeline import _events, _terms
from .recon import COMPONENTS, Reported, explain

DB = os.environ.get("LOANRECON_DB", "data/loanrecon.duckdb")
app = FastAPI(title="loan-subledger-reconciliation", version="0.1.0")


def _con() -> duckdb.DuckDBPyConnection:
    try:
        return duckdb.connect(DB, read_only=True)
    except duckdb.Error as exc:  # pragma: no cover - depends on deployment
        raise HTTPException(503, f"warehouse unavailable: {exc}") from exc


def _rows(con: duckdb.DuckDBPyConnection, sql: str, params: list) -> list[dict]:
    cur = con.execute(sql, params)
    cols = [c[0] for c in cur.description]
    return [{k: (str(v) if v is not None and not isinstance(v, (int, bool)) else v) for k, v in zip(cols, r, strict=False)} for r in cur.fetchall()]


@app.get("/healthz")
def healthz() -> dict:
    return {"status": "ok"}


@app.get("/loans/{loan_id}/balance")
def balance(loan_id: str, as_of: date, known_at: date | None = None) -> dict:
    with _con() as con:
        t = _terms(con).get(loan_id)
        if t is None:
            raise HTTPException(404, "unknown loan")
        events, _ = _events(con, known_at or as_of)
    b = replay(t, events.get(loan_id, []), as_of, known_at=known_at).balances
    return {"loan_id": loan_id, "as_of": str(as_of), "known_at": str(known_at or as_of), "status": b.status, "dpd": b.dpd,
            **{c: str(b.component(c)) for c in (*COMPONENTS, "suspense")}}


@app.get("/loans/{loan_id}/events")
def events(loan_id: str) -> dict:
    with _con() as con:
        rows = _rows(con, "SELECT * EXCLUDE (loan_id) FROM events WHERE loan_id = ? ORDER BY effective_date, recorded_at", [loan_id])
    if not rows:
        raise HTTPException(404, "no events for that loan")
    return {"loan_id": loan_id, "events": rows}


@app.get("/loans/{loan_id}/explain")
def explain_loan(loan_id: str, as_of: date) -> dict:
    with _con() as con:
        t = _terms(con).get(loan_id)
        if t is None:
            raise HTTPException(404, "unknown loan")
        events, _ = _events(con, as_of)
        r = con.execute("SELECT principal, interest, fees FROM servicer_balances WHERE loan_id = ? AND as_of = ?", [loan_id, as_of]).fetchone()
    if r is None:
        raise HTTPException(404, "no servicer balance for that loan and date")
    rep = Reported(loan_id, as_of, D(r[0]), D(r[1]), D(r[2]))
    b = replay(t, events.get(loan_id, []), as_of).balances
    diffs = {c: str(rep.component(c) - b.component(c)) for c in COMPONENTS}
    agrees = all(D(v) == 0 for v in diffs.values())
    return {"loan_id": loan_id, "as_of": str(as_of), "expected": {c: str(b.component(c)) for c in COMPONENTS},
            "reported": {c: str(rep.component(c)) for c in COMPONENTS}, "diff": diffs,
            "cause": None if agrees else explain(t, events.get(loan_id, []), rep)}


@app.get("/breaks")
def breaks(as_of: date, cause: str | None = None, limit: int = Query(200, ge=1, le=5000)) -> dict:
    sql = "SELECT *, datediff('day', first_seen, as_of) AS age_days FROM recon_breaks WHERE as_of = ?"
    params: list = [as_of]
    if cause:
        sql += " AND cause = ?"
        params.append(cause)
    with _con() as con:
        rows = _rows(con, sql + " ORDER BY first_seen, abs(diff) DESC LIMIT ?", [*params, limit])
    return {"as_of": str(as_of), "count": len(rows), "breaks": rows}


@app.get("/breaks/summary")
def summary(as_of: date) -> dict:
    with _con() as con:
        by_cause = _rows(con, """SELECT cause, count(DISTINCT loan_id) AS loans, sum(abs(diff)) AS abs_amount,
                                        max(datediff('day', first_seen, as_of)) AS oldest_days
                                 FROM recon_breaks WHERE as_of = ? GROUP BY cause ORDER BY abs_amount DESC""", [as_of])
        control = _rows(con, "SELECT * FROM control_breaks WHERE as_of = ?", [as_of])
    return {"as_of": str(as_of), "by_cause": by_cause, "control": control}


@app.get("/runs")
def runs(limit: int = Query(30, ge=1, le=365)) -> dict:
    with _con() as con:
        return {"runs": _rows(con, "SELECT * FROM recon_runs ORDER BY as_of DESC LIMIT ?", [limit])}
