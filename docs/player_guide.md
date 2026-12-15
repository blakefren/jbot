# 🎮 Daily Trivia — Player Guide

Welcome! This covers everything you need to know to play, score, and compete.

---

## 📅 How It Works

A trivia question is posted every morning. Guess as early as you can — answering **early and in fewer tries** earns bonus points. The hint drops at 7 PM PT, and the answer is revealed at 8 PM PT.

```text
8:00 AM PT   Question posted
12:00 PM PT  Auto-skip if nobody has answered correctly yet (answer revealed & new question posted)
7:00 PM PT   Hint posted — before-hint window closes
8:00 PM PT   Answer revealed, scores & leaderboard posted
```

---

## 💬 How to Answer

Use the **Answer** button or `/answer <your guess>`. Your reply is **private** — only you see whether you were right or wrong. A correct answer posts a public announcement in the channel.

- You can guess as many times as you want
- Previous guesses are shown for reference, but long lists are truncated to fit Discord's limits
- Matching is **case-insensitive and fuzzy** — close spelling counts
- Once you answer correctly, you're done **guessing** — but you can still use a power-up

---

## 🏆 Scoring & Bonuses

Each question has a **base value** (usually 100 pts). Bonuses stack on top:

```text
Bonus              Pts      Condition
──────────────────────────────────────────────────────────
🎯 First try       +20      Correct on your first guess
   Second try      +10      Correct on your second guess
   Third try        +5      Correct on your third guess
🧠 Before hint     +10      Answered before 7 PM PT
🥇 First correct   +10      First player correct today
🥈 Second correct   +5
🥉 Third correct    +1
🔥 Streak      up to +50    Soft-capped daily bonus starting at a 2-day streak (+6 at 2d, +19 at 5d, +39 at 14d)
💡 Crowd Wisdom  +0–100%*   End-of-day multiplier on your daily points for niche solves
```

A perfect round — first try, before the hint, first correct, with a 5-day streak — adds **+59** on top of the base, and longer streaks keep growing with diminishing returns toward +50.

- Crowd Wisdom only applies when not everyone solves (at least one wrong/rest), starts at +100% for a sole solver, and decays as more players solve.

### What are "daily points"?

Your **daily points** are the base value plus your try, before-hint, first-correct, and streak bonuses for today's question (0 if you don't solve). Crowd Wisdom, the rest bonus, and every power-up percentage are calculated from your daily points — they never multiply each other, and bonus points from power-ups or rest can never be stolen.

---

## 🔥 Streaks

Answering correctly every day builds a streak. **Miss a day and your streak resets to 0.** Your streak bonus grows each day with diminishing returns (approaching +50 pts/day), so a long streak is one of your biggest daily bonuses without letting early leaders run away out of reach.

> Streaks are tracked separately from score — even a late, no-bonus correct answer keeps your streak alive. If you don't know the answer, `/power rest` freezes your streak instead of losing it. Streaks are never spent on power-ups.

---

## ❓ Power-ups (Mystery Boxes)

Play today's question — answer it, guess wrong, rest, or use an item — and you earn **one ❓ Mystery Box** at the 8 PM PT answer reveal. It's free and private: nobody else sees what you got.

What's inside depends on where you are in the standings. Leaders mostly get small perks and defense; players further back get the big comeback items.

```text
Item             Front of pack   Middle   Back of pack
──────────────────────────────────────────────────────
🪙 Freebie            45%           10%        0%
🛡️ Shield             40%           20%        5%
🎲 Pickpocket         15%           25%       10%
🥷 Steal               0%           25%       25%
🚀 Boost               0%           15%       25%
👑 Heist               0%            0%       20%*
🌟 Superboost          0%            5%       15%
```

*Only one 👑 Heist can exist on the server at a time. While someone holds it, nobody else can roll it.

"Front of pack" is roughly the top quarter of the standings and "back of pack" roughly the bottom 30% (season standings during a season).

### 🎒 Your item bank

Open it with the **❓ Power-ups** button on the question post, or `/power items`.

- You hold up to **2 items** in order: **▶ Active** (Slot 1) and **⏳ On Deck** (Slot 2).
- Only the **Active** item can be used. Once it's used, the On Deck item moves up — and you can use it right away, the same day.
- **Bank full?** If you play today while holding 2 items, an unused Active item drops off at 8 PM to make room for the new box. Every item gets at least two days, so use them!
- **🗑️ Discard** throws away your Active item (no points, no replacement) so you can reach the On Deck item — handy when the Active item is blocked.
- **Break your streak (💔), lose your items.** When a missed day resets your streak at 8 PM, your item bank is emptied too.
- Every season starts with an empty bank. Day 1 is pure trivia; the first boxes drop at the end of Day 1.
- Items can be used any time while a question is live (8 AM – 8 PM PT). Overnight you can look at your bank, but not use it.

### The items

```text
Item            Effect
──────────────────────────────────────────────────────────────────────
🪙 Freebie      +10 pts. Usable any time, even while resting.
🛡️ Shield       Blocks a Pickpocket or Steal on you today (Heist breaks
                through). Never attacked + you solve = +10 pts at 8 PM.
🎲 Pickpocket   Steal 20% of a random active player's daily points.
🥷 Steal        Steal 25% of the daily points of a player you choose.
👑 Heist        Auto-targets the highest-ranked available player and
                steals 30%. Breaks through Shield.
🚀 Boost        +25% of your daily points.
🌟 Superboost   +35% of your daily points, and blocks every attack today
                (even Heist).
```

### Attacks (🎲 🥷 👑)

- Each player can be attacked **only once per day**, and resting players can't be attacked. If the top player is taken, 👑 Heist moves on to the next-highest available player (the confirmation tells you who before you fire).
- **Target hasn't solved yet** — only you are told. The points move (publicly) when they solve. If they rest instead, your attack whiffs 💨; if they never solve, nothing is stolen. Either way, the item is used up.
- **Target already solved** — the points move right away, announced publicly.
- Revenge is allowed: you can attack someone who attacked you.
- You can fire two attacks in one day (Active, then On Deck), as long as they hit different players.

### Boosts, Shields & Freebies

- **Before or after you solve — same result.** Use a Boost early and it's added when you solve; use it after solving and the points are added immediately with a public score update. There's no reason to wait.
- Bonuses add up separately on your daily points: two Boosts = +50%; Boost + rest bonus + Crowd Wisdom each count on their own.
- 🛡️ Shield and 🌟 Superboost only block attacks that haven't landed yet. Once an attack has landed on you, Shield is blocked — but Superboost still works for its +35%.
- Shield, Boost, and Superboost can't be used while resting. A second Shield on a day you're already protected is blocked — save it or discard it. Shield → Superboost is allowed (it upgrades your protection, but there's no +10 Shield payout).
- 🪙 Freebie points show up in your solve announcement, your rest announcement, or quietly at 8 PM.

---

### 😴 `/power rest`

**Skip today without losing your streak.** Your streak is frozen — it won't reset, but it won't grow either. Rest is separate from your item bank and always available.

**Bonus:** Earn stacking multipliers on your next correct answer. Each rest day adds **10%** if you're in first place, scaling up to **50%** if you're in last place (based on the standings when you rest — season standings during a season):

- Mid-pack rest = about +30%
- Resting twice in a row adds both bonuses together (e.g. 2 rests from last place = ×2.0)
- The lower your rank, the bigger the boost, so resting is a way to climb back up.

The bonus is calculated on your **daily points** the next day you answer correctly, then resets. Rest bonus points can never be stolen.

**Resting still counts as playing:** you'll get a Mystery Box at 8 PM, and you can still use a Freebie or fire an attack while resting.

> Resting makes you untargetable — any attack waiting for you will whiff.

---

## 📋 Commands

```text
/answer <guess>        Submit a guess (private)
/game status           Time until next event; your score & streak
/game profile          Your personal stats and accuracy
/power items           Open your item bank (Use / Discard buttons)
/power use [@player]   Use your Active item (@player is only for Steal)
/power discard         Throw away your Active item to reach the next one
/power rest            Skip today, freeze streak, earn a rank-scaled multiplier tomorrow
```

---

## 🏆 Seasons

The game runs on **monthly seasons**. Points reset at the start of each calendar month, giving everyone a fresh shot at the top spot. All-time stats are always preserved.

### What Resets Each Season

- **Season score** — back to 0, race begins again
- **Streak** — resets on the first question of the new season
- **Item bank** — emptied; new boxes drop after Day 1

### What Carries Over

- Your **lifetime total score** (visible with `all_time:True` in the leaderboard or stats)
- Lifetime correct answers, first answers, and personal bests
- Your **trophy collection** (see below)

### Trophies 🥇🥈🥉

Top 3 players at the end of each season earn a permanent trophy. Ties are allowed — if two players share first, both get 🥇 and the next unique score earns 🥉.

Use `/game leaderboard all_time:True` or `/game profile @player all_time:True` to see full trophy history.

---

## ❓ Questions or Issues?

Ping an **@admin** if something seems off — wrong answer not being accepted, a score looks incorrect, etc. Admins can add alternative correct answers and adjust scores retroactively. You can also leave #feedback if you have ideas!
