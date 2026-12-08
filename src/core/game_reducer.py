"""Copy-on-write game transitions for live play and replay."""

from collections.abc import Iterable, Mapping, Sequence, Set as AbstractSet
from copy import deepcopy
from dataclasses import dataclass, field
import random

from src.cfg.main import ConfigReader
from src.core.events import PowerUpEvent
from src.core.scoring import ScoreCalculator
from src.core.state import DailyPlayerState

INSURE_TYPES = frozenset({"insure", "insure_preload"})
MYSTERY_BOX_ITEMS: tuple[str, ...] = (
    "freebie",
    "shield",
    "pickpocket",
    "steal",
    "boost",
    "heist",
    "superboost",
)
SELF_BUFF_ITEMS = frozenset({"freebie", "shield", "boost", "superboost"})
ATTACK_ITEMS = frozenset({"pickpocket", "steal", "heist"})
DERIVED_EVENT_TYPES = frozenset(
    {"rest_wakeup", "crowd_wisdom", "insure_bonus", "shield_bonus", "freebie_bonus"}
)
DEFAULT_ITEM_WEIGHTS_FRONT: tuple[float, ...] = (45.0, 40.0, 15.0, 0.0, 0.0, 0.0, 0.0)
DEFAULT_ITEM_WEIGHTS_MID: tuple[float, ...] = (10.0, 20.0, 25.0, 25.0, 15.0, 0.0, 5.0)
DEFAULT_ITEM_WEIGHTS_BACK: tuple[float, ...] = (0.0, 5.0, 10.0, 25.0, 25.0, 20.0, 15.0)


@dataclass
class GuessTransition:
    """State changes produced by one submitted guess."""

    points_earned: int
    rest_bonus: int = 0
    consume_pending_rest_multiplier: bool = False
    jinx_attacker_id: str | None = None
    jinx_transfer: int = 0
    freebie_bonus: int = 0
    item_boost_bonus: int = 0
    attack_attacker_id: str | None = None
    attack_type: str | None = None
    attack_transfer: int = 0
    attack_deflected: bool = False
    attack_pierced_shield: bool = False


@dataclass
class PowerUpTransition:
    """State changes produced by one power-up event."""

    rejection_reason: str | None = None
    pending_rest_multiplier_increment: float = 0.0
    whiffed_jinx_id: str | None = None
    jinx_transfer: int = 0
    jinx_bonus_delta: int = 0
    insure_bonus_delta: int = 0
    streak_deducted: int = 0
    self_score_delta: int = 0
    whiffed_attack_from: str | None = None
    whiffed_attack_type: str | None = None
    attack_target_id: str | None = None
    attack_type: str | None = None
    attack_transfer: int = 0
    attack_deflected: bool = False
    attack_pierced_shield: bool = False


@dataclass
class EndOfDayTransition:
    """State changes and settlement effects produced at the end of a day."""

    streak_resets: dict[str, int] = field(default_factory=dict)
    jinx_refunds: dict[str, int] = field(default_factory=dict)
    insure_bonuses: dict[str, int] = field(default_factory=dict)
    shield_bonuses: dict[str, int] = field(default_factory=dict)
    freebie_bonuses: dict[str, int] = field(default_factory=dict)
    crowd_wisdom_bonuses: dict[str, int] = field(default_factory=dict)
    crowd_wisdom_multiplier: float = 0.0
    correct_solvers: int = 0
    active_participants: int = 0


@dataclass
class MysteryBoxSettlement:
    """Result of the 8:00 PM 3-step Mystery Box FIFO bank settlement."""

    item_banks: dict[str, list[str]] = field(default_factory=dict)
    cleared_banks: list[str] = field(default_factory=list)
    rotated_out: dict[str, str] = field(default_factory=dict)
    granted_items: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class ReducerResult:
    """The next daily state and effects produced by one domain transition."""

    daily_state: dict[str, DailyPlayerState]
    transition: GuessTransition | PowerUpTransition | EndOfDayTransition


class _DraftState:
    """Copy-on-write view of daily state that copies each touched player once."""

    def __init__(self, source: Mapping[str, DailyPlayerState]):
        self.states: dict[str, DailyPlayerState] = dict(source)
        self._copied: set[str] = set()

    def writable(self, player_id: str) -> DailyPlayerState:
        """Return this draft's private copy of a player, creating it if missing."""
        if player_id not in self._copied:
            current = self.states.get(player_id)
            self.states[player_id] = (
                deepcopy(current) if current is not None else DailyPlayerState()
            )
            self._copied.add(player_id)
        return self.states[player_id]


class DailyGameReducer:
    """Apply copy-on-write game transitions shared by live play and replay."""

    def __init__(self, config: ConfigReader):
        self._score_calculator = ScoreCalculator(config)
        self.jinx_share_ratio = float(config.get("JBOT_JINX_SHARE_RATIO", "0.25"))
        self.jinx_streak_cost = int(config.get("JBOT_JINX_STREAK_COST", "2") or "2")
        self.jinx_whiff_refund = int(config.get("JBOT_JINX_WHIFF_REFUND", "1") or "1")
        self.insure_streak_cost = int(config.get("JBOT_INSURE_STREAK_COST", "1") or "1")
        self.insure_jinx_mitigation = min(
            1.0,
            max(0.0, float(config.get("JBOT_INSURE_JINX_MITIGATION", "0.5") or "0.5")),
        )
        self.insure_unattacked_bonus = int(
            config.get("JBOT_INSURE_UNATTACKED_BONUS", "15") or "15"
        )
        # Per-rest increment: top is paid at 1st place, bottom at last place. Equal
        # values (the default when BOTTOM is unset) mean no rank scaling.
        self.rest_multiplier = float(config.get("JBOT_REST_MULTIPLIER", "0.2") or "0.2")
        self.rest_multiplier_bottom = float(
            config.get("JBOT_REST_MULTIPLIER_BOTTOM", str(self.rest_multiplier))
            or self.rest_multiplier
        )
        # Mystery Box bank & item effects
        self.item_bank_capacity = int(config.get("JBOT_ITEM_BANK_CAPACITY", "2") or "2")
        self.freebie_bonus = int(config.get("JBOT_FREEBIE_BONUS", "10") or "10")
        self.shield_unattacked_bonus = int(
            config.get("JBOT_SHIELD_UNATTACKED_BONUS", "10") or "10"
        )
        self.pickpocket_ratio = float(
            config.get("JBOT_PICKPOCKET_RATIO", "0.20") or "0.20"
        )
        self.steal_ratio = float(config.get("JBOT_STEAL_RATIO", "0.25") or "0.25")
        self.heist_ratio = float(config.get("JBOT_HEIST_RATIO", "0.30") or "0.30")
        self.boost_multiplier = float(
            config.get("JBOT_BOOST_MULTIPLIER", "0.25") or "0.25"
        )
        self.superboost_multiplier = float(
            config.get("JBOT_SUPERBOOST_MULTIPLIER", "0.35") or "0.35"
        )
        self.item_weights_front = self._parse_weights_csv(
            config.get("JBOT_ITEM_WEIGHTS_FRONT_CSV"), DEFAULT_ITEM_WEIGHTS_FRONT
        )
        self.item_weights_mid = self._parse_weights_csv(
            config.get("JBOT_ITEM_WEIGHTS_MID_CSV"), DEFAULT_ITEM_WEIGHTS_MID
        )
        self.item_weights_back = self._parse_weights_csv(
            config.get("JBOT_ITEM_WEIGHTS_BACK_CSV"), DEFAULT_ITEM_WEIGHTS_BACK
        )

    @staticmethod
    def _parse_weights_csv(
        raw: str | None, default: tuple[float, ...]
    ) -> tuple[float, ...]:
        """Parse a 7-item drop-weight CSV, falling back to `default` if invalid."""
        if not raw:
            return default
        try:
            values = tuple(float(part.strip()) for part in str(raw).split(","))
        except ValueError:
            return default
        if len(values) != len(MYSTERY_BOX_ITEMS) or any(v < 0 for v in values):
            return default
        return values

    def reduce_guess(
        self,
        daily_state: Mapping[str, DailyPlayerState],
        player_id: str,
        is_correct: bool,
        points_earned: int = 0,
        bonuses: dict[str, int] | None = None,
        pending_rest_multiplier: float = 0.0,
        submitted_guess_count: int | None = None,
        allow_resting_correction: bool = False,
    ) -> ReducerResult:
        """Return the next state and effects for a submitted guess."""
        draft = _DraftState(daily_state)
        normalized_player_id = str(player_id)
        state = draft.writable(normalized_player_id)
        if submitted_guess_count is None:
            state.guesses_count += 1
        else:
            state.guesses_count = submitted_guess_count

        if state.is_correct or (state.is_resting and not allow_resting_correction):
            return ReducerResult(draft.states, GuessTransition(points_earned=0))

        if allow_resting_correction:
            state.is_resting = False

        transition = self._reduce_eligible_guess(
            draft,
            normalized_player_id,
            is_correct,
            points_earned,
            bonuses,
            pending_rest_multiplier,
        )
        return ReducerResult(draft.states, transition)

    def _reduce_eligible_guess(
        self,
        draft: _DraftState,
        player_id: str,
        is_correct: bool,
        points_earned: int,
        bonuses: dict[str, int] | None,
        pending_rest_multiplier: float,
    ) -> GuessTransition:
        """Apply the complete native reducer transition for an eligible guess."""
        state = draft.writable(player_id)

        if not is_correct:
            return GuessTransition(
                points_earned=0,
                jinx_attacker_id=state.jinxed_by,
                attack_attacker_id=state.incoming_attack_from,
                attack_type=state.incoming_attack_type,
            )

        prior_freebie = state.bonuses.get("freebie", 0)
        state.is_correct = True
        state.ordinary_points = points_earned
        state.score_earned += points_earned
        state.bonuses = dict(bonuses) if bonuses is not None else {}
        if prior_freebie > 0:
            state.bonuses["freebie"] = prior_freebie
        state.streak_delta += 1

        rest_bonus = 0
        consume_pending_rest_multiplier = (
            pending_rest_multiplier > 0.0 and state.ordinary_points > 0
        )
        if consume_pending_rest_multiplier:
            rest_bonus = round(state.ordinary_points * pending_rest_multiplier)
            if rest_bonus > 0:
                state.score_earned += rest_bonus
                state.bonuses["rest"] = rest_bonus

        freebie_bonus = self._credit_pending_freebies(state)

        item_boost_bonus = 0
        if state.item_multiplier > 0.0 and state.ordinary_points > 0:
            item_boost_bonus = round(state.ordinary_points * state.item_multiplier)
            if item_boost_bonus > 0:
                state.score_earned += item_boost_bonus
                state.bonuses["item_boost"] = item_boost_bonus

        attack_attacker_id = state.incoming_attack_from
        attack_type = state.incoming_attack_type
        attack_transfer, attack_deflected, attack_pierced_shield = self._resolve_attack(
            draft, player_id
        )

        jinx_attacker_id = state.jinxed_by
        jinx_transfer = self._resolve_jinx(draft, player_id)

        return GuessTransition(
            points_earned=(
                points_earned
                + rest_bonus
                + freebie_bonus
                + item_boost_bonus
                - jinx_transfer
                - attack_transfer
            ),
            rest_bonus=rest_bonus,
            consume_pending_rest_multiplier=consume_pending_rest_multiplier,
            jinx_attacker_id=jinx_attacker_id,
            jinx_transfer=jinx_transfer,
            freebie_bonus=freebie_bonus,
            item_boost_bonus=item_boost_bonus,
            attack_attacker_id=attack_attacker_id,
            attack_type=attack_type,
            attack_transfer=attack_transfer,
            attack_deflected=attack_deflected,
            attack_pierced_shield=attack_pierced_shield,
        )

    def _attack_ratio(self, attack_type: str) -> float:
        if attack_type == "pickpocket":
            return self.pickpocket_ratio
        if attack_type == "steal":
            return self.steal_ratio
        if attack_type == "heist":
            return self.heist_ratio
        return 0.0

    def _resolve_attack(
        self, draft: _DraftState, target_id: str
    ) -> tuple[int, bool, bool]:
        """Resolve an incoming Mystery Box attack on a solved target.

        Returns (transfer, deflected, pierced_shield).
        """
        target_state = draft.writable(target_id)
        attacker_id = target_state.incoming_attack_from
        attack_type = target_state.incoming_attack_type
        if not attacker_id or not attack_type:
            return 0, False, False

        if attack_type in {"pickpocket", "steal"} and target_state.shield_tier >= 1:
            return 0, True, False
        if attack_type == "heist" and target_state.shield_tier >= 2:
            return 0, True, False

        pierced_shield = attack_type == "heist" and target_state.shield_tier == 1
        ratio = self._attack_ratio(attack_type)
        transfer = max(0, int(target_state.ordinary_points * ratio))
        if transfer > 0:
            attacker_state = draft.writable(attacker_id)
            target_state.score_earned -= transfer
            attacker_state.score_earned += transfer
            attacker_state.score_stolen += transfer
        return transfer, False, pierced_shield

    def _resolve_jinx(self, draft: _DraftState, target_id: str) -> int:
        target_state = draft.writable(target_id)
        attacker_id = target_state.jinxed_by
        if not attacker_id:
            return 0

        attacker_state = draft.writable(attacker_id)
        share = self._jinx_share(target_state)
        if share > 0:
            target_state.score_earned -= share
            attacker_state.score_earned += share
            attacker_state.score_stolen += share
        return share

    @property
    def insured_jinx_share_ratio(self) -> float:
        """Jinx share ratio against an insured target."""
        return self.jinx_share_ratio * (1.0 - self.insure_jinx_mitigation)

    def _jinx_share(self, target_state: DailyPlayerState) -> int:
        """Points a jinx takes from the target.

        The rest-multiplier bonus is immune, and insurance reduces the share.
        """
        earned_only = target_state.score_earned - target_state.score_stolen
        eligible = earned_only - target_state.bonuses.get("rest", 0)
        ratio = (
            self.insured_jinx_share_ratio
            if target_state.is_insured
            else self.jinx_share_ratio
        )
        return max(0, int(eligible * ratio))

    def rest_increment(self, rank_fraction: float = 0.0) -> float:
        """Multiplier a single rest adds; rank_fraction is 0.0 (1st) to 1.0 (last)."""
        fraction = min(1.0, max(0.0, rank_fraction))
        return self.rest_multiplier + (
            (self.rest_multiplier_bottom - self.rest_multiplier) * fraction
        )

    def reduce_powerup(
        self,
        daily_state: Mapping[str, DailyPlayerState],
        event: PowerUpEvent,
        initial_streak: int = 0,
        rest_rank_fraction: float = 0.0,
    ) -> ReducerResult:
        """Return the next state and effects for a power-up event."""
        draft = _DraftState(daily_state)
        user_id = str(event.user_id)
        target_id = (
            str(event.target_user_id) if event.target_user_id is not None else None
        )

        ptype = event.powerup_type

        if ptype in DERIVED_EVENT_TYPES or ptype.startswith(
            ("discard:", "item_grant:")
        ):
            return ReducerResult(draft.states, PowerUpTransition())

        # "jinx_late" retained so historical DB rows still replay identically to "jinx"
        if (
            ptype in {"jinx", "jinx_late", "jinx_preload"}
            and target_id
            and self._is_retaliation_blocked(draft, user_id, target_id)
        ):
            return ReducerResult(
                draft.states,
                PowerUpTransition(rejection_reason="retaliation_blocked"),
            )

        if ptype == "rest":
            state = self._get_state(draft, user_id)
            if state.is_correct:
                return ReducerResult(
                    draft.states,
                    PowerUpTransition(rejection_reason="already_answered"),
                )
            state.is_resting = True
            whiffed_jinx_id = state.jinxed_by
            state.jinxed_by = None
            whiffed_attack_from = state.incoming_attack_from
            whiffed_attack_type = state.incoming_attack_type
            state.incoming_attack_from = None
            state.incoming_attack_type = None
            freebie_delta = self._credit_pending_freebies(state)
            return ReducerResult(
                draft.states,
                PowerUpTransition(
                    pending_rest_multiplier_increment=self.rest_increment(
                        rest_rank_fraction
                    ),
                    whiffed_jinx_id=whiffed_jinx_id,
                    self_score_delta=freebie_delta,
                    whiffed_attack_from=whiffed_attack_from,
                    whiffed_attack_type=whiffed_attack_type,
                ),
            )

        if ptype == "freebie":
            state = self._get_state(draft, user_id)
            state.freebie_count += 1
            return ReducerResult(draft.states, PowerUpTransition())

        if ptype == "shield":
            state = self._get_state(draft, user_id)
            if state.is_resting:
                return ReducerResult(
                    draft.states,
                    PowerUpTransition(rejection_reason="already_resting"),
                )
            if self.is_shield_fraud(draft.states, user_id):
                return ReducerResult(
                    draft.states,
                    PowerUpTransition(rejection_reason="shield_fraud"),
                )
            if state.shield_tier >= 1:
                return ReducerResult(
                    draft.states,
                    PowerUpTransition(rejection_reason="already_protected"),
                )
            state.shield_tier = 1
            return ReducerResult(draft.states, PowerUpTransition())

        if ptype == "boost":
            state = self._get_state(draft, user_id)
            if state.is_resting:
                return ReducerResult(
                    draft.states,
                    PowerUpTransition(rejection_reason="already_resting"),
                )
            state.item_multiplier = round(
                state.item_multiplier + self.boost_multiplier, 10
            )
            delta = self._recalculate_item_boost(state)
            return ReducerResult(
                draft.states,
                PowerUpTransition(self_score_delta=delta),
            )

        if ptype == "superboost":
            state = self._get_state(draft, user_id)
            if state.is_resting:
                return ReducerResult(
                    draft.states,
                    PowerUpTransition(rejection_reason="already_resting"),
                )
            attack_already_landed = (
                state.is_correct and state.incoming_attack_from is not None
            )
            if not attack_already_landed:
                state.shield_tier = 2
            state.item_multiplier = round(
                state.item_multiplier + self.superboost_multiplier, 10
            )
            delta = self._recalculate_item_boost(state)
            return ReducerResult(
                draft.states,
                PowerUpTransition(self_score_delta=delta),
            )

        if ptype in ATTACK_ITEMS:
            if not target_id or target_id == user_id:
                return ReducerResult(
                    draft.states,
                    PowerUpTransition(rejection_reason="invalid_target"),
                )
            target_state = self._get_state(draft, target_id)
            if target_state.is_resting:
                return ReducerResult(
                    draft.states,
                    PowerUpTransition(rejection_reason="target_resting"),
                )
            if target_state.incoming_attack_from is not None:
                return ReducerResult(
                    draft.states,
                    PowerUpTransition(rejection_reason="target_already_attacked"),
                )
            attacker_state = self._get_state(draft, user_id)
            attacker_state.outgoing_targets.append(target_id)
            target_state.incoming_attack_from = user_id
            target_state.incoming_attack_type = ptype

            if not target_state.is_correct:
                return ReducerResult(
                    draft.states,
                    PowerUpTransition(attack_target_id=target_id, attack_type=ptype),
                )

            transfer, deflected, pierced = self._resolve_attack(draft, target_id)
            return ReducerResult(
                draft.states,
                PowerUpTransition(
                    attack_target_id=target_id,
                    attack_type=ptype,
                    attack_transfer=transfer,
                    attack_deflected=deflected,
                    attack_pierced_shield=pierced,
                ),
            )

        if ptype in INSURE_TYPES:
            state = self._get_state(draft, user_id)
            if state.attacked_by and state.is_correct:
                return ReducerResult(
                    draft.states,
                    PowerUpTransition(rejection_reason="insurance_fraud"),
                )
            if state.is_resting:
                return ReducerResult(
                    draft.states,
                    PowerUpTransition(rejection_reason="already_resting"),
                )
            deducted, bonus_delta = self._charge_streak_cost(
                draft, user_id, initial_streak, self.insure_streak_cost
            )
            state.is_insured = True
            return ReducerResult(
                draft.states,
                PowerUpTransition(
                    streak_deducted=deducted,
                    insure_bonus_delta=bonus_delta,
                ),
            )

        if event.powerup_type in {"jinx", "jinx_late", "jinx_preload"} and target_id:
            deducted, bonus_delta = self._charge_streak_cost(
                draft, user_id, initial_streak, self.jinx_streak_cost
            )
            transfer = self._apply_jinx(draft, user_id, target_id)
            return ReducerResult(
                draft.states,
                PowerUpTransition(
                    streak_deducted=deducted,
                    jinx_transfer=transfer,
                    jinx_bonus_delta=bonus_delta,
                ),
            )

        return ReducerResult(draft.states, PowerUpTransition())

    def reduce_end_of_day(
        self,
        daily_state: Mapping[str, DailyPlayerState],
        initial_player_states: Mapping[str, object],
        prev_streak_keepers: set[str] | None = None,
        apply_streak_resets: bool = True,
        apply_crowd_wisdom: bool = True,
        apply_insure_bonus: bool = True,
        already_awarded_crowd_wisdom: set[str] | None = None,
        already_awarded_insure: set[str] | None = None,
        apply_shield_bonus: bool = True,
        already_awarded_shield: set[str] | None = None,
        apply_freebie_bonus: bool = True,
        already_awarded_freebie: set[str] | None = None,
    ) -> ReducerResult:
        """Settle streaks, shield/insurance payouts, and Crowd Wisdom deterministically."""
        next_state = deepcopy(dict(daily_state))
        previous_keepers = prev_streak_keepers or set()
        transition = EndOfDayTransition()

        if apply_streak_resets:
            for user_id, player in initial_player_states.items():
                state = next_state.get(user_id)
                is_correct = state is not None and state.is_correct
                is_resting = state is not None and state.is_resting
                if (
                    not is_correct
                    and not is_resting
                    and user_id not in previous_keepers
                    and player.answer_streak > 0
                ):
                    state = next_state.setdefault(user_id, DailyPlayerState())
                    state.streak_delta = -player.answer_streak
                    transition.streak_resets[user_id] = player.answer_streak

            # A jinx on someone who did not solve (missed or rested) refunds part of
            # the attacker's cost, unless the attacker's streak was reset anyway.
            for user_id, state in next_state.items():
                if not state.jinx_target or user_id in transition.streak_resets:
                    continue
                target_state = next_state.get(state.jinx_target)
                if target_state is not None and target_state.is_correct:
                    continue
                if self.jinx_whiff_refund > 0:
                    state.streak_delta += self.jinx_whiff_refund
                    transition.jinx_refunds[user_id] = self.jinx_whiff_refund

        # Legacy insure unattacked payout (removed in Phase 2).
        if apply_insure_bonus and self.insure_unattacked_bonus > 0:
            awarded_insure = already_awarded_insure or set()
            for user_id, state in next_state.items():
                if (
                    state.is_insured
                    and state.is_correct
                    and not state.attacked_by
                    and user_id not in awarded_insure
                    and "insure" not in state.bonuses
                ):
                    state.score_earned += self.insure_unattacked_bonus
                    state.bonuses["insure"] = self.insure_unattacked_bonus
                    transition.insure_bonuses[user_id] = self.insure_unattacked_bonus

        # Unattacked Shield EOD payout (Tier 1 only; Superboost upgrades to Tier 2).
        if apply_shield_bonus and self.shield_unattacked_bonus > 0:
            awarded_shield = already_awarded_shield or set()
            for user_id, state in next_state.items():
                if (
                    state.shield_tier == 1
                    and state.is_correct
                    and state.incoming_attack_from is None
                    and user_id not in awarded_shield
                    and "shield" not in state.bonuses
                ):
                    state.score_earned += self.shield_unattacked_bonus
                    state.bonuses["shield"] = self.shield_unattacked_bonus
                    transition.shield_bonuses[user_id] = self.shield_unattacked_bonus

        # Deferred Freebie EOD payout (for Freebies not bundled into Solve/Rest).
        if apply_freebie_bonus and self.freebie_bonus > 0:
            awarded_freebie = already_awarded_freebie or set()
            for user_id, state in next_state.items():
                if state.freebie_count <= 0 or user_id in awarded_freebie:
                    continue
                uncredited = self._credit_pending_freebies(state)
                if uncredited > 0:
                    transition.freebie_bonuses[user_id] = uncredited

        if apply_crowd_wisdom:
            correct_solvers, active_participants = self._count_active_players(
                next_state
            )
            transition.correct_solvers = correct_solvers
            transition.active_participants = active_participants
            if active_participants > 0:
                multiplier = self._score_calculator.get_crowd_wisdom_multiplier(
                    correct_solvers, active_participants
                )
                transition.crowd_wisdom_multiplier = multiplier
                awarded = already_awarded_crowd_wisdom or set()
                if multiplier > 0:
                    for user_id, state in next_state.items():
                        if (
                            not state.is_correct
                            or user_id in awarded
                            or "crowd_wisdom" in state.bonuses
                        ):
                            continue
                        bonus = self._score_calculator.calculate_crowd_wisdom_bonus(
                            state.ordinary_points,
                            correct_solvers,
                            active_participants,
                            multiplier=multiplier,
                        )
                        if bonus > 0:
                            state.score_earned += bonus
                            state.bonuses["crowd_wisdom"] = bonus
                            transition.crowd_wisdom_bonuses[user_id] = bonus

        return ReducerResult(next_state, transition)

    def settle_mystery_boxes(
        self,
        item_banks: Mapping[str, Sequence[str]],
        daily_state: Mapping[str, DailyPlayerState],
        streak_resets: AbstractSet[str] | Mapping[str, int] = (),
        standings_scores: Mapping[str, int] | None = None,
        already_granted: AbstractSet[str] | Mapping[str, str] = (),
        rng=None,
    ) -> MysteryBoxSettlement:
        """Run the deterministic 3-step 8:00 PM Mystery Box bank settlement.

        Step 1: Clear broken-streak (💔) banks to [].
        Step 2: Slide full (>= capacity) participant queues off the front.
        Step 3: Roll 1 Mystery Box per active participant bottom-up, enforcing
                at most 1 'heist' across all banks.
        """
        banks: dict[str, list[str]] = {
            str(pid): list(bank) for pid, bank in item_banks.items()
        }
        if standings_scores is not None:
            for pid in standings_scores:
                banks.setdefault(str(pid), [])

        reset_ids = {str(uid) for uid in streak_resets}
        skip_ids = {str(uid) for uid in already_granted}
        cleared_banks: list[str] = []
        rotated_out: dict[str, str] = {}
        granted_items: dict[str, str] = {}

        # Step 1: Clear broken-streak banks (preventing dormant accounts holding Heist).
        for pid in sorted(reset_ids):
            if pid in skip_ids:
                continue
            if banks.get(pid):
                cleared_banks.append(pid)
            banks[pid] = []

        # Determine active participants eligible for tonight's roll.
        eligible_universe = (
            {str(pid) for pid in standings_scores}
            if standings_scores is not None
            else None
        )
        participants = [
            str(pid)
            for pid, st in daily_state.items()
            if str(pid) not in skip_ids
            and (eligible_universe is None or str(pid) in eligible_universe)
            and (st.is_correct or st.is_resting or st.guesses_count > 0)
        ]

        if self.item_bank_capacity <= 0:
            return MysteryBoxSettlement(
                item_banks=banks,
                cleared_banks=cleared_banks,
                rotated_out=rotated_out,
                granted_items=granted_items,
            )

        # Step 2: Slide 2/2 participant queues before rolling (frees Slot-1 Heist).
        for pid in sorted(participants):
            bank = banks.setdefault(pid, [])
            while len(bank) >= self.item_bank_capacity:
                rotated_out[pid] = bank.pop(0)

        # Step 3: Roll Mystery Boxes bottom-up with global 1-in-circulation Heist cap.
        scores_map = (
            {str(pid): score for pid, score in standings_scores.items()}
            if standings_scores is not None
            else {pid: 0 for pid in banks}
        )
        rank_fractions = self.compute_rank_fractions(scores_map)
        bottom_up_participants = sorted(
            participants, key=lambda pid: (scores_map.get(pid, 0), pid)
        )
        heist_idx = MYSTERY_BOX_ITEMS.index("heist")
        heist_in_circulation = any("heist" in b for b in banks.values())
        chooser = rng if rng is not None else random

        for pid in bottom_up_participants:
            r = rank_fractions.get(pid, 0.0)
            if r <= 0.25:
                weights = list(self.item_weights_front)
            elif r < 0.70:
                weights = list(self.item_weights_mid)
            else:
                weights = list(self.item_weights_back)

            if heist_in_circulation:
                weights[heist_idx] = 0.0

            if sum(weights) <= 0:
                continue

            item = chooser.choices(MYSTERY_BOX_ITEMS, weights=weights, k=1)[0]
            banks.setdefault(pid, []).append(item)
            granted_items[pid] = item
            if item == "heist":
                heist_in_circulation = True

        return MysteryBoxSettlement(
            item_banks=banks,
            cleared_banks=cleared_banks,
            rotated_out=rotated_out,
            granted_items=granted_items,
        )

    @staticmethod
    def compute_rank_fractions(scores: Mapping[str, int]) -> dict[str, float]:
        """Map each player to 0.0 (1st) .. 1.0 (last); ties share the better rank."""
        if len(scores) <= 1:
            return {str(pid): 0.0 for pid in scores}
        descending = sorted(scores.values(), reverse=True)
        first_index: dict[int, int] = {}
        for index, score in enumerate(descending):
            first_index.setdefault(score, index)
        denom = len(scores) - 1
        return {str(pid): first_index[score] / denom for pid, score in scores.items()}

    @staticmethod
    def _count_active_players(
        daily_state: Mapping[str, DailyPlayerState],
    ) -> tuple[int, int]:
        correct_solvers = sum(state.is_correct for state in daily_state.values())
        active_participants = sum(
            state.is_correct or state.is_resting or state.guesses_count > 0
            for state in daily_state.values()
        )
        return correct_solvers, active_participants

    def is_retaliation_blocked(
        self,
        daily_state: Mapping[str, DailyPlayerState],
        attacker_id: str,
        target_id: str,
    ) -> bool:
        """Return whether the target has already attacked the attacker today."""
        state = daily_state.get(str(attacker_id))
        return state is not None and str(target_id) in state.attacked_by

    def is_insurance_fraud(
        self,
        daily_state: Mapping[str, DailyPlayerState],
        player_id: str,
    ) -> bool:
        """Return whether a jinx has already publicly landed on the player today."""
        state = daily_state.get(str(player_id))
        return state is not None and bool(state.attacked_by) and state.is_correct

    def is_shield_fraud(
        self,
        daily_state: Mapping[str, DailyPlayerState],
        player_id: str,
    ) -> bool:
        """Return whether an attack has already publicly landed on the player today."""
        state = daily_state.get(str(player_id))
        return (
            state is not None
            and state.is_correct
            and state.incoming_attack_from is not None
        )

    @staticmethod
    def eligible_attack_targets(
        daily_state: Mapping[str, DailyPlayerState],
        attacker_id: str,
        candidate_ids: Iterable[str],
    ) -> list[str]:
        """Return non-self, non-resting, untargeted candidate player IDs."""
        attacker_key = str(attacker_id)
        eligible: list[str] = []
        for raw_pid in candidate_ids:
            pid = str(raw_pid)
            if pid == attacker_key:
                continue
            st = daily_state.get(pid)
            if st is not None and (
                st.is_resting or st.incoming_attack_from is not None
            ):
                continue
            eligible.append(pid)
        return eligible

    def resolve_heist_target(
        self,
        daily_state: Mapping[str, DailyPlayerState],
        attacker_id: str,
        players: Mapping[str, object],
        scores: Mapping[str, int] | None = None,
    ) -> str | None:
        """Auto-lock Heist onto the highest-ranked eligible rival."""
        eligible = self.eligible_attack_targets(
            daily_state, attacker_id, players.keys()
        )
        if not eligible:
            return None
        return min(
            eligible,
            key=lambda pid: (
                -(
                    scores[pid]
                    if scores is not None and pid in scores
                    else players[pid].score
                ),
                -getattr(players[pid], "answer_streak", 0),
                pid,
            ),
        )

    def pick_pickpocket_target(
        self,
        daily_state: Mapping[str, DailyPlayerState],
        attacker_id: str,
        candidate_ids: Iterable[str],
        active_ids: AbstractSet[str] | None = None,
        rng=None,
    ) -> str | None:
        """Choose a random eligible rival, preferring active/acted-today players."""
        eligible = self.eligible_attack_targets(daily_state, attacker_id, candidate_ids)
        if not eligible:
            return None
        acted_today = {
            str(pid)
            for pid, st in daily_state.items()
            if st.is_correct
            or st.is_resting
            or st.guesses_count > 0
            or st.freebie_count > 0
            or st.item_multiplier > 0
            or st.shield_tier > 0
            or bool(st.outgoing_targets)
        }
        active_set = (
            {str(pid) for pid in active_ids} if active_ids is not None else set()
        )
        active_pool = [
            pid for pid in eligible if pid in active_set or pid in acted_today
        ]
        pool = active_pool if active_pool else eligible
        chooser = rng if rng is not None else random
        return chooser.choice(pool)

    def _credit_pending_freebies(self, state: DailyPlayerState) -> int:
        """Credit any uncredited Freebie bonuses and return the delta applied."""
        if state.freebie_count <= 0 or self.freebie_bonus <= 0:
            return 0
        expected_total = state.freebie_count * self.freebie_bonus
        already_credited = state.bonuses.get("freebie", 0)
        uncredited = max(0, expected_total - already_credited)
        if uncredited > 0:
            state.score_earned += uncredited
            state.bonuses["freebie"] = expected_total
        return uncredited

    @staticmethod
    def _recalculate_item_boost(state: DailyPlayerState) -> int:
        """Recompute total item-multiplier bonus on ordinary_points and return delta."""
        if not state.is_correct or state.ordinary_points <= 0:
            return 0
        old_bonus = state.bonuses.get("item_boost", 0)
        new_bonus = round(state.ordinary_points * state.item_multiplier)
        delta = new_bonus - old_bonus
        if delta != 0:
            state.score_earned += delta
        if new_bonus > 0:
            state.bonuses["item_boost"] = new_bonus
        return delta

    @staticmethod
    def _get_state(draft: _DraftState, player_id: str) -> DailyPlayerState:
        return draft.writable(player_id)

    def _is_retaliation_blocked(
        self,
        draft: _DraftState,
        attacker_id: str,
        target_id: str,
    ) -> bool:
        attacker_state = self._get_state(draft, attacker_id)
        return target_id in attacker_state.attacked_by

    def _apply_jinx(
        self,
        draft: _DraftState,
        attacker_id: str,
        target_id: str,
    ) -> int:
        """Link attacker to target; transfer immediately if the target already solved."""
        attacker_state = self._get_state(draft, attacker_id)
        target_state = self._get_state(draft, target_id)
        attacker_state.jinx_target = target_id
        target_state.jinxed_by = attacker_id
        target_state.attacked_by.add(attacker_id)

        if not target_state.is_correct:
            return 0

        transfer = self._jinx_share(target_state)
        if transfer > 0:
            target_state.score_earned -= transfer
            attacker_state.score_earned += transfer
            attacker_state.score_stolen += transfer
        return transfer

    def _charge_streak_cost(
        self, draft: _DraftState, user_id: str, initial_streak: int, cost: int
    ) -> tuple[int, int]:
        """Deduct a power-up streak cost; return (days deducted, streak bonus delta).

        If the player already answered, their earned streak bonus is recalculated
        for the reduced streak. Otherwise the reduction applies to their later answer.
        """
        state = self._get_state(draft, user_id)
        current_streak = max(0, initial_streak + state.streak_delta)
        new_streak = max(0, current_streak - cost)
        state.streak_delta = new_streak - initial_streak

        bonus_delta = 0
        if state.is_correct and "streak" in state.bonuses:
            bonus_delta = self._recalculate_streak_bonus(state, new_streak)
        return current_streak - new_streak, bonus_delta

    def _recalculate_streak_bonus(
        self, state: DailyPlayerState, new_streak: int
    ) -> int:
        old_bonus = state.bonuses.get("streak", 0)
        new_bonus = self._score_calculator.get_streak_bonus(new_streak)
        delta = new_bonus - old_bonus
        if delta != 0:
            state.score_earned += delta
        if new_bonus > 0:
            state.bonuses["streak"] = new_bonus
        else:
            state.bonuses.pop("streak", None)
        return delta
