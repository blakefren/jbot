# jbot agent guide

`jbot` is a Discord daily trivia bot — a mashup of **Wordle** (one shared
daily question, low time commitment), **Jeopardy!** (trivia with dynamic point
values for harder questions), and **Mario Kart** (power-ups as a strategic
side-track with friendly-but-cutthroat competition). It posts a question each
morning, reveals the answer in the evening, and scores guesses, streaks, and
power-ups. It has an active player base, so changes should be fair, clear, and
low-disruption (see `docs/game_design.md` for design principles).

Python 3.14, `discord.py` hybrid commands (`/game`, `/power`, `/admin`),
SQLite with raw SQL (no ORM), `unittest`, Gemini for generated content.
Deployed to Railway from `production` (promoted nightly from `main` after game
hours).

## Where things live

- `src/cogs/` - Discord command groups (thin; delegate to managers)
- `src/core/` - game logic and managers (`GameRunner`, `GuessHandler`,
  `PowerUpManager`, `PlayerManager`, `DataManager`, `DailyGameSimulator`, ...)
- `src/cfg/main.py` - `ConfigReader` (`.env` + `sources.toml`)
- `data/readers/` - question datasets and selection
- `db/schema.sql` - the database schema (source of truth)
- `tests/` - mirrors the source tree (`tests/src/core/`, `tests/db/`, ...)
- `docs/` - design docs; read the relevant one before a major change

Read the code for implementation details. This file only lists the rules that
are easy to get wrong.

## Architecture rules

- **DataManager-only DB access.** Only `DataManager` touches the database.
  Never import `Database` in cogs/managers, never reach into
  `data_manager._db`; add a `DataManager` method instead. Dynamic SQL
  identifiers must come from allowlists inside `DataManager`.
- **Live play and replay must agree.** Scores are computed live
  (`GuessHandler`, `PowerUpManager`) and recomputed by replaying events
  (`DailyGameSimulator`) for corrections. All scoring math goes through
  `ScoreCalculator` (`src/core/scoring.py`). Any rule change must land in both
  paths; see `docs/game_engine_parity.md`.
- **One transaction per gameplay action.** A complete action (guess, power-up,
  correction, settlement, question setup/skip, refund, season rollover, role
  refresh) commits in a single `DataManager.transaction()`, and in-memory
  manager state is restored if persistence fails.
- **Serialized actions.** Gameplay actions run under
  `@serialize_game_action`. Don't hold it across Discord or Gemini calls.
- **Event order.** Same-second events tie-break by `event_sequence`, then
  timestamp, then guesses before power-ups, then row id - everywhere that ranks
  events (fastest answer, badges, replay).
- **Dependency injection.** Pass managers and `config` through constructors;
  don't rely on the `ConfigReader()` fallback in new code or tests.
- **Gemini is optional at runtime.** `GeminiManager.generate_content` returns
  `None` on failure; every caller needs a graceful fallback.
- Use the standard `logging` module (configured in `src/logging_config.py`).

## Sources of truth (don't duplicate them)

- Config keys and defaults: `.env.template` (env) and `sources.toml`
  (question sources).
- Schema: `db/schema.sql`.
- Player-facing rules: `docs/player_guide.md` - keep it in sync whenever
  scoring, power-ups, timing, or commands change.
- Open architecture work: `docs/architecture_improvement_plan.md` - update it
  when you finish or discover items.

## Working conventions

- Ask before adding a dependency to `requirements*.txt`.
- Edit files in place. No `*_new.py` / `*_tmp.py` copies. When delegating to
  sub-agents, give each a disjoint set of files.
- Dead code: search `src/`, `scripts/`, `data/`, `db/`, and docs for callers.
  Code reachable only from tests is dead; remove it with its tests. Don't drop
  schema columns without a migration plan.
- Verify, don't assume: check claims against the code and say what you did not
  verify (e.g., long simulations).

## Verify before finishing

```shell
python scripts/check.py            # black + markdown lint + full test suite
python scripts/check.py --coverage # also enforce the 90% coverage floor
python scripts/check.py --fix      # apply black and markdown fixes first
```

On Windows PowerShell, `unittest` writes to stderr and may show a
`NativeCommandError`; judge by the final `OK` / `FAILED` line.

On Windows, run `scripts/check.py`, `unittest`, `coverage`, `black`, and
`pymarkdown` outside the terminal sandbox (`BypassSandbox: true`): multi-worker
`black` and `IsolatedAsyncioTestCase` tests hang inside the Windows sandbox due
to blocked loopback sockets/pipes.

## Skills

Task-specific procedures live in `.agents/skills/` and load on demand:
`write-tests`, `db-schema-change`, `add-config-key`, `powerup-change`,
`railway-production`.
