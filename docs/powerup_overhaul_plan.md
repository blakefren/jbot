# Power-Up & Streak Economy Overhaul Plan

**Status**: Core gameplay, settlement ordering, preload hardening, and docs complete; `steal` removal and `insure` simulation queued for follow-up
**Last Reviewed**: December 3, 2026

---

## Overview & Goals

Overhaul `jbot`'s streak and power-up economy so streaks act as both the primary long-term scoring engine and the shared currency for offensive and defensive plays:

1. **Uncap streak bonuses** (`+5/day` starting at day 2, `JBOT_BONUS_STREAK_CAP=999`).
2. **Retire `steal`** from player-facing commands and quick actions (full code removal queued next).
3. **Move `jinx` to a streak-cost model** (`2` streak days up front, `25%` siphon of non-rest earned score, no self-silence, no wrong-guess penalties, `+1` streak-day refund on whiff).
4. **Introduce `insure`** (`1` streak day up front; halves incoming jinx theft from `25%` to `12.5%`, or pays a `+15` end-of-day bonus before Crowd Wisdom if unattacked and correct; blocked after being jinxed or while resting).
5. **Strengthen `rest` as a catch-up valve** (rank-scaled multiplier from `+0.1` in 1st place to `+0.5` in last place; rest bonus points are immune to jinx).

---

## Completed Work

### Configuration (`.env.template`)

- [x] Uncapped daily streak bonus (`JBOT_BONUS_STREAK_CAP=999`, `JBOT_BONUS_STREAK_PER_DAY=5`).
- [x] Added rank-scaled rest config (`JBOT_REST_MULTIPLIER=0.1`, `JBOT_REST_MULTIPLIER_BOTTOM=0.5`).
- [x] Added streak-cost jinx config (`JBOT_JINX_STREAK_COST=2`, `JBOT_JINX_WHIFF_REFUND=1`, `JBOT_JINX_SHARE_RATIO=0.25`).
- [x] Added insurance config (`JBOT_INSURE_STREAK_COST=1`, `JBOT_INSURE_JINX_MITIGATION=0.5`, `JBOT_INSURE_UNATTACKED_BONUS=15`, `JBOT_EMOJI_INSURED="🛡️"`).
- [x] Removed `JBOT_STEAL_STREAK_COST`, `JBOT_RETRO_STEAL_STREAK_COST`, and `JBOT_JINX_WRONG_GUESS_PENALTY`.

### Core Engine, Live Orchestration, & Replay (`src/core/`)

- [x] `DailyPlayerState` (`src/core/state.py`): Added `is_insured`, `jinx_target`, `attacked_by`; updated `attack_powerup_used_today`.
- [x] `DailyGameReducer` (`src/core/game_reducer.py`):
  - Removed jinx self-silence, late bonus stripping, and wrong-guess penalties.
  - Shared `_charge_streak_cost()` for `jinx` and `insure` (including late-day streak-bonus recalculation).
  - Protected `rest` bonus points from both forward and retroactive jinx transfers (`_jinx_share()`).
  - Applied `insure` jinx mitigation (`25% -> 12.5%`), "insurance fraud" rejection (`attacked_by` checked first, even after resting), and `already_resting` rejection (`rest -> insure` blocked).
  - Added rank-scaled `rest_increment()`.
  - Ordered end-of-day `insure_bonuses` **before** Crowd Wisdom in `reduce_end_of_day()` so unattacked insurance payouts are multiplied by Crowd Wisdom, while keeping `streak_resets` and `jinx_refunds` paired in `end_daily_game()` (never altering today's already-scored streak bonus).
- [x] `PowerUpManager` & `DataManager` (`src/core/powerup.py`, `src/core/data_manager.py`):
  - Rewrote `jinx()` for streak costs, daytime/retroactive resolution, and `jinx_preload` (including post-restart pending retaliation checks).
  - Added `insure()` and `can_insure()` with daytime, late-day, and `insure_preload` support plus fraud, resting, and combat-slot guards.
  - Hardened `hydrate_pending_powerups()`: re-validates streak sufficiency (e.g. across monthly season rollovers) and target/retaliation/fraud conflicts before promoting pending rows; invalid preload rows are logged and deleted (`delete_pending_powerup()`) so morning question setup never aborts and rejected rows never appear on badges or replay.
  - Updated `can_use_attack_powerup()` and `get_valid_jinx_targets()` to inspect persisted `question_id IS NULL` preload rows when no question is active (surviving overnight bot restarts).
  - Added `_rest_rank_fraction()` using active season standings (or 28-day all-time standings).
- [x] `GameRunner` & `DailyGameSimulator` (`src/core/game_runner.py`, `src/core/daily_game_simulator.py`):
  - Settled `insure_bonuses` (with `"insure_bonus"` idempotency logging) inside `apply_crowd_wisdom_bonus()` before Crowd Wisdom, `RolesGameMode`, and the 8 PM evening leaderboard; retained fallback idempotent check in `end_daily_game()`.
  - Skipped derived `"insure_bonus"` markers in `DailyGameSimulator.handle_powerup()`.
  - Added `🛡️` leaderboard badge support for `insure` and `insure_preload`.

### Discord Commands, Quick Actions, Simulation Fix, & Docs

- [x] `src/cogs/power.py` & `src/cogs/quick_actions.py`: Removed `/power steal` and the Steal button; updated `/power jinx`; added `/power insure` and `InsureConfirmationView` (with upfront `can_insure()` checks on button press).
- [x] `tests/src/cogs/test_action_parity.py`: Added `test_insure_slash_and_button_outcomes_match` covering early daytime, late daytime, and overnight preload routes.
- [x] `scripts/simulate_powerups.py`: Fixed double-counted `pending_rest_multiplier` bonus (now calculated solely by `DailyGameSimulator`), fixed end-of-day expiration of stale rest multipliers for zero-event players, fixed type annotations, and fixed the `"perfect_one"` reporting bucket.
- [x] Documentation & agent skills updated for `jinx` and `insure`: `docs/player_guide.md`, `docs/powerup_mechanics.md`, `docs/game_design.md`, `docs/gateway_feature_plan.md`, `README.md`, and `.agents/skills/powerup-change/SKILL.md`.

---

## Remaining Follow-Up Work

### Follow-Up 1 — `steal` & Legacy Silence Cleanup

`steal` is hidden from `/power` and `GameActionView`, with legacy engine/test/doc references still present pending cleanup.

- **Decision to confirm before deleting reducer paths**:
  - **Option A (Full removal)**: Remove `steal` everywhere (`PowerUpManager`, `DailyGameReducer`, `ScoreCalculator.pop_stealable_bonuses`, `DailyPlayerState`, `GameRunner._build_daily_badges`, `DataManager` preload lists, `quick_actions.py`, `.env.template`, docs, and `tests/`).
  - **Option B (Keep historical replay only)**: Keep `steal` branches in `DailyGameReducer` / `DailyGameSimulator` for historical `powerup_usage` rows, and delete all unreachable live-play `steal` code.
- **Checklist**:
  - [ ] Delete `PowerUpManager.steal()`, `get_valid_steal_targets()`, `_format_steal_resolution_message()`, and `steal_preload` hydration in `src/core/powerup.py`.
  - [ ] Delete unused `StealSelectView` in `src/cogs/quick_actions.py` and its tests/imports.
  - [ ] Clean up legacy jinx-silence leftovers: rename `JinxedError` in `src/core/guess_handler.py` (now only raised when resting), remove unused `hint_sent` param from `PowerUpManager.can_answer()`, replace `JBOT_EMOJI_SILENCED` (`🤐`) on resting-block messages with `JBOT_EMOJI_REST`, and prune unused emoji keys (`JBOT_EMOJI_SILENCED`, `JBOT_EMOJI_STEALING`, `JBOT_EMOJI_STOLEN_FROM`) from `.env.template` as appropriate.
  - [ ] Remove (or archive under Option B) `## STEAL` sections and `steal` rows in `docs/powerup_mechanics.md`, `docs/game_design.md`, and `tests/`.

---

### Follow-Up 2 — Add `insure` Strategy to Simulation & Notebook (`scripts/`)

- **Where**: `scripts/simulate_powerups.py`, `scripts/simulate_powerups_viz.ipynb`
- **Checklist**:
  - [ ] Replace `Thief` / `"steal"` strategies with `Insurer` / `"insure"` in `ProceduralStrategy` and `Random`.
  - [ ] Extend `AdaptiveStrategy` to compare expected net value of `jinx` vs. `insure` (accounting for incoming jinx probability, `50%` mitigation, and `+15` unattacked payout × expected Crowd Wisdom) vs. holding streak.
  - [ ] Update `daily_records` and `scripts/simulate_powerups_viz.ipynb` palettes/charts from `steal` to `insure`, and run a 28-day balance check.

---

## Quick Reference — Current Config Keys

| Variable | Default | Purpose |
|---|---|---|
| `JBOT_BONUS_STREAK_PER_DAY` | `5` | Points per streak day (starting at 2-day streak) |
| `JBOT_BONUS_STREAK_CAP` | `999` | Effectively uncapped daily streak bonus |
| `JBOT_REST_MULTIPLIER` | `0.1` | Rest multiplier added for 1st place |
| `JBOT_REST_MULTIPLIER_BOTTOM` | `0.5` | Rest multiplier added for last place (linear by rank) |
| `JBOT_JINX_SHARE_RATIO` | `0.25` | Share of target's non-rest earned points siphoned |
| `JBOT_JINX_STREAK_COST` | `2` | Streak days paid to jinx |
| `JBOT_JINX_WHIFF_REFUND` | `1` | Streak days refunded at EOD if target does not solve |
| `JBOT_INSURE_STREAK_COST` | `1` | Streak days paid to insure |
| `JBOT_INSURE_JINX_MITIGATION` | `0.5` | Fractional reduction of incoming jinx (`25% -> 12.5%`) |
| `JBOT_INSURE_UNATTACKED_BONUS` | `15` | EOD bonus if insured solver was never jinxed (credited before Crowd Wisdom) |
