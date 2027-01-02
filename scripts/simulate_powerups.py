import datetime
import math
import os
import random
import sys
from collections import defaultdict

# Add project root to path
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from src.cfg.main import ConfigReader
from src.core.daily_game_simulator import DailyGameSimulator
from src.core.events import GameEvent, GuessEvent, PowerUpEvent
from src.core.game_reducer import (
    ATTACK_ITEMS,
    DailyGameReducer,
    MYSTERY_BOX_ITEMS,
    SELF_BUFF_ITEMS,
)
from src.core.player import Player
from src.core.scoring import ScoreCalculator

# --- Configuration ---
SIMULATION_DAYS = 28  # 1 month for seasonal + quicker simulations
VERBOSE = False
GUESS_ACCURACY = 0.90
ANSWER_WINDOW_MINUTES = 60
POWERUP_FAIL_RATE = 0.2  # Chance that attack is used after target answers
HINT_DELAY_HOURS = 4  # Hours after question start until hint is revealed

# --- Difficulty ---
# Each day's question is drawn from one of three tiers.
DIFFICULTY_WEIGHTS = {"Low": 0.35, "Medium": 0.40, "High": 0.25}
DIFFICULTY_VALUES = {"Low": 100, "Medium": 200, "High": 300}
# Additive modifier applied to a player's base guess accuracy per difficulty tier.
DIFFICULTY_ACC_MODIFIER = {"Low": 0.05, "Medium": 0.0, "High": -0.20}
ACCURACY_MAP = {"Perfect": 1.0, "High": 0.98, "Usually": 0.90, "Sometimes": 0.60}

# Prior used when estimating a player's solve rate from the sim's history:
PRIOR_SOLVES = 4
PRIOR_DAYS = 5

# Prior used when estimating a player's probability of being attacked today:
PRIOR_ATTACK_DAYS = 5
PRIOR_ATTACK_RATE = 0.10


class MockQuestion:
    def __init__(self, text, clue_value=100):
        self.text = text
        self.clue_value = clue_value


# Offline simulation does not connect to Discord; satisfy required-secret check in CI.
os.environ.setdefault("JBOT_DISCORD_BOT_TOKEN", "simulation")
config = ConfigReader()
REDUCER = DailyGameReducer(config)
SCORER = ScoreCalculator(config)

HIGH_VALUE_ITEMS = frozenset({"boost", "superboost", "steal", "heist"})


def rest_rank_fractions(scores: dict[str, int]) -> dict[str, float]:
    """Map each player to 0.0 (1st) .. 1.0 (last); ties share the better rank."""
    return DailyGameReducer.compute_rank_fractions(scores)


def rank_tier_label(rank_fraction: float) -> str:
    if rank_fraction <= 0.25:
        return "Front"
    if rank_fraction < 0.70:
        return "Mid"
    return "Back"


# --- Game State Wrapper ---


class GameState:
    def __init__(
        self,
        players: dict[str, Player],
        base_time: datetime.datetime,
        difficulty: str = "Medium",
        clue_value: int = 100,
        days_left: int = 1,
        solve_counts: dict[str, int] | None = None,
        days_observed: int = 0,
        attacked_counts: dict[str, int] | None = None,
        recent_attack_rate: float = PRIOR_ATTACK_RATE,
        untargetable_ids: set[str] | None = None,
        active_ids: set[str] | None = None,
    ):
        self.players = players
        self.base_time = base_time
        self.difficulty = difficulty
        self.clue_value = clue_value
        self.days_left = days_left
        self.solve_counts = solve_counts if solve_counts is not None else {}
        self.days_observed = days_observed
        self.attacked_counts = attacked_counts if attacked_counts is not None else {}
        self.recent_attack_rate = recent_attack_rate
        self.untargetable_ids = (
            untargetable_ids if untargetable_ids is not None else set()
        )
        self.active_ids = active_ids if active_ids is not None else set()
        # Strict 1 incoming attack per target per day.
        self.claimed_targets: set[str] = set()
        # Rest timestamps and guess events from Phase 1.
        self.rest_times: dict[str, datetime.datetime] = {}
        self.guess_events: dict[str, GuessEvent] = {}
        # Cache playable player list for fast target selection.
        self.playable_ids: list[str] = [
            pid for pid in players if pid not in self.untargetable_ids
        ]
        self.playable_players: dict[str, Player] = {
            pid: players[pid] for pid in self.playable_ids
        }
        # Pre-sorted leader order for O(1) amortized Heist resolution.
        self.heist_order: list[str] = sorted(
            self.playable_ids,
            key=lambda pid: (-players[pid].score, -players[pid].answer_streak, pid),
        )
        # Pre-built active playable pool for Pickpocket.
        self.active_playable_ids: list[str] = [
            pid for pid in self.playable_ids if pid in self.active_ids
        ]

    def solve_rate(self, player_id: str) -> float:
        """Share of past days the player solved, smoothed with a prior."""
        return (self.solve_counts.get(player_id, 0) + PRIOR_SOLVES) / (
            self.days_observed + PRIOR_DAYS
        )

    def attack_rate(self, player_id: str) -> float:
        """Share of past days the player was attacked, smoothed toward recent global rate."""
        return (
            self.attacked_counts.get(player_id, 0)
            + PRIOR_ATTACK_DAYS * self.recent_attack_rate
        ) / (self.days_observed + PRIOR_ATTACK_DAYS)

    def is_eligible_target(
        self, attacker_id: str, target_id: str, at: datetime.datetime
    ) -> bool:
        if target_id == attacker_id or target_id in self.untargetable_ids:
            return False
        if target_id in self.claimed_targets:
            return False
        rest_at = self.rest_times.get(target_id)
        if rest_at is not None and rest_at <= at:
            return False
        return True

    def eligible_targets(self, attacker_id: str, at: datetime.datetime) -> list[Player]:
        """Playable players an attacker can pick at time `at`."""
        return [
            self.players[pid]
            for pid in self.playable_ids
            if self.is_eligible_target(attacker_id, pid, at)
        ]

    def resolve_heist_target(
        self, attacker_id: str, at: datetime.datetime
    ) -> str | None:
        """Highest-ranked eligible playable player (score desc, streak desc, id asc)."""
        for pid in self.heist_order:
            if self.is_eligible_target(attacker_id, pid, at):
                return pid
        return None

    def pick_pickpocket_target(
        self, attacker_id: str, at: datetime.datetime
    ) -> str | None:
        """Standings-weighted random eligible target, preferring today's participants."""
        acted_pool = [
            pid
            for pid in self.playable_ids
            if pid in self.guess_events
            and self.guess_events[pid].timestamp <= at
            and self.is_eligible_target(attacker_id, pid, at)
        ]
        if acted_pool:
            pool = acted_pool
        else:
            active_pool = [
                pid
                for pid in self.active_playable_ids
                if self.is_eligible_target(attacker_id, pid, at)
            ]
            pool = (
                active_pool
                if active_pool
                else [
                    pid
                    for pid in self.playable_ids
                    if self.is_eligible_target(attacker_id, pid, at)
                ]
            )
        if not pool:
            return None
        weights = [max(1, self.players[pid].score) for pid in pool]
        return random.choices(pool, weights=weights, k=1)[0]

    def claim_target(self, target_id: str) -> None:
        self.claimed_targets.add(target_id)


# --- Strategies ---


class Strategy:
    def __init__(self, name):
        self.name = name

    def decide_action(self, player_id: str, game_state: GameState) -> list[GameEvent]:
        """Phase 1: guess and rest events."""
        raise NotImplementedError

    def decide_attack(self, player_id: str, game_state: GameState) -> list[GameEvent]:
        """Phase 2: FIFO Mystery Box item usage (self-buffs, attacks, discards)."""
        return []

    def _create_powerup_time(self, base_time: datetime.datetime) -> datetime.datetime:
        """Most attacks fire early; some fire during the answer window."""
        if random.random() < POWERUP_FAIL_RATE:
            return base_time + datetime.timedelta(
                minutes=random.randint(5, ANSWER_WINDOW_MINUTES + 30)
            )
        return base_time - datetime.timedelta(minutes=5)

    def _create_guess_for_profile(
        self, player_id: str, game_state: GameState, speed: str, correctness: str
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

    def _pick_steal_target_weighted(
        self, my_id: str, game_state: GameState, at: datetime.datetime
    ) -> str | None:
        others = game_state.eligible_targets(my_id, at)
        if not others:
            return None
        weights = [max(1, p.score + 50 * p.answer_streak) for p in others]
        return random.choices(others, weights=weights, k=1)[0].id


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

    def decide_action(self, player_id: str, game_state: GameState) -> list[GameEvent]:
        timestamp = game_state.base_time + datetime.timedelta(minutes=30)
        return [GuessEvent(timestamp=timestamp, user_id=player_id, guess_text="answer")]


class UntargetableStrategy(BenchmarkStrategy):
    """
    Imperfect control player: guesses with the same speed/correctness model as
    procedural players, never uses powerups, and cannot be targeted by powerups.
    """

    def __init__(self, name="Untargetable", speed="Average", correctness="Usually"):
        super().__init__(name)
        self.core_strategy = name
        self.speed = speed
        self.correctness = correctness
        self.aggression = "N/A"

    def decide_action(self, player_id: str, game_state: GameState) -> list[GameEvent]:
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
        self.core_strategy = core_strategy  # Eager, Hoarder, Rester, Random, Passive

    def decide_action(self, player_id: str, game_state: GameState) -> list[GameEvent]:
        if self.core_strategy == "Rester":
            return self._rest_after_miss([self._create_guess(player_id, game_state)])

        if self.core_strategy == "Random":
            chance_map = {"Aggressive": 0.95, "Frequent": 0.50, "Rarely": 0.10}
            player = game_state.players[player_id]
            if (
                not player.item_bank
                and random.random() < chance_map.get(self.aggression, 0.5) * 0.15
            ):
                return [
                    PowerUpEvent(
                        timestamp=game_state.base_time - datetime.timedelta(minutes=5),
                        user_id=player_id,
                        powerup_type="rest",
                    )
                ]

        return [self._create_guess(player_id, game_state)]

    def decide_attack(self, player_id: str, game_state: GameState) -> list[GameEvent]:
        if self.core_strategy in {"Passive", "Rester"}:
            return []

        player = game_state.players[player_id]
        if not player.item_bank:
            return []

        chance_map = {"Aggressive": 0.95, "Frequent": 0.50, "Rarely": 0.10}
        base_chance = chance_map.get(self.aggression, 0.50)

        events: list[GameEvent] = []
        shield_tier_today = 0
        is_resting_today = player_id in game_state.rest_times
        early_ts = game_state.base_time - datetime.timedelta(minutes=10)

        # Evaluate up to 2 FIFO slots (Slot 1 -> promoted Slot 2).
        for slot_step in range(REDUCER.item_bank_capacity):
            if not player.item_bank:
                break
            item = player.item_bank[0]
            slot2 = player.item_bank[1] if len(player.item_bank) > 1 else None
            at_capacity = len(player.item_bank) >= REDUCER.item_bank_capacity

            if self.core_strategy == "Eager":
                if random.random() >= base_chance:
                    break
                if item == "shield" and (shield_tier_today >= 1 or is_resting_today):
                    if slot2 is not None:
                        player.item_bank.pop(0)
                        events.append(
                            PowerUpEvent(
                                timestamp=early_ts
                                + datetime.timedelta(seconds=slot_step),
                                user_id=player_id,
                                powerup_type=f"discard:{item}",
                            )
                        )
                        continue
                    break
                if item in SELF_BUFF_ITEMS and item != "freebie" and is_resting_today:
                    break
                ev = self._fire_item(
                    player_id,
                    item,
                    game_state,
                    early_ts + datetime.timedelta(seconds=slot_step),
                    self_buff_ts=early_ts + datetime.timedelta(seconds=slot_step),
                )
                if ev is None:
                    break
                player.item_bank.pop(0)
                if item == "shield":
                    shield_tier_today = max(shield_tier_today, 1)
                elif item == "superboost":
                    shield_tier_today = 2
                events.append(ev)

            elif self.core_strategy == "Hoarder":
                if random.random() >= base_chance and not at_capacity:
                    break
                # Discard blocked Shield or low-value Freebie blocking a High-day Slot 2.
                if item == "shield" and (shield_tier_today >= 1 or is_resting_today):
                    if slot2 is not None:
                        player.item_bank.pop(0)
                        events.append(
                            PowerUpEvent(
                                timestamp=early_ts
                                + datetime.timedelta(seconds=slot_step),
                                user_id=player_id,
                                powerup_type=f"discard:{item}",
                            )
                        )
                        continue
                    break
                if (
                    item == "freebie"
                    and game_state.difficulty == "High"
                    and slot2 in HIGH_VALUE_ITEMS
                    and is_resting_today
                ):
                    player.item_bank.pop(0)
                    events.append(
                        PowerUpEvent(
                            timestamp=early_ts + datetime.timedelta(seconds=slot_step),
                            user_id=player_id,
                            powerup_type=f"discard:{item}",
                        )
                    )
                    continue

                should_fire = (
                    item == "freebie"
                    or at_capacity
                    or game_state.days_left <= 1
                    or game_state.difficulty in {"Medium", "High"}
                )
                if not should_fire:
                    break
                if item in SELF_BUFF_ITEMS and item != "freebie" and is_resting_today:
                    break
                ev = self._fire_item(
                    player_id,
                    item,
                    game_state,
                    early_ts + datetime.timedelta(seconds=slot_step),
                    self_buff_ts=early_ts + datetime.timedelta(seconds=slot_step),
                )
                if ev is None:
                    break
                player.item_bank.pop(0)
                if item == "shield":
                    shield_tier_today = max(shield_tier_today, 1)
                elif item == "superboost":
                    shield_tier_today = 2
                events.append(ev)

            elif self.core_strategy == "Random":
                if random.random() >= base_chance:
                    break
                # 15% chance to randomly discard Slot 1 when holding 2 items.
                if slot2 is not None and random.random() < 0.15:
                    player.item_bank.pop(0)
                    events.append(
                        PowerUpEvent(
                            timestamp=early_ts + datetime.timedelta(seconds=slot_step),
                            user_id=player_id,
                            powerup_type=f"discard:{item}",
                        )
                    )
                    continue
                if item == "shield" and shield_tier_today >= 1:
                    break
                if item in SELF_BUFF_ITEMS and item != "freebie" and is_resting_today:
                    break
                ev = self._fire_item(
                    player_id,
                    item,
                    game_state,
                    early_ts + datetime.timedelta(seconds=slot_step),
                    self_buff_ts=early_ts + datetime.timedelta(seconds=slot_step),
                )
                if ev is None:
                    break
                player.item_bank.pop(0)
                if item == "shield":
                    shield_tier_today = max(shield_tier_today, 1)
                elif item == "superboost":
                    shield_tier_today = 2
                events.append(ev)

        return events

    def _fire_item(
        self,
        player_id: str,
        item: str,
        game_state: GameState,
        attack_hint_ts: datetime.datetime,
        self_buff_ts: datetime.datetime,
        steal_target_fn=None,
    ) -> PowerUpEvent | None:
        if item in SELF_BUFF_ITEMS:
            return PowerUpEvent(
                timestamp=self_buff_ts,
                user_id=player_id,
                powerup_type=item,
            )
        attack_ts = self._create_powerup_time(game_state.base_time)
        if item == "pickpocket":
            target = game_state.pick_pickpocket_target(player_id, attack_ts)
        elif item == "heist":
            target = game_state.resolve_heist_target(player_id, attack_ts)
        elif item == "steal":
            if steal_target_fn is not None:
                target = steal_target_fn(player_id, game_state, attack_ts)
            else:
                target = self._pick_steal_target_weighted(
                    player_id, game_state, attack_ts
                )
        else:
            return None
        if target is None:
            return None
        game_state.claim_target(target)
        return PowerUpEvent(
            timestamp=attack_ts,
            user_id=player_id,
            powerup_type=item,
            target_user_id=target,
        )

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

    def _create_guess(self, player_id: str, game_state: GameState) -> GuessEvent:
        return self._create_guess_for_profile(
            player_id, game_state, self.speed, self.correctness
        )


class AdaptiveStrategy(ProceduralStrategy):
    """
    Near-optimal Mystery Box FIFO & Rest strategy:
    - Guesses according to profile and rests after any wrong guess to preserve
      streak and bank a rank-scaled multiplier.
    - Activates Shield/Superboost early (before attacks land) and Freebie/Boost
      right after solving (leveraging Early == Late so self-buffs are never
      wasted on a wrong-guess rest day).
    - Holds a single (1/2) Boost/Superboost/Steal/Heist on Low (100-pt) days
      when days_left > 1, but always uses Slot 1 at 2/2 capacity (zero
      opportunity cost before 8:00 PM FIFO rotation).
    - Discards redundant Shield when already protected to unlock Slot 2.
    - Targets Steal at the highest-EV eligible player.
    """

    def decide_action(self, player_id: str, game_state: GameState) -> list[GameEvent]:
        return self._rest_after_miss([self._create_guess(player_id, game_state)])

    def decide_attack(self, player_id: str, game_state: GameState) -> list[GameEvent]:
        player = game_state.players[player_id]
        if not player.item_bank:
            return []

        guess = game_state.guess_events.get(player_id)
        solved_today = guess is not None and guess.guess_text == "answer"
        will_rest = player_id in game_state.rest_times
        early_ts = game_state.base_time - datetime.timedelta(minutes=10)
        late_ts = (
            guess.timestamp + datetime.timedelta(minutes=1)
            if guess is not None
            else game_state.base_time + datetime.timedelta(minutes=5)
        )

        events: list[GameEvent] = []
        shield_tier_today = 0

        for slot_step in range(REDUCER.item_bank_capacity):
            if not player.item_bank:
                break
            item = player.item_bank[0]
            slot2 = player.item_bank[1] if len(player.item_bank) > 1 else None
            at_capacity = len(player.item_bank) >= REDUCER.item_bank_capacity

            if item == "freebie":
                # Freebie is unconditional +10; fire immediately to clear Slot 1.
                player.item_bank.pop(0)
                events.append(
                    PowerUpEvent(
                        timestamp=early_ts + datetime.timedelta(seconds=slot_step),
                        user_id=player_id,
                        powerup_type="freebie",
                    )
                )
                continue

            if item == "shield":
                if shield_tier_today >= 1:
                    if slot2 is not None:
                        player.item_bank.pop(0)
                        events.append(
                            PowerUpEvent(
                                timestamp=early_ts
                                + datetime.timedelta(seconds=slot_step),
                                user_id=player_id,
                                powerup_type="discard:shield",
                            )
                        )
                        continue
                    break
                if will_rest:
                    if at_capacity and slot2 in ATTACK_ITEMS:
                        player.item_bank.pop(0)
                        events.append(
                            PowerUpEvent(
                                timestamp=early_ts
                                + datetime.timedelta(seconds=slot_step),
                                user_id=player_id,
                                powerup_type="discard:shield",
                            )
                        )
                        continue
                    break
                should_fire = (
                    at_capacity
                    or game_state.days_left <= 1
                    or game_state.difficulty in {"Medium", "High"}
                    or game_state.attack_rate(player_id) >= 0.15
                )
                if not should_fire:
                    break
                player.item_bank.pop(0)
                shield_tier_today = 1
                events.append(
                    PowerUpEvent(
                        timestamp=early_ts + datetime.timedelta(seconds=slot_step),
                        user_id=player_id,
                        powerup_type="shield",
                    )
                )
                continue

            if item == "boost":
                if not solved_today:
                    if at_capacity and slot2 in ATTACK_ITEMS:
                        player.item_bank.pop(0)
                        events.append(
                            PowerUpEvent(
                                timestamp=early_ts
                                + datetime.timedelta(seconds=slot_step),
                                user_id=player_id,
                                powerup_type="discard:boost",
                            )
                        )
                        continue
                    break
                should_fire = (
                    at_capacity
                    or game_state.days_left <= 1
                    or game_state.difficulty in {"Medium", "High"}
                )
                if not should_fire:
                    break
                player.item_bank.pop(0)
                events.append(
                    PowerUpEvent(
                        timestamp=late_ts + datetime.timedelta(seconds=slot_step),
                        user_id=player_id,
                        powerup_type="boost",
                    )
                )
                continue

            if item == "superboost":
                if will_rest:
                    if at_capacity and slot2 in ATTACK_ITEMS:
                        player.item_bank.pop(0)
                        events.append(
                            PowerUpEvent(
                                timestamp=early_ts
                                + datetime.timedelta(seconds=slot_step),
                                user_id=player_id,
                                powerup_type="discard:superboost",
                            )
                        )
                        continue
                    break
                should_fire = (
                    at_capacity
                    or game_state.days_left <= 1
                    or game_state.difficulty in {"Medium", "High"}
                )
                if not should_fire:
                    break
                player.item_bank.pop(0)
                shield_tier_today = 2
                events.append(
                    PowerUpEvent(
                        timestamp=early_ts + datetime.timedelta(seconds=slot_step),
                        user_id=player_id,
                        powerup_type="superboost",
                    )
                )
                continue

            if item in ATTACK_ITEMS:
                should_fire = (
                    at_capacity
                    or game_state.days_left <= 1
                    or game_state.difficulty in {"Medium", "High"}
                    or item == "pickpocket"
                )
                if not should_fire:
                    break
                ev = self._fire_item(
                    player_id,
                    item,
                    game_state,
                    early_ts + datetime.timedelta(seconds=slot_step),
                    self_buff_ts=early_ts + datetime.timedelta(seconds=slot_step),
                    steal_target_fn=self._best_steal_target,
                )
                if ev is None:
                    break
                player.item_bank.pop(0)
                events.append(ev)

        return events

    @staticmethod
    def _best_steal_target(
        player_id: str, game_state: GameState, at: datetime.datetime
    ) -> str | None:
        best_id, best_ev = None, -1.0
        # Sample top-ranked eligible pool if large for fast O(1) selection.
        candidates = []
        for pid in game_state.heist_order:
            if game_state.is_eligible_target(player_id, pid, at):
                candidates.append(game_state.players[pid])
                if len(candidates) >= 25:
                    break
        for target in candidates:
            ev = game_state.solve_rate(target.id) * (
                game_state.clue_value
                + SCORER.get_streak_bonus(target.answer_streak + 1)
            )
            if ev > best_ev:
                best_id, best_ev = target.id, ev
        return best_id


# --- Simulation Engine ---


def run_simulation(return_data=False, seed=None, on_day_complete=None, days=None):
    """
    Run the Mystery Box powerup simulation.

    Args:
        return_data: If True, returns (players, player_strategies, daily_records)
        seed: Random seed for reproducibility. If None, uses system randomness.
        on_day_complete: Optional callable invoked after each day completes.
        days: Number of days to simulate. Defaults to the module-level SIMULATION_DAYS.
    """
    if days is None:
        days = SIMULATION_DAYS
    sample_every = 1 if days <= 60 else 3
    if seed is not None:
        random.seed(seed)

    print(f"Starting simulation for {days} days...")

    players: dict[str, Player] = {}
    player_strategies: dict[str, Strategy] = {}
    untargetable_ids: set[str] = set()

    speeds = ["Fast", "Average", "Slow"]
    corrects = ["High", "Usually", "Sometimes"]
    aggressions = ["Aggressive", "Frequent", "Rarely"]
    cores = ["Eager", "Hoarder", "Rester", "Random", "Passive"]

    # 1. Benchmark: Single Perfect Player (100% accuracy, no powerups, untargetable)
    pid = "perfect_one"
    players[pid] = Player(id=pid, name="Perfect_Benchmark")
    player_strategies[pid] = BenchmarkStrategy("Benchmark")
    untargetable_ids.add(pid)

    # 1b. Imperfect Untargetable Control Group (270 players: 30 per Speed x Correctness)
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

    # 1c. Adaptive Players (60 players: 3 sub-types x 20)
    for i in range(20):
        pid = f"adaptive_expert_{i+1}"
        players[pid] = Player(id=pid, name=f"Adaptive_Expert_{i+1}")
        player_strategies[pid] = AdaptiveStrategy(
            "Adaptive", "Fast", "High", "Frequent", "Adaptive"
        )
    for i in range(20):
        pid = f"adaptive_scrapper_{i+1}"
        players[pid] = Player(id=pid, name=f"Adaptive_Scrapper_{i+1}")
        player_strategies[pid] = AdaptiveStrategy(
            "Adaptive", "Average", "Usually", "Frequent", "Adaptive"
        )
    for i in range(20):
        pid = f"adaptive_desperate_{i+1}"
        players[pid] = Player(id=pid, name=f"Adaptive_Desperate_{i+1}")
        player_strategies[pid] = AdaptiveStrategy(
            "Adaptive", "Slow", "Sometimes", "Aggressive", "Adaptive"
        )

    # 2. Procedural Population (1,500 players across 5 core strategies)
    for i in range(1500):
        pid = f"player_{i+1}"
        s = random.choice(speeds)
        c = random.choice(corrects)
        a = random.choice(aggressions)
        core = random.choice(cores)
        p_name = f"{core}_{s[0]}{c[0]}{a[0]}_{i+1}"
        players[pid] = Player(id=pid, name=p_name)
        player_strategies[pid] = ProceduralStrategy(core, s, c, a, core)

    playable_ids = [pid for pid in players if pid not in untargetable_ids]

    # 3. Daily Loop
    current_date = datetime.date(2024, 1, 1)
    daily_records = []
    prev_streak_keepers: set[str] = set()
    solve_counts: dict[str, int] = defaultdict(int)
    attacked_counts: dict[str, int] = defaultdict(int)
    recent_attack_rate = PRIOR_ATTACK_RATE
    active_ids: set[str] = set()

    # Economy-wide tracking for CLI summary
    tier_drops: dict[str, dict[str, int]] = {
        "Front": defaultdict(int),
        "Mid": defaultdict(int),
        "Back": defaultdict(int),
    }
    max_concurrent_heists = 0
    total_combo_days = 0
    total_item_days = 0
    total_playable_player_days = 0

    for day in range(days):
        base_time = datetime.datetime.combine(current_date, datetime.time(12, 0))
        hint_time = base_time + datetime.timedelta(hours=HINT_DELAY_HOURS)

        difficulty = random.choices(
            list(DIFFICULTY_WEIGHTS.keys()),
            weights=list(DIFFICULTY_WEIGHTS.values()),
            k=1,
        )[0]
        clue_value = DIFFICULTY_VALUES[difficulty]

        day_events: list[GameEvent] = []
        game_state = GameState(
            players,
            base_time,
            difficulty=difficulty,
            clue_value=clue_value,
            days_left=days - day,
            solve_counts=solve_counts,
            days_observed=day,
            attacked_counts=attacked_counts,
            recent_attack_rate=recent_attack_rate,
            untargetable_ids=untargetable_ids,
            active_ids=active_ids,
        )

        # Phase 1: guesses and rests.
        decision_order = list(player_strategies.items())
        random.shuffle(decision_order)
        for pid, strat in decision_order:
            p_events = strat.decide_action(pid, game_state)
            day_events.extend(p_events)
            for ev in p_events:
                if isinstance(ev, GuessEvent):
                    game_state.guess_events[ev.user_id] = ev
                elif isinstance(ev, PowerUpEvent) and ev.powerup_type == "rest":
                    game_state.rest_times[ev.user_id] = ev.timestamp

        # Phase 2: Mystery Box FIFO items (self-buffs, attacks, discards).
        random.shuffle(decision_order)
        for pid, strat in decision_order:
            day_events.extend(strat.decide_attack(pid, game_state))

        question_answers = ["answer"]
        active_rest_pids = [
            pid
            for pid in playable_ids
            if pid in active_ids
            or pid in game_state.guess_events
            or pid in game_state.rest_times
        ] or playable_ids
        rest_fractions = rest_rank_fractions(
            {pid: players[pid].score for pid in active_rest_pids}
        )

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
        day_attacked = 0
        for pid, state in simulator.daily_state.items():
            if state.is_correct:
                solve_counts[pid] += 1
            if state.incoming_attack_from is not None:
                attacked_counts[pid] += 1
                day_attacked += 1
            if state.is_correct or state.is_resting or state.guesses_count > 0:
                active_ids.add(pid)

        targetable_count = max(1, len(playable_ids))
        recent_attack_rate = day_attacked / targetable_count
        prev_streak_keepers = {
            pid
            for pid, state in simulator.daily_state.items()
            if state.is_correct or state.is_resting
        }

        # Collect per-player powerup actions taken today.
        resting_pids: set[str] = set()
        items_used_by_pid: dict[str, list[str]] = defaultdict(list)
        discarded_pids: set[str] = set()
        for ev in day_events:
            if not isinstance(ev, PowerUpEvent):
                continue
            if ev.powerup_type == "rest":
                resting_pids.add(ev.user_id)
                items_used_by_pid[ev.user_id].append("rest")
            elif ev.powerup_type.startswith("discard:"):
                discarded_pids.add(ev.user_id)
            elif ev.powerup_type in MYSTERY_BOX_ITEMS:
                items_used_by_pid[ev.user_id].append(ev.powerup_type)

        # Update persistent score & streak.
        streak_resets: set[str] = set()
        for pid, result in daily_results.items():
            p = players[pid]
            p.score = result["final_score"]
            p.answer_streak = result["final_streak"]
            if result["streak_delta"] < 0 and result["final_streak"] == 0:
                streak_resets.add(pid)

        # Update pending rest multipliers.
        for pid, p in players.items():
            if pid in resting_pids:
                p.pending_rest_multiplier += REDUCER.rest_increment(
                    rest_fractions.get(pid, 0.0)
                )
            elif p.pending_rest_multiplier > 0.0:
                p.pending_rest_multiplier = 0.0

        # 8:00 PM 3-step Mystery Box settlement ranked over today's participants.
        today_participant_pids = [
            pid
            for pid in playable_ids
            if pid in simulator.daily_state
            and REDUCER.has_acted_today(simulator.daily_state[pid])
        ]
        standings_scores = {pid: players[pid].score for pid in today_participant_pids}
        eod_rank_fractions = REDUCER.compute_rank_fractions(standings_scores)
        settlement = REDUCER.settle_mystery_boxes(
            item_banks={pid: players[pid].item_bank for pid in playable_ids},
            daily_state=simulator.daily_state,
            streak_resets=streak_resets,
            standings_scores=standings_scores,
        )
        for pid in playable_ids:
            players[pid].item_bank = settlement.item_banks[pid]

        heist_holders_eod = sum(
            1 for pid in playable_ids if "heist" in players[pid].item_bank
        )
        max_concurrent_heists = max(max_concurrent_heists, heist_holders_eod)
        for pid, granted in settlement.granted_items.items():
            tier = rank_tier_label(eod_rank_fractions[pid])
            tier_drops[tier][granted] += 1

        for pid in playable_ids:
            total_playable_player_days += 1
            box_items_used = [
                it for it in items_used_by_pid.get(pid, []) if it != "rest"
            ]
            if box_items_used:
                total_item_days += 1
            if len(box_items_used) >= 2:
                total_combo_days += 1

        # Record per-day observations.
        if day % sample_every == 0:
            for pid, result in daily_results.items():
                strat = player_strategies[pid]
                state = simulator.daily_state[pid]
                core = getattr(strat, "core_strategy", strat.name)
                used_list = list(items_used_by_pid.get(pid, []))
                box_items_used = [it for it in used_list if it != "rest"]
                primary_powerup = (
                    "rest"
                    if pid in resting_pids
                    else (box_items_used[0] if box_items_used else None)
                )
                r_frac = eod_rank_fractions.get(pid)
                daily_records.append(
                    {
                        "day": day + 1,
                        "player_id": pid,
                        "difficulty": difficulty,
                        "core_strategy": core,
                        "correctness": getattr(strat, "correctness", "N/A"),
                        "speed": getattr(strat, "speed", "N/A"),
                        "targetable": pid not in untargetable_ids,
                        "ordinary_points": state.ordinary_points,
                        "score_earned": result["score_earned"],
                        "score_stolen": state.score_stolen,
                        "rested": pid in resting_pids,
                        "correct": state.is_correct,
                        "was_targeted": state.incoming_attack_from is not None,
                        "powerup_type": primary_powerup,
                        "powerups_used": used_list,
                        "combo_used": len(box_items_used) >= 2,
                        "discarded": pid in discarded_pids,
                        "item_granted": settlement.granted_items.get(pid),
                        "rotated_out": settlement.rotated_out.get(pid),
                        "rank_tier": (
                            rank_tier_label(r_frac) if r_frac is not None else "N/A"
                        ),
                        "heist_holders_eod": heist_holders_eod,
                    }
                )

        if VERBOSE:
            print(f"Day {day+1} complete.")

        if on_day_complete is not None:
            on_day_complete()

        current_date += datetime.timedelta(days=1)

    if return_data:
        return players, player_strategies, daily_records

    # 4. Report
    print("\n--- Final Results (Top 10 Players) ---")
    print(f"{'Strategy':<15} | {'Name':<22} | {'Score':<10} | {'Streak':<10}")
    print("-" * 67)

    strat_scores = defaultdict(list)
    speed_scores = defaultdict(list)
    correct_scores = defaultdict(list)
    aggro_scores = defaultdict(list)
    untargetable_by_corr = defaultdict(list)
    passive_by_corr = defaultdict(list)
    passive_attacked_by_corr = defaultdict(list)

    sorted_players = sorted(players.values(), key=lambda p: p.score, reverse=True)

    for p in sorted_players:
        s_obj = player_strategies[p.id]
        strat_name = s_obj.name
        strat_scores[strat_name].append(p.score)

        if isinstance(s_obj, ProceduralStrategy):
            speed_scores[s_obj.speed].append(p.score)
            correct_scores[s_obj.correctness].append(p.score)
            aggro_scores[s_obj.aggression].append(p.score)
            if s_obj.core_strategy == "Passive":
                passive_by_corr[s_obj.correctness].append(p.score)
                passive_attacked_by_corr[s_obj.correctness].append(
                    attacked_counts[p.id] / days
                )
        elif isinstance(s_obj, UntargetableStrategy):
            untargetable_by_corr[s_obj.correctness].append(p.score)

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
        margin_of_error = 1.96 * std_err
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

        stats_rows = []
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
            stats_rows.append((cat, ratio, ratio_moe, mean, moe))

        stats_rows.append(("Benchmark", 1.0, 0.0, benchmark_mean, benchmark_moe))
        stats_rows.sort(key=lambda x: x[1], reverse=True)

        for cat, ratio, r_moe, mean, m_moe in stats_rows:
            sig_marker = ""
            if cat != "Benchmark":
                if not (ratio - r_moe <= 1.0 <= ratio + r_moe):
                    sig_marker = "*"
            print(
                f"{cat:<15} : {ratio:.3f} ± {r_moe:.3f}      ({mean:.1f} ± {m_moe:.1f}) {sig_marker}"
            )

    print_stats_table("--- By Core Strategy ---", strat_scores)

    print("\n--- Baseline Breakdown: Correctness & Targeting EV ---")
    print(
        f"{'Correctness':<12} | {'Untargetable':<14} | {'vs Perfect':<16} | "
        f"{'Passive':<14} | {'Target EV (Δ)':<16} | {'Attack %/d':<10}"
    )
    print("-" * 96)
    for tier in ["High", "Usually", "Sometimes"]:
        u_mean, _, _ = calculate_stats(untargetable_by_corr[tier])
        p_mean, _, _ = calculate_stats(passive_by_corr[tier])
        corr_ev = u_mean - benchmark_mean
        target_ev = p_mean - u_mean
        atk_pct = (
            sum(passive_attacked_by_corr[tier]) / len(passive_attacked_by_corr[tier])
            if passive_attacked_by_corr[tier]
            else 0.0
        )
        print(
            f"{tier:<12} | {u_mean:>7.1f} ({u_mean/benchmark_mean:.3f}) | "
            f"{corr_ev:>+7.1f} ({corr_ev/days:>+5.1f}/d) | "
            f"{p_mean:>7.1f} ({p_mean/benchmark_mean:.3f}) | "
            f"{target_ev:>+7.1f} ({target_ev/days:>+5.1f}/d) | "
            f"{atk_pct:>8.1%}"
        )
    u_all, _, _ = calculate_stats(strat_scores["Untargetable"])
    p_all, _, _ = calculate_stats(strat_scores["Passive"])
    all_atk = [r for rates in passive_attacked_by_corr.values() for r in rates]
    all_atk_pct = sum(all_atk) / len(all_atk) if all_atk else 0.0
    print("-" * 96)
    print(
        f"{'Overall':<12} | {u_all:>7.1f} ({u_all/benchmark_mean:.3f}) | "
        f"{u_all - benchmark_mean:>+7.1f} ({(u_all - benchmark_mean)/days:>+5.1f}/d) | "
        f"{p_all:>7.1f} ({p_all/benchmark_mean:.3f}) | "
        f"{p_all - u_all:>+7.1f} ({(p_all - u_all)/days:>+5.1f}/d) | "
        f"{all_atk_pct:>8.1%}"
    )

    print_stats_table("--- By Answer Speed ---", speed_scores)
    print_stats_table("--- By Correctness ---", correct_scores)
    print_stats_table("--- By Aggression ---", aggro_scores)

    print("\n--- Mystery Box Economy Summary ---")
    item_day_rate = total_item_days / max(1, total_playable_player_days)
    combo_day_rate = total_combo_days / max(1, total_playable_player_days)
    print(
        f"Max concurrent Heists: {max_concurrent_heists} (cap = 1) | "
        f"Item-use days: {item_day_rate:.1%} | 2-item combo days: {combo_day_rate:.1%}"
    )
    header = f"{'Tier':<8} | " + " | ".join(f"{it[:6]:>6}" for it in MYSTERY_BOX_ITEMS)
    print(header)
    print("-" * len(header))
    for tier in ("Front", "Mid", "Back"):
        counts = tier_drops[tier]
        total = max(1, sum(counts.values()))
        row_str = " | ".join(
            f"{(counts.get(it, 0) / total) * 100:>5.1f}%" for it in MYSTERY_BOX_ITEMS
        )
        print(f"{tier:<8} | {row_str}")

    return


if __name__ == "__main__":
    run_simulation(seed=42)
