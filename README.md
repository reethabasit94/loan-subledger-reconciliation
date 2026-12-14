# loan-subledger-reconciliation

A loan subledger that never stores a balance. Every loan's principal, interest receivable, fees, days past due and GL postings are **replayed from the contract terms and the servicing event history**. The replay is compared daily with what the servicing platform reports and with the general ledger, and every difference is **explained by replaying the loan under the defect that would cause it**.

## The problem

A servicing platform's balance is a stored number that every posting, reversal and backfill has changed in place. When it disagrees with the contract, the usual reconciliation reports a difference and a person investigates it, often for days. Most of those differences come from a short list of platform behaviours:

| Behaviour | What it looks like |
|---|---|
| Wrong day-count convention | ACT/360 configured on a 30/360 product: a few dollars of interest a month on every loan of that product |
| Different payment waterfall | Fees taken last instead of first: the split between fees and principal drifts |
| Daily vs at-posting rounding | Cents a month |
| Backdated events not recomputed | An NSF reversal five days after the payment adds the balance back without the interest that accrued on it in between. A payment posted Monday for Friday is applied Monday. |
| Extract cut-off | The servicer's file was cut before the day's last postings |

Each of these can be replayed. If replaying the loan under one of them reproduces the servicer's numbers **to the cent**, that is the explanation. The break is routed as a configuration ticket for the whole product, or as a timing item that clears tomorrow. Only what nothing reproduces goes to an analyst as `unexplained`.

## How it works

```
servicer extracts (daily files)                         landing/<date>/{loan_terms,events,servicer_balances,gl_balances,gl_journals}.csv
   │  store.load_landing: SHA-256 manifest (re-delivered files are no-ops), merge on natural keys, newest extract wins
   ▼
DuckDB warehouse (Snowflake in prod via dbt)
   │  pipeline.replay_all: per loan, resume from checkpoint or full replay
   ▼
engine.replay(terms, events, as_of, known_at, options)
   │  segment accrual by day-count convention, waterfall allocation, reversals, rate resets with recast,
   │  modifications with capitalisation, charge-off and recoveries, double-entry postings, days past due
   ▼
recon: loan level (expected vs servicer) + control level (servicer totals vs GL)
   │  explain(): counterfactual replays → timing | backdating | day_count:* | waterfall:* | rounding:* | unexplained
   ▼
dbt: dim_loan (SCD2 snapshot of terms), fct_loan_daily_balance, fct_payment_allocation, fct_recon_breaks,
     mart_break_aging, mart_delinquency_roll, mart_gl_trial_balance  + tests (double entry, control tie-out)
   ▼
FastAPI (port 8650) and an Airflow DAG: load → replay+reconcile → dbt snapshot/build → alert on unexplained amount
```

### Engine details that matter

- **Effective date vs knowledge date.** Every event has an `effective_date` and a `recorded_at`. `replay(..., known_at=)` answers "what should the balance on March 10 have been, given what we knew on March 10?" Backdated events are applied at their effective date and everything after them is recomputed. A reversed payment disappears from history, so the interest it had saved is charged again. `Options(backdating="post_on_record")` replays the platform shortcut instead.
- **Accrual is exact.**
  - Interest accrues in segments between events as `P × r × days/basis`, with day counts per ISDA 2006 (ACT/360, ACT/365F, 30/360 bond basis, 30E/360).
  - Unrounded accrued interest is kept as a `Fraction`, because Decimal division is not associative. Accruing 9 days in two pieces gave 337.12499…9 and in one piece 337.125, which round to different cents. The checkpoint test caught this.
- **Cent rounding is half toward +∞, not Python's `ROUND_HALF_UP`.**
  - `ROUND_HALF_UP` rounds ties away from zero. After paying 100.01 against 100.005 of accrued interest, the −0.005 residual rounds to −0.01, and the subledger silently drops a cent below the GL.
  - The end-to-end test caught this as a 3-cent control-account break across 80 loans.
- **Double entry throughout.** Every event's postings net to zero (`ledger.assert_balanced`, also a dbt test), and the summed loan balances equal the control accounts (`control_accounts_tie_out`).
- **Checkpoints.**
  - Each loan's engine state is stored after each run, and the next run resumes from it.
  - A loan is replayed in full only when an event arrives that takes effect on or before the checkpoint date: a backdated payment, any reversal, or a corrected re-send.
  - "Arrives" means loaded after the checkpoint (`extract_date`), not recorded after it, so an extract delivered two days late is not missed.
  - A test checks that resumed balances equal a full replay for every loan.

### Break causes

| Cause | Replayed as | Route to |
|---|---|---|
| `timing` | the servicer's view one day earlier | nobody: clears on the next extract |
| `backdating` | backdated events posted on the record date, reversals without recompute | servicing operations (re-apply) |
| `day_count:<conv>` | another day-count convention | platform configuration (every loan on the product) |
| `waterfall:<order>` | another allowed allocation order | platform configuration |
| `rounding:<policy>` | daily vs at-posting rounding | platform configuration |
| `missing_in_servicer` / `missing_in_contracts` | – | onboarding / boarding |
| `unallocated_journal` (control level) | GL minus subledger equals manual journals with no loan id | GL accounting |
| `unexplained` | nothing reproduces it | an analyst; the DAG alerts above a threshold |

The engine only *names* a break. It never corrects a balance.

## Running it

```bash
uv venv && uv pip install -e ".[dev]"
loanrecon simulate --loans 200                 # sample extracts in data/landing (small, synthetic)
loanrecon load                                  # idempotent merge into data/loanrecon.duckdb
loanrecon run 2025-03-03                        # replay + reconcile one business date
loanrecon serve                                 # http://localhost:8650/docs
pytest -q && ruff check src tests dags

uv pip install -e ".[dbt]" && cd dbt && dbt snapshot --profiles-dir . && dbt build --profiles-dir .
```

For production, set `LOANRECON_TARGET=prod` and the `SNOWFLAKE_*` variables; the profile uses key-pair auth. `dags/loan_recon_daily.py` runs business dates in order (`depends_on_past`, one active run) and fails the run when the unexplained amount passes `LOANRECON_UNEXPLAINED_LIMIT`.

`loanrecon simulate` writes a small synthetic portfolio and injects one known defect into a share of the loans. The servicer's balances come from the same engine run with that defect, so every break has a known right answer. `tests/test_pipeline.py` checks three things on 80 loans over 10 business days:
- every break names the injected defect;
- loans without a defect never break;
- the control accounts break only by the top-side journals.

API:

```
GET /loans/{id}/balance?as_of=2025-03-10&known_at=2025-03-08   replay on demand
GET /loans/{id}/explain?as_of=2025-03-10                       expected vs reported vs cause
GET /breaks?as_of=2025-03-10&cause=day_count:ACT/360           oldest first, with age
GET /breaks/summary?as_of=2025-03-10                           per cause + control-account breaks
GET /runs
```

## Layout

```
src/loanrecon/money.py       Decimal money, translation-invariant cent rounding, exact fractions
src/loanrecon/daycount.py    ACT/360, ACT/365F, 30/360, 30E/360
src/loanrecon/terms.py       contract terms, allowed waterfalls, rate floor/cap
src/loanrecon/schedule.py    level-payment amortisation, days past due
src/loanrecon/events.py      events, effective vs known, backdating policies
src/loanrecon/engine.py      replay, postings, allocations, checkpoints
src/loanrecon/recon.py       loan and control reconciliation, counterfactual explanation
src/loanrecon/store.py       warehouse DDL, idempotent incremental loader
src/loanrecon/pipeline.py    daily run: resume/replay, reconcile, break aging
src/loanrecon/simulate.py    sample extracts with injected defects
dbt/                         staging, SCD2 snapshot, marts, data tests (DuckDB local, Snowflake prod)
dags/                        Airflow DAG
docs/adr/                    decisions
```

## Limitations

- **One cause per break.** A loan with two simultaneous defects is `unexplained`. Searching pairs would take about 36 replays per break instead of 8.
- **No escrow, insurance or late-fee assessment rules.** Fees arrive as events from the servicer. Assessing them from the contract is the next extension.
- **Level-payment amortisation only.** Interest-only periods, balloons and daily-simple-interest payoff quotes are not modelled.
