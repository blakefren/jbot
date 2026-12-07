import datetime
import random
import sys
import os
import math
from collections import defaultdict

# Add project root to path
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from src.core.daily_game_simulator import DailyGameSimulator
from src.core.player import Player
from src.core.events import GameEvent, GuessEvent, PowerUpEvent
from src.core.game_reducer import DailyGameReducer
from src.core.scoring import ScoreCalculator

# --- Configuration ---
SIMULATION_DAYS = 28  # 1 month for seasonal + quicker simulations
VERBOSE = False
GUESS_ACCURACY = 0.90
ANSWER_WINDOW_MINUTES = 60
POWERUP_FAIL_RATE = 0.2  # Chance that powerup is used after target answers
HINT_DELAY_HOURS = 4  # Hours after question start until hint is revealed

# --- Difficulty ---
# Each day's question is drawn from one of three tiers.
DIFFICULTY_WEIGHTS = {"Low": 0.35, "Medium": 0.40, "High": 0.25}
DIFFICULTY_VALUES = {"Low": 100, "Medium": 200, "High": 300}
# Additive modifier applied to a player's base guess accuracy per difficulty tier.
# Hard questions are harder to answer correctly; easy questions give a small boost.
DIFFICULTY_ACC_MODIFIER = {"Low": 0.05, "Medium": 0.0, "High": -0.20}
ACCURACY_MAP = {"Perfect": 1.0, "High": 0.98, "Usually": 0.90, "Sometimes": 0.60}

# --- Real Config ---
from src.cfg.main import ConfigReader


class MockQuestion:
    def __init__(self, text, clue_value=100):
        self.text = text
        self.clue_value = clue_value


config = ConfigReader()
REDUCER = DailyGameReducer(config)
SCORER = ScoreCalculator(config)

# Prior used when estimating a player's solve rate from the sim's history:
# PRIOR_SOLVES solved out of PRIOR_DAYS days before any observations.
PRIOR_SOLVES = 4
PRIOR_DAYS = 5

# Prior used when estimating a player's probability of being jinxed today:
# blends per-player jinx history toward the previous day's global jinx rate.
PRIOR_ATTACK_DAYS = 5
PRIOR_ATTACK_RATE = 0.05


def rest_rank_fractions(scores: dict[str, int]) -> dict[str, float]:
    """Map each player to 0.0 (1st) .. 1.0 (last); ties share the better rank."""
    if len(scores) <= 1:
        return {pid: 0.0 for pid in scores}
    descending = sorted(scores.values(), reverse=True)
    first_index = {}
    for index, score in enumerate(descending):
        first_index.setdefault(score, index)
    return {
        pid: first_index[score] / (len(scores) - 1) for pid, score in scores.items()
    }


# --- Strategies ---


class Strategy:
    def __init__(self, name):
        self.name = name

    def decide_action(self, player_id: str, game_state: "GameState") -> list[GameEvent]:
        """Phase 1: guess and rest events. Rests are visible to attackers in phase 2."""
        raise NotImplementedError

    def decide_attack(self, player_id: str, game_state: "GameState") -> list[GameEvent]:
        """Phase 2: attack events, chosen once every player's rest is known."""
        return []

    def _pick_target_weighted(self, my_id, game_state, weight_func, kind, at):
        others = game_state.eligible_targets(my_id, kind, at)
        if not others:
            return None

        weights = [max(0, weight_func(p)) for p in others]
        total_weight = sum(weights)
        if total_weight == 0:
            target = random.choice(others).id
        else:
            target = random.choices(others, weights=weights, k=1)[0].id
        game_state.claim_target(target, kind)
        return target

    def _create_powerup_time(self, base_time):
        """
        Determine powerup timestamp.
        Most of the time, it's before the game starts (prepared).
        Sometimes, it's late (simulating human delay/reaction time), potentially after target answers.
        """
        if random.random() < POWERUP_FAIL_RATE:
            # Late usage: Random time within the answer window + buffer
            # This risks being after the target has answered.
            return base_time + datetime.timedelta(
                minutes=random.randint(5, ANSWER_WINDOW_MINUTES + 30)
            )
        else:
            # Early usage: Before game starts
            return base_time - datetime.timedelta(minutes=5)

    def _create_guess_for_profile(
        self, player_id: str, game_state: "GameState", speed: str, correctness: str
    ) -> GuessEvent:
        """Create a guess event from a player's speed and correctness profile."""
        base_time = game_state.base_time
        difficulty = game_state.difficulty

        if speed == "Fast":
            delta = datetime.timedelta(minutes=random.randint(0, 5))
        elif speed == "Slow":
            delta = datetime.timedelta(minutes=random.randint(360, 720))
        else:  # Average
            delta = datetime.timedelta(minutes=random.randint(0, 60))
        timestamp = base_time + delta

        if correctness == "Perfect":
            acc = 1.0
        else:
            acc = max(
                0.0,
                min(
                    1.0,
                    ACCURACY_MAP.get(correctness, GUESS_ACCURACY)
                    + DIFFICULTY_ACC_MODIFIER[difficulty],
                ),
            )
        text = "answer" if random.random() < acc else "wrong"
        return GuessEvent(timestamp=timestamp, user_id=player_id, guess_text=text)


class BenchmarkStrategy(Strategy):
    """
    Single perfect baseline player: always guesses correctly before the hint,
    never uses powerups, and cannot be targeted by powerups.
    """

    def __init__(self, name="Benchmark"):
        super().__init__(name)
        self.core_strategy = name
        self.speed = "Average"
        self.correctness = "Perfect"
        self.aggression = "N/A"

    def decide_action(self, player_id: str, game_state: "GameState") -> list[GameEvent]:
        # Fixed pre-hint timestamp (after Fast 0-5m window) so the perfect baseline
        # earns first_try + before_hint + streak without random fastest-bonus noise.
        timestamp = game_state.base_time + datetime.timedelta(minutes=30)
        return [GuessEvent(timestamp=timestamp, user_id=player_id, guess_text="answer")]


class UntargetableStrategy(BenchmarkStrategy):
    """
    Imperfect control player: guesses with the same speed/correctness model as
    procedural players, never uses powerups, and cannot be targeted by powerups.
    Comparing Benchmark -> Untargetable isolates guess-correctness/speed impact;
    comparing Untargetable -> Passive isolates the impact of being targeted.
    """

    def __init__(self, name="Untargetable", speed="Average", correctness="Usually"):
        super().__init__(name)
        self.core_strategy = name
        self.speed = speed
        self.correctness = correctness
        self.aggression = "N/A"

    def decide_action(self, player_id: str, game_state: "GameState") -> list[GameEvent]:
        return [
            self._create_guess_for_profile(
                player_id, game_state, self.speed, self.correctness
            )
        ]


class ProceduralStrategy(Strategy):
    def __init__(self, name, speed, correctness, aggression, core_strategy):
        super().__init__(name)
        self.speed = speed  # Fast, Average, Slow
        self.correctness = correctness  # High, Usually, Sometimes
        self.aggression = aggression  # Aggressive, Frequent, Rarely
        self.core_strategy = core_strategy  # Troll, Insurer, Rester, Random, Passive
        # Attack chosen in decide_action, resolved in decide_attack (one instance per player).
        self._attack_type = None

    def decide_action(self, player_id: str, game_state: "GameState") -> list[GameEvent]:
        events = []
        difficulty = game_state.difficulty
        self._attack_type = None

        # Resters only rest after missing the question and never use attack power-ups.
        if self.core_strategy == "Rester":
            return self._rest_after_miss([self._create_guess(player_id, game_state)])

        # 1. Powerup Logic
        # Base probability of using a powerup, scaled per-strategy by difficulty.
        # Troll & Insurer: more active on Hard (bigger scores and streaks at risk).
        # Random: unaffected by difficulty.
        if self.core_strategy != "Passive":
            chance_map = {"Aggressive": 0.95, "Frequent": 0.50, "Rarely": 0.10}
            base_chance = chance_map.get(self.aggression, 0.0)
            diff_scale = {
                "Troll": {"Low": 0.70, "Medium": 1.00, "High": 1.30},
                "Insurer": {"Low": 0.70, "Medium": 1.00, "High": 1.30},
            }.get(self.core_strategy, {"Low": 1.0, "Medium": 1.0, "High": 1.0})
            adjusted_chance = min(1.0, base_chance * diff_scale[difficulty])
            use_powerup = random.random() < adjusted_chance
        else:
            use_powerup = False

        if use_powerup:
            # Simulation emits live-day powerup types ("jinx", "insure", "rest").
            p_type = None
            if self.core_strategy == "Troll":
                p_type = "jinx"
            elif self.core_strategy == "Insurer":
                p_type = "insure"
            elif self.core_strategy == "Random":
                p_type = random.choice(["rest", "jinx", "insure"])

            if p_type == "rest":
                # Resting players skip guessing for the day
                return [
                    PowerUpEvent(
                        timestamp=self._create_powerup_time(game_state.base_time),
                        user_id=player_id,
                        powerup_type="rest",
                    )
                ]
            if (
                p_type == "insure"
                and game_state.players[player_id].answer_streak
                >= REDUCER.insure_streak_cost
            ):
                # Insure before morning jinxes (-5m) so coverage lands ahead of attacks.
                events.append(
                    PowerUpEvent(
                        timestamp=game_state.base_time - datetime.timedelta(minutes=10),
                        user_id=player_id,
                        powerup_type="insure",
                    )
                )
            # Live requires enough streak days to pay for a jinx.
            can_jinx = (
                game_state.players[player_id].answer_streak >= REDUCER.jinx_streak_cost
            )
            if p_type == "jinx" and can_jinx:
                self._attack_type = p_type

        # 2. Guess Logic
        events.append(self._create_guess(player_id, game_state))
        return events

    def decide_attack(self, player_id: str, game_state: "GameState") -> list[GameEvent]:
        if self._attack_type is None:
            return []
        timestamp = self._create_powerup_time(game_state.base_time)
        weight = lambda p: p.answer_streak
        target = self._pick_target_weighted(
            player_id, game_state, weight, self._attack_type, timestamp
        )
        if target is None:
            return []
        return [
            PowerUpEvent(
                timestamp=timestamp,
                user_id=player_id,
                powerup_type=self._attack_type,
                target_user_id=target,
            )
        ]

    def _rest_after_miss(self, events: list[GameEvent]) -> list[GameEvent]:
        """Add a rest shortly after a wrong guess; players rest when they miss."""
        guess = next((e for e in events if isinstance(e, GuessEvent)), None)
        if guess is not None and guess.guess_text != "answer":
            events.append(
                PowerUpEvent(
                    timestamp=guess.timestamp
                    + datetime.timedelta(minutes=random.randint(1, 5)),
                    user_id=guess.user_id,
                    powerup_type="rest",
                )
            )
        return events

    def _create_guess(self, player_id, game_state):
        return self._create_guess_for_profile(
            player_id, game_state, self.speed, self.correctness
        )


class AdaptiveStrategy(ProceduralStrategy):
    """
    Look-forward combat strategy (jinx vs. insure vs. hold). Fires with
    probability from self.aggression (Aggressive=95%, Frequent=50%, Rarely=10%)
    and picks whichever combat power-up has the higher positive expected net
    value:

    - Jinx:
        gain = P(target solves) * share_ratio * (clue value + target's streak bonus)
        cost = future streak bonus points sacrificed by paying the jinx streak cost,
               net of the whiff refund
    - Insure:
        gain = P(I solve) * [P(attacked) * mitigation_saved + (1 - P(attacked)) * unattacked_bonus]
        cost = future streak bonus points sacrificed by paying the insure streak cost

    The streak cost is a persistent offset along the soft-capped streak curve:
    every future correct answer earns fewer streak points at the reduced streak,
    so the cost is summed over the days left. Solve rates and attack rates come from
    the sim's history (with attack rates blended toward the recent global jinx rate).
    Other bonuses (try, fastest) are ignored on both sides.

    Rest — whatever the branch above, a wrong guess is followed by a rest, so a
    miss freezes the streak and banks a multiplier instead of resetting.
    """

    def decide_action(self, player_id: str, game_state: "GameState") -> list[GameEvent]:
        return self._rest_after_miss([self._create_guess(player_id, game_state)])

    def decide_attack(self, player_id: str, game_state: "GameState") -> list[GameEvent]:
        chance_map = {"Aggressive": 0.95, "Frequent": 0.50, "Rarely": 0.10}
        if random.random() > chance_map.get(self.aggression, 0.50):
            return []

        timestamp = self._create_powerup_time(game_state.base_time)
        jinx_target, jinx_net = self._best_jinx_target(player_id, game_state, timestamp)
        insure_net = self._insure_net_value(player_id, game_state)

        if insure_net > jinx_net and insure_net > 0.0:
            return [
                PowerUpEvent(
                    timestamp=game_state.base_time - datetime.timedelta(minutes=10),
                    user_id=player_id,
                    powerup_type="insure",
                )
            ]

        if jinx_target is not None and jinx_net > 0.0:
            game_state.claim_target(jinx_target, "jinx")
            return [
                PowerUpEvent(
                    timestamp=timestamp,
                    user_id=player_id,
                    powerup_type="jinx",
                    target_user_id=jinx_target,
                )
            ]

        return []

    @staticmethod
    def _future_streak_points(streak: int, solve_rate: float, days_left: int) -> float:
        """Expected streak bonus points over the remaining days starting from `streak`."""
        return sum(
            solve_rate * SCORER.get_streak_bonus(round(streak + 1 + day * solve_rate))
            for day in range(days_left)
        )

    def _insure_net_value(self, player_id: str, game_state: "GameState") -> float:
        """Return expected net value of insuring today, or 0.0 if ineligible."""
        me = game_state.players[player_id]
        cost_days = REDUCER.insure_streak_cost
        if me.answer_streak < cost_days:
            return 0.0

        my_rate = game_state.solve_rate(player_id)
        p_attacked = game_state.attack_rate(player_id)
        days_left = game_state.days_left

        # After paying cost_days and solving today, streak length is answer_streak - cost_days + 1.
        expected_score = game_state.clue_value + SCORER.get_streak_bonus(
            me.answer_streak - cost_days + 1
        )
        mitigation_saved = (
            REDUCER.jinx_share_ratio * REDUCER.insure_jinx_mitigation * expected_score
        )
        gain = my_rate * (
            p_attacked * mitigation_saved
            + (1.0 - p_attacked) * REDUCER.insure_unattacked_bonus
        )
        keep = self._future_streak_points(me.answer_streak, my_rate, days_left)
        paid = self._future_streak_points(
            me.answer_streak - cost_days, my_rate, days_left
        )
        return gain - (keep - paid)

    def _best_jinx_target(self, player_id: str, game_state: "GameState", at):
        """Return (target_id, net_value) for the best positive-EV target, else (None, 0.0)."""
        me = game_state.players[player_id]
        cost_days = REDUCER.jinx_streak_cost
        if me.answer_streak < cost_days:
            return None, 0.0

        my_rate = game_state.solve_rate(player_id)
        days_left = game_state.days_left
        keep = self._future_streak_points(me.answer_streak, my_rate, days_left)
        paid = self._future_streak_points(
            me.answer_streak - cost_days, my_rate, days_left
        )
        refunded = self._future_streak_points(
            me.answer_streak - cost_days + REDUCER.jinx_whiff_refund,
            my_rate,
            days_left,
        )

        best_target, best_net = None, 0.0
        for target in game_state.eligible_targets(player_id, "jinx", at):
            solve_rate = game_state.solve_rate(target.id)
            gain = (
                solve_rate
                * REDUCER.jinx_share_ratio
                * (
                    game_state.clue_value
                    + SCORER.get_streak_bonus(target.answer_streak + 1)
                )
            )
            streak_cost = keep - (solve_rate * paid + (1 - solve_rate) * refunded)
            net = gain - streak_cost
            if net > best_net:
                best_target, best_net = target.id, net
        return best_target, best_net


# --- Game State Wrapper ---
class GameState:
    def __init__(
        self,
        players: dict[str, Player],
        base_time: datetime.datetime,
        difficulty: str = "Medium",
        clue_value: int = 100,
        days_left: int = 1,
        solve_counts: dict[str, int] = None,
        days_observed: int = 0,
        jinxed_counts: dict[str, int] = None,
        recent_jinx_rate: float = PRIOR_ATTACK_RATE,
        untargetable_ids: set[str] | None = None,
    ):
        self.players = players
        self.base_time = base_time
        self.difficulty = (
            difficulty  # "Low", "Medium", or "High" — visible to all strategies
        )
        self.clue_value = clue_value
        self.days_left = days_left  # Including today
        self.solve_counts = solve_counts if solve_counts is not None else {}
        self.days_observed = days_observed
        self.jinxed_counts = jinxed_counts if jinxed_counts is not None else {}
        self.recent_jinx_rate = recent_jinx_rate
        self.untargetable_ids = (
            untargetable_ids if untargetable_ids is not None else set()
        )
        # A player can be the target of one jinx per day.
        self.claimed_targets: dict[str, set] = {"jinx": set()}
        # When each resting player rested today; resters can't be targeted afterwards.
        self.rest_times: dict[str, datetime.datetime] = {}

    def solve_rate(self, player_id: str) -> float:
        """Share of past days the player solved, smoothed with a prior."""
        return (self.solve_counts.get(player_id, 0) + PRIOR_SOLVES) / (
            self.days_observed + PRIOR_DAYS
        )

    def attack_rate(self, player_id: str) -> float:
        """Share of past days the player was jinxed, smoothed toward the recent global rate."""
        return (
            self.jinxed_counts.get(player_id, 0)
            + PRIOR_ATTACK_DAYS * self.recent_jinx_rate
        ) / (self.days_observed + PRIOR_ATTACK_DAYS)

    def eligible_targets(
        self, attacker_id: str, kind: str, at: datetime.datetime
    ) -> list[Player]:
        """Players an attacker could pick at time `at`: not claimed, not yet resting."""
        claimed = self.claimed_targets[kind]
        return [
            p
            for p in self.players.values()
            if p.id != attacker_id
            and p.id not in self.untargetable_ids
            and p.id not in claimed
            and not (p.id in self.rest_times and self.rest_times[p.id] < at)
        ]

    def claim_target(self, target_id: str, kind: str) -> None:
        self.claimed_targets[kind].add(target_id)


# --- Simulation Engine ---


def run_simulation(return_data=False, seed=None, on_day_complete=None, days=None):
    """
    Run the powerup simulation.

    Args:
        return_data: If True, returns (players, player_strategies) dict
        seed: Random seed for reproducibility. If None, uses system randomness.
        on_day_complete: Optional callable invoked after each day completes.
        days: Number of days to simulate. Defaults to the module-level SIMULATION_DAYS.
    """
    if days is None:
        days = SIMULATION_DAYS
    # Sample every day for short runs; every 3rd day for long runs to keep records manageable.
    sample_every = 1 if days <= 60 else 3
    if seed is not None:
        random.seed(seed)

    print(f"Starting simulation for {days} days...")

    players = {}
    player_strategies = {}
    untargetable_ids: set[str] = set()

    speeds = ["Fast", "Average", "Slow"]
    corrects = ["High", "Usually", "Sometimes"]
    aggressions = ["Aggressive", "Frequent", "Rarely"]
    cores = ["Troll", "Insurer", "Rester", "Random", "Passive"]

    # 1. Benchmark: Single Perfect Player (100% accuracy, no powerups, untargetable)
    pid = "perfect_one"
    players[pid] = Player(id=pid, name="Perfect_Benchmark")
    player_strategies[pid] = BenchmarkStrategy("Benchmark")
    untargetable_ids.add(pid)

    # 1b. Imperfect Untargetable Control Group (270 players: 30 per Speed × Correctness)
    # Same guessing model and sample scale as Passive (~300), no powerups, untargetable.
    # - Benchmark vs Untargetable isolates guess-correctness / speed impact.
    # - Untargetable vs Passive isolates the impact of being targeted by powerups.
    ctrl_idx = 0
    for s in speeds:
        for c in corrects:
            for _ in range(30):
                ctrl_idx += 1
                pid = f"untargetable_{ctrl_idx}"
                players[pid] = Player(
                    id=pid, name=f"Untargetable_{s[0]}{c[0]}_{ctrl_idx}"
                )
                player_strategies[pid] = UntargetableStrategy(
                    "Untargetable", speed=s, correctness=c
                )
                untargetable_ids.add(pid)

    # 1c. Adaptive Players
    # Create a few distinct Adaptive types to see range
    # 1. The Expert (Fast, High Acc) -> Should be mostly passive, maybe shield near end
    for i in range(20):
        pid = f"adaptive_expert_{i+1}"
        players[pid] = Player(id=pid, name=f"Adaptive_Expert_{i+1}")
        player_strategies[pid] = AdaptiveStrategy(
            "Adaptive", "Fast", "High", "Frequent", "Adaptive"
        )

    # 2. The Scrapper (Average, Usually Acc) -> Should jinx to catch up
    for i in range(20):
        pid = f"adaptive_scrapper_{i+1}"
        players[pid] = Player(id=pid, name=f"Adaptive_Scrapper_{i+1}")
        player_strategies[pid] = AdaptiveStrategy(
            "Adaptive", "Average", "Usually", "Frequent", "Adaptive"
        )

    # 3. The Desperate (Slow, Sometimes Acc) -> Should be very aggressive
    for i in range(20):
        pid = f"adaptive_desperate_{i+1}"
        players[pid] = Player(id=pid, name=f"Adaptive_Desperate_{i+1}")
        player_strategies[pid] = AdaptiveStrategy(
            "Adaptive", "Slow", "Sometimes", "Aggressive", "Adaptive"
        )

    # 2. Random Population Coverage
    for i in range(1500):  # Increased from 500 to 1500 players
        pid = f"player_{i+1}"

        s = random.choice(speeds)
        c = random.choice(corrects)
        a = random.choice(aggressions)
        core = random.choice(cores)

        # Name convention: Core_Speed_Acc_Agg (Condensed)
        # Actually just maintain Core grouping for the final table
        # We can print their stats in the Name maybe?
        # e.g. "Troll(F,H,A)" -> Fast, High, Aggressive

        short_s = s[0]
        short_c = c[0]
        short_a = a[0]

        p_name = f"{core}_{short_s}{short_c}{short_a}_{i+1}"

        players[pid] = Player(id=pid, name=p_name)
        player_strategies[pid] = ProceduralStrategy(core, s, c, a, core)

    # 2. Daily Loop
    current_date = datetime.date(2024, 1, 1)
    daily_records = []  # Per-day observations for difficulty analysis
    # Players who answered correctly or rested yesterday keep their streak through a
    # single miss today (the live game's 1-day grace period).
    prev_streak_keepers: set = set()
    solve_counts: dict = defaultdict(int)
    jinxed_counts: dict = defaultdict(int)
    recent_jinx_rate = PRIOR_ATTACK_RATE
    for day in range(days):
        # New Day Setup
        base_time = datetime.datetime.combine(
            current_date, datetime.time(12, 0)
        )  # Noon
        hint_time = base_time + datetime.timedelta(hours=HINT_DELAY_HOURS)

        # Draw today's difficulty (visible to all players when they decide their action)
        difficulty = random.choices(
            list(DIFFICULTY_WEIGHTS.keys()),
            weights=list(DIFFICULTY_WEIGHTS.values()),
            k=1,
        )[0]
        clue_value = DIFFICULTY_VALUES[difficulty]

        day_events = []
        game_state = GameState(
            players,
            base_time,
            difficulty=difficulty,
            clue_value=clue_value,
            days_left=days - day,
            solve_counts=solve_counts,
            days_observed=day,
            jinxed_counts=jinxed_counts,
            recent_jinx_rate=recent_jinx_rate,
            untargetable_ids=untargetable_ids,
        )

        # Phase 1: guesses and rests, in random order.
        decision_order = list(player_strategies.items())
        random.shuffle(decision_order)
        for pid, strat in decision_order:
            day_events.extend(strat.decide_action(pid, game_state))
        for event in day_events:
            if isinstance(event, PowerUpEvent) and event.powerup_type == "rest":
                game_state.rest_times[event.user_id] = event.timestamp

        # Phase 2: attacks, first come, first served, against players not yet resting
        # at the attack's time. A target may still rest afterwards and whiff the attack.
        random.shuffle(decision_order)
        for pid, strat in decision_order:
            day_events.extend(strat.decide_attack(pid, game_state))

        # Determine Correct Answer
        question_answers = ["answer"]

        # Rank at rest time uses start-of-day standings, as in live play.
        rest_fractions = rest_rank_fractions({p.id: p.score for p in players.values()})

        # Run Simulator
        simulator = DailyGameSimulator(
            question=MockQuestion("What is the answer?", clue_value=clue_value),
            answers=question_answers,
            hint_timestamp=hint_time,
            events=day_events,
            initial_player_states=players,
            config=config,
            prev_streak_keepers=prev_streak_keepers,
        )

        daily_results = simulator.run(apply_end_of_day=True)
        day_jinxed = 0
        for pid, state in simulator.daily_state.items():
            if state.is_correct:
                solve_counts[pid] += 1
            if state.attacked_by:
                jinxed_counts[pid] += 1
                day_jinxed += 1
        targetable_count = max(1, len(players) - len(untargetable_ids))
        recent_jinx_rate = day_jinxed / targetable_count
        prev_streak_keepers = {
            pid
            for pid, state in simulator.daily_state.items()
            if state.is_correct or state.is_resting
        }

        # Determine which players used each powerup type today
        resting_pids = {
            event.user_id
            for event in day_events
            if isinstance(event, PowerUpEvent) and event.powerup_type == "rest"
        }
        jinx_pids = {
            event.user_id
            for event in day_events
            if isinstance(event, PowerUpEvent) and event.powerup_type == "jinx"
        }
        insure_pids = {
            pid for pid, state in simulator.daily_state.items() if state.is_insured
        }

        # Update Persistent State (DailyGameSimulator already applied any
        # pending_rest_multiplier to correct guesses during handle_guess).
        for pid, result in daily_results.items():
            p = players[pid]
            p.score = result["final_score"]
            p.answer_streak = result["final_streak"]

        # Match end_daily_game / clear_stale_rest_multipliers: non-resting players
        # consume or forfeit yesterday's pending rest multiplier; resting players
        # stack today's rank-scaled increment.
        for pid, p in players.items():
            if pid in resting_pids:
                p.pending_rest_multiplier += REDUCER.rest_increment(rest_fractions[pid])
            elif p.pending_rest_multiplier > 0.0:
                p.pending_rest_multiplier = 0.0

        # Record per-day stats for difficulty & targeting analysis
        if day % sample_every == 0:
            for pid, result in daily_results.items():
                strat = player_strategies[pid]
                state = simulator.daily_state[pid]
                core = getattr(strat, "core_strategy", strat.name)
                daily_records.append(
                    {
                        "day": day + 1,
                        "player_id": pid,
                        "difficulty": difficulty,
                        "core_strategy": core,
                        "correctness": getattr(strat, "correctness", "N/A"),
                        "speed": getattr(strat, "speed", "N/A"),
                        "targetable": pid not in untargetable_ids,
                        "score_earned": result["score_earned"],
                        "score_stolen": state.score_stolen,
                        "rested": pid in resting_pids,
                        "correct": state.is_correct,
                        "was_targeted": bool(state.attacked_by),
                        "powerup_type": (
                            "rest"
                            if pid in resting_pids
                            else (
                                "jinx"
                                if pid in jinx_pids
                                else ("insure" if pid in insure_pids else None)
                            )
                        ),
                    }
                )

        if VERBOSE:
            print(f"Day {day+1} complete.")

        if on_day_complete is not None:
            on_day_complete()

        current_date += datetime.timedelta(days=1)

    if return_data:
        return players, player_strategies, daily_records

    # 3. Report
    print("\n--- Final Results (Top 10 Players) ---")
    print(f"{'Strategy':<15} | {'Name':<22} | {'Score':<10} | {'Streak':<10}")
    print("-" * 67)

    # Aggregates
    strat_scores = defaultdict(list)
    speed_scores = defaultdict(list)
    correct_scores = defaultdict(list)
    aggro_scores = defaultdict(list)
    untargetable_by_corr = defaultdict(list)
    passive_by_corr = defaultdict(list)
    passive_jinxed_by_corr = defaultdict(list)

    sorted_players = sorted(players.values(), key=lambda p: p.score, reverse=True)

    # Collect stats for all players
    for p in sorted_players:
        s_obj = player_strategies[p.id]
        strat_name = s_obj.name
        strat_scores[strat_name].append(p.score)

        # Dimension aggregation (playable procedural/adaptive players)
        if isinstance(s_obj, ProceduralStrategy):
            speed_scores[s_obj.speed].append(p.score)
            correct_scores[s_obj.correctness].append(p.score)
            aggro_scores[s_obj.aggression].append(p.score)
            if s_obj.core_strategy == "Passive":
                passive_by_corr[s_obj.correctness].append(p.score)
                passive_jinxed_by_corr[s_obj.correctness].append(
                    jinxed_counts[p.id] / days
                )
        elif isinstance(s_obj, UntargetableStrategy):
            untargetable_by_corr[s_obj.correctness].append(p.score)

    # Only print top 10 players
    for p in sorted_players[:10]:
        s_obj = player_strategies[p.id]
        print(
            f"{s_obj.name:<15} | {p.name:<22} | {p.score:<10} | {p.answer_streak:<10}"
        )

    print("\n--- Performance Ratio by Strategy (vs Perfect Benchmark) ---")

    def calculate_stats(scores):
        if not scores:
            return 0.0, 0.0, 0.0
        n = len(scores)
        mean = sum(scores) / n
        if n < 2:
            return mean, 0.0, 0.0
        variance = sum((x - mean) ** 2 for x in scores) / (n - 1)
        std_dev = math.sqrt(variance)
        std_err = std_dev / math.sqrt(n)
        margin_of_error = 1.96 * std_err  # 95% confidence
        return mean, margin_of_error, std_err

    benchmark_mean, benchmark_moe, benchmark_se = 0.0, 0.0, 0.0
    if "Benchmark" in strat_scores:
        benchmark_mean, benchmark_moe, benchmark_se = calculate_stats(
            strat_scores["Benchmark"]
        )

    def print_stats_table(title, data_dict):
        print(f"\n{title}")
        print(f"Perfect Benchmark Score: {benchmark_mean:.1f}")
        print("-" * 75)
        print(f"{'Category':<15} | {'Ratio':<18} | {'Avg Score':<15}")
        print("-" * 75)

        stats = []
        for cat, scores in data_dict.items():
            if cat == "Benchmark":
                continue
            mean, moe, se = calculate_stats(scores)

            if benchmark_mean > 0:
                ratio = mean / benchmark_mean
                rel_se_mean = (se / mean) if mean != 0 else 0
                rel_se_bench = benchmark_se / benchmark_mean
                se_ratio = ratio * math.sqrt(rel_se_mean**2 + rel_se_bench**2)
                ratio_moe = 1.96 * se_ratio
            else:
                ratio, ratio_moe = 0.0, 0.0

            stats.append((cat, ratio, ratio_moe, mean, moe))

        # Add Benchmark
        stats.append(("Benchmark", 1.0, 0.0, benchmark_mean, benchmark_moe))

        stats.sort(key=lambda x: x[1], reverse=True)

        for cat, ratio, r_moe, mean, m_moe in stats:
            sig_marker = ""
            if cat != "Benchmark":
                if not (ratio - r_moe <= 1.0 <= ratio + r_moe):
                    sig_marker = "*"
            print(
                f"{cat:<15} : {ratio:.3f} ± {r_moe:.3f}      ({mean:.1f} ± {m_moe:.1f}) {sig_marker}"
            )

    # 1. Strategy
    print_stats_table("--- By Core Strategy ---", strat_scores)

    # 2. Baseline Breakdown: Correctness vs. Targeting EV
    print("\n--- Baseline Breakdown: Correctness & Targeting EV ---")
    print(
        f"{'Correctness':<12} | {'Untargetable':<14} | {'vs Perfect':<16} | "
        f"{'Passive':<14} | {'Target EV (Δ)':<16} | {'Jinx %/day':<10}"
    )
    print("-" * 96)
    for tier in ["High", "Usually", "Sometimes"]:
        u_mean, _, _ = calculate_stats(untargetable_by_corr[tier])
        p_mean, _, _ = calculate_stats(passive_by_corr[tier])
        corr_ev = u_mean - benchmark_mean
        target_ev = p_mean - u_mean
        jinx_pct = (
            sum(passive_jinxed_by_corr[tier]) / len(passive_jinxed_by_corr[tier])
            if passive_jinxed_by_corr[tier]
            else 0.0
        )
        print(
            f"{tier:<12} | {u_mean:>7.1f} ({u_mean/benchmark_mean:.3f}) | "
            f"{corr_ev:>+7.1f} ({corr_ev/days:>+5.1f}/d) | "
            f"{p_mean:>7.1f} ({p_mean/benchmark_mean:.3f}) | "
            f"{target_ev:>+7.1f} ({target_ev/days:>+5.1f}/d) | "
            f"{jinx_pct:>8.1%}"
        )
    u_all, _, _ = calculate_stats(strat_scores["Untargetable"])
    p_all, _, _ = calculate_stats(strat_scores["Passive"])
    all_jinx = [r for rates in passive_jinxed_by_corr.values() for r in rates]
    all_jinx_pct = sum(all_jinx) / len(all_jinx) if all_jinx else 0.0
    print("-" * 96)
    print(
        f"{'Overall':<12} | {u_all:>7.1f} ({u_all/benchmark_mean:.3f}) | "
        f"{u_all - benchmark_mean:>+7.1f} ({(u_all - benchmark_mean)/days:>+5.1f}/d) | "
        f"{p_all:>7.1f} ({p_all/benchmark_mean:.3f}) | "
        f"{p_all - u_all:>+7.1f} ({(p_all - u_all)/days:>+5.1f}/d) | "
        f"{all_jinx_pct:>8.1%}"
    )

    # 3. Dimensions
    print_stats_table("--- By Answer Speed ---", speed_scores)
    print_stats_table("--- By Correctness ---", correct_scores)
    print_stats_table("--- By Aggression ---", aggro_scores)

    return  # End run


if __name__ == "__main__":
    run_simulation(seed=42)
