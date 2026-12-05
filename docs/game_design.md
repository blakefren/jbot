# jbot — Game Design Document

## Purpose

jbot is a daily group trivia game for a small, recurring community of players — a mashup of Wordle, Jeopardy!, and Mario Kart. A question is posted each morning; players have until the evening to answer. The answer is revealed at the end of the day, alongside scores and a leaderboard.

The game is designed to reward **consistency over any single brilliant performance**. A player who answers correctly every day — even slowly, even after the hint — will outperform an irregular player who occasionally nails it first-try and fast. Streaks are the primary mechanism for this: they accumulate value over time and make every player's daily participation feel meaningful.

Power-ups layer a competitive, strategic dimension on top of that baseline. They give skilled or daring players ways to extend their advantage — or close the gap on leaders — while never being so powerful that they override the core streak economy.

---

## Design Principles

### 1. Trivia is the core

Every other mechanic exists to make the trivia more engaging, not to replace it. Answering the daily question correctly is how the most points are earned. Questions span a wide range — Jeopardy-style recall, general knowledge, and AI-generated riddles — so "good at trivia" is deliberately broad.

### 2. Consistency beats perfection

No single bonus is large enough to overcome a multi-week streak advantage. The highest single-question bonus a player can earn is meaningful, but not insurmountable. Players who show up every day build a durable advantage.

### 3. Every day is a fresh decision

Even with their streak on the line, players make interesting decisions each day:

- *Do I guess before the hint and risk burning tries?*
- *Do I rest today to protect my streak and bank a multiplier?*
- *Is today a good day to use jinx or insure — or should I preload one tonight before the next question?*

These decisions create engagement beyond the question itself.

### 4. Maximize player agency

Players have as much control as possible within each day. Guesses are unlimited — the only penalty for wrong answers is a smaller try bonus. Power-ups can target any registered player, including those who have already answered. Players can even preload power-ups overnight, locking in their strategy before the next question is revealed.

### 5. The game is social and competitive

All gameplay happens in a single public channel by design. Players see each other reaching the answer in real time. Power-up effects play out publicly. Leaderboard standings shift throughout the day. The channel is meant to generate conversation — celebration, commiseration, and trash talk are all part of the experience.

### 6. Fun for players who are bad at trivia

Speed and knowledge aren't everything. The fastest, most knowledgeable players are also the biggest targets for power-ups — their large streaks and bonuses make them attractive marks for steal and jinx. The hint is designed to get players one step away from the right answer, not just to confirm they already know it. Season resets level the playing field periodically, giving less consistent or frankly weaker trivia players a fresh shot at the top. A player doesn't need to be brilliant to be competitive; they need to be consistent and strategic.

### 7. Power-ups have meaningful costs

All power-ups require the player to give something up. Rest freezes your streak — no increment today. Jinx and Insure spend streak days directly, which also lowers future daily streak bonuses. This prevents power-ups from being "obviously good" choices and keeps their usage interesting.

### 8. Attacking players take on risk

Jinx and steal can fail or produce nothing — if the target never answers, or answers with no stealable bonuses, the attacker still paid their cost. This is by design: forward attacks (used before the target has answered) are cheaper precisely *because* they carry this risk.

### 9. Transparency over secrecy for effects

When a power-up takes effect — a jinx transfers a bonus, a steal completes, a rest cancels an attack — the outcome is announced publicly. Everyone sees what happened, even if they don't know who launched the attack. This keeps the game feel fair and legible.

### 10. Retroactive corrections don't distort history

Admins can add accepted answers after the fact. When they do, all scores for that day are recalculated as if the new answer had always been valid. Players who were robbed of credit get it retroactively. No manual adjustments needed.

---

## The Daily Loop

### Morning

The question is posted to the game channel. The leaderboard is posted simultaneously. Players are @-mentioned with a morning ping.

### Guessing

Players submit guesses at any time. Each guess is private — only the guesser sees their correct/incorrect feedback. When a player answers correctly, a **public announcement** is made: the player's name, how many tries it took, and the points they earned. The standings shift in real-time throughout the day.

Players get unlimited wrong guesses, but only the first few correct-try milestones earn bonus points. Getting it right on a later attempt still earns base points — just no try bonus.

### Reminder / Hint Reveal

The hint is revealed in a reminder message. This is also a **deadline**: the before-hint window closes at this moment. Players who answer after the hint can still earn all other bonuses, but not the before-hint bonus.

### Evening / Answer Reveal

The answer is revealed. Scores are finalized. The evening leaderboard posts with **badges** showing each player's notable achievements for the day. Streaks reset for players who didn't answer. The day ends.

### Overnight

Players can use power-ups overnight to preload them for the next day's question. The target and power-up type are locked in, but effects don't apply until morning — at which point the preloaded power-up behaves identically to one placed first thing in the morning.

---

## Scoring

Scores are built from a base question value plus bonuses. Harder questions are worth more base points. Bonuses stack and reward different kinds of skill and consistency: answering on fewer tries, answering before the hint is revealed, being among the first players to answer correctly that day, and maintaining an answer streak. A skilled, consistent player can earn all of them on a good day.

The streak bonus is the dominant long-term scoring driver. It scales uncapped (`+5/day`) with the player's consecutive-day streak and is earned on every correct answer once a streak is established. A streak of 0 or 1 earns no streak bonus; the bonus kicks in at 2+ consecutive days.

---

## Streaks

A streak counts consecutive days with at least one correct answer. Missing a day (without resting) resets it to 0.

Streaks play multiple roles simultaneously:

- **Scoring multiplier**: The uncapped streak bonus adds points every day.
- **Power-up currency**: Jinx (2 days) and Insure (1 day) — as well as legacy Steal — spend streak days directly.
- **Attack surface**: High-scoring and long-streak players earn larger daily totals, making them lucrative jinx targets (25% siphon of non-rest earned score).
- **Rest protection**: Players can freeze their streak for a day to avoid a reset and earn a rank-scaled, jinx-immune multiplier on their next solve.

This multi-role tension is intentional: growing a streak is good, but large streaks also invite attacks and create pressure around days a player isn't confident about.

---

## Power-Ups

Each player has **one combat power-up per day** (jinx or insure; steal is hidden pending removal). **Rest is independent** and does not count toward this limit — a player can rest and use a combat power-up on the same day. Combat power-ups are not rechargeable mid-day; using one locks the player out of the others for the rest of that day.

See [powerup_mechanics.md](powerup_mechanics.md) for the full behavior specification.

### 😴 Rest

Skip today without losing your streak. Your streak is frozen — neither incremented nor reset. The pending rest multiplier is incremented by an amount that scales with the player's rank when they rest: `JBOT_REST_MULTIPLIER` (default 0.1) for 1st place up to `JBOT_REST_MULTIPLIER_BOTTOM` (default 0.5) for last place, linear in between (equal values disable scaling). Rank uses season score when a season is active, otherwise all-time score. Multiple consecutive rests stack additively. The accumulated multiplier is applied to your next correct answer, then reset. Today's answer is privately revealed to you.

Rest also acts as a **shield**: any pending incoming jinx or steal against you is cancelled when you rest. Legacy steal's streak cost is forfeit; a whiffed jinx refunds `JBOT_JINX_WHIFF_REFUND` (default 1) streak day at end of day unless the attacker's own streak resets.

Design intent: Rest gives players control over their streak and provides a strategic option to bank jinx-immune multipliers for high-value questions.

### 🥶 Jinx

Pay streak days to siphon a fraction of the target's earned points when they answer correctly.

The attacker pays `JBOT_JINX_STREAK_COST` (default 2) streak days up front and is not silenced or otherwise restricted. They siphon `JBOT_JINX_SHARE_RATIO` (default 25%) of the target's earned points (excluding the rest-multiplier bonus) — regardless of whether the attacker has answered yet (if the attacker already answered, their earned streak bonus for today is recalculated downward). If the target does not solve the question (miss or rest), `JBOT_JINX_WHIFF_REFUND` (default 1) streak day is refunded at end of day.

### 🛡️ Insure

Pay `JBOT_INSURE_STREAK_COST` (default 1) streak day for protection that settles on the day's outcome:

- **If jinxed** (insure must come first), the jinx share is reduced by `JBOT_INSURE_JINX_MITIGATION` (default 50%, i.e. 25% → 12.5%).
- **If never jinxed** and the player solves the question, they receive a flat `JBOT_INSURE_UNATTACKED_BONUS` (default 15) points at end of day before Crowd Wisdom runs (so Crowd Wisdom multiplies it). No bonus on a miss or rest.

Buying insurance after being jinxed is rejected ("insurance fraud"), and resting players cannot buy insurance (`rest -> insure` is blocked). Insure replies are private, so attackers can't see who is covered. It can also be preloaded overnight.

### 💰 Steal *(hidden pending removal)*

Pay streak days to receive the target's non-streak bonuses (try bonus, before-hint, fastest-answer bonuses, rest multiplier bonus).

Steal costs more streak days when used after the target has already answered (retroactive). If the thief doesn't have enough streak days to cover the full cost, they pay all they have and receive a proportional fraction of the stolen bonuses.

### Timing Asymmetry

Both jinx and steal distinguish between **forward** (target hasn't answered) and **retroactive** (target already answered) use:

- **Forward**: Cheaper cost, but no guarantee the target answers or earns bonuses. Higher risk, higher ceiling.
- **Retroactive**: Higher cost, but the outcome is known. Lower risk, lower ceiling.

This asymmetry creates interesting timing decisions for both attackers and potential targets.

---

## Seasons

When seasons are enabled, the leaderboard defaults to **season score** — points earned since the season began. Lifetime scores are tracked separately and never reset.

### Season Lifecycle

1. A season runs for a defined period (calendar month by default).
2. At the end of a season, final standings are announced and trophies are awarded to the top finishers.
3. A new season begins. Season scores and streaks reset to 0, but lifetime stats are preserved.
4. A reminder is posted a few days before season end showing current standings.

### Trophies

Top finishers earn a permanent trophy (🥇🥈🥉) recorded on their lifetime profile. Trophies accumulate across seasons. Ties at any position are honored — two players tied for first both earn 🥇.

### What Resets vs. What Persists

| Resets at Season End | Persists |
|---|---|
| Season score | Lifetime score |
| Current streak | Best-ever streak |
| — | Lifetime correct answers |
| — | Trophies |

---

## Leaderboard

The leaderboard is posted automatically each morning (alongside the question) and each evening (alongside the answer reveal). Players can also request it at any time via command.

The morning leaderboard shows current standings and each player's active streak. The evening leaderboard adds **badges** — per-player indicators showing what each player did that day (fastest, before-hint, streak bonus, power-ups used). Badges give the leaderboard a narrative quality and let players scan at a glance whose day was notable.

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

- **Overnight preload cost**: Preloading a power-up overnight carries the most risk of any timing — the question isn't known, the target might not answer, and the attacker is committed. The current cost structure doesn't reflect this. The intended risk ordering from highest to lowest is: preload → forward → retroactive. A lower overnight cost (relative to forward) would make preloading feel appropriately risky-but-rewarded rather than just strictly worse than waiting.
