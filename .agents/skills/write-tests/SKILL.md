---
name: write-tests
description: >-
  Use when writing, fixing, or reviewing tests in jbot, especially anything
  touching DataManager, PlayerManager, GuessHandler, PowerUpManager,
  GameRunner, SeasonManager, or the Discord cogs. Covers the real in-memory
  database stack, shared test helpers, and when mocks are acceptable.
---

# Writing jbot tests

Tests use `unittest` and mirror the source tree (`tests/src/core/`,
`tests/src/cogs/`, `tests/db/`, `tests/data/`).

## Don't mock the database

Use a real in-memory SQLite stack for anything built on `DataManager`. Mocks
don't run SQL, so schema/column mismatches and calls to attributes that don't
exist (a mocked `data_manager.db` once hid a broken nightly backup) go
unnoticed. Don't write hand-rolled `DataManager` fakes either; they drift.

Minimal setup (`Database` loads `db/schema.sql` in its constructor):

```python
class TestSomething(unittest.TestCase):
    def setUp(self):
        self.db = Database(":memory:")
        self.addCleanup(self.db.close)
        self.data_manager = DataManager(self.db)
        self.player_manager = PlayerManager(self.data_manager)
```

## Prefer the shared helpers

- `tests/src/core/_powerup_helpers.py`: `make_config()` and
  `make_stack(test, players, question=None)` returning a `RealStack` with
  seeded `(id, name, score, streak)` players and today's question. Read the
  file for its helpers (`mark_answered_today`, `send_hint`, `usages()`, ...).
- `tests/src/cogs/_game_stack.py`: `build_game_stack(test, ...)` gives a real
  `GameRunner` + `PowerUpManager`; only `ConfigReader` and the question
  selector are doubles. Use it for cog and Discord tests.

## What to mock

Only: Discord objects, Gemini / the question source, `ConfigReader`, the
clock, and failure injection via
`patch.object(real_obj, "method", side_effect=...)`. Justify any other mock in
a short comment.

## What to assert

- Assert on stored state (scores, streaks, `powerup_usage`, `guesses`,
  `score_adjustments`, messages), not `mock.assert_called*`.
- Seed through real methods. Set timestamps with `db.execute_update` when
  ordering matters; use recent dates for anything filtered by "last 28 days".
- For each new transactional workflow, inject a DB write failure and assert
  that both persisted state and in-memory manager state roll back.
- Every `DataManager` method that executes SQL needs integration coverage.

## Run

```shell
python scripts/check.py --coverage
```

A single module: `python -m unittest tests.src.core.test_scoring`.
CI enforces a 90% branch-coverage floor on PRs (`coverage-exempt` label skips
only the threshold, for urgent fixes).
