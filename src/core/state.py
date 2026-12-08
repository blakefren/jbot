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

    # Legacy fields retained through Phase 1; removed in Phase 2
    is_insured: bool = False  # Insure used today; halves incoming jinx, else +bonus
    jinxed_by: str | None = None  # User ID
    attacked_by: set[str] = field(
        default_factory=set
    )  # User IDs that have attacked this player today (for retaliation blocking)
    jinx_target: str | None = None  # User ID jinxed today; stays set for the whole day

    @property
    def attack_powerup_used_today(self) -> bool:
        """
        Determines if the daily combat power-up (jinx or insure) was used.
        Rest is tracked separately and does not count here.
        """
        return self.is_insured or self.jinx_target is not None
