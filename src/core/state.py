from dataclasses import dataclass, field


@dataclass
class DailyPlayerState:
    """
    Represents the transient state of a player for a single day.
    This state is recalculated daily via the DailyGameSimulator or
    managed in-memory by the PowerUpManager.
    """

    # Scoring & Progress
    ordinary_points: int = 0  # Base + try + before_hint + fastest + streak
    score_earned: int = 0
    score_stolen: int = 0  # Points siphoned from other players (via steal/jinx)
    streak_delta: int = 0
    is_correct: bool = False
    guesses_count: int = 0
    bonuses: dict[str, int] = field(default_factory=dict)

    # Power-up: Defense / Rest / Mystery Box Self-Buffs
    is_resting: bool = False
    freebie_count: int = 0
    item_multiplier: float = 0.0  # Additive sum of Boost (+0.25) & Superboost (+0.35)
    shield_tier: int = 0  # 0 = none, 1 = Shield, 2 = Superboost (blocks all)

    # Power-up: Mystery Box Attacks
    incoming_attack_from: str | None = None
    incoming_attack_type: str | None = None
    outgoing_targets: list[str] = field(default_factory=list)
