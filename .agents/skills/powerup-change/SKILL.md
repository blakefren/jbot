---
name: powerup-change
description: >-
  Use when changing jbot scoring, bonuses, streaks, or power-ups (jinx, steal,
  rest, insure), including overnight pre-loading and retroactive targeting.
  Keeps live play, event replay, the simulation, and player docs in sync.
---

# Changing scoring or power-ups

Read first: `docs/powerup_mechanics.md` and `docs/game_engine_parity.md`.

## Keep both engines in agreement

Scores are computed live (`GuessHandler`, `PowerUpManager`) and recomputed by
replay (`DailyGameSimulator` + `game_reducer.py`) when an answer is corrected.
A rule change must land in both paths, with math centralized in
`ScoreCalculator`. `tests/src/core/test_live_replay_parity.py` guards this;
extend it for new rules.

## Easy-to-miss invariants

- `DailyPlayerState` (`src/core/state.py`) is the single source of truth for
  a round. Increment `guesses_count` for every guess in both live and replay.
- `streak_delta` records streak costs already persisted, so replay doesn't
  charge them twice.
- Jinx penalties must be persisted to the attacker's score live, not just held
  in transient state.
- Overnight jinx/steal is stored with `question_id = NULL` and promoted by
  `PowerUpManager.hydrate_pending_powerups()` when the next question is set.
  Steal's streak cost is charged at pre-load time.
- Every power-up runs in one transaction under `@serialize_game_action`, with
  `snapshot_transaction_state` / `restore_transaction_state` around it.

## Checklist

1. Implement in live and replay paths.
2. Add/adjust config keys (see the `add-config-key` skill).
3. Tests: real stack, parity, and a failure/rollback case.
4. Quick simulation (a full 28-day run takes many minutes; CI runs it via
   `.github/workflows/simulation.yml`):

   ```shell
   python -c "import sys; sys.path.insert(0, 'scripts'); from simulate_powerups import run_simulation; run_simulation(days=3, seed=1)"
   ```

5. Update `docs/player_guide.md` and `docs/powerup_mechanics.md`.
6. Think like a player: is it fair, understandable, and not frustrating? Flag
   anything that isn't.
