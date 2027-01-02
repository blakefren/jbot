# jbot — Game Design Document

## Purpose

jbot is a daily group trivia game for a small, recurring community of players — a mashup of Wordle, Jeopardy!, and Mario Kart. A question is posted each morning; players have until the evening to answer. The answer is revealed at the end of the day, alongside scores and a leaderboard.

The game is designed to reward **consistency over any single brilliant performance**. A player who answers correctly every day — even slowly, even after the hint — will outperform an irregular player who occasionally nails it first-try and fast. Streaks are the primary mechanism for this: they accumulate value over time and make every player's daily participation feel meaningful.

Power-ups layer party-game chaos on top of that baseline. Every player who shows up earns a free, random **❓ Mystery Box** each evening; what's inside is weighted by standings, so leaders get small perks and defense while trailing players get the big comeback items. Power-ups are a strategic side-track — they can swing a day, but never override the core trivia and streak economy.

---

## Design Principles

### 1. Trivia is the core

Every other mechanic exists to make the trivia more engaging, not to replace it. Answering the daily question correctly is how the most points are earned. Questions span a wide range — Jeopardy-style recall, general knowledge, and AI-generated riddles — so "good at trivia" is deliberately broad.

### 2. Consistency beats perfection

No single bonus is large enough to overcome a multi-week streak advantage. The highest single-question bonus a player can earn is meaningful, but not insurmountable. Players who show up every day build a durable advantage.

### 3. Separate the core game from the action economy

The **core game** (trivia + streaks) and the **action economy** (power-ups) never compete for the same resource:

- **Core game**: answering accurately, quickly, and consistently builds your daily points and your streak. Streaks are never spent as currency.
- **Action economy**: every daily participant — solvers, wrong guessers, and resters — rolls one Mystery Box at the answer reveal, at zero point or streak cost.

This replaced the earlier streak-currency design (`jinx` / `insure` paid in streak days), where spending a streak day early in a season cost far more in lost future streak bonus than the power-up could ever return. Rational play under that design meant weeks of silence followed by a month-end fire sale.

### 4. Every day is a fresh decision

Even with their streak on the line, players make interesting decisions each day:

- *Do I guess before the hint and risk burning tries?*
- *Do I rest today to protect my streak and bank a multiplier?*
- *Do I fire my Steal at the leader now, or wait to see who solves?*
- *Is my Active item worth holding, or should I discard it to reach the one On Deck?*

These decisions create engagement beyond the question itself.

### 5. Maximize player agency

Players have as much control as possible within each day. Guesses are unlimited — the only penalty for wrong answers is a smaller try bonus. Items can be used at any time while the question is live, before or after solving, and attacks can target players who have already answered. Players hold up to two items and can fire both on the same day.

### 6. Fresh, scarce items (no hoarding)

Each player holds at most **2 items** in a FIFO queue (Active → On Deck). A new drop pushes the oldest unused item off the front, so every item gets about two days of shelf life. Banks clear when a streak breaks, after `JBOT_ITEM_BANK_INACTIVE_DAYS` (default `3`) days of inactivity, and at each season reset, while an unplayed **👑 Heist** expires after a single missed day with no participation (leaving any other held item intact). This keeps casual players' banks fresh, prevents idle accounts from sitting on the server's sole Heist, prevents stockpiling rare items for a month-end blitz, and makes "use it or lose it" a daily consideration.

### 7. No timing manipulation (Early ≡ Late)

Every percentage effect — rest, Boost, Superboost, steals, and Crowd Wisdom — is calculated from the same base: the player's **daily points** (`ordinary_points` = base + try + before-hint + fastest + streak). Effects never multiply each other, and bonus points from items or rest can never be stolen. Using an item before or after solving produces the same score, so there is no reason to camp until the last minute.

### 8. Natural rubber-banding

Two mechanisms keep the race close without punishing leaders for playing well:

- **Soft-capped streaks**: the streak bonus grows with diminishing returns toward `+50/day`, so an unbroken streak is a cushion, not a runaway.
- **Rank-weighted Mystery Boxes**: the front of the pack rolls mostly Freebies and Shields; the back of the pack rolls Steals, Boosts, Superboosts, and the server's single **👑 Heist**, which auto-targets the leader and pierces Shield.

### 9. The game is social and competitive

All gameplay happens in a single public channel by design. Players see each other reaching the answer in real time. Power-up effects play out publicly. Leaderboard standings shift throughout the day. The channel is meant to generate conversation — celebration, commiseration, and trash talk are all part of the experience.

### 10. Fun for players who are bad at trivia

Speed and knowledge aren't everything. The fastest, most knowledgeable players are also the biggest targets — their large daily point totals make them lucrative marks for steals, and the back of the pack rolls the strongest items. The hint is designed to get players one step away from the right answer, not just to confirm they already know it. Season resets level the playing field periodically. A player doesn't need to be brilliant to be competitive; they need to be consistent and strategic.

### 11. Attacks carry risk

A forward attack (fired before the target solves) can whiff — if the target rests or never solves, the item is spent for nothing. Retroactive attacks (target already solved) are guaranteed but give the target no chance to respond. Each player can be attacked only once per day, so attackers also race each other for the best target.

### 12. Public when points move

When points change hands, the outcome is announced publicly: steals, deflections, whiffs, and late Boosts all post a one-line channel message. Actions that don't move points yet stay private — drops, Shields, early self-buffs, and forward attacks confirm only to the player until they resolve. This keeps the game legible without leaking strategy.

### 13. Retroactive corrections don't distort history

Admins can add accepted answers after the fact. When they do, all scores for that day are recalculated as if the new answer had always been valid. Players who were robbed of credit get it retroactively. No manual adjustments needed.

---

## The Daily Loop

### Morning

The question is posted to the game channel with **Answer**, **❓ Power-ups**, **😴 Rest**, and **⚙️ Admin** buttons. The leaderboard is posted simultaneously. Players are @-mentioned with a morning ping.

### Guessing

Players submit guesses at any time. Each guess is private — only the guesser sees their correct/incorrect feedback. When a player answers correctly, a **public announcement** is made: the player's name, how many tries it took, and the points they earned (including any early Boost, Freebie, or pending steal that resolves on that solve). The standings shift in real-time throughout the day.

Players get unlimited wrong guesses, but only the first few correct-try milestones earn bonus points. Getting it right on a later attempt still earns base points — just no try bonus.

### Reminder / Hint Reveal

The hint is revealed in a reminder message. This is also a **deadline**: the before-hint window closes at this moment. Players who answer after the hint can still earn all other bonuses, but not the before-hint bonus.

### Evening / Answer Reveal

The answer is revealed. Unattacked Shield payouts and Crowd Wisdom settle, and the evening leaderboard posts with **badges** showing each player's notable achievements for the day. Then end-of-day settlement runs: broken streaks (💔) reset and those players' item banks are emptied, and every participant silently receives a new Mystery Box. The day ends.

### Overnight

No question is live, so items can't be used. Players can open `/power items` to see their bank, including tonight's new drop, and plan for tomorrow.

---

## Scoring

Scores are built from a base question value plus bonuses. Harder questions are worth more base points. Bonuses stack and reward different kinds of skill and consistency: answering on fewer tries, answering before the hint is revealed, being among the first players to answer correctly that day, and maintaining an answer streak. A skilled, consistent player can earn all of them on a good day. Together these make up a player's **daily points**, the base for every percentage modifier.

The streak bonus is the dominant long-term scoring driver. It scales with diminishing returns (exponentially approaching `JBOT_STREAK_MAX_BONUS`, default `+50/day`) with the player's consecutive-day streak and is earned on every correct answer once a streak is established. A streak of 0 or 1 earns no streak bonus; the bonus kicks in at 2+ consecutive days.

---

## Streaks

A streak counts consecutive days with at least one correct answer. Missing a day (without resting) resets it to 0.

Streaks play multiple roles simultaneously:

- **Scoring engine**: The soft-capped streak bonus adds points every day while naturally rubber-banding runaway leaders.
- **Item bank lifeline**: Breaking a streak (💔) or going inactive for `JBOT_ITEM_BANK_INACTIVE_DAYS` days (default `3`) empties the player's item bank, so dormant accounts — even at a 0 streak — can't sit on a Heist.
- **Attack surface**: Long-streak players earn larger daily point totals, making them lucrative steal targets.
- **Rest protection**: Players can freeze their streak for a day to avoid a reset and earn a rank-scaled, steal-immune multiplier on their next solve.

This multi-role tension is intentional: growing a streak is good, but large streaks also invite attacks and create pressure around days a player isn't confident about.

---

## Power-Ups

Power-ups come from **❓ Mystery Boxes** earned by playing. Rest is separate: an always-available pit stop outside the item bank.

See [powerup_mechanics.md](powerup_mechanics.md) for the full behavior specification and [player_guide.md](player_guide.md) for the player-facing rules.

### ❓ Mystery Boxes

Every player who participated today (solved, guessed, or rested) rolls one Mystery Box at end-of-day settlement. Drop odds are weighted by each participant's standings rank among today's participants (`JBOT_ITEM_WEIGHTS_FRONT_CSV`, `_MID_CSV`, `_BACK_CSV`), and at most one 👑 Heist may exist across all banks. Drops are private; players discover them in the ❓ Power-ups menu.

### The 7 items

The items fall into three families:

- **Utility / Defense**: 🪙 Freebie (`+10`) · 🛡️ Shield (blocks Pickpocket/Steal, or `+10` if unattacked)
- **Boost evolution**: 🚀 Boost (`+25%`) → 🌟 Superboost (`+35%` and blocks every attack)
- **Steal evolution**: 🎲 Pickpocket (`20%`, random) → 🥷 Steal (`25%`, chosen) → 👑 Heist (`30%`, auto-targets the leader, pierces Shield)

Defense ordering: `Pickpocket / Steal < Shield < Heist < Superboost`. Because the front of the pack never rolls Superboost, a leader can only block a Heist by "smuggling" a Superboost earned while trailing.

### 😴 Rest

Skip today without losing your streak. Your streak is frozen — neither incremented nor reset. The pending rest multiplier is incremented by an amount that scales with the player's rank among active participants when they rest: `JBOT_REST_MULTIPLIER` (default 0.1) for 1st place up to `JBOT_REST_MULTIPLIER_BOTTOM` (default 0.5) for last place, linear in between (equal values disable scaling). Rank uses season score when a season is active, otherwise all-time score. Multiple consecutive rests stack additively. The accumulated multiplier is applied to your daily points on your next correct answer, then reset. Today's answer is privately revealed to you.

Rest also makes you untargetable: any pending attack against you whiffs (publicly), and new attacks can't target you. Resting still counts as participation, so resters earn a Mystery Box.

Design intent: Rest gives players control over their streak and a catch-up multiplier, without costing them their place in the action economy.

---

## Seasons

When seasons are enabled, the leaderboard defaults to **season score** — points earned since the season began. Lifetime scores are tracked separately and never reset.

### Season Lifecycle

1. A season runs for a defined period (calendar month by default).
2. At the end of a season, final standings are announced and trophies are awarded to the top finishers.
3. A new season begins. Season scores, streaks, and item banks reset, but lifetime stats are preserved. Day 1 is a pure trivia qualifying round; the first Mystery Boxes drop at the end of Day 1.
4. A reminder is posted a few days before season end showing current standings.

### Trophies

Top finishers earn a permanent trophy (🥇🥈🥉) recorded on their lifetime profile. Trophies accumulate across seasons. Ties at any position are honored — two players tied for first both earn 🥇.

### What Resets vs. What Persists

| Resets at Season End | Persists |
|---|---|
| Season score | Lifetime score |
| Current streak | Best-ever streak |
| Item bank | Lifetime correct answers |
| — | Trophies |

---

## Leaderboard

The leaderboard is posted automatically each morning (alongside the question) and each evening (alongside the answer reveal). Players can also request it at any time via command.

The morning leaderboard shows current standings and each player's active streak. The evening leaderboard adds **badges** — per-player indicators showing what each player did that day (fastest, before-hint, streak bonus, power-ups used, steals landed or whiffed). Badges give the leaderboard a narrative quality and let players scan at a glance whose day was notable.

Players whose streak will reset tonight (they didn't answer today) are marked on the evening leaderboard so everyone can see who's at risk.

---

## Questions

Questions are drawn from a weighted pool of sources. Sources include pre-curated dataset files (Jeopardy archives, general trivia, quiz show databases) and AI-generated riddles. The selection is weighted random — harder sources appear less frequently than easier ones.

Questions are not repeated. Answer matching is fuzzy and case-insensitive — minor spelling variations count as correct. Admins can add additional accepted answers retroactively.

Each question has an optional hint, revealed at the reminder. If no hint is provided with the question, the bot generates one using AI. The goal of the hint is to get a player who's close one step further — not just to confirm they already know it.

---

## Player Onboarding

New players must accept the server rules before gaining access to game channels. This gate ensures players have at least seen the rules before participating.

---

## Open Design Questions

These are areas where the current design has known gaps, ambiguities, or potential future decisions. They are documented here to inform future design work — not necessarily to be resolved immediately.

- **Drop-weight tuning**: The rank-weighted odds were validated in `scripts/simulate_powerups.py`, but real player behavior (how often items are used vs. aged out, how often Heist is held to expiry) should be checked against production data after the first full season.
- **Answer corrections after settlement**: An admin correction made after the answer reveal recalculates scores, but does not re-roll or grant Mystery Boxes for that day.
- **More items**: Candidate Mario Kart-inspired items (multi-target or item-stealing effects) are listed in [mario_kart_powerups_plan.md](mario_kart_powerups_plan.md#future-work-items).
