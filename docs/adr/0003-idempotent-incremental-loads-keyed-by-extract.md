# 0003: Idempotent incremental loads; "new" means loaded after, not recorded after

Status: accepted

## Context

Servicer extracts are re-delivered, arrive late, and occasionally carry corrected versions of rows already loaded. The checkpointed replay has to know which events it has not yet applied.

## Decision

- **Skip files already loaded.** Each file is identified by its SHA-256 in `load_manifest`; a re-delivered identical file is a no-op.
- **Merge on natural keys.** Rows are merged on their natural key (`loan_id, event_id`, `loan_id, as_of`, and so on). Within a file the last row wins; across files the newer `extract_date` wins.
- **Detect new events by extract date.** A checkpoint records the newest extract date it had seen (`loaded_through`, capped at its own business date for backfills). The next run treats events loaded after that as new, *regardless of their `recorded_at`*.
- **Treat anything effective on or before the checkpoint as backdated.** A new event effective on or before the checkpoint date (including a corrected re-send of an applied event, and any reversal) forces a full replay of that loan.

## Consequences

- Re-running any day, or re-loading any folder, produces the same warehouse.
- An extract delivered two days late is not missed, because its events count as new by load date even though they were recorded earlier.
- Capping `loaded_through` at the business date makes backfills conservative: at worst a loan is replayed in full when a resume would have done.
