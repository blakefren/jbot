from dataclasses import dataclass, field


@dataclass
class DailyPlayerState:
    """
    Represents the transient state of a player for a single day.
    This state is recalculated daily via the DailyGameSimulator or
    managed in-memory by the PowerUpManager.
    """

    # Scoring & Progress
    score_earned: int = 0
    score_stolen: int = 0  # Points stolen from other players (via steal power-up)
    streak_delta: int = 0
    is_correct: bool = False
    guesses_count: int = 0
    bonuses: dict[str, int] = field(default_factory=dict)

    # Power-up: Defense / Rest
    is_resting: bool = False
    is_insured: bool = False  # Insure used today; halves incoming jinx, else +bonus

    # Power-up: Attack (Incoming)
    jinxed_by: str | None = None  # User ID
    steal_attempt_by: str | None = None  # User ID
    attacked_by: set[str] = field(
        default_factory=set
    )  # User IDs that have attacked this player today (for retaliation blocking)

    # Power-up: Attack (Outgoing)
    jinx_target: str | None = None  # User ID jinxed today; stays set for the whole day
    stealing_from: str | None = None  # User ID
    steal_ratio: float = (
        1.0  # Fraction of stealable bonuses the thief receives (≤1.0 when partial)
    )

    @property
    def attack_powerup_used_today(self) -> bool:
        """
        Determines if the daily combat power-up (jinx, steal or insure) was used.
        Rest is tracked separately and does not count here.
        """
        return (
            self.is_insured
            or self.stealing_from is not None
            or self.jinx_target is not None
        )
