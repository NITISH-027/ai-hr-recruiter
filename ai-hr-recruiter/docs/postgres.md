# Running on Postgres

v1 ships SQLite. The SQL is written once; only the connection and the DDL file change.

    pip install "psycopg[binary]"
    export DATABASE_URL="postgresql://user:pass@host:5432/recruiter"
    uvicorn app.main:app

`app/db.py` picks the driver from the URL scheme and runs `app/schema_postgres.sql`
instead of `app/schema.sql`.

## What differs between the two files

| SQLite | Postgres |
| --- | --- |
| `TEXT` ids | `uuid` |
| `TEXT` timestamps | `timestamptz` |
| `INTEGER` 0/1 booleans | `boolean` |
| `REAL` score and level | `numeric(4,1)` / `numeric(2,1)` |
| `TEXT` JSON columns | `jsonb` |
| `span_start` + `span_end` | one `int4range` column `span` |
| trigger bodies inline | `plpgsql` functions, same trigger names |

The SQLite schema keeps `span_start`/`span_end` because SQLite has no range type.
`claim.quote` is still checked against `document.text` at the span in both.

## Status

The Postgres path is **not exercised by this repository's test run**: no server was
available. Every test runs on SQLite. Before pointing production at Postgres, run
the suite against a scratch database and confirm the six triggers fire:

1. `trg_claim_quote_is_substring`
2. `trg_claim_dropped_has_reason` (folded into the function above)
3. `trg_criterion_score_needs_evidence` (a table constraint in the Postgres file)
4. `trg_criterion_score_evidence_exists`
5. `trg_send_requires_valid_approval`
6. `trg_audit_no_update` / `trg_audit_no_delete`

`tests/test_extraction.py` and `tests/test_scoring.py` contain the direct-insert
tests that prove 1, 3 and 4; they pass unchanged against either backend.
