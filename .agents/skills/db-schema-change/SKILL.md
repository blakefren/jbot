---
name: db-schema-change
description: >-
  Use when changing the jbot database schema, writing a migration, fixing
  production data, or adjusting scores directly in the database. Covers
  getting a fresh local copy, updating schema.sql, and verifying the result.
---

# Database schema and data changes

> **Note for the next schema change:** Do **not** add another `_ensure_*`
> startup hook in `db/database.py` or rely on `db/update_schema.py`. Before
> applying the next schema migration, set up **Alembic on SQLite** (with
> `render_as_batch=True` for `ALTER TABLE` support), baseline the existing
> schema, and replace the manual migration flow below. Keep SQLite +
> Litestream.

## 1. Start from fresh data

Ask the user: "Have you run `python db/restore_db.py` recently to get a fresh
local copy of the production DB?" Don't start until they've answered.

The real `jbot.db` lives in the repo root (gitignored), not in `db/`.

## 2. Change the schema

1. Edit `db/schema.sql` - it is the source of truth.
2. Apply it locally: `python db/update_schema.py` (diffs the live DB against
   `schema.sql` and migrates incrementally).
3. Verify: `python db/verify_schema.py`.

Don't drop columns without a migration plan for production data.

## 3. Update the code

- New queries go in `DataManager` only. Dynamic identifiers come from
  allowlists in `DataManager`.
- `get_daily_snapshot` returns `{}` when there are no rows; check with
  `if snapshot:`.
- Writes that are part of a gameplay action belong inside that action's
  single transaction.

## 4. Test

Add integration tests against `Database(":memory:")` (see the `write-tests`
skill), then run `python scripts/check.py`.

## 5. Deploy

On startup, `Database` runs `schema.sql` as a script. That creates missing
tables and indexes, but does not alter existing tables. For column changes,
agree with the user on how `update_schema.py` will run against the production
DB (see the `railway-production` skill), and time it so it doesn't land
mid-game.
