# 0002: Explain breaks by counterfactual replay; never auto-correct

Status: accepted

## Context

**What a typical recon produces.** It reports a list of differences, and an analyst works out the cause of each by hand. The same platform defect (for example, a day-count convention misconfigured on one product) shows up as hundreds of independent breaks, each investigated separately.

**What we can do instead.** The defects that cause most breaks are known and finite: the cut-off timing, backdating handling, day-count convention, waterfall order and rounding policy. Each one is a parameter of the replay engine.

## Decision

- **Search the known causes.** For each loan-level break, replay the loan under each candidate cause in a fixed order: `timing`, `backdating`, each other `day_count`, each other allowed `waterfall`, each other `rounding`. The first replay that matches the servicer's principal, interest and fees within one cent names the cause.
- **Otherwise say so.** If no replay matches, the cause is `unexplained`.
- **Explain the control level separately.** A GL-minus-subledger difference that equals the manual journals with no loan id is `unallocated_journal`.
- **Never fix anything.** The classification changes no balance. It routes the break:
  - configuration causes become a ticket covering every loan on the product;
  - `timing` is expected to clear on the next run;
  - `unexplained` goes to an analyst, and the Airflow DAG alerts when its total passes a limit.

## Consequences

- Breaks are triaged in bulk. `mart_break_aging` shows the cost of each cause and how long it has been open.
- **Only single causes are found.** A loan with two simultaneous defects lands in `unexplained`. Searching pairs is possible, at about 36 replays per break instead of 8.
- **Allowed waterfalls only.** Only waterfalls a servicing policy can legitimately use are candidates: interest is always satisfied before principal. A platform doing something outside that set is `unexplained` by design.
