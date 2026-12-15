# Mystery Box Power-Ups & Streak Soft-Cap — Design Plan

**Status**: Implemented on `mario-kart-powerups` (Phases 0–3 Complete)
**Date Created**: December 5, 2026
**Last Updated**: December 13, 2026

## Motivation & Core Framing

`jbot` combines **daily trivia** (Wordle/Jeopardy! consistency and knowledge) with **party-game chaos** (Mario Kart-inspired rubber-banding and friendly sabotage).

Under the previous streak-currency rules (`+5/day` uncapped streaks + paying streak days for `jinx`/`insure`), the **core game** and the **action economy** competed for the same compounding resource:

1. **Early-season paralysis**: Paying 2 streak days in Week 1 permanently cost `10 pts/day` for the rest of the 28-day month (`~200+ pts` lost) for a one-time `~35–90 pt` siphon. Rational play produced three weeks of silence followed by a month-end fire sale. Production data from the first 6 days of December 2026 (`18` active players) reflected this directly: `15` rests, **`1` jinx**, and **`1` insure**.
2. **Leader runaway**: Linear `+5/day` streaks paid `+140 pts/day` by Day 28 — more than an entire base question every day — letting top streakers pull `1,000+` points ahead of anyone who missed once mid-month.

### Design Pillars (`docs/game_design.md` Updates)

1. **Separate the Core Game from the Action Economy**:
   - **Core Game (Trivia + Streaks)**: Answering accurately, quickly, and consistently builds `ordinary_points` and your streak. Streaks are never spent as currency.
   - **Action Economy (`❓` Mystery Boxes)**: Every daily participant (solvers, wrong guessers, and resters) rolls a rank-weighted Mystery Box at `8:00 PM` at zero streak/point cost.
2. **Sliding 2-Slot FIFO Queue (`deque(maxlen=2)`)**:
   - Players hold up to **2 power-ups in FIFO order** (`Active` -> `On Deck`) and can fire **one or both** on the same day.
   - New `8:00 PM` drops push the oldest item off the front (`[P1, P2] -> [P2, P3]`), keeping casual banks fresh and preventing rare-item hoarding, while **`🗑️ Discard`** lets players skip a blocked/unwanted `Slot 1` mid-day to reach `Slot 2`.
3. **Unified `ordinary_points` Base (Zero Timing Manipulation)**:
   - Every percentage modifier in `jbot` — `😴 Rest`, `🚀 Boost`, `🌟 Superboost`, `🎲 Pickpocket`, `🥷 Steal`, `👑 Heist`, and `💡 Crowd Wisdom` — operates strictly on **`ordinary_points`** (`base + try + before_hint + fastest + streak`).
   - Multipliers never compound quadratically, item bonuses are never stolen, and `Early ≡ Late` holds in every ordering with zero `7:59 PM` camping incentive.
4. **Dual Natural Rubber-Banding**:
   - **Exponential soft-capped streaks** curb runaway leader compounding while still rewarding unbroken streaks.
   - **Rank-weighted Mystery Boxes** deal mild utility/defense to front-runners and high-impact catch-up power-ups (including a server-wide **1-in-circulation `👑 Heist`**) to the back of the pack.
5. **Radical Simplification**:
   - Cleanly retires streak-cost `jinx`/`insure`, overnight preloads (`1.5%` historical usage), `*_late` event types, starter-box weights, and retaliation blocking (which previously leaked secret forward attacks via missing dropdown entries).

---

## 1. Soft-Capped Streak Bonus (Phase 0 — Completed on `main`)

> [!NOTE]
> Implemented on `main` in commits `1afe2c1` (exponential streak soft-cap) and `0bcff26` (retiring `jinx_late` writes).

```text
streak_bonus(s) = 0                                                     if s < 2
streak_bonus(s) = round(MAX_BONUS * (1 - exp(-DECAY_K * (s - 1))))      if s >= 2
```

With defaults `JBOT_STREAK_MAX_BONUS=50` and `JBOT_STREAK_DECAY_K=0.12`, streak bonuses pay `+6` at Day 2, `+19` at Day 5, `+26` at Day 7, `+39` at Day 14, and `+48` at Day 28 (`891 pts` across an unbroken 28-day month vs. `603 pts` with a mid-month reset — a ~290-pt cushion instead of a `1,085-pt` runaway).

---

## 2. Mystery Box Economy & Sliding 2-Slot FIFO Queue

### Queue & Lifecycle Rules

- **Pure Qualifying Day 1 & Clean Cutover**:
  - Every new season starts all players at `0/2` (`item_bank = []`). Day 1 is a pure trivia qualifying round; at `8:00 PM` on Day 1, real standings exist and all Day 1 participants roll their first rank-weighted Mystery Box (same natural flow on initial feature launch — no special starter weights or seeding scripts needed).
- **Who Rolls at `8:00 PM` — All Active Participants**:
  - Every player who participated today (`state.is_correct or state.is_resting or state.guesses_count > 0`, matching `_count_active_players()`) earns **1 Mystery Box** at `8:00 PM` settlement.
  - Wrong guessers and resters still receive boxes so struggling players aren't locked out of catch-up items; completely absent players do not roll.
  - **`8:00 PM` rolls are private/silent**: No item drops are announced in the channel at `8:00 PM` (keeping `🛡️ Shield` and `🌟 Superboost` secret); players discover their items when they open `❓ Power-ups` or `/power`.
- **Sliding 2-Slot FIFO Queue (`[Slot 1: Active, Slot 2: On Deck]`)**:
  - Players hold up to **2 items** (`JBOT_ITEM_BANK_CAPACITY=2`).
  - Only **Slot 1 (`Active`)** can be used or discarded at a given moment. Using or discarding Slot 1 pops it (`item_bank.pop(0)`) and promotes **Slot 2 (`On Deck`)** into Slot 1 (`[P1, P2] -> [P2]`).
  - **Both items can be used on the same day**: Once `P2` slides into `Slot 1`, the player can immediately fire it too for a 2-piece combo.
  - **Sliding Rotation (`[P1, P2] -> [P2, P3]`)**: If a participant already holds `2` items at `8:00 PM`, their new roll pops `P1` off the front and appends `P3` to the back (giving every item **2 full active days** of shelf life).
- **Streak-Break Bank Clear (`💔` = Drop Items)**:
  - Non-participants whose streak resets at `8:00 PM` (`💔`, after missing without resting and without `🧊` 1-day grace protection) have their `item_bank` cleared to `[]`. *(Note: an active wrong guesser whose streak breaks clears stale items in Step 1 below and still earns 1 fresh box from today's participation in Step 3.)*
- **Discard ("Skip `Slot 1`" `🗑️`)**:
  - Permanently deletes `Slot 1` (`[P1, P2] -> [P2]`) with **zero points, zero replacement, and no public message**; the freed slot stays empty until the next `8:00 PM` drop. Exists purely to skip a blocked/unwanted `P1` mid-day so you can reach `P2` today.
- **`😴 Rest` Stays Separate**: Rest remains an independent pit-stop command/button (`😴 Rest`) outside the item bank.

### `8:00 PM` Settlement Sequence & `👑 Heist` Uniqueness Cap

During `end_daily_game()`, item settlement runs in a deterministic 3-step order so **`👑 Heist` is capped at max 1 copy in circulation** across the entire server and can never be hogged for more than 2–3 days:

1. **Clear broken-streak banks**: Every player in `EndOfDayTransition.streak_resets` (`💔`) has `item_bank` cleared to `[]` (preventing dormant accounts from holding `Heist`).
2. **Slide `2/2` participant queues**: Every active participant (`is_correct or is_resting or guesses_count > 0`) currently at `len(item_bank) >= 2` pops `item_bank[0]` (`[P1, P2] -> [P2]`) *before* new rolls begin — immediately freeing `Heist` back into the pool if an active holder let it age off `Slot 1`.
3. **Roll Mystery Boxes (bottom-up)**: Active participants roll **1 Mystery Box** each (iterated from lowest rank to highest rank, ties broken by `player_id`), appended via `item_bank.append(item)`. Before each roll, if `"heist"` already exists in *any* player's `item_bank`, `"heist"`'s weight is zeroed for that roll (remaining Back-Pack weights normalize proportionally).

---

## 3. Power-Up Roster & Scoring Rules

The channel button uses the **`❓` Mystery Box** icon, and the 7 power-ups use single-word names grouped into three intuitive families:

- **Utility / Defense**: `🪙 Freebie` · `🛡️ Shield`
- **Boost Evolution**: `🚀 Boost` (`+25%`) -> `🌟 Superboost` (`+35%` + Total Immunity)
- **Steal Evolution**: `🎲 Pickpocket` (`20%` random) -> `🥷 Steal` (`25%` chosen) -> `👑 Heist` (`30%` highest leader, pierces `Shield`)

### Unified Scoring & Visibility Rules

- **`ordinary_points`**: `base_value + try_bonus + before_hint_bonus + fastest_bonus + streak_bonus` (`0` if the player does not solve today).
- **Non-stealable bonuses**: `😴 Rest`, `🪙 Freebie`, `🚀 Boost`, `🌟 Superboost`, `🛡️ Shield` EOD payout, and `💡 Crowd Wisdom` are **never stolen**. Steals (`Pickpocket`, `Steal`, `Heist`) take `int(target.ordinary_points * ratio)` only.
- **Additive multipliers on `ordinary_points`**: `😴 Rest`, `🚀 Boost`, `🌟 Superboost`, and `💡 Crowd Wisdom` each multiply `ordinary_points` independently (never compounding against each other).
- **Retaliation allowed**: Because attacks come from scarce random rolls and steals only touch `ordinary_points` (no ping-pong loop), players **may** target someone who already attacked them today. This also eliminates the dropdown info leak where a missing name revealed a secret forward attacker.
- **Strict 1 incoming attack per target per day**: Once any attack (`Pickpocket`, `Steal`, or `Heist`) targets a player today, no second attack can target that player today.
- **Channel message rule ("Public when points move")**:
  - `Early` self-buffs (`Freebie`, `Boost`, `Superboost` before solving) and `Shield` confirm **ephemerally**; `Early` self-buff points appear inside your single public solve message when you answer correctly (`Freebie` also bundles into your public `😴 Rest` message if you rest, or credits silently at `8:00 PM` otherwise — never posting a standalone `Freebie` message).
  - `Late` multiplier self-buffs (`Boost`, `Superboost` activated *after* you already solved today) immediately credit points and post a **1-line public score update** so live standings never shift silently (`Late` `Freebie` confirms ephemerally and credits silently at `8:00 PM`).
  - `Forward` attacks (target hasn't solved yet) confirm **ephemerally** to the attacker and announce publicly only when the target solves (or invokes `😴 Rest`).
  - `Retroactive` attacks (target already solved) resolve and announce **publicly immediately**.

### Item Definitions

#### 🪙 Freebie (`freebie`) — *Leader Pocket Change*

- **Targeting**: Self (unconditional — usable anytime during an active question, including while resting).
- **Effect**: Adds a flat **`+10 pts`** (`JBOT_FREEBIE_BONUS=10`). Bundled into your public Solve or `😴 Rest` message when one comes later; otherwise granted silently at `8:00 PM` EoD (never posts a standalone channel message). Steal-immune.

#### 🛡️ Shield (`shield`) — *Full-Deflection Defense*

- **Targeting**: Self (always private on activation).
- **When usable**: Daytime before an attack has publicly landed on your solved answer (blocked if resting, already shielded/superboosted today, or post-hit fraud).
- **Effect**:
  - **If hit by `🎲 Pickpocket` or `🥷 Steal`**: **100% deflection (`0%` stolen)**, announced publicly when the attack resolves (`🛡️ @defender's Shield deflected @attacker's Steal!`).
  - **If hit by `👑 Heist`**: **Pierced** — `Heist` cracks normal `Shield` security.
  - **If never attacked today** (`incoming_attack_from is None`) and you solve: Credits **`+10 pts`** (`JBOT_SHIELD_UNATTACKED_BONUS=10`) at `8:00 PM` (`💰` badge).

#### 🎲 Pickpocket (`pickpocket`) — *Random Steal (20%)*

- **Targeting**: **Random eligible active player** (no target selector).
  - Eligible pool: Non-self, non-resting players not yet targeted by an attack today.
  - **Active-player filter**: Draws from eligible players who have acted today or participated in the current season / last 14 days (falling back to all eligible players only if empty) so hits don't waste on dormant accounts.
- **Effect**: Steals **`20%`** (`JBOT_PICKPOCKET_RATIO=0.20`) of `target.ordinary_points` when they solve (or immediately if retroactive). Blocked by `🛡️ Shield` and `🌟 Superboost`.

#### 🥷 Steal (`steal`) — *Targeted Steal (25%)*

- **Targeting**: **Chosen player** (not self, not resting, not already targeted by an attack today).
- **Effect**: Steals **`25%`** (`JBOT_STEAL_RATIO=0.25`) of `target.ordinary_points` when they solve (or immediately if retroactive). Blocked by `🛡️ Shield` and `🌟 Superboost`.

#### 👑 Heist (`heist`) — *Leader Vault Job (30%, Pierces Shield, Max 1 Held)*

- **Targeting**: **Auto-locks onto the highest-ranked eligible player** (not self, not resting, not already targeted by an attack today; falls through from #1 to #2 if #1 is resting, is the attacker, or was already targeted today; ties broken deterministically by longer streak, then `player_id`). The confirmation prompt displays the exact target before firing.
- **Global Scarcity**: At most **1 `Heist`** may exist across all player banks at any time.
- **Effect**:
  - **Pierces `🛡️ Shield`** (only `🌟 Superboost` or `😴 Rest` stops `Heist`).
  - Steals **`30%`** (`JBOT_HEIST_RATIO=0.30`) of `target.ordinary_points` today.

#### 🚀 Boost (`boost`) — *Score Multiplier (+25%)*

- **Targeting**: Self (blocked if resting).
- **Effect**: Adds **`+25%`** (`JBOT_BOOST_MULTIPLIER=0.25`) of your `ordinary_points` when you solve today (`round(ordinary_points * total_item_multiplier)`). Steal-immune; stacks additively with `😴 Rest`, another `🚀 Boost`, or `🌟 Superboost`.

#### 🌟 Superboost (`superboost`) — *Total Immunity + Multiplier (+35%)*

- **Targeting**: Self (blocked if resting).
- **Effect**:
  - **Super Multiplier**: Adds **`+35%`** (`JBOT_SUPERBOOST_MULTIPLIER=0.35`) of your `ordinary_points` when you solve today (steal-immune).
  - **Total Immunity (when activated before a hit lands)**: Shatters **all** incoming attacks — including `🎲 Pickpocket`, `🥷 Steal`, **and `👑 Heist`** — for `0%` stolen (`Pickpocket / Steal < Shield < Heist < Superboost`). Because Front-Pack (`r <= 0.25`) has `0%` `Superboost` odds, #1 can only block `Heist` by "smuggling" a `Superboost` earned while trailing into 1st place within its 2-day window.
  - **Post-hit usability**: If you already solved and were hit retroactively *before* activating `Superboost`, activating `Superboost` is still allowed for its **`+35%` personal multiplier** (the already-landed steal stays resolved as-is, so `Superboost` is never a dead slot).

---

### Rank-Weighted Mystery Box Odds

Using standings rank fraction `r ∈ [0.0, 1.0]` (`0.0` = 1st place, `1.0` = last place):

| Power-Up | Emoji | Front (`r <= 0.25`) | Mid (`r > 0.25` to `< 0.70`) | Back (`r >= 0.70`) |
| --- | --- | --- | --- | --- |
| **Freebie** (`+10 pts`) | 🪙 | **45%** | 10% | 0% |
| **Shield** (100% block 🎲/🥷, else `+10` EOD) | 🛡️ | **40%** | 20% | 5% |
| **Pickpocket** (`20%` random steal) | 🎲 | **15%** | 25% | 10% |
| **Steal** (`25%` targeted steal) | 🥷 | 0% | **25%** | **25%** |
| **Boost** (`+25%` self-multiplier) | 🚀 | 0% | **15%** | **25%** |
| **Heist** (`30%` leader steal, pierces 🛡️, max 1) | 👑 | 0% | 0% | **20%*** |
| **Superboost** (Blocks all + `+35%` boost) | 🌟 | 0% | **5%** | **15%** |

*\*If any player already holds `👑 Heist`, `Heist` weight is `0%` and the remaining `80%` Back-Pack weights normalize proportionally.*

---

### Interaction & Combo Matrix

| Scenario | Outcome |
| --- | --- |
| Attacker fires `🎲 Pickpocket` (`Slot 1`) then `🥷 Steal` (`Slot 2`) | Allowed — hits two **different** eligible players; attacker collects both steals |
| Player A steals from Player B -> Player B holds `🥷 Steal` and targets Player A back | **Allowed** — steals only touch `ordinary_points` (no ping-pong loop) |
| #1 was already targeted today -> trailing player opens `👑 Heist` | Confirmation shows `Heist` locking onto #2 (highest-ranked untargeted non-resting player) |
| Player fires `🚀 Boost` (`+25%`) then `🚀 Boost` (`+25%`) | Allowed — additive `+50%` of `ordinary_points` (`Early+Early`, `Early+Late`, and `Late+Late` match) |
| Player fires `🪙 Freebie` early, then later clicks `😴 Rest` (or misses) | Allowed — `+10` `Freebie` points bundled into the `😴 Rest` announcement (or granted silently at `8:00 PM` EoD if missed); `Freebie` is also usable after resting |
| Player fires `🛡️ Shield` then `🌟 Superboost` | Allowed — upgrades Tier 1 (`Shield`) -> Tier 2 (`Superboost`, blocks `Heist`) + `+35%` boost; no `+10` EOD `Shield` payout |
| Player tries `🛡️ Shield` when already shielded / in Superboost today | Blocked ("Already protected today — save it for tomorrow or `🗑️ Discard` to reach Slot 2") |
| `🛡️ Shield` active -> hit by `🎲 Pickpocket` or `🥷 Steal` | `100%` deflected (`0` pts stolen); no `+10` EOD unattacked payout |
| `🛡️ Shield` active -> hit by `👑 Heist` | `Heist` pierces `Shield` and steals `30%` of `ordinary_points`; no `+10` EOD payout |
| `🌟 Superboost` active (including smuggled to #1) -> hit by `🎲`, `🥷`, or `👑` | **`Superboost` wins** — attack shatters (`0` pts stolen); defender keeps full `+35%` boost |
| Landed steal (`solve + hit`) -> defender activates `🌟 Superboost` | Allowed — prior steal stands, defender receives `+35%` of `ordinary_points` (public 1-line score update) |
| Landed steal (`solve + hit`) -> defender tries `🛡️ Shield` | Blocked — `Shield` fraud (no retroactive deflection) |
| Target of unlanded `🎲`/`🥷`/`👑` invokes `😴 Rest` | Attack whiffs (`💨` public announcement); attacker's item remains spent |

---

## 4. Player UX & Discord Interface

### Channel Persistent Views (`src/cogs/quick_actions.py`)

```text
Daytime Question (GameActionView):
┌──────────┐  ┌───────────────┐  ┌──────────┐  ┌───────────┐
│  Answer  │  │ ❓ Power-ups  │  │ 😴 Rest  │  │ ⚙️ Admin  │
└──────────┘  └───────────────┘  └──────────┘  └───────────┘

Evening Reveal (EveningActionView):
┌───────────┐
│ ⚙️ Admin  │
└───────────┘
```

### Ephemeral FIFO HUD (`PowerUpHubView`)

```text
❓ Your Power-Ups (2/2 — participating today rotates out Slot 1 at 8 PM if unused)

▶ Active:  🪙 Freebie
  Adds +10 pts when you solve today's question.

⏳ On Deck: 👑 Heist
  Locks onto highest-ranked available leader — steals 30% and pierces 🛡️ Shield!
```

- **Buttons (Daytime)**: `[ ⚡ Use 🪙 Freebie ]` · `[ 🗑️ Discard ]`
  - After using or discarding `Slot 1`, the ephemeral message refreshes in-place (or shows a `[ Next Power-up -> ]` button when a public action finishes) so `Slot 2` is immediately actionable.
  - Choosing `🥷 Steal` edits in-place to `StealTargetSelectView` (dropdown of eligible players sorted by score descending + `[ ← Back ]`).
  - Choosing any other item edits in-place to a 1-line confirmation (`[ Confirm ]` · `[ ← Back ]`, naming the resolved leader target for `👑 Heist`).
- **Overnight (`/power` when no active question)**: Displays your current bank (including tonight's `8:00 PM` drop) with action buttons disabled (`"Items unlock at 8:00 AM when the next question posts"`).
- **Hybrid Slash Commands (`src/cogs/power.py`)**:
  - `/power items`: Opens `PowerUpHubView` (DMs the bank text for prefix commands).
  - `/power use [target:@member]`: Fires `Slot 1` directly (`target` accepted only when `Slot 1` is `🥷 Steal`).
  - `/power discard`: Discards `Slot 1`.
  - `/power rest`: Unchanged.

---

## 5. Architecture, Schema & Cleanup

### Code Removed on Cutover

- Remove streak-cost `jinx` / `insure` commands, UI views (`JinxSelectView`, `InsureConfirmationView`), `JBOT_JINX_*` / `JBOT_INSURE_*` config keys, and streak-deduction/whiff-refund reducer logic.
- Remove overnight preload plumbing (`hydrate_pending_powerups`, `_has_pending_overnight_attack`, `get_pending_powerups`, `promote_pending_powerup`, `delete_pending_powerup`, preload re-NULLing in `rollback_question_day`, and `EveningActionView` preload buttons).
- Remove retaliation-blocking tracking (`attacked_by`, `is_retaliation_blocked`).

### Database Schema (`db/schema.sql`)

1. **`players` table**:

   ```sql
   item_bank TEXT NOT NULL DEFAULT '[]' -- FIFO JSON array of <= 2 slugs, e.g. '["freebie","heist"]'
   ```

   `item_bank[0]` is `Active`; `item_bank[1]` is `On Deck`. Reset to `'[]'` on season rollover (`DataManager.reset_all_player_season_scores`).

2. **`daily_player_states` table**:

   ```sql
   item_bank TEXT NOT NULL DEFAULT '[]'
   ```

   Snapshotted at morning question setup so `DataManager.rollback_question_day()` restores every player's pre-question FIFO queue atomically if a question is skipped.

3. **`powerup_usage` Event Types**:

   | `powerup_type` | `target_user_id` | Notes |
   | --- | --- | --- |
   | `freebie`, `shield`, `boost`, `superboost` | `NULL` | Self-targeted items |
   | `pickpocket`, `steal`, `heist` | Concrete target ID | Target resolved & persisted before reducer runs |
   | `discard:<item>` | `NULL` | Audit marker for discarded `Slot 1` (ignored by scoring reducer) |
   | `shield_bonus` | `NULL` | EOD unattacked `Shield` `+10` idempotency marker |
   | `freebie_bonus` | `NULL` | EOD deferred `Freebie` `+10` idempotency marker |
   | `item_grant:<item>` | `NULL` | EOD Mystery Box grant marker (idempotency on re-settlement) |
   | `rest`, `rest_wakeup`, `crowd_wisdom` | `NULL` | Unchanged (`crowd_wisdom` now multiplies `ordinary_points`) |

### Reducer State (`src/core/state.py` & `src/core/game_reducer.py`)

`DailyPlayerState` becomes smaller and cleaner than before:

- `ordinary_points: int = 0` (base + try + before_hint + fastest + streak on correct guess)
- `score_earned: int = 0` and `score_stolen: int = 0`
- `streak_delta: int = 0`, `is_correct: bool = False`, `guesses_count: int = 0`
- `bonuses: dict[str, int] = field(default_factory=dict)`
- `is_resting: bool = False`
- `freebie_count: int = 0` (`+10` per `Freebie` applied when `is_correct`)
- `item_multiplier: float = 0.0` (sum of `0.25` `Boost` + `0.35` `Superboost` applied to `ordinary_points`)
- `shield_tier: int = 0` (`0` = none, `1` = `Shield` blocks `pickpocket`/`steal`, `2` = `Superboost` blocks all; only set to `2` if `Superboost` activated before an attack landed)
- `incoming_attack_from: str | None = None` and `incoming_attack_type: str | None = None`
- `outgoing_targets: list[str] = field(default_factory=list)`

---

## 6. Config Keys (`.env.template`)

```ini
# Soft-Capped Streak Bonus (already on main)
JBOT_STREAK_MAX_BONUS=50
JBOT_STREAK_DECAY_K=0.12

# Mystery Box Bank & Item Effects
JBOT_ITEM_BANK_CAPACITY=2
JBOT_FREEBIE_BONUS=10
JBOT_SHIELD_UNATTACKED_BONUS=10
JBOT_PICKPOCKET_RATIO=0.20
JBOT_STEAL_RATIO=0.25
JBOT_HEIST_RATIO=0.30
JBOT_BOOST_MULTIPLIER=0.25
JBOT_SUPERBOOST_MULTIPLIER=0.35

# Drop Weights CSV: freebie,shield,pickpocket,steal,boost,heist,superboost
JBOT_ITEM_WEIGHTS_FRONT_CSV="45,40,15,0,0,0,0"
JBOT_ITEM_WEIGHTS_MID_CSV="10,20,25,25,15,0,5"
JBOT_ITEM_WEIGHTS_BACK_CSV="0,5,10,25,25,20,15"

# Item Emojis
JBOT_EMOJI_ITEM_BOX="❓"
JBOT_EMOJI_FREEBIE="🪙"
JBOT_EMOJI_SHIELD="🛡️"
JBOT_EMOJI_SHIELD_PAYOUT="💰"
JBOT_EMOJI_PICKPOCKET="🎲"
JBOT_EMOJI_STEAL="🥷"
JBOT_EMOJI_HEIST="👑"
JBOT_EMOJI_WHIFF="💨"
JBOT_EMOJI_BOOST="🚀"
JBOT_EMOJI_SUPERBOOST="🌟"
```

---

## 7. Implementation Roadmap

1. **Phase 0 (Done on `main`) — Exponential Streak Soft-Cap + `jinx_late` Cleanup**:
   - Shipped in `1afe2c1` and `0bcff26`.
2. **Phase 1 (Done — `0d071f2`) — Mystery Box Reducer, Unified Scoring & Simulation**:
   - Implement the 7-item sliding FIFO mechanics, `ordinary_points` base (including additive Crowd Wisdom), `1-in-circulation` `Heist` cap, participant drops, and `💔` bank clears in `DailyPlayerState`, `DailyGameReducer`, and `scripts/simulate_powerups.py`.
   - Re-run `scripts/simulate_powerups_viz.ipynb` to validate drop weights, combo rates, and score balance across tiers.
3. **Phase 2 (Done — `5b76239`) — Schema, `DataManager` & `PowerUpManager` (+ Preload & Legacy Removal)**:
   - Add `item_bank` to `players` and `daily_player_states` + `db/update_schema.py` migration.
   - Replace `jinx`/`insure`/preload/retaliation code with sliding FIFO consumption, `Discard`, `8:00 PM` 3-step participant settlement, season-reset bank clear, and skip rollback.
   - Update live/replay parity and transaction rollback test suites.
4. **Phase 3 (Done — `6138b56` + close-out) — Discord `❓ Power-ups` HUD, Docs & Principles**:
   - Build `PowerUpHubView` + target/confirm sub-views in `src/cogs/quick_actions.py`, strip `EveningActionView` down to `⚙️ Admin`, and update `/power` commands in `src/cogs/power.py`.
   - Update `docs/game_design.md` ("Core Game vs. Action Economy" principles), `docs/powerup_mechanics.md`, `docs/player_guide.md`, `README.md`, and `.agents/skills/powerup-change/SKILL.md`.

### Codebase Traps & Implementation Notes

1. **Pre-commit gate across the Phase 1 / Phase 2 boundary**:
   - `.githooks/pre-commit` runs `python scripts/check.py` (full test suite + `90%` branch-coverage floor) on every commit.
   - In **Phase 1**, add the new Mystery Box fields and reducer transitions **alongside** legacy `is_insured` / `jinxed_by` / `jinx_target` (and keep `JBOT_JINX_*` / `JBOT_INSURE_*` in `.env.template`) so `PowerUpManager` and `tests/src/core/test_powerup*.py` continue passing on the Phase 1 commit. Delete the legacy `jinx`/`insure`/preload/retaliation code and old config keys together in **Phase 2**.
2. **`ConfigReader.validate_config()` & test config factories**:
   - `ConfigReader()` validates at startup that every key in `.env.template` exists in `os.environ` (loaded from local gitignored `.env`). Whenever adding keys to `.env.template`, also sync default values into local `.env` and update `make_config()` in `tests/src/core/_powerup_helpers.py` (plus standalone `ConfigReader` mocks in `tests/src/core/`) so tests constructing `GameRunner` don't raise `MissingConfigurationError`.
3. **Crowd Wisdom base change (`ordinary_points` vs. `score_earned`)**:
   - Updating `DailyGameReducer.reduce_end_of_day()` so Crowd Wisdom multiplies `state.ordinary_points` instead of net `state.score_earned` will intentionally change expected totals in existing simulator, runner, and parity tests that combine Crowd Wisdom with `Rest` or steals. Update those test expectations to match the additive `ordinary_points` formula.
4. **Two-step live `8:00 PM` evening lifecycle (`discord.py` / `game_runner.py`)**:
   - `evening_message_task` runs `apply_crowd_wisdom_bonus()` **before** `RolesGameMode` and the evening leaderboard message, then runs `end_daily_game()` **after** posting the message, followed by `verify_daily_play()`.
   - Credit unattacked `🛡️ Shield` `+10` payouts during `apply_crowd_wisdom_bonus()` (replacing `insure_bonuses`, so evening roles and the `8:00 PM` leaderboard include those `+10` pts), and run the 3-step `item_bank` clear/slide/roll during `end_daily_game()` (guarded idempotently by `item_grant:<item>` rows in `powerup_usage`, which `DailyGameSimulator.handle_powerup()` skips alongside `rest_wakeup`, `crowd_wisdom`, and `shield_bonus`).
5. **Read `scripts/simulate_powerups.py` fresh (`ffc83a7`)**:
   - Commit `ffc83a7` recently updated `scripts/simulate_powerups.py` and `scripts/simulate_powerups_viz.ipynb` (`Perfect` player benchmark and EV breakdowns); inspect the current file structure before designing the Phase 1 Mystery Box strategies.

### Future work items

Evaluation of candidate MK8-inspired power-ups to consider after gathering real-world data on the initial 7-item roster. **Next up:** `landmine` and `loot`.

| Item | Verdict | Effort | Summary |
| --- | --- | --- | --- |
| 🍌 `landmine` (Banana) | **Next** | Medium | Trivia-native trap-answer mindgames; no attack-cap conflict |
| 👻 `loot` (Boo) | **Next** | Small–Med | Iconic item theft + immunity; combo chains without point inflation |
| 🌱 `snatch` (Piranha Plant) | Later | Med–Large | Mid-pack neighbor rivalry, but requires lifting 1-attack-per-victim cap |
| 💣 `bomb` (Bob-omb) | Cut | Med–Large | Redundant with `Pickpocket` (if random) or `Snatch` (if positional) |
| ⚡ `shock` (Lightning) | Cut | Large | Scales poorly with server size, breaks all Shields, spams solve messages |
| 🦑 `obscure` (Blooper) | Cut | N/A | Can't hide shared channel question per-player; `0` point EV |

#### Next Candidates: Design & Implementation Proposals

1. **🍌 `landmine` (Banana)** — *Poison an incorrect guess for flat `-N` / `+N` pts*:
   - **Rules**: Forward-only (only wrong guesses submitted *after* planting trigger it — rewards early reads, no `7:59 PM` camping). Flat transfer (e.g., `-10` victim / `+10` planter), max once per victim per mine, no self-trigger, never affects streaks.
   - **Spoiler-free planting**: Accept any trap string silently and always evaluate **correctness before landmines** in `reduce_guess`. Planting the real answer never leaks correctness, and `/admin add_answer` automatically self-heals on replay.
   - **Implementation**: Add a nullable `payload TEXT` column to `powerup_usage` (persisting the trap text for `DailyGameSimulator` replay), fuzzy-match incoming wrong guesses via `AnswerChecker`, and add a `TextInput` modal from `PowerUpHubView` (plus an optional text arg on `/power use`).

2. **👻 `loot` (Boo / Ghost)** — *Steal a player's Slot-1 item (FIFO) + untargetable today*:
   - **Rules**: Randomly selects a non-self player with `len(item_bank) > 0`, pops `victim_bank[0]` into the actor's newly vacated slot (preserving `2/2` capacity and the global `1-in-circulation` `Heist` cap), and makes the actor untargetable/immune for the day. Disabled when no other player holds an item.
   - **Visibility**: Public announcement naming the victim without revealing *which* item was stolen (e.g., *"👻 @Alice vanished into the shadows and pilfered an item from @Bob!"*), keeping the stolen item secret while explaining why `@Bob`'s slot moved and `@Alice` is untargetable.
   - **Implementation**: No schema change. Mutate both `item_bank` rows in one `DataManager.transaction()` and log `("loot", target_user_id=victim_id)`. Replay stays simple: `DailyGameSimulator` only applies the day's untargetability/immunity (subsequent use of the stolen item logs its own `powerup_usage` row), and morning `daily_player_states.item_bank` snapshots already cover `/admin skip` rollback.

#### Deferred / Cut Notes

- **Multi-target steals (`snatch`, `bomb`, `shock`)**: All three conflict with the current scalar `DailyPlayerState.incoming_attack_*` fields and strict 1-incoming-attack-per-victim invariant. Respecting the cap would let one `shock` lock the server out of `Pickpocket`/`Steal`/`Heist`; lifting it requires list-based incoming attacks, multi-target persistence, Shield multi-hit rules, and a daily victim loss cap to avoid dogpiling. `snatch` (targeting active `rank - 1` and `rank + 1` neighbors at `~12–15%` each) is the only multi-target idea worth revisiting later; `bomb` is redundant, and `shock` risks server-size payout explosion and channel spam.
- **`obscure` (Blooper)**: Discord's shared public question/hint messages cannot be hidden per-player; hiding a player's own guess list in `guess_display.py` has negligible impact and `0` direct point EV.
