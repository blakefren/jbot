---
name: powerup-change
description: >-
  Use when changing jbot scoring, bonuses, streaks, or power-ups (Mystery Box
  items and rest), including FIFO bank settlement and retroactive targeting.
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
- `ordinary_points` (`base + try + before_hint + fastest + streak`) is the
  single base for every percentage modifier (`rest`, `boost`, `superboost`,
  `pickpocket`, `steal`, `heist`, `crowd_wisdom`). Modifiers are additive and
  non-stealable, so `Early ≡ Late` holds in every ordering.
- Each player's 2-slot sliding FIFO `item_bank` (`players.item_bank`) is
  snapshotted in `daily_player_states.item_bank` for mid-day skip rollback and
  reset to `[]` on broken streak (`💔`) and season rollover.
- Two-step evening lifecycle: `apply_crowd_wisdom_bonus()` credits unattacked
  Tier-1 `shield_bonuses`, deferred `freebie_bonuses`, and
  `crowd_wisdom_bonuses` **before** `RolesGameMode` and the evening leaderboard;
  `end_daily_game()` resets broken streaks and runs the 3-step
  `settle_mystery_boxes()` (clear `💔` banks, slide full `2/2` participant
  banks, roll 1 box per active participant bottom-up with max 1 `heist` across
  all banks).
- `DailyGameSimulator` skips derived/audit rows (`rest_wakeup`, `crowd_wisdom`,
  `shield_bonus`, `freebie_bonus`, legacy `insure_bonus`, `discard:*`,
  `item_grant:*`) and replays persisted `target_user_id` values without
  re-rolling random/auto targets.
- Every power-up runs in one `DataManager.transaction()` under
  `@serialize_game_action`, with `snapshot_transaction_state` /
  `restore_transaction_state` around it. Interactive menu confirmations pass
  `expected_item` to reject stale Slot-1 prompts.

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
