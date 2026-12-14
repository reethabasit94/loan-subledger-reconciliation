"""End to end on a small simulated portfolio: every break must name the defect that was injected."""

import json
from datetime import date

import pytest

from loanrecon.pipeline import run
from loanrecon.simulate import portfolio, write_extracts
from loanrecon.store import connect, load_file, load_landing

FIRST, LAST = date(2025, 3, 3), date(2025, 3, 12)
FAMILY = {"day_count": "day_count", "waterfall": "waterfall", "rounding": "rounding", "backdating": "backdating", "timing": "timing"}


@pytest.fixture(scope="module")
def warehouse(tmp_path_factory):
    root = tmp_path_factory.mktemp("recon")
    p = portfolio(80, start=date(2025, 1, 1), seed=11)
    write_extracts(p, root / "landing", FIRST, LAST)
    con = connect(root / "w.duckdb")
    stats = []
    d = FIRST
    while d <= LAST:
        load_landing(con, root / "landing", d)
        stats.append(run(con, d))
        d = date.fromordinal(d.toordinal() + 1)
    return con, json.loads((root / "landing" / "_truth.json").read_text()), stats, root


def test_reloading_the_same_files_merges_nothing(warehouse):
    con, _, _, root = warehouse
    assert load_landing(con, root / "landing", LAST) == {k: 0 for k in ("loan_terms", "events", "servicer_balances", "gl_balances", "gl_journals")}
    f = root / "landing" / LAST.isoformat() / "events.csv"
    assert load_file(con, f, "events", LAST) == 0


def test_correct_loans_reconcile_and_defects_are_named(warehouse):
    con, truth, _, _ = warehouse
    rows = con.execute("SELECT loan_id, cause FROM recon_breaks").fetchall()
    for loan_id, cause in rows:
        injected = truth[loan_id]
        assert injected != "none", f"{loan_id} has no defect but broke with {cause}"
        assert cause.split(":")[0] == FAMILY[injected], f"{loan_id}: injected {injected}, explained as {cause}"


def test_checkpoints_are_used_and_agree_with_full_replay(warehouse):
    con, _, stats, _ = warehouse
    assert sum(s["loans_resumed"] for s in stats) > 0
    from loanrecon.engine import replay
    from loanrecon.pipeline import _events, _terms

    terms, (events, _) = _terms(con), _events(con, LAST)
    for loan_id, p, i, f in con.execute("SELECT loan_id, principal, interest, fees FROM expected_balances WHERE as_of = ?", [LAST]).fetchall():
        b = replay(terms[loan_id], events.get(loan_id, []), LAST).balances
        assert (b.principal, b.interest, b.fees) == (p, i, f), loan_id


def test_control_accounts_explained_by_topside_journals(warehouse):
    con, _, _, _ = warehouse
    causes = {r[0] for r in con.execute("SELECT cause FROM control_breaks").fetchall()}
    assert causes <= {"unallocated_journal"}


def test_break_aging_carries_first_seen(warehouse):
    con, _, _, _ = warehouse
    bad = con.execute("""SELECT count(*) FROM recon_breaks b JOIN recon_breaks p
                         ON p.loan_id = b.loan_id AND p.component = b.component AND p.as_of = b.as_of - 1
                         WHERE b.first_seen <> p.first_seen""").fetchone()[0]
    assert bad == 0


def test_api_explains_a_break(warehouse, monkeypatch):
    from fastapi.testclient import TestClient

    from loanrecon import api

    con, truth, _, root = warehouse
    row = con.execute("SELECT loan_id, cause FROM recon_breaks WHERE as_of = ? LIMIT 1", [LAST]).fetchone()
    con.close()  # the API opens the file read-only; DuckDB refuses a second config in one process
    monkeypatch.setattr(api, "DB", str(root / "w.duckdb"))
    c = TestClient(api.app)
    assert c.get("/breaks/summary", params={"as_of": LAST.isoformat()}).status_code == 200
    if row:
        r = c.get(f"/loans/{row[0]}/explain", params={"as_of": LAST.isoformat()}).json()
        assert r["cause"] == row[1]
    assert c.get("/loans/NOPE/balance", params={"as_of": LAST.isoformat()}).status_code == 404
