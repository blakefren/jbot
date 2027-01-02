# Power-Up Mechanics

## Overview

Power-ups come in two independent parts:

- **😴 Rest** — an always-available pit stop: skip today, freeze your streak, and bank a rank-scaled multiplier for your next solve.
- **❓ Mystery Box items** — seven items (`freebie`, `shield`, `pickpocket`, `steal`, `boost`, `heist`, `superboost`) dropped free to every daily participant at end-of-day settlement and held in a 2-slot FIFO bank.

This document defines the **expected** behavior for every interaction path. Use it as the source of truth when auditing or modifying the implementation. Player-facing rules live in [player_guide.md](player_guide.md); the design rationale lives in [game_design.md](game_design.md) and [mario_kart_powerups_plan.md](mario_kart_powerups_plan.md).

---

## Architecture

```text
Discord UI
  ❓ Power-ups button (GameActionView) ─┐
  /power items | use | discard | rest ──┤   src/cogs/quick_actions.py, src/cogs/power.py
         │                              │   PowerUpHubView → ItemConfirmView / StealTargetSelectView
         ▼
┌────────────────────┐
│   PowerUpManager   │  Orchestrates live play. Owns daily_state, reads/writes
│   (powerup.py)     │  item banks via PlayerManager, logs powerup_usage,
└────────┬───────────┘  builds Discord messages and the private HUD text.
         │ delegates state transitions to
         ▼
┌────────────────────┐
│ DailyGameReducer   │  Copy-on-write transitions, attack resolution, end-of-day
│ (game_reducer)     │  settlement, and Mystery Box rolls. No DB or Discord calls.
└────────┬───────────┘
         │ reads/writes
         ▼
┌────────────────────┐
│  DailyPlayerState  │  In-memory per-player state for the current round.
│    (state.py)      │  Discarded at end of day.
└────────────────────┘

Replay path (corrections):
┌─────────────────────────┐
│  DailyGameSimulator     │  Replays GuessEvents + PowerUpEvents from the DB in
│ (daily_game_simulator)  │  event_sequence order using the same reducer.
└─────────────────────────┘

Persistence:
  players.item_bank              FIFO JSON array (≤ JBOT_ITEM_BANK_CAPACITY slugs)
  daily_player_states.item_bank  Morning snapshot, restored on question skip
  powerup_usage                  One row per activation / settlement marker
```

### Key Classes

| Class | Responsibility |
|---|---|
| `DailyGameReducer` | Copy-on-write state transitions, attack resolution, end-of-day settlement, Mystery Box rolls |
| `PowerUpManager` | Live orchestration — bank persistence, DB writes, Discord messages, HUD formatting |
| `DailyPlayerState` | In-memory state per player per round |
| `DailyGameSimulator` | Replay engine — uses `DailyGameReducer` for corrections |
| `ScoreCalculator` | Bonus computation, Crowd Wisdom multiplier |

---

## Daily Points (`ordinary_points`)

Every percentage effect is calculated from a single base:

```text
ordinary_points = base_value + try_bonus + before_hint_bonus + fastest_bonus + streak_bonus
```

`ordinary_points` is `0` if the player does not solve today.

- **Additive multipliers**: Rest (`pending_rest_multiplier`), Boost (`+0.25`), Superboost (`+0.35`), and Crowd Wisdom each multiply `ordinary_points` independently — they never compound against each other. Boost and Superboost add into `state.item_multiplier`, applied as `round(ordinary_points * item_multiplier)`.
- **Non-stealable bonuses**: Rest, Freebie, Boost, Superboost, the Shield payout, and Crowd Wisdom are never stolen.
- **Steals** take `int(target.ordinary_points * ratio)` (truncated) and nothing else.

---

## `powerup_usage` Table

```sql
powerup_type   TEXT     -- see values below
question_id    INTEGER  -- the live question
target_user_id TEXT     -- concrete target for attacks, NULL otherwise
event_sequence INTEGER  -- per-question ordering shared with guesses
```

### `powerup_type` values

| Value | When Written | Replay |
|---|---|---|
| `freebie`, `shield`, `boost`, `superboost` | Slot 1 self-buff used | Applied |
| `pickpocket`, `steal`, `heist` | Slot 1 attack used; target resolved and persisted before the reducer runs | Applied |
| `rest` | Player rests during an active question | Applied |
| `discard:<item>` | Slot 1 discarded (audit marker) | Skipped |
| `item_grant:<item>` | End-of-day Mystery Box grant (idempotency marker) | Skipped |
| `admin_grant:<item>` | Out-of-band admin Mystery Box grant (audit marker) | Skipped |
| `shield_bonus` | Unattacked Shield `+10` payout (idempotency marker) | Skipped |
| `freebie_bonus` | Legacy deferred Freebie payout (no longer written) | Skipped |
| `rest_wakeup` | Rest multiplier applied at next correct guess | Skipped |
| `crowd_wisdom` | Crowd Wisdom payout (idempotency marker) | Skipped |
| `jinx`, `jinx_late`, `jinx_preload`, `insure`, `insure_preload`, `insure_bonus` | Legacy (no longer written) | Ignored |

---

## Common Rules

1. **Slot 1 only**: Only `item_bank[0]` (Active) can be used or discarded. Using or discarding pops it and promotes Slot 2 (On Deck), which can be used immediately the same day.
2. **Active question required**: Items can be used or discarded only while a question is live. Overnight, the HUD shows the bank with actions disabled.
3. **One transaction per action**: Each use, discard, or rest validates, reduces, pops the bank, logs `powerup_usage`, and applies score deltas in a single `DataManager.transaction()` under `@serialize_game_action`; in-memory state is restored if persistence fails.
4. **Stale-prompt guard**: Interactive confirmations pass `expected_item`; if Slot 1 changed after the prompt was shown, the action is rejected without consuming anything.
5. **No self-targeting**: Attacks require a different registered player.
6. **One incoming attack per target per day**: Once any attack targets a player, no second attack can target them that day.
7. **Resting players can't be attacked**, and a pending attack whiffs when its target rests.
8. **Retaliation allowed**: A player may attack someone who attacked them. (Retaliation blocking was removed — it leaked secret forward attacks via missing dropdown entries.)
9. **Public when points move**: See [Visibility](#visibility).

---

## Design Principles

### 1. Early ≡ Late (no timing manipulation)

A player's score must be identical whether they use an item before or after solving. Early self-buffs apply when the player solves; late self-buffs recompute the item bonus against the already-earned `ordinary_points` immediately. Every modifier uses the same `ordinary_points` base, so there is no `7:59 PM` camping incentive.

### 2. Risk vs. guarantee

| | Forward (target not yet solved) | Retroactive (target already solved) |
|---|---|---|
| **Attack** | Private until it resolves; whiffs (item spent) if the target rests or never solves; the target can still raise a Shield/Superboost before solving | Resolves immediately and publicly; the target can no longer defend |

### 3. Core game vs. action economy

Streaks are never spent. Items are free but scarce: one roll per participation day, two slots, and FIFO rotation (see [game_design.md](game_design.md)).

---

## Terminology

| Term | Applies To | Meaning |
|---|---|---|
| **Early** | Item user | The user has **not** yet solved today |
| **Late** | Item user | The user **has** already solved today |
| **Forward** | Attack target | The target has **not** yet solved today |
| **Retroactive** | Attack target | The target **has** already solved today |
| **Landed** | Attack | The target has solved and an attack has resolved on them (`is_correct and incoming_attack_from`) |

---

## Mystery Box Economy

### Who rolls

Every player who participated today (`DailyGameReducer.has_acted_today()`: solved, rested, guessed, or used an item) rolls exactly one Mystery Box at end-of-day settlement. Completely absent players do not roll. Rolls are private — nothing is announced in the channel.

### End-of-day settlement (`end_daily_game()`)

`PowerUpManager.settle_mystery_boxes()` runs `DailyGameReducer.settle_mystery_boxes()` inside the end-of-day transaction, after streak resets:

1. **Clear broken-streak, inactive, and unplayed-Heist banks**: Every player in `EndOfDayTransition.streak_resets` (💔) and every non-participating player with a non-empty bank who has not submitted a guess or non-grant power-up in the last `JBOT_ITEM_BANK_INACTIVE_DAYS` days (default `3`) has `item_bank` cleared to `[]`. In addition, any player who did not participate today has `heist` removed from their bank (leaving any non-`heist` item intact), immediately freeing `heist` back into tonight's pool after a single missed day.
2. **Slide full participant queues**: Every participant at `len(item_bank) >= JBOT_ITEM_BANK_CAPACITY` pops `item_bank[0]` *before* any rolls (immediately freeing a Slot-1 Heist back into the pool).
3. **Roll bottom-up**: Participants roll from lowest to highest standings score (ties by `player_id`) and append the item. Before each roll, if any bank holds `heist`, Heist's weight is zeroed and the remaining weights normalize.

Players with an `item_grant:<item>` row for the question are skipped entirely, so re-running settlement is idempotent.

### Drop weights

Rank fraction `r = (rank - 1) / (players - 1)` is computed over **today's participants** ordered by their standings scores (season points when seasons are enabled with an active season, or all-time scores when seasons are disabled; ties share the better rank), so absent casual or dormant accounts never compress active trailing players out of the Back tier. `0.0` is 1st, `1.0` is last.

| Item | Front (`r <= 0.25`) | Mid (`0.25 < r < 0.70`) | Back (`r >= 0.70`) |
|---|---|---|---|
| 🪙 `freebie` | 45 | 10 | 0 |
| 🛡️ `shield` | 30 | 20 | 5 |
| 🎲 `pickpocket` | 25 | 25 | 10 |
| 🥷 `steal` | 0 | 25 | 25 |
| 🚀 `boost` | 0 | 15 | 25 |
| 👑 `heist` | 0 | 0 | 20 (0 while any bank holds one) |
| 🌟 `superboost` | 0 | 5 | 15 |

Weights come from `JBOT_ITEM_WEIGHTS_{FRONT,MID,BACK}_CSV` (order: `freebie,shield,pickpocket,steal,boost,heist,superboost`); an invalid CSV falls back to the defaults above.

### Bank lifecycle

- **Heist 1-day miss expiry**: Any holder who does not participate in a day's round loses `heist` specifically at end-of-day settlement (other held items are unaffected), so a `0`-streak or grace-day miss never locks up the server's sole 👑 Heist overnight.
- **Inactivity expiry**: Players with a non-empty bank who have had no guess or non-grant power-up in the last `JBOT_ITEM_BANK_INACTIVE_DAYS` days (default `3`; `0` disables) have their entire bank cleared to `[]` at end-of-day settlement (and before admin rolls).
- **Season rollover**: `DataManager.reset_all_player_season_scores()` resets every bank to `[]`. Day 1 is a pure trivia qualifying round; the first rolls happen at the end of Day 1.
- **Question skip**: The morning snapshot in `daily_player_states.item_bank` is restored by `DataManager.rollback_question_day()`, undoing every use/discard on the skipped question.
- **Discard**: Pops Slot 1 with zero points and no replacement; logs `discard:<item>`; private confirmation only.

---

## REST

### When Available

- Question is active.
- Player has not answered correctly today.
- Player has not already rested today.

### Behavior

1. The player's streak is **frozen** — neither incremented nor reset.
2. The **pending rest multiplier** is incremented by a rank-scaled amount: `JBOT_REST_MULTIPLIER` (default 0.1) for 1st place up to `JBOT_REST_MULTIPLIER_BOTTOM` (default 0.5) for last place, linear in `(rank - 1) / (players - 1)`. Equal values disable scaling. Rank is sampled at rest time over active participants (today's participants plus players active within `JBOT_ITEM_BANK_INACTIVE_DAYS` days, falling back to the full season or all-time table only on the very first action of a season) using season scores when an active season exists or all-time scores otherwise; ties share the better rank. Multiple rests stack additively.
3. On the player's next correct answer, the rest bonus is `round(ordinary_points × pending_multiplier)`; the multiplier then resets to 0.0. The rest bonus is never stolen.
4. Any **pending incoming attack** whiffs, with a public `💨` announcement. The attacker's item stays spent.
5. Resting counts as participation: the player rolls a Mystery Box at end of day.
6. A private message reveals today's answer to the resting player.

### Expected Behavior

| Scenario | Expected Result |
|---|---|
| Rest with no incoming attacks | Streak frozen, multiplier incremented by rank, answer revealed privately |
| Rest with a pending attack | Attack whiffs publicly (`💨`); attacker's item stays spent |
| Freebie + Rest (either order) | `+10` credited & announced immediately on Freebie use; Rest freezes streak |
| Rest, then Shield / Boost / Superboost | Blocked — `RESTING_ITEM_MESSAGE` |
| Rest, then attack someone | Allowed — resting doesn't stop you attacking |
| Rest after answering / rest twice | Blocked |

---

## Items

### 🪙 Freebie (`freebie`)

- **Usable**: Any time a question is live, including while resting or after solving.
- **Effect**: `+JBOT_FREEBIE_BONUS` (default `10`) per Freebie, steal-immune. Credited and announced publicly immediately on use.

### 🛡️ Shield (`shield`)

- **Usable**: Not resting, not already protected (`shield_tier >= 1`, including Superboost), and no attack has landed (`SHIELD_FRAUD_MESSAGE`).
- **Effect**: Sets `shield_tier = 1`. Deflects Pickpocket and Steal (`0` stolen, public deflection message). Heist pierces it.
- **Unattacked payout**: If `shield_tier == 1`, the player solved, and `incoming_attack_from is None`, credit `+JBOT_SHIELD_UNATTACKED_BONUS` (default `10`) during `apply_crowd_wisdom_bonus()` (before the evening leaderboard and roles), with a `shield_bonus` marker. Upgrading to Superboost forfeits the payout.

### 🎲 Pickpocket (`pickpocket`)

- **Targeting**: Standings-weighted random eligible player (non-self, not resting, not yet attacked today), weighted by `max(1, standings_score)`. The pool prioritizes players who have already acted today, falling back to players active in the last 3 days (`get_recent_active_player_ids(days=3)`) and then all eligible players.
- **Effect**: `JBOT_PICKPOCKET_RATIO` (default `20%`) of the target's `ordinary_points`. Blocked by Shield and Superboost.

### 🥷 Steal (`steal`)

- **Targeting**: Chosen player from the eligible list (sorted by standings, then streak, then id; the Discord dropdown shows the first 25).
- **Effect**: `JBOT_STEAL_RATIO` (default `25%`). Blocked by Shield and Superboost.

### 👑 Heist (`heist`)

- **Targeting**: Auto-locks onto the available leader (standings score, then longer streak, then `player_id`), falling through to the next if #1 is resting, the attacker, or already attacked. The confirmation prompt names the resolved target; the target is re-resolved at fire time.
- **Effect**: `JBOT_HEIST_RATIO` (default `30%`). **Pierces Shield**; only Superboost (or Rest) stops it.
- **Scarcity**: At most one Heist across all banks (enforced at roll time, and reclaimed at end-of-day settlement if its holder did not participate that day).

### 🚀 Boost (`boost`)

- **Usable**: Not resting.
- **Effect**: `item_multiplier += JBOT_BOOST_MULTIPLIER` (default `0.25`). Early: applied on solve. Late: the item bonus is recomputed immediately and a public one-line score update posts.

### 🌟 Superboost (`superboost`)

- **Usable**: Not resting.
- **Effect**: `item_multiplier += JBOT_SUPERBOOST_MULTIPLIER` (default `0.35`) and, if no attack has landed yet, `shield_tier = 2` (blocks every attack, including Heist).
- **Post-hit**: If an attack already landed, Superboost is still allowed for its multiplier; the landed steal stands.

### Attack resolution

- **Forward**: The attack is recorded on the target (`incoming_attack_from`, `incoming_attack_type`) and confirmed privately. It resolves when the target solves: deflected by `shield_tier` (Pickpocket/Steal: `>= 1`; Heist: `>= 2`), otherwise `int(ordinary_points × ratio)` moves to the attacker, announced in the target's solve message.
- **Retroactive**: Resolves immediately with a public announcement.
- **Whiff**: If the target rests, the attack is cancelled publicly. If the target never solves, nothing moves; the evening leaderboard shows `💨` on the attacker.
- Wrong guesses by the target have no effect on attacks.

---

## Visibility

| Action | Channel message |
|---|---|
| Mystery Box drop, Discard | None (private only) |
| Freebie | Public immediately (`🪙 <@player> popped **Freebie**! (+10 pts)`) |
| Shield, early Boost / Superboost | Private confirmation; early Boost/Superboost points appear in the public solve message |
| Late Boost / Superboost | Public one-line score update |
| Forward attack | Private confirmation; public when the target solves (or rests → whiff) |
| Retroactive attack | Public immediately (landed, deflected, pierced, or nothing to steal) |
| Rest | Public rest message (with any whiff line) + private answer reveal |

The ❓ Power-ups HUD, confirmations, and Steal dropdown are ephemeral. When a player submits a guess while holding one or more Mystery Box items, their ephemeral guess reply also includes a one-line bank summary (noting when a `2/2` Slot 1 rotates out tonight) and an inline `❓ Power-ups (N/2)` button that opens the HUD directly. Public outcomes from the menu are posted as new channel messages (not replies); `/power use` posts public outcomes as a public reply.

---

## Interaction Matrix

| Scenario | Outcome |
|---|---|
| Pickpocket (Slot 1) then Steal (Slot 2) | Allowed — two different players; attacker collects both |
| A steals from B, then B steals from A | Allowed — retaliation is permitted |
| #1 already attacked today, then someone fires Heist | Heist locks onto #2 (highest-ranked untargeted, non-resting player) |
| Boost + Boost | Allowed — additive `+50%` of `ordinary_points` in any early/late order |
| Freebie + Rest / Miss | `+10` already credited & announced when Freebie was used |
| Shield, then Superboost | Allowed — upgrades to tier 2; no `+10` Shield payout |
| Shield or Superboost active, then Shield | Blocked — `ALREADY_PROTECTED_MESSAGE` |
| Shield, then hit by Pickpocket/Steal | Deflected (`0` stolen); no Shield payout |
| Shield, then hit by Heist | Pierced — `30%` stolen; no Shield payout |
| Superboost (before any hit), then any attack | Shattered (`0` stolen); defender keeps `+35%` |
| Landed steal, then Superboost | Allowed — steal stands; `+35%` credited with a public update |
| Landed steal, then Shield | Blocked — `SHIELD_FRAUD_MESSAGE` |
| Pending attack, then target rests | Whiff (`💨`); attacker's item stays spent |
| Menu confirmation after Slot 1 changed | Rejected — `STALE_SLOT_MESSAGE`; nothing consumed |

---

## Simulator (Replay) Behavior

The interaction matrix above is enforced by the live/replay contract suite in `tests/src/core/test_live_replay_parity.py`. The focused tests in `tests/src/core/test_powerup*.py` and `tests/src/core/test_mystery_box_reducer.py` remain the detailed arithmetic and validation contract.

The `DailyGameSimulator` replays `powerup_usage` rows interleaved with guesses using the same `DailyGameReducer`, so answer corrections (`/admin add_answer`) recalculate scores accurately. Attack targets (including random Pickpocket picks and auto-locked Heist targets) are persisted with the event, so replay never re-rolls them. Derived and audit markers (`rest_wakeup`, `crowd_wisdom`, `shield_bonus`, `freebie_bonus`, legacy `insure_bonus`, `discard:*`, `item_grant:*`, `admin_grant:*`) are skipped and recomputed by `handle_guess` / `end_of_day` where applicable. Item banks are not replayed: corrections change scores, not inventories.

---

## Admin Tools

Admins can grant Mystery Boxes out of band using `/admin roll_powerups` or the **Roll Power-ups** button in the ⚙️ Admin menu. Both run the same `PowerUpManager.roll_powerups()` path, rolling and saving in one step (the admin menu shows a confirmation with scope and eligible/grant/skip counts before clicking **Roll & Save**).

- **Scopes** (mutually exclusive with targeting a single `member`):
  - `active_season` (default): players in the active season who have been active in the last `JBOT_ITEM_BANK_INACTIVE_DAYS` days (or participated today).
  - `today_participants`: players who have participated in today's live question (requires an active question).
  - `all_players`: every registered player.
- **`force`** (default `False`): by default, players who already hold an item are skipped. Setting `force: True` rolls for them anyway, sliding full banks (`>= JBOT_ITEM_BANK_CAPACITY`) off the front via the reducer.
- **Inactivity cleanup**: before rolling, any non-participating player with a non-empty bank who has been inactive for at least `JBOT_ITEM_BANK_INACTIVE_DAYS` days has their bank cleared, freeing a stuck 👑 Heist back into the pool.
- **Counts-only results**: because admins are also players, the ephemeral summary reports counts only (`Eligible`, `Granted`, `Skipped`, and `Rotated out`) — never per-player items or aggregate item distributions, even for a single-member roll.
- **Snapshot & evening compatibility**: when a daily question is live, today's snapshot `item_bank` is updated so `/admin skip` does not undo the grant, and the audit row does not block tonight's 8:00 PM Mystery Box settlement.

---

## Config Reference

| Key | Default | Effect |
|---|---|---|
| `JBOT_STREAK_MAX_BONUS` | `50` | Asymptotic maximum daily streak bonus (starting at day 2) |
| `JBOT_STREAK_DECAY_K` | `0.12` | Exponential growth rate toward `JBOT_STREAK_MAX_BONUS` |
| `JBOT_REST_MULTIPLIER` | `0.1` | Multiplier a rest adds for the 1st-ranked player |
| `JBOT_REST_MULTIPLIER_BOTTOM` | `0.5` | Multiplier a rest adds for the last-ranked player |
| `JBOT_ITEM_BANK_CAPACITY` | `2` | FIFO bank slots per player |
| `JBOT_ITEM_BANK_INACTIVE_DAYS` | `3` | Days without a guess or power-up before an idle bank is emptied (`0` disables) |
| `JBOT_FREEBIE_BONUS` | `10` | Flat Freebie points |
| `JBOT_SHIELD_UNATTACKED_BONUS` | `10` | End-of-day payout for an unattacked Shield holder who solved |
| `JBOT_PICKPOCKET_RATIO` | `0.20` | Share of target `ordinary_points` taken by Pickpocket |
| `JBOT_STEAL_RATIO` | `0.25` | Share taken by Steal |
| `JBOT_HEIST_RATIO` | `0.30` | Share taken by Heist |
| `JBOT_BOOST_MULTIPLIER` | `0.25` | Boost multiplier on `ordinary_points` |
| `JBOT_SUPERBOOST_MULTIPLIER` | `0.35` | Superboost multiplier on `ordinary_points` |
| `JBOT_ITEM_WEIGHTS_FRONT_CSV` | `45,30,25,0,0,0,0` | Front-of-pack drop weights |
| `JBOT_ITEM_WEIGHTS_MID_CSV` | `10,20,25,25,15,0,5` | Mid-pack drop weights |
| `JBOT_ITEM_WEIGHTS_BACK_CSV` | `0,5,10,25,25,20,15` | Back-of-pack drop weights |
| `JBOT_EMOJI_ITEM_BOX` | `❓` | Power-ups button and HUD icon |
| `JBOT_EMOJI_FREEBIE`, `_SHIELD`, `_PICKPOCKET`, `_STEAL`, `_HEIST`, `_BOOST`, `_SUPERBOOST` | `🪙 🛡️ 🎲 🥷 👑 🚀 🌟` | Item emojis (messages, HUD, badges) |
| `JBOT_EMOJI_SHIELD_PAYOUT` | `💰` | Evening badge replacing `🛡️` when the unattacked payout is collected |
| `JBOT_EMOJI_ROBBED` | `💸` | Evening badge on a target hit by a landed Pickpocket, Steal, or Heist |
| `JBOT_EMOJI_WHIFF` | `💨` | Evening badge on an attacker whose target didn't solve or deflected with Shield/Superboost, and the rest whiff message |

---

## Code Review Checklist

- [x] Does every activation path write a row to `powerup_usage` (including `discard:*` and `item_grant:*` markers)?
- [x] Does every use/discard/rest commit bank, usage row, and score deltas in one transaction, restoring in-memory state on failure?
- [x] Does `DailyGameReducer` contain zero DB calls or Discord calls?
- [x] Do all percentage modifiers use `ordinary_points`, with item/rest/Crowd Wisdom bonuses excluded from steals?
- [x] Is the unattacked Shield payout credited before Crowd Wisdom totals, evening roles, and the leaderboard?
- [x] Is end-of-day settlement idempotent (`item_grant:*`, `shield_bonus`, `crowd_wisdom` markers)?
- [x] Is Heist capped at one copy across all banks at roll time?
- [x] Are derived/audit markers skipped in simulator replay, and attack targets persisted so replay never re-rolls them?
- [x] Do interactive confirmations guard against a stale Slot 1 (`expected_item`)?
