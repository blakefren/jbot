# Mystery Box Power-Ups & Streak Soft-Cap — Design Plan

**Status**: Draft v2 (Branch: `mario-kart-powerups`)
**Date Created**: December 5, 2026
**Last Updated**: December 6, 2026

## Motivation & Core Framing

`jbot` combines **daily trivia** (Wordle/Jeopardy! consistency and knowledge) with **party-game chaos** (Mario Kart-inspired rubber-banding and friendly sabotage).

Under the streak-currency rules (`+5/day` uncapped streaks + paying streak days for `jinx`/`insure`), the **core game** and the **action economy** competed for the same compounding resource:

1. **Early-season paralysis**: Paying 2 streak days in Week 1 permanently costs `10 pts/day` for the rest of the 28-day month (`~200+ pts` lost) for a one-time `~35–90 pt` siphon. Rational play produces three weeks of silence followed by a month-end fire sale. Production data from the first 6 days of December 2026 (`18` active players) already reflects this: `15` rests, **`1` jinx**, and **`1` insure**.
2. **Leader runaway**: Linear `+5/day` streaks pay `+140 pts/day` by Day 28 — more than an entire base question every day — letting top streakers pull `1,000+` points ahead of anyone who misses once mid-month.

### Design Pillars (`docs/game_design.md` Updates)

1. **Separate the Core Game from the Action Economy**:
   - **Core Game (Trivia + Streaks)**: Answering accurately, quickly, and consistently builds your score and streak. Streaks are never spent as currency.
   - **Action Economy (`❓` Mystery Boxes)**: Power-ups drop into a separate **2-slot FIFO bank** at zero streak/point cost, removing EV anxiety so using power-ups is pure upside and chaos.
2. **Strict 2-Slot FIFO Bank (Use It, Combo It, or Toss It)**:
   - Players hold up to **2 power-ups in FIFO order** (`Active` -> `On Deck`) and can fire **one or both** on the same day.
   - Full `2/2` banks bounce off new drops — no swaps or rerolls — with a zero-value **`🗑️ Discard`** option to clear `Slot 1` into the void.
3. **Dual Natural Rubber-Banding**:
   - **Exponential soft-capped streaks** curb runaway leader compounding while still rewarding unbroken streaks.
   - **Rank-weighted Mystery Boxes** deal mild utility/defense to front-runners and high-impact catch-up power-ups to the back of the pack.
4. **Drop Unused Complexity (`*_preload` and `*_late`)**:
   - Production history shows overnight preloads represent only **`1.5%`** of combat uses over the last four months (`4` of `261` uses from Aug–Dec 2026). Dropping overnight preloads and redundant `jinx_late` event types removes hundreds of lines of hydration, rollback, and validation code.
5. **Single-Button UX & Deterministic Replay**:
   - Channel posts show `Answer · ❓ Power-ups · 😴 Rest · ⚙️ Admin`.
   - Random/rank-based targets resolve at activation time and persist concrete IDs so `DailyGameReducer` and `DailyGameSimulator` stay 100% deterministic.

---

## 1. Soft-Capped Streak Bonus (Standalone Phase 0 on `main`)

Daily streak bonus (starting at `streak >= 2`) follows an exponential soft cap matching `ScoreCalculator`'s Crowd Wisdom decay pattern:

```text
streak_bonus(s) = 0                                                     if s < 2
streak_bonus(s) = round(MAX_BONUS * (1 - exp(-DECAY_K * (s - 1))))      if s >= 2
```

With defaults `JBOT_STREAK_MAX_BONUS=50` and `JBOT_STREAK_DECAY_K=0.12`:

| Streak Length | Current Linear (`+5/d`) | Exponential Soft Cap (`max=50, k=0.12`) |
|---|---|---|
| Day 1 | `+0` | `+0` |
| Day 2 | `+10` | `+6` |
| Day 5 | `+25` | `+19` |
| Day 7 | `+35` | `+26` |
| Day 10 | `+50` | `+33` |
| Day 14 | `+70` | `+40` |
| Day 21 | `+105` | `+45` |
| Day 28 | `+140` | `+48` |
| **28-Day Unbroken Total** | **1,925 pts** | **891 pts** |
| **28-Day w/ 1 Reset at Day 14** | **840 pts** (`-1,085` gap) | **603 pts** (`-288` gap) |

### Verified 28-Day Simulation Impact (Even Before Item Boxes)

Running `scripts/simulate_powerups.py` (`seed=42`, `28` days, `1,581` players) with **only** the streak formula changed to `max=50, k=0.12` on top of current live rules:

| Metric | Current Linear (`+5/d`) | Exponential Soft Cap (`max=50, k=0.12`) |
|---|---|---|
| **Top-10 vs. Median Gap** | `1.37x` (`+2,040 pts`) | **`1.28x` (`+1,482 pts`, `-27%` runaway)** |
| **P95 vs. P25 Spread** | `1.73x` | **`1.57x`** |
| **`Troll` vs. `Passive` Ratio** | `0.768` vs. `0.820` (`Troll` loses by `-5.2%`) | **`0.833` vs. `0.830` (`Troll` catches up!)** |
| **`Adaptive` vs. `Rester` Ratio** | `0.913` vs. `0.903` (tied) | **`0.950` vs. `0.905` (`+4.5%` edge)** |
| **`Adaptive` Jinx Rate (Wk 1 / 2 / 3 / 4)** | `0.0% / 0.7% / 8.6% / 41.7%` | **`4.3% / 21.2% / 36.0% / 31.9%`** |

Shipping this curve directly to `main` as **Phase 0** immediately curbs December leader runaway *and* unlocks mid-season jinxing while the full Mystery Box system is built on `mario-kart-powerups`.

---

## 2. Mystery Box Economy & Strict 2-Slot FIFO Bank

### Bank Rules

- **Strict FIFO Queue (`[Slot 1: Active, Slot 2: On Deck]`)**:
  - Players hold up to **2 items** (`JBOT_ITEM_BANK_CAPACITY=2`).
  - Only **Slot 1 (`Active`)** can be used or discarded right now. Using or discarding Slot 1 pops it (`item_bank.pop(0)`) and immediately promotes **Slot 2 (`On Deck`)** into Slot 1 (`[A, B] -> [B]`).
  - **Both items can be used on the same day**: Once Slot 2 slides into Slot 1, the player can immediately fire it too for maximum combo chaos (e.g. `🛡️ Shield` + `🧲 Siphon`, or `🚀 Boost` + `👑 Dethrone`).
  - **No Swaps When Full**: If a player's bank is already `2/2` at `8:00 PM` when boxes drop, **their new Mystery Box bounces off and is lost**.
- **Discard ("Toss Into the Void" `🗑️`)**:
  - Destroys `Slot 1` permanently with **zero points, zero replacement, and no public message**.
  - **The freed slot stays empty until the next scheduled `8:00 PM` drop** — discarding never rolls a replacement item. Its purpose is purely to clear an unusable or unwanted `Slot 1` so you can either reach `Slot 2` today or open a slot before `8:00 PM`.
- **`😴 Rest` Stays Separate**: Rest remains an independent pit-stop command/button (`😴 Rest`) outside the item bank.

### 1-Slot vs. 2-Slot FIFO Bank — Gameplay Comparison

| Dimension | 1-Slot Bank | 2-Slot Strict FIFO Bank (Selected) |
|---|---|---|
| **Busy-day forgiveness** | **Harsh**: If you only have 10 seconds to answer one day and forget to use your item, tonight's `8:00 PM` drop is wasted (`100%` overflow). | **Forgiving**: Starting at `1/2` lets you bank tonight's drop (`1/2 -> 2/2`) without losing value, then unload tomorrow. |
| **Tactical expression** | **Flat**: Every item is forced out within 24 hours; zero multi-item combos. | **High**: Enables saving a 2-piece burst (`Boost + Siphon` on a 300-pt clue) while FIFO ordering creates fun micro-puzzles ("pop my `Freebie` to uncover `Dethrone`"). |
| **Dud-roll frustration** | **High**: Pulling a situational item when nobody is eligible forces an immediate empty day. | **Low**: Slot 2 cushions variance while FIFO prevents cherry-picking the best item forever. |
| **Hoarding risk** | Zero (1-day horizon). | **Negligible** (2-day max horizon out of a 28-day season — by Day 2, hoarding still overflows). |

### Drop Timing (`8:00 PM`) & Dropping Overnight Preloads

1. **Season Start (Day 1 Setup)**: Banks clear on season rollover, and active players receive **1 Starter Mystery Box** (neutral starter weights) when Day 1 begins.
2. **Daily Drop (`8:00 PM` Settlement)**: Every player who **solved today's question** (`state.is_correct == True`) and has `< 2` items in `item_bank` rolls **1 Mystery Box** weighted by their post-settlement standings rank, appended to the back of their queue (`item_bank.append(item)`).
3. **Daytime-Only Activation (`8:00 AM – 8:00 PM`, No Preloads)**:
   - Players can inspect their bank anytime (including right after `8:00 PM` to see what they pulled for tomorrow!), **but items can only be activated or discarded while a question is active**.
   - **Why preloads are safe to retire**:
     - Production usage is near zero (`14` `jinx_preload` rows all-time; `4` preloads total since August 2026 across `18` active players).
     - Defensive items (`🛡️ Shield`, `🌟 Superboost`) already protect against unlanded forward attacks as long as you activate them *before* submitting your correct answer (`Early` or `Unlanded` window), so nobody needs to wake up at `7:59 AM` to beat morning attackers.
     - Retiring preloads deletes `hydrate_pending_powerups()`, `question_id IS NULL` rows, preload conflict resolution, and skip re-NULLing.

---

## 3. Power-Up Roster (Unique `jbot` Branding)

The button keeps the iconic **`❓` Mystery Box** vibe, while the 7 power-ups use self-explanatory, `jbot`-native names and distinct emojis (zero collisions with existing leaderboard badges):

### Item Definitions

All 7 power-ups use **single-word, self-explanatory names** organized into clear functional progressions so casual players on a once-a-day cadence immediately grasp what each item does:

- **Utility / Defense**: `🪙 Freebie` -> `🛡️ Shield`
- **Multipliers**: `🚀 Boost` (`+25%`) -> `🌟 Superboost` (`+35%` + Total Immunity)
- **Point Siphons**: `🎲 Ricochet` (`20%` random) -> `🧲 Siphon` (`25%` targeted) -> `👑 Dethrone` (`30%` #1 leader, pierces `Shield`)

#### 🪙 Freebie (`freebie`) — *Leader Pocket Change*

- **Targeting**: Self (instant). Blocked if resting.
- **Effect**: Adds a flat **`+10 pts`** (`JBOT_FREEBIE_BONUS=10`) when you solve today's question (or immediately if you already solved). Included in Crowd Wisdom; siphon-eligible like ordinary points.
- **Role**: Effortless 1-click slot clearer for front-runners so 1st place isn't shielded `100%` of days and doesn't snowball on percentage multipliers.

#### 🛡️ Shield (`shield_item`) — *Full-Deflection Defense*

- **Targeting**: Self (private activation — attackers can't tell who is shielded).
- **When usable**: Daytime before an attack has publicly landed on your solved answer (blocked if resting, already shielded today, or post-hit fraud).
- **Effect**:
  - **If hit by `🎲 Ricochet` or `🧲 Siphon`**: **100% deflection (`0%` stolen)**, announced publicly when the attack resolves (`🛡️ @defender's Shield deflected @attacker's Siphon!`).
  - **If hit by `👑 Dethrone`**: **Pierced** — `Dethrone` cuts right through `Shield`.
  - **If never attacked today** and you solve: Credits **`+10 pts`** (`JBOT_SHIELD_UNATTACKED_BONUS=10`) at `8:00 PM` before Crowd Wisdom (`💰` badge).

#### 🎲 Ricochet (`ricochet`) — *Random Siphon (20%)*

- **Targeting**: **Random eligible active rival** (no target selector — bounces unpredictably!).
  - Eligible pool: Non-self, non-resting players not yet targeted by an attack today and who haven't attacked you today.
  - **Active-player filter**: Draws from eligible players who have acted today or solved in the current season / last 14 days (falling back to all eligible players only if empty) so ricochets don't waste hits on dormant accounts.
- **Effect**: Siphons **`20%`** (`JBOT_RICOCHET_RATIO=0.20`) of the target's non-rest earned points when they solve (or immediately if retroactive). Blocked by `🛡️ Shield` and `🌟 Superboost`.

#### 🧲 Siphon (`siphon`) — *Targeted Siphon (25%)*

- **Targeting**: **Chosen rival** (not self, not resting, not already targeted today, no retaliation).
- **Effect**: Siphons **`25%`** (`JBOT_SIPHON_RATIO=0.25`) of the target's non-rest earned points when they solve (or immediately if retroactive). Blocked by `🛡️ Shield` and `🌟 Superboost`.

#### 👑 Dethrone (`dethrone`) — *Leader Siphon (30%, Pierces Shield)*

- **Targeting**: **Auto-locks onto #1 in the standings** (highest-ranked non-resting player not already targeted today, excluding self; ties broken deterministically by longer streak, then `player_id`).
- **Effect**:
  - **Pierces `🛡️ Shield`** (only `🌟 Superboost` or `😴 Rest` stops `Dethrone`).
  - Siphons **`30%`** (`JBOT_DETHRONE_RATIO=0.30`) of the leader's non-rest earned points today to the attacker. Siphons **today's** earned score only — never banked season totals or streaks.

#### 🚀 Boost (`boost`) — *Score Multiplier (+25%)*

- **Targeting**: Self (blocked if resting).
- **Effect**: Adds **`+25%`** (`JBOT_BOOST_MULTIPLIER=0.25`) of your `ordinary_points` (`base + try + before_hint + fastest + streak`).
  - **Additive stacking**: Multiple multipliers (`😴 Rest`, double `🚀 Boost`, `🚀 Boost + 🌟 Superboost`) sum additively against `ordinary_points` — never compounding multiplicatively.
  - **Counterplay**: Unlike `😴 Rest` wakeup points, `🚀 Boost` points **are** siphon-eligible if you get hit unshielded.

#### 🌟 Superboost (`superboost`) — *Total Immunity + Multiplier (+35%)*

- **Targeting**: Self (blocked if resting or after an attack has already publicly landed on your solved answer).
- **Effect**:
  - **Total Immunity**: Shatters **all** incoming attacks (`🎲 Ricochet`, `🧲 Siphon`, and `👑 Dethrone`) for `0%` stolen, including unlanded forward attacks already queued on you.
  - **Super Multiplier**: Adds **`+35%`** (`JBOT_SUPERBOOST_MULTIPLIER=0.35`) of your `ordinary_points` when you solve today.

---

### Rank-Weighted Mystery Box Odds

Using standings rank fraction `r ∈ [0.0, 1.0]` (`0.0` = 1st place, `1.0` = last place):

| Power-Up | Emoji | Front (`r <= 0.25`) | Mid (`0.25 < r < 0.70`) | Back (`r >= 0.70`) | Day 1 Starter |
|---|---|---|---|---|---|
| **Freebie** (`+10 pts`) | 🪙 | **45%** | 10% | 0% | 15% |
| **Shield** (100% block 🎲/🧲, else `+10` EOD) | 🛡️ | **40%** | 20% | 5% | 30% |
| **Ricochet** (`20%` random siphon) | 🎲 | **15%** | 25% | 10% | 25% |
| **Siphon** (`25%` targeted siphon) | 🧲 | 0% | **25%** | **25%** | 15% |
| **Boost** (`+25%` self-multiplier) | 🚀 | 0% | **15%** | **25%** | 15% |
| **Dethrone** (`30%` #1 siphon, pierces 🛡️) | 👑 | 0% | 0% | **20%** | 0% |
| **Superboost** (Blocks all + `+35%` boost) | 🌟 | 0% | **5%** | **15%** | 0% |

---

### Same-Day Combo & Interaction Rules

Allowing both FIFO slots to fire on the same day stays clean and bounded because **each target can still only be targeted by at most 1 incoming attack per day**:

| Same-Day Scenario | Outcome |
|---|---|
| Attacker fires `🎲 Ricochet` (Slot 1) then `🧲 Siphon` (Slot 2) | Allowed — hits two **different** eligible rivals; attacker collects both siphons |
| Player fires `🚀 Boost` (`+25%`) then `🚀 Boost` (`+25%`) | Allowed — additive `+50%` of `ordinary_points` (Early+Early, Early+Late, and Late+Late produce identical totals) |
| Player fires `🪙 Freebie` then `🪙 Freebie` | Allowed — `+20 pts` flat on solve |
| Player fires `🛡️ Shield` then `🌟 Superboost` | Allowed — shield upgrades from Tier 1 (`Shield`) to Tier 2 (`Superboost`, blocks `Dethrone`) + `+35%` boost; no `+10` EOD `Shield` payout |
| Player tries `🛡️ Shield` when already shielded / in Superboost today | Blocked ("Already protected today — save it for tomorrow or `🗑️ Discard` to reach Slot 2") |
| `🛡️ Shield` active -> hit by `🎲 Ricochet` or `🧲 Siphon` | `100%` deflected (`0` pts stolen); no `+10` EOD unattacked payout |
| `🛡️ Shield` active -> hit by `👑 Dethrone` | `Dethrone` pierces `Shield` and siphons `30%`; no `+10` EOD payout |
| `🌟 Superboost` active -> hit by `🎲`, `🧲`, or `👑` | Attack shatters (`0` pts stolen); defender keeps full `+35%` boost |
| Target of unlanded `🎲`/`🧲`/`👑` invokes `😴 Rest` | Attack whiffs (`💨` public announcement); attacker's item remains spent |

---

## 4. Player UX & Discord Interface

### Channel Persistent Views (`src/cogs/quick_actions.py`)

With overnight preloads retired, power-up buttons are removed from the evening message completely — `EveningActionView` keeps **only `⚙️ Admin`**:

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

Strict FIFO makes the ephemeral menu dead simple — **only 2 buttons** (`Use Active` and `Discard Active`), never 4:

```text
❓ Your Power-Ups (2/2 full — use or discard 1 before 8 PM to catch tonight's drop!)

▶ Active:  🪙 Freebie
  Adds +10 pts when you solve today's question.

⏳ On Deck: 👑 Dethrone
  Locks onto #1 in standings — siphons 30% and pierces 🛡️ Shield!
```

- **Buttons (Daytime)**: `[ ⚡ Use 🪙 Freebie ]` · `[ 🗑️ Discard ]`
  - After using or discarding `Slot 1`, the ephemeral message refreshes to show `👑 Dethrone` promoted to `▶ Active` so the player can immediately fire their 2-piece combo in one flow if they want!
- **Evening / Overnight (`/power` when no active question)**: Shows your updated bank (including tonight's `8:00 PM` drop) with action buttons disabled (`"Items unlock at 8:00 AM when the next question posts"`).
- **Hybrid Slash Commands (`src/cogs/power.py`)**:
  - `/power`: Opens `PowerUpHubView`.
  - `/power use [target:@member]`: Fires `Slot 1` directly (`target` required only when `Slot 1` is `🧲 Siphon`).
  - `/power discard`: Discards `Slot 1`.
  - `/power rest`: Unchanged.

---

## 5. Architecture, Schema & Cleanup

### Simplifications Unlocked

1. **Retire `*_late` Event Names (Including `jinx_late`)**:
   - `DailyGameReducer` (`game_reducer.py#L282`) and `GameRunner` (`game_runner.py#L732`) **already** handle `"jinx"` and `"jinx_late"` through the exact same branch, checking `state.is_correct` dynamically in `event_sequence` order.
   - New activations always write canonical names (`"siphon"`, `"ricochet"`, `"dethrone"`, `"shield_item"`, `"freebie"`, `"boost"`, `"superboost"`). Legacy `"jinx"`, `"jinx_late"`, `"jinx_preload"`, `"insure"`, `"insure_preload"`, `"steal"`, and `"shield"` remain in historical read allowlists so past questions replay cleanly.
2. **Retire Overnight Preload Plumbing**:
   - Remove `PowerUpManager.hydrate_pending_powerups()`, `_has_pending_overnight_attack()`, `question_id is None` branches, and `DataManager` pending-preload helpers (`get_pending_powerups`, `promote_pending_powerup`, `delete_pending_powerup`, and preload re-NULLing in `rollback_question_day`).

### Database Schema (`db/schema.sql`)

1. **`players` table**:

   ```sql
   item_bank TEXT NOT NULL DEFAULT '[]' -- FIFO JSON array of <= 2 slugs, e.g. '["freebie","dethrone"]'
   ```

   `item_bank[0]` is always `Active`; `item_bank[1]` is `On Deck`; `8:00 PM` drops `append()` to the end. No `last_rolled_item` column is needed.

2. **`daily_player_states` table**:

   ```sql
   item_bank TEXT NOT NULL DEFAULT '[]'
   ```

   Snapshotting `item_bank` at morning question setup lets `DataManager.rollback_question_day()` restore every player's pre-question FIFO queue atomically if a question is skipped.

3. **`powerup_usage` Event Types**:

   | `powerup_type` | `target_user_id` | Notes |
   |---|---|---|
   | `freebie`, `shield_item`, `boost`, `superboost` | `NULL` | Self-targeted items (`shield_item` avoids colliding with legacy 2025 `shield` rows) |
   | `ricochet`, `siphon`, `dethrone` | Concrete target ID | Resolved & persisted before reducer runs |
   | `discard:<item>` | `NULL` | Audit marker for discarded `Slot 1` (ignored by scoring reducer) |
   | `shield_bonus` | `NULL` | EOD unattacked `Shield` `+10` idempotency marker |
   | `item_grant:<item>` | `NULL` | EOD Mystery Box grant marker (idempotency on re-settlement) |
   | `rest`, `rest_wakeup`, `crowd_wisdom` | `NULL` | Unchanged |

### Reducer State (`src/core/state.py` & `src/core/game_reducer.py`)

- `DailyPlayerState` tracks:
  - `ordinary_points: int = 0` (cached base + try + before_hint + fastest + streak on correct guess, enabling exact integer `Early ≡ Late` parity across multi-item combos)
  - `freebie_points: int = 0` (`+10` per `Freebie` used)
  - `item_multiplier: float = 0.0` (sum of `0.25` `Boost` / `0.35` `Superboost` used today)
  - `shield_tier: int = 0` (`0` = none, `1` = `Shield` blocks `ricochet`/`siphon`, `2` = `Superboost` blocks all)
  - `incoming_attack_from: str | None = None` and `incoming_attack_type: str | None = None`
  - `outgoing_targets: list[str] = field(default_factory=list)` (supports firing two attacks in one day at two different targets)
  - `attacked_by: set[str]` and `is_resting: bool`

---

## 6. Config Keys (`.env.template`)

```ini
# Soft-Capped Streak Bonus
JBOT_STREAK_MAX_BONUS=50
JBOT_STREAK_DECAY_K=0.12

# Mystery Box Bank & Item Effects
JBOT_ITEM_BANK_CAPACITY=2
JBOT_FREEBIE_BONUS=10
JBOT_SHIELD_UNATTACKED_BONUS=10
JBOT_RICOCHET_RATIO=0.20
JBOT_SIPHON_RATIO=0.25
JBOT_DETHRONE_RATIO=0.30
JBOT_BOOST_MULTIPLIER=0.25
JBOT_SUPERBOOST_MULTIPLIER=0.35

# Drop Weights CSV: freebie,shield_item,ricochet,siphon,boost,dethrone,superboost
JBOT_ITEM_WEIGHTS_FRONT_CSV="45,40,15,0,0,0,0"
JBOT_ITEM_WEIGHTS_MID_CSV="10,20,25,25,15,0,5"
JBOT_ITEM_WEIGHTS_BACK_CSV="0,5,10,25,25,20,15"
JBOT_ITEM_WEIGHTS_STARTER_CSV="15,30,25,15,15,0,0"

# Item Emojis
JBOT_EMOJI_ITEM_BOX="❓"
JBOT_EMOJI_FREEBIE="🪙"
JBOT_EMOJI_SHIELD="🛡️"
JBOT_EMOJI_SHIELD_PAYOUT="💰"
JBOT_EMOJI_RICOCHET="🎲"
JBOT_EMOJI_SIPHON="🧲"
JBOT_EMOJI_WHIFF="💨"
JBOT_EMOJI_BOOST="🚀"
JBOT_EMOJI_DETHRONE="👑"
JBOT_EMOJI_SUPERBOOST="🌟"
```

---

## 7. Implementation Roadmap

1. **Phase 0 (Ship to `main` now) — Exponential Streak Soft-Cap + `jinx_late` Cleanup**:
   - Implement `JBOT_STREAK_MAX_BONUS` & `JBOT_STREAK_DECAY_K` in `ScoreCalculator` (`.agents/skills/add-config-key` + `.agents/skills/powerup-change`).
   - Stop emitting `"jinx_late"` in `PowerUpManager.jinx()` (retaining `"jinx_late"` in read allowlists for historical replay).
   - Update `docs/player_guide.md`, `docs/game_design.md`, and `docs/powerup_mechanics.md` for the live season.
2. **Phase 1 (`mario-kart-powerups`) — Mystery Box Reducer & Simulation**:
   - Build the 7-item FIFO mechanics in `DailyPlayerState`, `DailyGameReducer`, and `scripts/simulate_powerups.py`.
   - Re-run `scripts/simulate_powerups_viz.ipynb` to validate drop weights, combo rates, and score balance across tiers.
3. **Phase 2 (`mario-kart-powerups`) — Schema, `DataManager` & `PowerUpManager` (+ Preload Removal)**:
   - Add `item_bank` to `players` and `daily_player_states` + `db/update_schema.py` migration.
   - Remove overnight preload code paths; implement FIFO consumption, `Discard`, `8:00 PM` rank-weighted drops, Day 1 starter boxes, and skip rollback.
   - Extend live/replay parity and transaction rollback suites.
4. **Phase 3 (`mario-kart-powerups`) — Discord `❓ Power-ups` HUD, Docs & Principles**:
   - Build `PowerUpHubView` + target/confirm sub-views in `src/cogs/quick_actions.py` and update `/power` commands in `src/cogs/power.py`.
   - Update `docs/game_design.md` ("Core Game vs. Action Economy" principles), `docs/powerup_mechanics.md`, and `docs/player_guide.md`.
