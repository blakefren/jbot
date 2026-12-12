# Product Requirements Document (PRD): Battle Mode Game Variants

## 1. Overview & Goals

Introduce a toggleable **Battle Mode** feature to the daily trivia game, inspired by *Mario Kart* battle modes. While the standard season follows a "Grand Prix" format (position-weighted items and standard scoring), Battle Mode provides high-variance, chaotic alternative rulesets that can be toggled on by admins for special single-day events (e.g., "Chaos Fridays") or standalone mini-events.

**Design Objectives:**

- Inject high-variance chaos and social deduction into the daily game loop.
- Avoid rewarding passive speed/race conditions (e.g., rushing to claim a single target).
- Ensure balanced, engaging experiences regardless of individual trivia solve rates.
- Keep technical complexity low so modes act as modular rule modifiers on top of the existing daily scoring and item systems.

---

## 2. Mode Switcher Architecture (High-Level)

- **Global Toggle:** Admins can set an active `battle_mode` state (`none`, `blind_chaos`, `cops_and_robbers`, `king_of_the_hill`, `balloon_battle`).
- **Announcement:** When a Battle Mode is active at the 8:00 AM daily question drop, the bot clearly announces the active mode, its modified rules, and its duration in the daily prompt.

---

## 3. Game Mode Specifications

### Mode 1: Blind Chaos (Priority 1 — Single-Day Event)

*A psychological "Fog of War" mode where players must deduce who actually solved the riddle before deploying overpowered items.*

- **Duration:** 1 Day.
- **Hidden Answer Correctness:**
  - When a player submits a guess, the bot responds privately (ephemeral message or DM) rather than confirming correctness publicly in the channel.
  - Public solve indicators (leaderboards, solve counts, "first to answer" announcements) are suppressed until the 8:00 PM reveal.
  - Players can still chat and bluff publicly, creating uncertainty about who actually has points worth stealing or disrupting.
- **Unweighted "OP" Item Boxes:**
  - Position-based item weighting is disabled for the day. Every active player rolls from an unweighted pool of high-impact "OP" items (e.g., Blue Shells, Lightning, Double Steals, Super Horns) regardless of their leaderboard rank.
- **End-of-Day Resolution:** All correct answers, bluffs, item hits, and final scores are revealed simultaneously at 8:00 PM.

---

### Mode 2: Cops & Robbers / Renegade Roundup (Priority 2 — Single-Day Event)

*An asymmetric 1-day team heist mode where one team tries to pull off a collective score while the other tries to lock them down.*

- **Duration:** 1 Day.
- **Team Assignment:**
  - At 8:00 AM, active players are split into two teams: **Robbers (Renegades)** and **Cops (Authorities)**.
  - *Balancing Rule:* Teams are either assigned **randomly** (50/50 split) OR the **top half of the leaderboard is assigned to Robbers** (ensuring the team responsible for driving the heist payout has a strong trivia solve rate).
- **Gameplay & Scoring:**
  - **Robbers:** Earn their standard daily points, plus a **Team Heist Bonus** (e.g., +15 points per Robber) for every teammate who solves the daily question.
  - **Cops:** Can target Robbers with offensive items to **"Capture"** them. A captured Robber's points are frozen and excluded from the Team Heist Bonus unless another uncaptured Robber solves the riddle *after* the capture to trigger a **"Jailbreak"** (freeing all currently captured teammates).
  - Cops earn bonus points at 8:00 PM for every Robber remaining in capture at the end of the day.

---

### Mode 3: King of the Hill / Shine Thief (Priority 3 — Single-Day Event)

*A crown-holding mode redesigned to avoid a morning "first-click race condition" to attack a single target.*

- **Duration:** 1 Day.
- **The Crown ("Shine Sprite"):**
  - At 8:00 AM, the current #1 player (or a random player) starts with the Crown.
  - Holding the Crown at the 8:00 PM reveal awards a massive flat bonus (e.g., +150 points), provided the holder also solved today's question.
- **Solving the Single-Target Race Condition:**
  - Instead of locking the Crown holder after a single incoming attack (which creates an unfair race to be the first attacker), **the Crown holder has no incoming attack limit** for the day, **OR** the Crown passes dynamically via a **Bounty Pool**:
  - **Recommended Mechanics (Dynamic Pass + Shield):**
    - Any player who solves today's riddle *and* hits the current Crown holder with an offensive item steals the Crown.
    - Upon stealing the Crown, the new holder receives a **2-hour grace shield** (cannot be stolen from immediately) before the Crown becomes eligible to be stolen again.
    - To compensate for taking heavy fire, each time the Crown changes hands, +20 points are added to the Crown's 8:00 PM payout pot.

---

### Mode 4: Balloon Battle (Priority 4 — Week-Long Mini-Event)

*A standalone 5-to-7-day survival tournament best suited for special themed weeks rather than single days.*

- **Duration:** 5–7 Days (Standalone Mini-Event).
- **Lives ("Balloons"):**
  - Every player begins the week with **3 Balloons** displayed next to their name (`🎈🎈🎈`).
- **Popping Balloons:**
  - A player loses 1 Balloon at 8:00 PM if they fail to answer the daily question correctly (resting preserves balloons, or costs 1 balloon if used more than once during the week).
  - Getting hit by a major offensive item pops 1 Balloon (max 1 balloon popped per day from items).
- **Respawn / Elimination:**
  - If a player hits **0 Balloons**, they suffer a score penalty (e.g., lose 25% of their event points) and respawn the next morning with **2 Balloons** so nobody is locked out of playing trivia for the rest of the week.
  - Surviving players earn a end-of-week bonus for each remaining Balloon.

---

## 4. Phased Rollout Recommendation

1. **Phase 1:** Implement the `battle_mode` toggle and **Blind Chaos** (minimal changes to existing scoring; high immediate fun).
2. **Phase 2:** Add **Cops & Robbers** as a second Friday rotation mode.
3. **Phase 3:** Build **King of the Hill** (with dynamic Crown passing + grace cooldown) and **Balloon Battle** for special event weeks.
