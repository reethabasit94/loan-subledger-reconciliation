# 0001: Replay balances from terms and events; never store a balance

Status: accepted

## Context

**The usual design.** A subledger keeps a running balance per loan and updates it as postings arrive. Recon then compares that stored balance with the servicer's stored balance.

**Why it fails.** Neither stored number can answer the questions that matter:
- What *should* the balance be under the contract?
- What would it have been if the backdated payment had been applied on its effective date?
- What did we know on March 8?

**Corrections compound the problem.** NSF reversals, backdated postings and corrected re-sends arrive days late. Each one makes the stored balance a sum of corrections, with interest that was never recomputed.

## Decision

- **Events are the source of truth.** The contract terms and the events, each with an effective date and a knowledge date, are the only stored truth.
- **Balances are derived.** Every balance, posting, allocation and days-past-due figure comes from `engine.replay(terms, events, as_of, known_at, options)`.
- **Checkpoints are only a cache.**
  - A per-loan checkpoint stores engine state so the nightly run can resume instead of replaying from origination.
  - A loan falls back to a full replay whenever an event lands on or before its checkpoint date.
  - A test asserts that resumed and full replays agree for every loan.
- **Exact arithmetic.** Accrued interest is an exact `Fraction`, and cent rounding is half toward +∞. Both choices make resumed and full replays, and the subledger and its GL postings, agree to the cent, not approximately.

## Consequences

- Any (effective, known-at) balance can be answered on demand, which is what an auditor or a borrower complaint asks for.
- The same engine replays a loan the way a misconfigured platform would, and that makes break classification possible ([ADR 0002](0002-explain-breaks-by-counterfactual-replay.md)).
- **Cost.** A full replay touches all of a loan's history: CPU grows with history length. Checkpoints keep the daily cost proportional to the day's events, except for backdated ones.
