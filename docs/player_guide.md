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

---

## 🔥 Streaks

Answering correctly every day builds a streak. **Miss a day and your streak resets to 0.** Your streak bonus grows each day with diminishing returns (approaching +50 pts/day), so a long streak is one of your biggest daily bonuses without letting early leaders run away out of reach.

> Streaks are tracked separately from score — even a late, no-bonus correct answer keeps your streak alive. If you don't know the answer, `/power rest` freezes your streak instead of losing it.

---

## ⚡ Power-ups

You get **one combat power-up per day** — **jinx** (offense) or **insure** (defense). **Rest is independent** and can be used alongside a combat power-up. Power-ups can be used at any time **until the answer is revealed at 8 PM PT** — or overnight to preload for the next question using the buttons on the evening message or `/power` commands.

---

### 😴 `/power rest`

**Skip today without losing your streak.** Your streak is frozen — it won't reset, but it won't grow either.

**Bonus:** Earn stacking multipliers on your next correct answer. Each rest day adds **10%** if you're in first place, scaling up to **50%** if you're in last place (based on the standings when you rest — season standings during a season):

- Mid-pack rest = about +30%
- Resting twice in a row adds both bonuses together (e.g. 2 rests from last place = ×2.0)
- The lower your rank, the bigger the boost, so resting is a way to climb back up.

The bonus applies to your **entire score** (base + all bonuses) on the next day you answer correctly, then resets. The extra points from the rest bonus are **immune to jinx** — a jinx never takes a share of them.

**Rest is independent:** You can rest AND use a combat power-up on the same day.

> Resting makes you untargetable — any jinx queued for you will whiff.

---

### 🥶 `/power jinx @player`

**Cost:** **2 streak days**, paid immediately. You need a streak of at least 2. If you've already answered today, your streak bonus is recalculated for the shorter streak. You are **not** silenced — you can answer as normal.
**Effect:** Parasitically link yourself to your target. When your **target answers correctly**, you siphon **25%** of their total score earned for the day.

**Refund:** If your target doesn't solve the question today (they miss it or rest), you get **1 streak day back** at the end of the day.

**Timing matters:**

- **Target hasn't answered yet** — the transfer fires when *they* answer.
- **Target already answered** — you immediately receive **25%** of their score earned.
- **Overnight** — a queued jinx pays its streak cost when the next question starts.

> Streak bonuses are shared by jinx like the rest of the target's earned score, but the **rest bonus is not** — it stays with the target.

---

### 🛡️ `/power insure`

**Cost:** **1 streak day**, paid immediately. You need a streak of at least 1. Replies are private, so attackers can't tell who is insured.

**If you get jinxed:** the jinx only takes **12.5%** of your points instead of 25%.

**If nobody jinxes you:** answer today's question correctly and you get a flat **+15 pts** at the end of the day (included in Crowd Wisdom!). No bonus if you miss or rest.

**No insurance fraud:** you can't buy insurance *after* a jinx has already landed on you publicly (once you've been jinxed and answered correctly) — insure before the jinx lands or not at all. You also can't buy insurance after resting for the day. Insurance can be queued overnight; it pays its streak cost when the next question starts.

---

## 📋 Commands

```text
/answer <guess>        Submit a guess (private)
/game status           Time until next event; your score & streak
/game profile          Your personal stats and accuracy
/power rest            Skip today, freeze streak, earn a rank-scaled multiplier tomorrow
/power jinx @...       Pay 2 streak days; siphon 25% of their score
/power insure          Pay 1 streak day; halve a jinx on you, or +15 pts if untouched
```

---

## 🏆 Seasons

The game runs on **monthly seasons**. Points reset at the start of each calendar month, giving everyone a fresh shot at the top spot. All-time stats are always preserved.

### What Resets Each Season

- **Season score** — back to 0, race begins again
- **Streak** — resets on the first question of the new season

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
