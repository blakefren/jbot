---
name: add-config-key
description: >-
  Use when adding, renaming, or removing a jbot configuration setting
  (a JBOT_* env var, Gemini setting, or sources.toml entry). Lists every place
  a key must be kept in sync.
---

# Adding or renaming a config key

Keys silently diverge when they're read in more places than you updated. A
stale `JBOT_REST_BONUS_PER_DAY` once left the CI simulation ignoring
`JBOT_REST_MULTIPLIER`.

## Env keys (`.env`)

1. Add the key to `.env.template` with a descriptive comment and a sensible
   default. This file is the documentation for env config.
2. Read it through `ConfigReader` (`src/cfg/main.py`) with `get()`,
   `get_bool()`, or a specialized getter.
3. Grep for the key name (and the old name, if renaming) across everything
   that reads it:

   ```shell
   git grep -n "JBOT_YOUR_KEY"
   ```

   Must agree: `src/`, `scripts/simulate_powerups.py` (feeds the CI
   simulation), `.env.template`, `tests/` (`make_config()` in
   `tests/src/core/_powerup_helpers.py`), and `docs/`.
4. If the value is player-visible (scores, costs, timing), update
   `docs/player_guide.md`.
5. Remind the user that existing `.env` files and Railway variables don't
   update automatically.

Naming: feature toggles are `JBOT_ENABLE_*`, emoji are `JBOT_EMOJI_*`.

## Question sources (`sources.toml`)

Dataset paths go under `[datasets]`; sources are `[[source]]` entries with
`type = "file"` or `type = "gemini"`. Dataset-specific settings live on the
source entry, not in `.env`. At least one valid source is required to start.

## Verify

`python scripts/check.py`. If the key affects power-ups or scoring, also run a
quick simulation (see the `powerup-change` skill).
