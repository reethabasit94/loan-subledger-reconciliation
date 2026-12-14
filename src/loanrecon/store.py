"""Warehouse tables (DuckDB locally; the dbt project targets Snowflake in production) and the
incremental, idempotent loader for the servicer's daily extracts.

Extracts land as files under ``landing/<extract_date>/<kind>.csv``. Loading is safe to repeat:

* a file whose SHA-256 is already in ``load_manifest`` is skipped (re-delivered files, retries);
* rows are merged on their natural key, newest extract wins (a corrected event replaces the old one);
* ``watermarks`` records the newest ``recorded_at`` seen per source, which drives which loans the
  pipeline has to replay.
"""

from __future__ import annotations

import hashlib
from datetime import UTC, date, datetime
from pathlib import Path

import duckdb

KINDS = {
    "loan_terms": ("loan_id",),
    "events": ("loan_id", "event_id"),
    "servicer_balances": ("loan_id", "as_of"),
    "gl_balances": ("account", "as_of"),
    "gl_journals": ("journal_id",),
}

DDL = """
CREATE TABLE IF NOT EXISTS loan_terms (
    loan_id VARCHAR PRIMARY KEY, product VARCHAR, principal DECIMAL(18,2), annual_rate DECIMAL(9,6),
    term_months INTEGER, origination_date DATE, first_payment_date DATE, day_count VARCHAR, waterfall VARCHAR,
    rounding VARCHAR, margin DECIMAL(9,6), rate_floor DECIMAL(9,6), rate_cap DECIMAL(9,6), recast_on_reset BOOLEAN,
    extract_date DATE);
CREATE TABLE IF NOT EXISTS events (
    loan_id VARCHAR, event_id VARCHAR, kind VARCHAR, effective_date DATE, recorded_at DATE, amount DECIMAL(18,2),
    ref VARCHAR, data VARCHAR, extract_date DATE, PRIMARY KEY (loan_id, event_id));
CREATE TABLE IF NOT EXISTS servicer_balances (
    loan_id VARCHAR, as_of DATE, principal DECIMAL(18,2), interest DECIMAL(18,2), fees DECIMAL(18,2),
    extract_date DATE, PRIMARY KEY (loan_id, as_of));
CREATE TABLE IF NOT EXISTS gl_balances (account VARCHAR, as_of DATE, balance DECIMAL(18,2), extract_date DATE, PRIMARY KEY (account, as_of));
CREATE TABLE IF NOT EXISTS gl_journals (
    journal_id VARCHAR PRIMARY KEY, account VARCHAR, as_of DATE, amount DECIMAL(18,2), loan_id VARCHAR, memo VARCHAR,
    extract_date DATE);
CREATE TABLE IF NOT EXISTS load_manifest (
    file_sha256 VARCHAR PRIMARY KEY, path VARCHAR, kind VARCHAR, extract_date DATE, row_count INTEGER, loaded_at TIMESTAMP);
CREATE TABLE IF NOT EXISTS watermarks (source VARCHAR PRIMARY KEY, high_water DATE, updated_at TIMESTAMP);

-- engine outputs
CREATE TABLE IF NOT EXISTS loan_checkpoints (
    loan_id VARCHAR PRIMARY KEY, balance_date DATE, loaded_through DATE, state_json VARCHAR, replayed_at TIMESTAMP);
CREATE TABLE IF NOT EXISTS expected_balances (
    loan_id VARCHAR, as_of DATE, principal DECIMAL(18,2), interest DECIMAL(18,2), fees DECIMAL(18,2),
    suspense DECIMAL(18,2), dpd INTEGER, status VARCHAR, PRIMARY KEY (loan_id, as_of));
CREATE TABLE IF NOT EXISTS postings (
    loan_id VARCHAR, event_id VARCHAR, posted_on DATE, account VARCHAR, amount DECIMAL(18,2));
CREATE TABLE IF NOT EXISTS allocations (
    loan_id VARCHAR, payment_id VARCHAR, effective_date DATE, amount DECIMAL(18,2), fees DECIMAL(18,2),
    interest DECIMAL(18,2), principal DECIMAL(18,2), unapplied DECIMAL(18,2), recovery DECIMAL(18,2),
    PRIMARY KEY (loan_id, payment_id));
CREATE TABLE IF NOT EXISTS recon_breaks (
    loan_id VARCHAR, as_of DATE, component VARCHAR, expected DECIMAL(18,2), reported DECIMAL(18,2), diff DECIMAL(18,2),
    cause VARCHAR, first_seen DATE, PRIMARY KEY (loan_id, as_of, component));
CREATE TABLE IF NOT EXISTS control_breaks (
    as_of DATE, account VARCHAR, subledger_total DECIMAL(18,2), gl_balance DECIMAL(18,2), diff DECIMAL(18,2),
    cause VARCHAR, journals VARCHAR, PRIMARY KEY (as_of, account));
CREATE TABLE IF NOT EXISTS recon_runs (
    as_of DATE PRIMARY KEY, loans_replayed INTEGER, loans_resumed INTEGER, breaks INTEGER, unexplained INTEGER,
    control_breaks INTEGER, started_at TIMESTAMP, finished_at TIMESTAMP);
"""


def connect(path: str | Path = "data/loanrecon.duckdb") -> duckdb.DuckDBPyConnection:
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect(str(path))
    con.execute(DDL)
    return con


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def load_file(con: duckdb.DuckDBPyConnection, path: Path, kind: str, extract_date: date) -> int:
    """Merge one extract file. Returns rows merged (0 if the identical file was loaded before)."""
    if kind not in KINDS:
        raise ValueError(f"unknown extract kind {kind!r}")
    digest = sha256(path)
    if con.execute("SELECT 1 FROM load_manifest WHERE file_sha256 = ?", [digest]).fetchone():
        return 0
    cols = [r[0] for r in con.execute(f"DESCRIBE {kind}").fetchall() if r[0] != "extract_date"]
    key = KINDS[kind]
    con.execute("BEGIN")
    try:
        con.execute("CREATE OR REPLACE TEMP TABLE _incoming AS SELECT * FROM read_csv(?, header=true, all_varchar=true)", [str(path)])
        present = {r[0] for r in con.execute("DESCRIBE _incoming").fetchall()}
        missing = [c for c in key if c not in present]
        if missing:
            raise ValueError(f"{path}: key columns missing {missing}")
        select = ", ".join(f"TRY_CAST(NULLIF({c}, '') AS {_type(con, kind, c)}) AS {c}" if c in present else f"NULL AS {c}" for c in cols)
        # within one file the last row for a key wins; across files the newer extract wins
        n = con.execute(f"""
            INSERT INTO {kind} ({', '.join(cols)}, extract_date)
            SELECT {', '.join(cols)}, ?::DATE FROM (
                SELECT {select}, row_number() OVER (PARTITION BY {', '.join(key)} ORDER BY _ord DESC) AS _rn
                FROM (SELECT *, row_number() OVER () AS _ord FROM _incoming)) WHERE _rn = 1
            ON CONFLICT ({', '.join(key)}) DO UPDATE SET {', '.join(f'{c} = EXCLUDED.{c}' for c in cols if c not in key)},
                extract_date = EXCLUDED.extract_date
            WHERE EXCLUDED.extract_date >= {kind}.extract_date""", [extract_date]).fetchone()[0]
        con.execute("INSERT INTO load_manifest VALUES (?, ?, ?, ?, ?, ?)",
                    [digest, str(path), kind, extract_date, n, datetime.now(UTC)])
        if kind == "events":
            con.execute("""INSERT INTO watermarks SELECT 'events', max(recorded_at), now() FROM events
                           ON CONFLICT (source) DO UPDATE SET high_water = EXCLUDED.high_water, updated_at = EXCLUDED.updated_at""")
        con.execute("COMMIT")
    except Exception:
        con.execute("ROLLBACK")
        raise
    return n


def load_landing(con: duckdb.DuckDBPyConnection, landing: Path, through: date | None = None) -> dict[str, int]:
    """Load every extract folder up to ``through`` in date order."""
    merged: dict[str, int] = {}
    for folder in sorted(p for p in landing.iterdir() if p.is_dir()):
        d = date.fromisoformat(folder.name)
        if through and d > through:
            continue
        for kind in KINDS:
            f = folder / f"{kind}.csv"
            if f.exists():
                merged[kind] = merged.get(kind, 0) + load_file(con, f, kind, d)
    return merged


def _type(con: duckdb.DuckDBPyConnection, table: str, col: str) -> str:
    return next(r[1] for r in con.execute(f"DESCRIBE {table}").fetchall() if r[0] == col)
