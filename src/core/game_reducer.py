"""Copy-on-write game transitions for live play and replay."""

from copy import deepcopy
from dataclasses import dataclass, field
from typing import Mapping

from src.cfg.main import ConfigReader
from src.core.events import PowerUpEvent
from src.core.scoring import ScoreCalculator
from src.core.state import DailyPlayerState

INSURE_TYPES = frozenset({"insure", "insure_preload"})


@dataclass
class GuessTransition:
    """State changes produced by one submitted guess."""

    points_earned: int
    rest_bonus: int = 0
    consume_pending_rest_multiplier: bool = False
    jinx_attacker_id: str | None = None
    jinx_transfer: int = 0
    steal_thief_id: str | None = None
    steal_transfer: int = 0


@dataclass
class PowerUpTransition:
    """State changes produced by one power-up event."""

    rejection_reason: str | None = None
    pending_rest_multiplier_increment: float = 0.0
    whiffed_jinx_id: str | None = None
    whiffed_steal_id: str | None = None
    jinx_transfer: int = 0
    jinx_bonus_delta: int = 0
    insure_bonus_delta: int = 0
    streak_deducted: int = 0
    steal_transfer: int = 0
    steal_bonus_delta: int = 0


@dataclass
class EndOfDayTransition:
    """State changes and settlement effects produced at the end of a day."""

    streak_resets: dict[str, int] = field(default_factory=dict)
    jinx_refunds: dict[str, int] = field(default_factory=dict)
    insure_bonuses: dict[str, int] = field(default_factory=dict)
    crowd_wisdom_bonuses: dict[str, int] = field(default_factory=dict)
    crowd_wisdom_multiplier: float = 0.0
    correct_solvers: int = 0
    active_participants: int = 0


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
        self.steal_streak_cost = int(config.get("JBOT_STEAL_STREAK_COST", "3") or "3")
        self.retro_steal_streak_cost = int(
            config.get("JBOT_RETRO_STEAL_STREAK_COST", "5") or "5"
        )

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
            return GuessTransition(points_earned=0, jinx_attacker_id=state.jinxed_by)

        state.is_correct = True
        state.score_earned += points_earned
        state.bonuses = bonuses if bonuses is not None else {}
        state.streak_delta += 1

        rest_bonus = 0
        consume_pending_rest_multiplier = (
            pending_rest_multiplier > 0.0 and points_earned > 0
        )
        if consume_pending_rest_multiplier:
            rest_bonus = round(points_earned * pending_rest_multiplier)
            if rest_bonus > 0:
                state.score_earned += rest_bonus
                state.bonuses["rest"] = rest_bonus

        jinx_attacker_id = state.jinxed_by
        jinx_transfer = self._resolve_jinx(draft, player_id)
        steal_thief_id = state.steal_attempt_by
        steal_transfer = self._resolve_steal(draft, player_id)

        return GuessTransition(
            points_earned=points_earned + rest_bonus - jinx_transfer - steal_transfer,
            rest_bonus=rest_bonus,
            consume_pending_rest_multiplier=consume_pending_rest_multiplier,
            jinx_attacker_id=jinx_attacker_id,
            jinx_transfer=jinx_transfer,
            steal_thief_id=steal_thief_id,
            steal_transfer=steal_transfer,
        )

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

    def _resolve_steal(self, draft: _DraftState, target_id: str) -> int:
        target_state = draft.writable(target_id)
        thief_id = target_state.steal_attempt_by
        if not thief_id:
            return 0

        stealable = self._score_calculator.pop_stealable_bonuses(target_state.bonuses)
        if stealable <= 0:
            return 0

        thief_state = draft.writable(thief_id)
        stolen = round(stealable * thief_state.steal_ratio)
        if stolen > 0:
            target_state.score_earned -= stolen
            thief_state.score_earned += stolen
            thief_state.score_stolen += stolen
        return stolen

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

        if (
            event.powerup_type
            in {"jinx", "jinx_late", "jinx_preload", "steal", "steal_preload"}
            and target_id
            and self._is_retaliation_blocked(draft, user_id, target_id)
        ):
            return ReducerResult(
                draft.states,
                PowerUpTransition(rejection_reason="retaliation_blocked"),
            )

        if event.powerup_type == "rest":
            state = self._get_state(draft, user_id)
            state.is_resting = True
            whiffed_jinx_id = state.jinxed_by
            whiffed_steal_id = state.steal_attempt_by
            state.jinxed_by = None
            state.steal_attempt_by = None
            return ReducerResult(
                draft.states,
                PowerUpTransition(
                    pending_rest_multiplier_increment=self.rest_increment(
                        rest_rank_fraction
                    ),
                    whiffed_jinx_id=whiffed_jinx_id,
                    whiffed_steal_id=whiffed_steal_id,
                ),
            )

        if event.powerup_type in INSURE_TYPES:
            state = self._get_state(draft, user_id)
            if state.attacked_by:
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

        if event.powerup_type in {"steal", "steal_preload"} and target_id:
            deducted, transfer, bonus_delta = self._apply_steal(
                draft, user_id, target_id, initial_streak
            )
            return ReducerResult(
                draft.states,
                PowerUpTransition(
                    streak_deducted=deducted,
                    steal_transfer=transfer,
                    steal_bonus_delta=bonus_delta,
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
    ) -> ReducerResult:
        """Settle streaks, insurance payouts, and Crowd Wisdom deterministically."""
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

        # Applied before Crowd Wisdom so the unattacked insurance payout is included
        # in Crowd Wisdom multiplication and credited before evening standings/roles.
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
                            state.score_earned,
                            correct_solvers,
                            active_participants,
                            multiplier=multiplier,
                        )
                        if bonus > 0:
                            state.score_earned += bonus
                            state.bonuses["crowd_wisdom"] = bonus
                            transition.crowd_wisdom_bonuses[user_id] = bonus

        return ReducerResult(next_state, transition)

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

    def _apply_steal(
        self,
        draft: _DraftState,
        thief_id: str,
        target_id: str,
        initial_streak: int,
    ) -> tuple[int, int, int]:
        thief_state = self._get_state(draft, thief_id)
        target_state = self._get_state(draft, target_id)
        cost = (
            self.retro_steal_streak_cost
            if target_state.is_correct
            else self.steal_streak_cost
        )

        bonus_delta = 0
        if thief_state.is_correct:
            effective_streak = initial_streak + 1
            streak_deducted = min(cost, effective_streak)
            steal_ratio = min(1.0, effective_streak / cost)
            new_bonus_streak = max(0, effective_streak - cost)
            thief_state.streak_delta = new_bonus_streak - initial_streak
            if "streak" in thief_state.bonuses:
                bonus_delta = self._recalculate_streak_bonus(
                    thief_state, new_bonus_streak
                )
        else:
            if initial_streak == 0:
                return 0, 0, 0
            streak_deducted = min(cost, initial_streak)
            steal_ratio = min(1.0, initial_streak / cost)
            thief_state.streak_delta = -streak_deducted

        thief_state.steal_ratio = steal_ratio
        thief_state.stealing_from = target_id
        target_state.attacked_by.add(thief_id)

        transfer = 0
        if target_state.is_correct:
            stealable = self._score_calculator.pop_stealable_bonuses(
                target_state.bonuses
            )
            transfer = round(stealable * steal_ratio)
            if transfer > 0:
                target_state.score_earned -= transfer
                thief_state.score_earned += transfer
                thief_state.score_stolen += transfer
            target_state.steal_attempt_by = thief_id
        else:
            target_state.steal_attempt_by = thief_id

        return streak_deducted, transfer, bonus_delta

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
