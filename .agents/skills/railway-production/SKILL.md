---
name: railway-production
description: >-
  Use when deploying jbot, debugging production, or working with the Railway
  environment, Docker image, Litestream backups, or dataset sync.
---

# Production (Railway)

Railway builds the `Dockerfile` and deploys from the `production` branch, which
`.github/workflows/promote-to-production.yml` fast-forwards from `main`
twice daily at `05:05 UTC` (9:05 PM PST / 10:05 PM PDT) and `14:05 UTC`
(6:05 AM PST / 7:05 AM PDT) only when `main` has new green commits. Trigger that
workflow manually via `workflow_dispatch` for an urgent deploy.

## Layout

A persistent volume is mounted at `/data`:

```text
/data/
  jbot.db      # database
  datasets/    # question CSV/TSV files (gitignored)
```

Railway variables: `JBOT_DB_PATH=/data/jbot.db` and `JBOT_DATASETS_DIR=/data`.
Relative dataset paths in `sources.toml` resolve against `JBOT_DATASETS_DIR`
(or the repo root when unset).

## Startup (`entrypoint.sh`)

1. If no local DB exists, Litestream (`litestream.yml`) restores it from the
   replica. It refuses to start with an empty DB when the replica is
   unreachable, unless `JBOT_ALLOW_EMPTY_START=1`. An existing local DB is
   used as-is.
2. `scripts/sync_datasets.py` pulls missing datasets from S3-compatible
   storage.
3. `litestream replicate -exec "python run.py"` starts replication and the
   bot.

## Running elsewhere

- Local: `python run.py`.
- Docker: `docker compose up -d` (mounts `.env` and `jbot.db`).
- Local copy of the production DB: `python db/restore_db.py`.

## Debugging

`railway logs` for live logs, `railway ssh` for a shell. These need the
Railway CLI and the user's credentials; ask before running them.

## Admin operations

- `/admin roll_powerups` (or the **Roll Power-ups** button in the ⚙️ Admin
  menu): rolls and saves Mystery Boxes in one step for `active_season`
  (narrowed to players active in the last `JBOT_ITEM_BANK_INACTIVE_DAYS` days),
  `today_participants`, `all_players`, or a single `member`. Skips non-empty
  banks unless `force: True`, clears inactive banks before rolling to free any
  stuck Heist, and reports counts only (no item reveal).

## Deploying responsibly

Players are active daily. Batch changes, avoid deploying mid-round when a
change affects scoring or state, and draft short player-facing update notes
for gameplay changes.
