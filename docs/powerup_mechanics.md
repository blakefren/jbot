# Power-Up Mechanics

## Overview

The power-up system allows players to influence scoring through three abilities: **Rest**, **Jinx**, and **Insure**. Each has multiple interaction paths depending on when the attacker and target have answered relative to the power-up being used, and they interact with each other when combined on the same day.

This document defines the **expected** behavior for every interaction path. Use it as the source of truth when auditing or modifying the implementation.

---

## Architecture

```text
Discord Command (/power jinx, /power insure, /power rest)
         │
         ▼
┌────────────────────┐
│   PowerUpManager   │  Orchestrates live play. Owns daily_state, calls DB,
│   (powerup.py)     │  reads config, builds Discord messages.
└────────┬───────────┘
         │ delegates state transitions to
         ▼
┌────────────────────┐
│ DailyGameReducer   │  Copy-on-write state transitions and effects.
│ (game_reducer)     │  No DB access or Discord calls.
└────────────────────┘
         │ reads/writes
         ▼
┌────────────────────┐
│  DailyPlayerState  │  In-memory per-player state for the current round.
│    (state.py)      │  Discarded at end of day.
└────────────────────┘

Replay path (corrections/end-of-day):
┌─────────────────────────┐
│  DailyGameSimulator     │  Replays GuessEvents + PowerUpEvents from DB in
│ (daily_game_simulator)  │  chronological order using the same reducer.
└─────────────────────────┘

Persistence:
┌────────────────────┐
│  powerup_usage     │  DB table. One row per power-up activation.
│  (schema.sql)      │  question_id is NULL for overnight pre-loads.
└────────────────────┘
```

### Key Classes

| Class | Responsibility |
|---|---|
| `DailyGameReducer` | Copy-on-write daytime state transitions and effects |
| `PowerUpManager` | Live-game orchestration — DB writes, Discord messages, config |
| `DailyPlayerState` | In-memory state per player per round |
| `DailyGameSimulator` | Replay engine — uses `DailyGameReducer` for corrections |
| `ScoreCalculator` | Bonus computation, Crowd Wisdom multiplier |

---

## `powerup_usage` Table

```sql
powerup_type TEXT      -- see values below
question_id  INTEGER   -- NULL for overnight pre-loads; set at hydration
target_user_id TEXT    -- NULL for rest
attacker_user_id TEXT
```

### `powerup_type` values

| Value | When Written |
|---|---|
| `rest` | Player invokes `/power rest` during active question |
| `rest_wakeup` | Rest multiplier applied at next correct guess |
| `jinx` | Daytime jinx (including after the attacker has answered) |
| `jinx_late` | Legacy late-day jinx row (no longer written; replayed identically to `jinx`) |
| `jinx_preload` | Overnight jinx before question goes live |
| `insure` | Daytime insure (including after the player has answered) |
| `insure_preload` | Overnight insure before question goes live |
| `insure_bonus` | End-of-day unattacked insurance payout marker (idempotency; skipped in replay) |
| `crowd_wisdom` | End-of-day Crowd Wisdom payout marker (idempotency; skipped in replay) |

---

## Common Rules

These apply to all three power-ups unless a path explicitly overrides them.

1. **Combat power-ups are mutually exclusive**: A player can use only one combat power-up (jinx or insure) per day. Rest is independent and can be used alongside a combat power-up, except that a player who is already resting cannot buy insurance (`rest -> insure` has no possible benefit and is blocked). Insurance can't be bought once a jinx has already landed on the player publicly ("insurance fraud", i.e. they have been jinxed AND have answered correctly); buying insurance while a forward/preloaded jinx is still unlanded is allowed and halves the jinx share when it later lands (`JBOT_INSURE_JINX_MITIGATION`). A jinx may also land on an already-insured player with the same halved share. An unattacked, insured solver earns `JBOT_INSURE_UNATTACKED_BONUS` at end of day before Crowd Wisdom is calculated (so Crowd Wisdom multiplies it).
2. **No self-targeting**: Jinx requires a different player as the target.
3. **One jinx per target**: A player cannot be jinxed twice in one day.
4. **Target must be a registered player**.
5. **Power-up events are persisted**: Every activation writes a row to `powerup_usage`.
6. **Attacking powerups are private**: Powerup activations that attack players are silent/ephemeral to maintain secrecy for the attacker.
7. **Public bot responses go directly to the channel**: Bot messages in response to power-up commands or effects are sent as new channel messages, not as replies to the invoking player's message (so other players don't see who used the command).
8. **Powerup effects are transparent**: Public bot messages tag both the attacker and target, and informs them of all point and bonus adjustments. Targeting remains private.

---

## Design Principles

These principles govern how power-up costs and effects are structured. Use them to evaluate proposed changes and resolve ambiguity in edge cases.

### 1. Attacker and defender timing symmetry (Early ≡ Late)

A player's net streak cost and score must be identical whether they use a streak-cost power-up (`jinx` or `insure`) before or after answering their own question. An early user deducts streak days before answering, so their subsequent streak bonus is naturally lower; a late user (already answered today) has their already-earned streak bonus recalculated downward immediately. This ensures there is no purely mechanical advantage to waiting until after solving to spend streak days.

### 2. Risk vs. guarantee

Forward power-ups (target hasn't answered) carry risk: the target might not answer or might rest.

| | Forward | Retroactive |
|---|---|---|
| **JINX** | Costs `JBOT_JINX_STREAK_COST` (default 2) streak days; transfers 25% of target's non-rest earned score when target answers; refunds `JBOT_JINX_WHIFF_REFUND` (default 1) streak day at EOD if target never solves | Costs `JBOT_JINX_STREAK_COST` (default 2) streak days; transfers 25% of target's non-rest earned score immediately |

### 3. Streak as a strategic resource

Streaks serve multiple roles simultaneously — and the tension between those roles is the core meta-game driver:

- **Scoring**: The soft-capped streak bonus (exponentially approaching `JBOT_STREAK_MAX_BONUS`, starting at day 2) rewards consistent daily play while curbing runaway leads.
- **Combat currency**: Both **Jinx** (offense, 2 days) and **Insure** (defense/hedge, 1 day) spend streak days directly.
- **Attack surface**: High-scoring and long-streak players earn big daily totals, making them lucrative jinx targets (since streak bonuses ARE jinx-eligible, while rest bonuses are immune).
- **Rest gives control**: Players can freeze their streak to avoid a reset on days they don't know the answer, trading today's score for a rank-scaled, jinx-immune multiplier on their next solve.

The system is designed so that players *must* build and maintain a streak to be competitive — while constantly weighing whether to compound their streak or spend streak days on offense (`jinx`) and defense (`insure`).

---

## Terminology

These terms describe when events occur relative to a player answering, and are used throughout the rest of this document.

| Term | Applies To | Meaning |
|---|---|---|
| **Early** | Attacker | The attacker has **not** yet answered today |
| **Late** | Attacker | The attacker **has** already answered today |
| **Forward** | Target | The target has **not** yet answered today |
| **Retroactive** | Target | The target **has** already answered today |

The four combinations — **early-forward**, **early-retroactive**, **late-forward**, **late-retroactive** — describe every possible timing scenario for an offensive power-up.

---

## Overnight Pre-loads and Hydration

Players can invoke `/power jinx` or `/power insure` **overnight** (when no question is active). The activation is stored immediately, and streak payment is deferred until the morning question begins.

**At command time (overnight)**:

- Eligibility is validated against both in-memory state and persisted `question_id IS NULL` rows (required streak days, one queued power-up per player, no duplicate jinx on the same target, no retaliation). Because no jinx can have landed overnight, `jinx_preload` and `insure_preload` on the same target are both allowed regardless of order.
- The power-up is logged to `powerup_usage` (`jinx_preload` or `insure_preload`) with `question_id = NULL`.
- The streak cost is **not** deducted yet.

**At morning hydration** (before the question is announced):

- Pending preload rows are re-validated in insertion order against current player streaks and state (protecting against overnight streak resets such as monthly season rollovers or conflicting rows).
- Valid rows are promoted to the new `question_id`, assigned a deterministic `event_sequence`, applied to `daily_state` as early-forward transitions, and have their streak costs deducted immediately.
- Invalid or conflicting preload rows (for example `streak < cost` after a season rollover or retaliation conflict) are logged and deleted so morning question setup never aborts and rejected rows never appear on leaderboard badges or replay.

---

## REST

### Purpose

Skip today's question. Freeze your streak (no reset). Stack multipliers for your **next** correct answer.

### When Available

- Question is active (not overnight).
- Player has not answered correctly today.
- Player has not already rested today.

### Behavior

1. The player's streak is **frozen** — neither incremented nor reset.
2. The **pending rest multiplier** is incremented by a rank-scaled amount: `JBOT_REST_MULTIPLIER` (default 0.1) for 1st place up to `JBOT_REST_MULTIPLIER_BOTTOM` (default 0.5) for last place, linear in `(rank - 1) / (players - 1)`. Equal values disable scaling. Rank is sampled at rest time from season scores (seasons enabled with an active season) or all-time scores (28-day-active players, as for roles); ties share the better rank. Multiple rests stack additively, e.g. two rests from last place = +1.0.
3. The accumulated multiplier is applied to the player's next correct answer: `round(points × pending_multiplier)`.
4. Once applied, the multiplier resets to 0.0.
5. Any **incoming jinx** is cancelled, with a public announcement. The jinxer's upfront streak cost stays spent during the day, and because the target did not solve today's question, the jinxer receives `JBOT_JINX_WHIFF_REFUND` (default 1) streak day at end-of-day settlement (unless the jinxer's own streak resets).
6. A private message reveals today's answer to the resting player.
7. **Rest vs. combat power-ups**: A player can rest AND use `jinx` in either order, or buy `insure` first and later decide to `rest` (forfeiting the insurance bonus). Once a player is already resting, buying `insure` is blocked so they cannot accidentally burn a streak day for no possible effect.

### Expected Behavior

| Scenario | Expected Result |
|---|---|
| Rest with no incoming attacks | Streak frozen, multiplier incremented by 0.1 (1st) to 0.5 (last) by rank, answer revealed privately |
| Rest with incoming jinx | Jinx cancelled (public announcement); attacker receives `JBOT_JINX_WHIFF_REFUND` at end of day unless attacker's streak resets |
| Player tries to rest after answering | Blocked — already answered today |
| Player tries to rest twice in one day | Blocked — already resting today |
| Player rests 2 days in a row | Increments add: e.g. last place twice = 1.0, next answer gets ×2.0 (1.0 + 1.0) |
| Player rests, then uses jinx | Allowed — rest is independent from offensive powerups |
| Player insures, then rests | Allowed — streak stays frozen (minus 1 day paid for insure), no EOD insurance bonus |
| Player rests, then tries to insure | Blocked — resting players cannot be jinxed or solve for the insurance bonus |

---

## JINX

### Purpose

Spend `JBOT_JINX_STREAK_COST` (default 2) streak days to parasitically siphon a fraction of the target's non-rest earned score when they answer correctly. You are **not** silenced and take **no** penalty when the target guesses wrong.

### When Available

- Attacker has not used a combat power-up (`jinx` or `insure`) today (or queued one overnight).
- Attacker has at least `JBOT_JINX_STREAK_COST` streak days.
- Target has not already been jinxed today (or queued for jinx overnight).
- Target is not resting today.
- Target has not already attacked the attacker today (no retaliation).
- Target and attacker are different players.

### Streak Cost & Whiff Refund

- Activating daytime `jinx` immediately deducts `JBOT_JINX_STREAK_COST` (default 2) streak days from the attacker (for `jinx_preload`, deducted at morning hydration).
- If the target does **not** solve today's question (either misses or rests), the attacker receives `JBOT_JINX_WHIFF_REFUND` (default 1) streak day back during `end_daily_game()`, unless the attacker's own streak reset at end of day.
- Because the whiff refund is settled at end of day alongside streak resets, it never alters today's already-scored streak bonus — it applies starting tomorrow.

### Score Share, Rest Immunity, & Insurance Mitigation

When the target answers correctly (or immediately for a retroactive jinx):

- Eligible points = `target.score_earned - target.score_stolen - target.bonuses.get("rest", 0)`.
  - Streak, try, fastest, and before-hint bonuses ARE jinx-eligible.
  - Points stolen from other players and **rest-multiplier bonus points** are **immune** to jinx.
- Uninsured target share: `int(eligible * JBOT_JINX_SHARE_RATIO)` (default `25%`, truncated down).
- Insured target share: `int(eligible * JBOT_JINX_SHARE_RATIO * (1 - JBOT_INSURE_JINX_MITIGATION))` (default `12.5%`, truncated down).

### Behavior by Timing

| | **Forward** (target not yet answered) | **Retroactive** (target already answered) |
|---|---|---|
| **Early** (attacker not yet answered) | `JBOT_JINX_STREAK_COST` deducted immediately (lowering attacker's streak bonus when they later answer). Ephemeral confirmation. Share transfers publicly when target solves. | `JBOT_JINX_STREAK_COST` deducted immediately. Share transfers immediately with a public announcement. |
| **Late** (attacker already answered) | `JBOT_JINX_STREAK_COST` deducted immediately; attacker's earned streak bonus for today is recalculated downward to match the reduced streak. Ephemeral confirmation. Share transfers publicly when target solves. | `JBOT_JINX_STREAK_COST` deducted immediately; attacker's earned streak bonus recalculated downward. Share transfers immediately with a public announcement. |

### Expected Behavior

| Scenario | Expected Result |
|---|---|
| Attacker streak `< JBOT_JINX_STREAK_COST` | Blocked — insufficient streak days |
| Target never answers (attacker solved or rested) | Attacker receives `+1` (`JBOT_JINX_WHIFF_REFUND`) streak day at end of day |
| Target never answers and attacker also missed (no grace) | Attacker's streak resets to 0; no whiff refund |
| Target rests after being jinxed | Jinx cancelled publicly; attacker receives `+1` whiff refund at end of day (unless attacker's streak resets) |
| Target has a rest-wakeup bonus | Jinx siphons 25% of base + non-rest bonuses; rest bonus stays 100% with target |
| Target is insured | Jinx siphons 12.5% instead of 25% |
| Second jinx attempt on same target | Blocked — target already jinxed |
| Target tries to jinx attacker back | Blocked — retaliation not allowed |

---

## INSURE

### Purpose

Spend `JBOT_INSURE_STREAK_COST` (default 1) streak day to hedge against incoming jinxes: halve any jinx that lands on you today, or collect a flat bonus at end of day if nobody jinxes you and you solve the question.

### When Available

- Player has not used a combat power-up (`jinx` or `insure`) today (or queued one overnight).
- Player has at least `JBOT_INSURE_STREAK_COST` streak day(s).
- Player has **not** already been hit by a landed jinx today (`state.attacked_by` is non-empty AND `state.is_correct` is true) — buying insurance after a jinx has publicly landed is rejected as **insurance fraud**. If a forward or preloaded jinx is pending and the player has not yet answered correctly, buying insurance is allowed (and does not reveal the pending jinx).
- Player is **not** resting today (`rest -> insure` is blocked).

### Effects & Settlement Order

1. **Private activation**: Replies are always ephemeral so attackers cannot see who is insured until a jinx resolves or the evening leaderboard posts `🛡️` (active/mitigated) or `💰` (unattacked payout) badges.
2. **Streak cost & late-day symmetry**: Deducts `JBOT_INSURE_STREAK_COST` (default 1) streak day immediately (or at morning hydration for `insure_preload`). If the player has already answered today, their earned streak bonus is recalculated downward immediately.
3. **If jinxed (`insure -> jinx`, or unlanded `jinx -> insure -> solve`)**: Reduces the attacker's siphon ratio by `JBOT_INSURE_JINX_MITIGATION` (default `0.5`, cutting `25%` to `12.5%`). No end-of-day flat bonus is paid.
4. **If never attacked (`not state.attacked_by`) and correct (`state.is_correct`)**: Credits a flat `+JBOT_INSURE_UNATTACKED_BONUS` (default `+15` pts) at end of day **before** Crowd Wisdom runs, so:
   - Crowd Wisdom multiplies `(daytime score_earned + 15)`, and
   - Evening roles (`RolesGameMode`) and the 8 PM evening leaderboard include both the `+15` payout and any Crowd Wisdom amplification.
   - An `"insure_bonus"` marker row is written to `powerup_usage` so evening settlement and `end_daily_game()` remain idempotent.
5. **If missed or rested**: No end-of-day bonus is paid.

### Expected Behavior

| Scenario | Expected Result |
|---|---|
| Insure -> solve -> never attacked (all players solved) | `+15` pts credited before evening roles/leaderboard |
| Insure -> solve -> never attacked (sole solver of 2 active, +100% CW) | `+15` pts added to `score_earned`, then Crowd Wisdom doubles `(daytime + 15)` |
| Insure -> jinxed -> solve | Jinx takes 12.5% instead of 25%; no `+15` EOD bonus |
| Forward/preloaded jinx -> insure -> solve | Allowed — jinx had not landed yet; jinx takes 12.5% instead of 25%; no `+15` EOD bonus |
| Landed jinx (forward + solve, or solve + retroactive jinx) -> try to insure | Blocked — `INSURANCE_FRAUD_MESSAGE` |
| Forward jinx -> rest -> try to insure | Blocked — `RESTING_INSURE_MESSAGE` |
| Rest -> try to insure | Blocked — `RESTING_INSURE_MESSAGE` |
| Insure -> rest | Allowed — 1 streak day spent, streak frozen, no `+15` EOD bonus |

---

## Interaction Matrix

Here we explicitly define some more complex interactions for multiple power-ups involving the same player(s) on the same day:

> **Reminder**: early/late is based on the attacker's answer status; forward/retro is based on the target's. See [Terminology](#terminology).

| Situation | Outcome | Order |
|---|---|---|
| Jinxed player rests | Jinx cancelled publicly; target gets rest multiplier; attacker gets `+1` whiff refund at EOD (unless attacker's streak resets) | jinx -> rest (whiffs jinx) |
| Rested player targeted by jinx | Attempt blocked — no actions taken or costs paid | rest -> jinx (blocked) |
| Rested player tries to insure | Attempt blocked — resting players cannot be jinxed or earn the EOD bonus | rest -> insure (blocked) |
| Insured player rests | Allowed — 1 streak day remains paid, streak frozen, no `+15` EOD bonus | insure -> rest |
| Insured player is jinxed | Allowed — jinx share halved from 25% to 12.5%; no `+15` EOD bonus | insure -> jinx |
| Unlanded forward/preloaded jinx, then target insures before solving | Allowed — both take effect; jinx share halved from 25% to 12.5%; no `+15` EOD bonus | jinx -> insure -> solve |
| Player hit by landed jinx tries to insure | Blocked — insurance fraud (jinx already landed publicly) | jinx + solve -> insure (blocked) |
| Players A and B both try to jinx target C | Second attempt blocked — C already jinxed | A jinx C -> B jinx C (blocked) |
| Player A jinxes B, then rests | Allowed — rest is independent; A paid 2 streak days, rest multiplier stacks for tomorrow | A jinx B -> A rest |
| Player A rests, then jinxes B | Allowed — rest is independent; A pays 2 streak days, rest multiplier stacks for tomorrow | A rest -> A jinx B |

---

## Simulator (Replay) Behavior

The interaction matrix above is enforced by the live/replay contract suite in
`tests/src/core/test_live_replay_parity.py`. That suite is the blocking
behavior contract for cross-feature sequences; the focused power-up tests
remain the detailed arithmetic and validation contract. Answer-correction
cases are included in the parity suite because an admin correction changes
which historical guesses are correct during replay.

The `DailyGameSimulator` replays `powerup_usage` rows in chronological order
using the same `DailyGameReducer`. This ensures retroactive corrections (e.g.
answer changes via `/admin add_answer`) recalculate scores accurately.

### Event Dispatch

| `powerup_type` DB value | Behavior |
|---|---|
| `rest` | Rest applied; pending attacks cancelled |
| `jinx`, `jinx_preload` (and legacy `jinx_late`) | Streak cost charged (with late-day streak bonus recalculation if already correct); jinx applied (forward or retroactive based on target state at replay time) |
| `insure`, `insure_preload` | Rejected if `is_resting` or (`attacked_by` and `is_correct`); otherwise streak cost charged (with late-day streak bonus recalculation if already correct) and `is_insured = True` |
| `rest_wakeup`, `crowd_wisdom`, `insure_bonus` | Skipped — derived markers recomputed during `handle_guess` / `end_of_day` |

### Streak Deduction Replay

Because `jinx` and `insure` streak costs are persisted to the DB at live time, the simulator avoids double-deducting by replaying from the pre-hydration daily snapshot (`daily_player_snapshots`) and tracking streak adjustments via `streak_delta`.

---

## Config Reference

| Key | Default | Effect |
|---|---|---|
| `JBOT_STREAK_MAX_BONUS` | `50` | Asymptotic maximum daily streak bonus (starting at day 2) |
| `JBOT_STREAK_DECAY_K` | `0.12` | Exponential growth rate toward `JBOT_STREAK_MAX_BONUS` |
| `JBOT_REST_MULTIPLIER` | `0.1` | Multiplier a rest adds for the 1st-ranked player (applied on the next correct answer) |
| `JBOT_REST_MULTIPLIER_BOTTOM` | `0.5` | Multiplier a rest adds for the last-ranked player; falls back to `JBOT_REST_MULTIPLIER` (no scaling) if unset |
| `JBOT_JINX_SHARE_RATIO` | `0.25` | Fraction of target's non-rest earned points siphoned by jinx |
| `JBOT_JINX_STREAK_COST` | `2` | Streak days deducted to activate jinx |
| `JBOT_JINX_WHIFF_REFUND` | `1` | Streak days refunded at end of day if the jinxed target did not solve |
| `JBOT_INSURE_STREAK_COST` | `1` | Streak days deducted to activate insure |
| `JBOT_INSURE_JINX_MITIGATION` | `0.5` | Fractional reduction applied to jinx share on an insured target (`0.5` = `25% -> 12.5%`) |
| `JBOT_INSURE_UNATTACKED_BONUS` | `15` | End-of-day bonus for an unattacked insured solver (credited before Crowd Wisdom) |
| `JBOT_EMOJI_INSURED` | `🛡️` | Evening leaderboard badge for an active or jinx-mitigating insurance |
| `JBOT_EMOJI_INSURE_PAYOUT` | `💰` | Evening leaderboard badge replacing `🛡️` when an unattacked insured solver collects the payout |
| `JBOT_EMOJI_JINX_WHIFF` | `💨` | Evening leaderboard badge replacing `🧙` on the attacker when a jinx whiffs (target missed or rested) |

---

## Code Review Checklist

- [x] Does every activation path write a row to `powerup_usage`?
- [x] Does overnight pre-load defer streak deduction to morning hydration and drop invalid/under-streak preloads cleanly?
- [x] Does `DailyGameReducer` contain zero DB calls or Discord calls?
- [x] Does `PowerUpManager` delegate daytime and end-of-day state transitions to `DailyGameReducer`?
- [x] Do public bot responses go to the channel directly (not as replies to player messages)?
- [x] Does rest cancel attacks with a public announcement and block subsequent `insure` on the same day?
- [x] Is the unattacked `insure` bonus credited before Crowd Wisdom and evening leaderboards/roles?
- [x] Are `rest_wakeup`, `crowd_wisdom`, and `insure_bonus` events skipped in simulator replay?
- [x] Does the simulator use the snapshotted initial streak (not the current DB value) for power-up replay?
