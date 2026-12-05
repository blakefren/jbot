"""
POWERUP mode logic for jbot trivia game.
Implements power-up actions: jinx, insure, and rest (steal is deprecated).
"""

import logging
from copy import deepcopy
from functools import wraps
from src.cfg.main import ConfigReader
from src.core.base_manager import BaseManager, serialize_game_action
from src.core.data_manager import DataManager
from src.core.events import (
    GuessContext,
    PowerUpEvent,
    PowerUpOutcome,
    RestOutcome,
)
from src.core.player_manager import PlayerManager
from src.core.game_reducer import DailyGameReducer
from src.core.state import DailyPlayerState


def _transactional_powerup_action(method):
    @wraps(method)
    def wrapped(self, *args, **kwargs):
        state_snapshot = self.snapshot_transaction_state()
        target_id = None
        if method.__name__ in {"jinx", "steal"}:
            target_id = kwargs.get("target_id")
            if target_id is None and len(args) >= 2:
                target_id = args[1]
        target_was_correct = (
            state_snapshot.get(str(target_id)).is_correct
            if target_id is not None and str(target_id) in state_snapshot
            else False
        )
        try:
            with self.data_manager.transaction():
                result = method(self, *args, **kwargs)
                if method.__name__ in {"jinx", "steal"}:
                    return PowerUpOutcome(str(result), public=target_was_correct)
                if method.__name__ == "rest" and isinstance(result, tuple):
                    return RestOutcome(result[0], result[1])
                return result
        except BaseException:
            self.restore_transaction_state(state_snapshot)
            raise

    return wrapped


class PowerUpError(Exception):
    """Exception raised for errors in power-up usage."""

    def __init__(self, message):
        self.message = message
        super().__init__(self.message)


COMBAT_USED_MESSAGE = "You have already used a combat power-up (jinx or insure) today."
OVERLOAD_QUEUED_MESSAGE = "You already have a powerup queued for tomorrow."
RESTING_INSURE_MESSAGE = (
    "You are resting today — resting players can't be jinxed or earn the "
    "insurance bonus!"
)
INSURANCE_FRAUD_MESSAGE = (
    "🚨 Insurance fraud! You can't buy insurance after you've already been "
    "jinxed. Nice try."
)


class PowerUpManager(BaseManager):
    """
    Manages power-up actions for jbot trivia game, including jinx, steal, and rest.
    """

    def __init__(
        self,
        player_manager: PlayerManager,
        data_manager: DataManager,
        config: ConfigReader = None,
    ):
        """
        Initialize the PowerUpManager.
        Args:
            player_manager (PlayerManager): The player manager instance.
            data_manager (DataManager): The data manager instance.
            config (ConfigReader): Optional config instance; creates one if not provided.
        """
        self.player_manager = player_manager
        self.data_manager = data_manager
        _config = config or ConfigReader()
        self.config = _config
        self.reducer = DailyGameReducer(_config)
        # Config-driven constants
        self.emoji_jinxed = _config.get("JBOT_EMOJI_JINXED", "🥶")
        self.emoji_insured = _config.get("JBOT_EMOJI_INSURED", "🛡️")
        self.emoji_silenced = _config.get("JBOT_EMOJI_SILENCED", "🤐")
        self.emoji_stolen_from = _config.get("JBOT_EMOJI_STOLEN_FROM", "💸")
        self.emoji_stealing = _config.get("JBOT_EMOJI_STEALING", "💰")
        self.emoji_rest = _config.get("JBOT_EMOJI_REST", "😴")
        self.emoji_rest_wakeup = _config.get("JBOT_EMOJI_REST_WAKEUP", "⏰")
        self.emoji_streak = _config.get("JBOT_EMOJI_STREAK", "🔥")
        self.rest_multiplier = self.reducer.rest_multiplier
        self.jinx_share_ratio = self.reducer.jinx_share_ratio
        # Transient state for the day
        self.daily_state: dict[str, DailyPlayerState] = {}

    def _get_daily_state(self, player_id: str) -> DailyPlayerState:
        if player_id not in self.daily_state:
            self.daily_state[player_id] = DailyPlayerState()
        return self.daily_state[player_id]

    def _has_answered_today(self, player_id: str) -> bool:
        """Return whether reducer state or persisted history says the player answered."""
        state = self._get_daily_state(player_id)
        if state.is_correct:
            return True
        return (
            self.data_manager.get_last_correct_guess_date(player_id)
            == self.data_manager.get_today()
        )

    def reset_daily_state(self):
        """
        Reset the transient daily state for all players.
        Called at the end of the game day.
        """
        self.daily_state.clear()
        logging.info("PowerUpManager daily state reset.")

    @serialize_game_action
    @_transactional_powerup_action
    def rollback_to_snapshot(self, old_question_id: int):
        """
        Rolls back DB-persisted state to the snapshot for old_question_id, then
        clears the in-memory daily state.

        Called by GameRunner._setup_new_question when force_new=True so that
        skipping a question leaves players in their pre-question state (scores,
        streaks, season stats all restored) and overnight preloads are re-queued
        for the replacement question.

        Args:
            old_question_id: The daily_question_id of the question being replaced.
        """
        self.data_manager.rollback_question_day(old_question_id)
        self.reset_daily_state()
        logging.info(
            "PowerUpManager: rolled back to snapshot for question_id=%d",
            old_question_id,
        )

    def restore_daily_state(self, player_id: str, simulated_state: DailyPlayerState):
        """
        Restores the daily state for a player from the simulator.
        """
        # If simulated_state is already the class (which it should be now), just assign it
        if isinstance(simulated_state, DailyPlayerState):
            self.daily_state[player_id] = simulated_state
        else:
            # Fallback for safety if passed a dict (e.g. from old tests)
            # But we should update tests too.
            pass

    def snapshot_transaction_state(self) -> dict[str, DailyPlayerState]:
        return deepcopy(self.daily_state)

    def restore_transaction_state(self, snapshot: dict[str, DailyPlayerState]) -> None:
        self._adopt_daily_state(snapshot)

    def can_answer(self, player_id: str, hint_sent: bool = False) -> tuple[bool, str]:
        """
        Check if a player is allowed to answer.
        Returns (bool, reason).
        """
        state = self._get_daily_state(player_id)
        if state.is_resting:
            return False, "You are resting today. You cannot submit any guesses."
        return True, ""

    def can_use_attack_powerup(
        self, player_id: str, question_id: int | None = None
    ) -> tuple[bool, str]:
        """
        Check if a player can use their daily combat power-up (jinx or insure).
        Returns (bool, reason).
        """
        state = self._get_daily_state(player_id)
        if state.attack_powerup_used_today:
            return False, COMBAT_USED_MESSAGE
        if question_id is None and self.data_manager.get_pending_powerup(player_id):
            return False, OVERLOAD_QUEUED_MESSAGE
        return True, ""

    def can_insure(
        self, player_id: str, question_id: int | None = None
    ) -> tuple[bool, str]:
        """
        Check if a player can use insure right now (daytime or overnight preload).
        Returns (bool, reason).
        """
        can_use, reason = self.can_use_attack_powerup(player_id, question_id)
        if not can_use:
            return False, reason
        state = self._get_daily_state(player_id)
        if state.attacked_by or (
            question_id is None
            and self.data_manager.get_pending_powerup_for_target(
                player_id, "jinx_preload"
            )
        ):
            return False, INSURANCE_FRAUD_MESSAGE
        if question_id is not None and state.is_resting:
            return False, RESTING_INSURE_MESSAGE
        return True, ""

    def can_rest(self, player_id: str) -> tuple[bool, str]:
        """
        Check if a player can use the rest power-up.
        Returns (bool, reason).
        """
        state = self._get_daily_state(player_id)
        if state.is_resting:
            return False, "You are already resting today."
        if state.is_correct:
            return False, "You have already answered correctly today. You cannot rest."
        return True, ""

    def on_guess(self, ctx: GuessContext) -> list[str]:
        pid = str(ctx.player_id)
        messages = []
        pending_multiplier = 0.0
        if ctx.is_correct and ctx.points_earned > 0:
            pending_multiplier = self.data_manager.get_pending_multiplier(pid)

        result = self.reducer.reduce_guess(
            self.daily_state,
            pid,
            is_correct=ctx.is_correct,
            points_earned=ctx.points_earned,
            bonuses=ctx.bonus_values,
            pending_rest_multiplier=pending_multiplier,
            submitted_guess_count=ctx.guess_number,
        )
        self._adopt_daily_state(result.daily_state)
        transition = result.transition

        if transition.rest_bonus > 0:
            self.player_manager.update_score(pid, transition.rest_bonus)
            multiplier_display = 1.0 + pending_multiplier
            messages.append(
                f"{self.emoji_rest_wakeup} Rest bonus! ×{multiplier_display:.2f} "
                f"(+{transition.rest_bonus})"
            )
            self.data_manager.log_powerup_usage(
                pid, "rest_wakeup", None, ctx.question_id
            )
        if transition.consume_pending_rest_multiplier:
            self.data_manager.clear_pending_multiplier(pid)

        if transition.jinx_transfer > 0:
            self.player_manager.update_score(pid, -transition.jinx_transfer)
            self.player_manager.update_score(
                transition.jinx_attacker_id, transition.jinx_transfer
            )

        if transition.steal_transfer > 0:
            self.player_manager.update_score(pid, -transition.steal_transfer)
            self.player_manager.update_score(
                transition.steal_thief_id, transition.steal_transfer
            )

        if ctx.is_correct:
            ctx.points_earned = transition.points_earned
            msg = self._format_jinx_resolution_message(pid, transition)
            if msg:
                messages.append(msg)
            msg = self._format_steal_resolution_message(pid, transition)
            if msg:
                messages.append(msg)

        return messages

    def _reduce_powerup(
        self,
        event: PowerUpEvent,
        initial_streak: int = 0,
        rest_rank_fraction: float = 0.0,
    ):
        """Apply a copy-on-write power-up reduction and retain its next state."""
        result = self.reducer.reduce_powerup(
            self.daily_state,
            event,
            initial_streak=initial_streak,
            rest_rank_fraction=rest_rank_fraction,
        )
        self._adopt_daily_state(result.daily_state)
        return result.transition

    def _rest_rank_fraction(self, player_id: str) -> float:
        """Return 0.0 (1st) to 1.0 (last) for the player's current standing.

        Uses season scores when a season is active, else all-time scores, like
        RolesGameMode. Ties share the better rank. A player missing from the
        standings (inactive or no season row) is ranked by their own score
        (all-time) or 0 (season).
        """
        scores = None
        absent_score = 0
        if self.config.is_seasons_enabled():
            season = self.data_manager.get_current_season()
            if season:
                season_scores = self.data_manager.get_season_scores(
                    season.season_id, limit=1000
                )
                if season_scores:
                    scores = {str(s.player_id): s.points for s in season_scores}
        if scores is None:
            scores = {
                str(row["id"]): row["score"]
                for row in self.data_manager.get_player_scores()
            }
            player = self.player_manager.get_player(player_id)
            absent_score = player.score if player else 0

        player_id = str(player_id)
        own_score = scores.setdefault(player_id, absent_score)
        if len(scores) <= 1:
            return 0.0
        rank = 1 + sum(1 for score in scores.values() if score > own_score)
        return (rank - 1) / (len(scores) - 1)

    def reduce_end_of_day(
        self,
        initial_player_states: dict[str, object],
        prev_streak_keepers: set[str] | None = None,
        apply_streak_resets: bool = True,
        apply_crowd_wisdom: bool = True,
        apply_insure_bonus: bool = True,
        already_awarded_crowd_wisdom: set[str] | None = None,
        already_awarded_insure: set[str] | None = None,
    ):
        """Apply the shared end-of-day settlement and retain its next state."""
        result = self.reducer.reduce_end_of_day(
            self.daily_state,
            initial_player_states,
            prev_streak_keepers=prev_streak_keepers,
            apply_streak_resets=apply_streak_resets,
            apply_crowd_wisdom=apply_crowd_wisdom,
            apply_insure_bonus=apply_insure_bonus,
            already_awarded_crowd_wisdom=already_awarded_crowd_wisdom,
            already_awarded_insure=already_awarded_insure,
        )
        self._adopt_daily_state(result.daily_state)
        return result.transition

    def _adopt_daily_state(self, next_state: dict[str, DailyPlayerState]) -> None:
        """Adopt a reducer snapshot without invalidating retained player-state references."""
        removed_player_ids = self.daily_state.keys() - next_state.keys()
        for player_id in removed_player_ids:
            del self.daily_state[player_id]

        for player_id, next_player_state in next_state.items():
            current_player_state = self.daily_state.get(player_id)
            if current_player_state is None:
                self.daily_state[player_id] = next_player_state
                continue
            if current_player_state is next_player_state:
                continue
            current_player_state.__dict__.clear()
            current_player_state.__dict__.update(next_player_state.__dict__)

    def _jinx_share_pct(self, target_id: str) -> str:
        """Jinx share against this target as a percentage (insurance halves it)."""
        target_state = self._get_daily_state(target_id)
        ratio = (
            self.reducer.insured_jinx_share_ratio
            if target_state.is_insured
            else self.jinx_share_ratio
        )
        return f"{ratio * 100:g}"

    def _format_jinx_resolution_message(self, player_id: str, transition) -> str:
        """Format the public result of a shared jinx resolution."""
        attacker_id = transition.jinx_attacker_id
        if not attacker_id or transition.jinx_transfer <= 0:
            return ""
        return (
            f"{self.emoji_jinxed} <@{attacker_id}>'s Jinx pays off! "
            f"Siphoned {transition.jinx_transfer} pts "
            f"({self._jinx_share_pct(player_id)}%) from <@{player_id}>."
        )

    def _format_steal_resolution_message(self, player_id: str, transition) -> str:
        """Format the public result of a shared steal resolution."""
        thief_id = transition.steal_thief_id
        if not thief_id:
            return ""
        if transition.steal_transfer == 0:
            return (
                f"{self.emoji_stealing} <@{thief_id}> tried to steal from "
                f"<@{player_id}>, but there was nothing to steal!"
            )
        thief_state = self._get_daily_state(thief_id)
        partial_note = " (partial steal)" if thief_state.steal_ratio < 1.0 else ""
        return (
            f"{self.emoji_stealing} <@{thief_id}> stole "
            f"{transition.steal_transfer} pts from <@{player_id}>!{partial_note}"
        )

    @staticmethod
    def _raise_for_rejected_powerup(transition, target_id: str) -> None:
        """Raise a player-facing error for a rejected shared power-up transition."""
        if transition.rejection_reason == "retaliation_blocked":
            raise PowerUpError(
                f"You can't retaliate against <@{target_id}> today after being attacked!"
            )
        if transition.rejection_reason == "insurance_fraud":
            raise PowerUpError(INSURANCE_FRAUD_MESSAGE)
        if transition.rejection_reason == "already_resting":
            raise PowerUpError(RESTING_INSURE_MESSAGE)

    def _has_pending_overnight_attack(self, attacker_id: str, victim_id: str) -> bool:
        """Return whether attacker_id has an unapplied overnight attack on victim_id."""
        return any(
            row["user_id"] == attacker_id
            and row["target_user_id"] == victim_id
            and row["powerup_type"] in {"jinx_preload", "steal_preload"}
            for row in self.data_manager.get_pending_powerups()
        )

    @serialize_game_action
    @_transactional_powerup_action
    def hydrate_pending_powerups(self, question_id: int):
        """
        Applies overnight pre-loaded powerups to the current day's daily_state.
        Called at the start of a new question day before the question is announced.
        Streak costs for jinx_preload, insure_preload, and steal_preload are
        re-validated and deducted here at hydration; invalid or conflicting
        preload rows are logged and discarded so question setup never aborts.
        """
        if not isinstance(question_id, int) or question_id <= 0:
            logging.warning(
                "hydrate_pending_powerups called with invalid question_id=%r; skipping.",
                question_id,
            )
            return
        pending = self.data_manager.get_pending_powerups()
        for row in pending:
            usage_id = row["id"]
            attacker_id = row["user_id"]
            target_id = row["target_user_id"]
            ptype = row["powerup_type"]

            player = self.player_manager.get_player(attacker_id)
            if not player:
                logging.warning(
                    "[Hydration] Dropping overnight %s for unknown player %s.",
                    ptype,
                    attacker_id,
                )
                self.data_manager.delete_pending_powerup(usage_id)
                continue

            if self._get_daily_state(attacker_id).attack_powerup_used_today:
                logging.warning(
                    "[Hydration] Dropping duplicate overnight %s for %s.",
                    ptype,
                    attacker_id,
                )
                self.data_manager.delete_pending_powerup(usage_id)
                continue

            initial_streak = player.answer_streak

            if ptype == "jinx_preload":
                target = (
                    self.player_manager.get_player(target_id) if target_id else None
                )
                if not target or attacker_id == target_id:
                    logging.warning(
                        "[Hydration] Dropping overnight jinx for %s -> %s: invalid target.",
                        attacker_id,
                        target_id,
                    )
                    self.data_manager.delete_pending_powerup(usage_id)
                    continue
                if self._get_daily_state(target_id).jinxed_by:
                    logging.warning(
                        "[Hydration] Dropping overnight jinx for %s -> %s: target already jinxed.",
                        attacker_id,
                        target_id,
                    )
                    self.data_manager.delete_pending_powerup(usage_id)
                    continue
                if initial_streak < self.reducer.jinx_streak_cost:
                    logging.warning(
                        "[Hydration] Dropping overnight jinx for %s: streak %d < %d.",
                        attacker_id,
                        initial_streak,
                        self.reducer.jinx_streak_cost,
                    )
                    self.data_manager.delete_pending_powerup(usage_id)
                    continue

                transition = self._reduce_powerup(
                    PowerUpEvent(
                        timestamp=None,
                        user_id=attacker_id,
                        powerup_type=ptype,
                        target_user_id=target_id,
                    ),
                    initial_streak=initial_streak,
                )
                if transition.rejection_reason:
                    logging.warning(
                        "[Hydration] Dropping overnight jinx for %s -> %s: %s",
                        attacker_id,
                        target_id,
                        transition.rejection_reason,
                    )
                    self.data_manager.delete_pending_powerup(usage_id)
                    continue
                self.data_manager.promote_pending_powerup(usage_id, question_id)
                if transition.streak_deducted > 0:
                    self.player_manager.set_streak(
                        attacker_id, initial_streak - transition.streak_deducted
                    )
                logging.info(
                    "[Hydration] Overnight jinx applied: %s \u2192 %s (-%d streak)",
                    attacker_id,
                    target_id,
                    transition.streak_deducted,
                )
            elif ptype == "insure_preload":
                if initial_streak < self.reducer.insure_streak_cost:
                    logging.warning(
                        "[Hydration] Dropping overnight insure for %s: streak %d < %d.",
                        attacker_id,
                        initial_streak,
                        self.reducer.insure_streak_cost,
                    )
                    self.data_manager.delete_pending_powerup(usage_id)
                    continue
                transition = self._reduce_powerup(
                    PowerUpEvent(
                        timestamp=None, user_id=attacker_id, powerup_type=ptype
                    ),
                    initial_streak=initial_streak,
                )
                if transition.rejection_reason:
                    logging.warning(
                        "[Hydration] Dropping overnight insure for %s: %s",
                        attacker_id,
                        transition.rejection_reason,
                    )
                    self.data_manager.delete_pending_powerup(usage_id)
                    continue
                self.data_manager.promote_pending_powerup(usage_id, question_id)
                if transition.streak_deducted > 0:
                    self.player_manager.set_streak(
                        attacker_id, initial_streak - transition.streak_deducted
                    )
                logging.info(
                    "[Hydration] Overnight insure applied: %s (-%d streak)",
                    attacker_id,
                    transition.streak_deducted,
                )
            elif ptype == "steal_preload":
                target = (
                    self.player_manager.get_player(target_id) if target_id else None
                )
                if not target or attacker_id == target_id:
                    logging.warning(
                        "[Hydration] Dropping overnight steal for %s -> %s: invalid target.",
                        attacker_id,
                        target_id,
                    )
                    self.data_manager.delete_pending_powerup(usage_id)
                    continue
                if self._get_daily_state(target_id).steal_attempt_by:
                    logging.warning(
                        "[Hydration] Dropping overnight steal for %s -> %s: target already targeted.",
                        attacker_id,
                        target_id,
                    )
                    self.data_manager.delete_pending_powerup(usage_id)
                    continue
                if initial_streak < 1:
                    logging.warning(
                        "[Hydration] Dropping overnight steal for %s: streak %d < 1.",
                        attacker_id,
                        initial_streak,
                    )
                    self.data_manager.delete_pending_powerup(usage_id)
                    continue
                transition = self._reduce_powerup(
                    PowerUpEvent(
                        timestamp=None,
                        user_id=attacker_id,
                        powerup_type=ptype,
                        target_user_id=target_id,
                    ),
                    initial_streak=initial_streak,
                )
                if transition.rejection_reason:
                    logging.warning(
                        "[Hydration] Dropping overnight steal for %s -> %s: %s",
                        attacker_id,
                        target_id,
                        transition.rejection_reason,
                    )
                    self.data_manager.delete_pending_powerup(usage_id)
                    continue
                self.data_manager.promote_pending_powerup(usage_id, question_id)
                streak_deducted = transition.streak_deducted
                if streak_deducted > 0:
                    self.player_manager.set_streak(
                        attacker_id, initial_streak - streak_deducted
                    )
                logging.info(
                    "[Hydration] Overnight steal applied: %s \u2192 %s (-%d streak)",
                    attacker_id,
                    target_id,
                    streak_deducted,
                )

    @serialize_game_action
    @_transactional_powerup_action
    def jinx(self, attacker_id: str, target_id: str, question_id: int = None) -> str:
        """
        Jinx another player: pay streak days to siphon a share of their points.

        The streak cost is persisted immediately for daytime jinxes. An overnight
        pre-load (question_id is None) is queued and its cost is paid at hydration.
        If the target already answered, the share transfers immediately; otherwise
        it transfers when they answer. A jinx on a target who never solves refunds
        part of the cost at end of day.
        """
        attacker = self.player_manager.get_player(attacker_id)
        target = self.player_manager.get_player(target_id)

        if not attacker or not target:
            raise PowerUpError("Invalid player(s).")

        if attacker_id == target_id:
            raise PowerUpError("You cannot target yourself.")

        jinx_cost = self.reducer.jinx_streak_cost
        current_streak = attacker.answer_streak

        def require_streak() -> None:
            if current_streak < jinx_cost:
                raise PowerUpError(
                    f"Jinx costs {jinx_cost} streak days, but your streak is "
                    f"{current_streak}."
                )

        if question_id is None:
            # --- Overnight pre-load path ---
            if self.data_manager.get_pending_powerup(attacker_id):
                raise PowerUpError(OVERLOAD_QUEUED_MESSAGE)
            if self.data_manager.get_pending_powerup_for_target(
                target_id, "jinx_preload"
            ):
                raise PowerUpError(
                    f"<@{target_id}> is already being targeted by a Jinx!"
                )
            if self._has_pending_overnight_attack(target_id, attacker_id):
                raise PowerUpError(
                    f"You can't retaliate against <@{target_id}> today after being attacked!"
                )
            require_streak()

            # Apply preload state immediately for retaliation blocking logic.
            # The streak cost is paid at hydration, not now.
            transition = self._reduce_powerup(
                PowerUpEvent(
                    timestamp=None,
                    user_id=attacker_id,
                    powerup_type="jinx_preload",
                    target_user_id=target_id,
                ),
                initial_streak=current_streak,
            )
            self._raise_for_rejected_powerup(transition, target_id)
            self.data_manager.log_powerup_usage(
                attacker_id, "jinx_preload", target_id, None
            )
            share_pct = int(self.jinx_share_ratio * 100)
            return (
                f"{self.emoji_jinxed} Jinx queued for tomorrow! "
                f"{target.name} won't know until it takes effect. "
                f"You'll pay {jinx_cost} streak days and siphon {share_pct}% "
                f"of their points."
            )

        # --- Daytime path ---
        attacker_state = self._get_daily_state(attacker_id)
        is_late_day = self._has_answered_today(attacker_id)
        if attacker_state.attack_powerup_used_today:
            raise PowerUpError(COMBAT_USED_MESSAGE)

        target_state = self._get_daily_state(target_id)

        if target_state.is_resting:
            raise PowerUpError(
                f"<@{target_id}> is resting today — you can't jinx a resting player!"
            )

        if target_state.jinxed_by:
            raise PowerUpError(f"<@{target_id}> has already been jinxed!")

        require_streak()

        # The reducer expects the pre-answer streak; drop the +1 earned for answering.
        engine_streak = max(0, current_streak - 1) if is_late_day else current_streak

        transition = self._reduce_powerup(
            PowerUpEvent(
                timestamp=None,
                user_id=attacker_id,
                powerup_type="jinx_late" if is_late_day else "jinx",
                target_user_id=target_id,
            ),
            initial_streak=engine_streak,
        )
        self._raise_for_rejected_powerup(transition, target_id)
        self.data_manager.log_powerup_usage(
            attacker_id, "jinx_late" if is_late_day else "jinx", target_id, question_id
        )

        deducted = transition.streak_deducted
        transferred = transition.jinx_transfer
        self.player_manager.set_streak(attacker_id, max(0, current_streak - deducted))
        if transition.jinx_bonus_delta != 0:
            self.player_manager.update_score(attacker_id, transition.jinx_bonus_delta)
        if transferred > 0:
            self.player_manager.update_score(target_id, -transferred)
            self.player_manager.update_score(attacker_id, transferred)

        cost_str = f"Paid {deducted} streak days."
        share_pct = self._jinx_share_pct(target_id)
        if self._get_daily_state(target_id).is_correct:
            if transferred > 0:
                return (
                    f"<@{attacker_id}> {self.emoji_jinxed} <@{target_id}> already "
                    f"answered! Siphoned {transferred} pts ({share_pct}%). {cost_str}"
                )
            return (
                f"<@{attacker_id}> {self.emoji_jinxed} Jinx landed on "
                f"<@{target_id}>, but they had no points to siphon. {cost_str}"
            )

        return (
            f"{self.emoji_jinxed} Jinx set on {target.name}! "
            f"You'll siphon {share_pct}% of their points if they answer. "
            f"{cost_str} Get {self.reducer.jinx_whiff_refund} back if they "
            f"don't solve it."
        )

    @serialize_game_action
    @_transactional_powerup_action
    def insure(self, player_id: str, question_id: int = None) -> str:
        """
        Buy insurance: pay streak days now for protection settled at end of day.

        If jinxed, the jinx's share is reduced (applied when the jinx resolves).
        If never jinxed and the player solves today's question, they earn a flat
        bonus at end of day. Insurance can't be bought once the player has been
        jinxed ("insurance fraud"). An overnight pre-load (question_id is None)
        is queued and its cost is paid at hydration.
        """
        player = self.player_manager.get_player(player_id)
        if not player:
            raise PowerUpError("Invalid player.")

        cost = self.reducer.insure_streak_cost
        current_streak = player.answer_streak
        mitigation_pct = f"{self.reducer.insure_jinx_mitigation * 100:g}"
        bonus = self.reducer.insure_unattacked_bonus
        summary = (
            f"If you're jinxed, the theft is reduced by {mitigation_pct}%. "
            f"If not and you solve today's question, +{bonus} pts at end of day."
        )

        def require_streak() -> None:
            if current_streak < cost:
                raise PowerUpError(
                    f"Insure costs {cost} streak day(s), but your streak is "
                    f"{current_streak}."
                )

        if question_id is None:
            # --- Overnight pre-load path ---
            if self.data_manager.get_pending_powerup(player_id):
                raise PowerUpError("You already have a powerup queued for tomorrow.")
            if self.data_manager.get_pending_powerup_for_target(
                player_id, "jinx_preload"
            ):
                raise PowerUpError(INSURANCE_FRAUD_MESSAGE)
            require_streak()

            transition = self._reduce_powerup(
                PowerUpEvent(
                    timestamp=None, user_id=player_id, powerup_type="insure_preload"
                ),
                initial_streak=current_streak,
            )
            self._raise_for_rejected_powerup(transition, player_id)
            self.data_manager.log_powerup_usage(player_id, "insure_preload", None, None)
            return (
                f"{self.emoji_insured} Insurance queued for tomorrow! "
                f"You'll pay {cost} streak day(s) when the question drops. "
                f"{summary}"
            )

        # --- Daytime path ---
        state = self._get_daily_state(player_id)
        if state.attack_powerup_used_today:
            raise PowerUpError(COMBAT_USED_MESSAGE)
        if state.attacked_by:
            raise PowerUpError(INSURANCE_FRAUD_MESSAGE)
        if state.is_resting:
            raise PowerUpError(RESTING_INSURE_MESSAGE)
        require_streak()

        is_late_day = self._has_answered_today(player_id)
        # The reducer expects the pre-answer streak; drop the +1 earned for answering.
        engine_streak = max(0, current_streak - 1) if is_late_day else current_streak

        transition = self._reduce_powerup(
            PowerUpEvent(timestamp=None, user_id=player_id, powerup_type="insure"),
            initial_streak=engine_streak,
        )
        self._raise_for_rejected_powerup(transition, player_id)
        self.data_manager.log_powerup_usage(player_id, "insure", None, question_id)

        deducted = transition.streak_deducted
        self.player_manager.set_streak(player_id, max(0, current_streak - deducted))
        if transition.insure_bonus_delta != 0:
            self.player_manager.update_score(player_id, transition.insure_bonus_delta)

        return (
            f"{self.emoji_insured} You're insured! Paid {deducted} streak day(s). "
            f"{summary}"
        )

    @serialize_game_action
    @_transactional_powerup_action
    def steal(self, thief_id: str, target_id: str, question_id: int = None) -> str:
        """
        Steal points from another player.

        Overnight (question_id is None): pre-loads the steal for the next question day;
        streak cost deducted immediately.
        Daytime normal: streak cost deducted, bonuses stolen when target answers.
        Daytime retroactive (target already answered): higher streak cost
        (retro_steal_streak_cost), bonuses transferred immediately.
        """
        thief = self.player_manager.get_player(thief_id)
        target = self.player_manager.get_player(target_id)

        if not thief or not target:
            raise PowerUpError("Invalid player(s).")

        if thief_id == target_id:
            raise PowerUpError("You cannot target yourself.")

        current_streak = thief.answer_streak if thief else 0

        if question_id is None:
            # --- Overnight pre-load path ---
            if self.data_manager.get_pending_powerup(thief_id):
                raise PowerUpError("You already have a powerup queued for tomorrow.")
            if self.data_manager.get_pending_powerup_for_target(
                target_id, "steal_preload"
            ):
                raise PowerUpError(
                    f"<@{target_id}> is already being targeted for theft!"
                )

            if current_streak == 0:
                raise PowerUpError(
                    "You don't have any streak days to sacrifice. "
                    "Keep your streak going before stealing!"
                )

            # Apply steal state immediately for retaliation blocking logic.
            # Engine sets: thief.steal_ratio, thief.stealing_from, thief.streak_delta,
            # target.attacked_by, target.steal_attempt_by
            transition = self._reduce_powerup(
                PowerUpEvent(
                    timestamp=None,
                    user_id=thief_id,
                    powerup_type="steal_preload",
                    target_user_id=target_id,
                ),
                initial_streak=current_streak,
            )
            self._raise_for_rejected_powerup(transition, target_id)
            steal_cost = self.reducer.steal_streak_cost
            actual_lost = min(steal_cost, current_streak)
            self.data_manager.log_powerup_usage(
                thief_id, "steal_preload", target_id, None
            )
            if current_streak < steal_cost:
                return (
                    f"{self.emoji_stealing} Partial steal queued! You only have "
                    f"{current_streak}/{steal_cost} streak days toward the cost — "
                    f"will sacrifice all {actual_lost} for a partial steal when the question drops."
                )
            return (
                f"{self.emoji_stealing} You've queued a steal for tomorrow! "
                f"Will sacrifice {actual_lost} streak days when the question drops. "
                f"If they answer correctly, you'll steal their bonuses."
            )

        # --- Daytime path ---
        thief_state = self._get_daily_state(thief_id)
        is_late_day = self._has_answered_today(thief_id)
        if thief_state.attack_powerup_used_today:
            raise PowerUpError(COMBAT_USED_MESSAGE)

        target_state = self._get_daily_state(target_id)

        if target_state.is_resting:
            raise PowerUpError(
                f"<@{target_id}> is resting today — you can't steal from a resting player!"
            )

        if target_state.steal_attempt_by:
            raise PowerUpError(f"<@{target_id}> is already being targeted for theft!")

        if current_streak == 0:
            raise PowerUpError(
                "You don't have any streak days to sacrifice. "
                "Keep your streak going before stealing!"
            )

        # The engine expects the pre-answer streak (it adds +1 internally for late-day).
        # When the thief has already answered today, subtract the +1 that was just earned.
        engine_streak = max(0, current_streak - 1) if is_late_day else current_streak

        if target_state.is_correct:
            # --- Retroactive: target already answered — higher cost, immediate resolution ---
            # Engine: sets state flags, streak_delta, bonus recalc (if late-day), score transfer.
            transition = self._reduce_powerup(
                PowerUpEvent(
                    timestamp=None,
                    user_id=thief_id,
                    powerup_type="steal",
                    target_user_id=target_id,
                ),
                initial_streak=engine_streak,
            )
            self._raise_for_rejected_powerup(transition, target_id)
            self.data_manager.log_powerup_usage(
                thief_id, "steal", target_id, question_id
            )
            deducted = transition.streak_deducted
            stealable_amount = transition.steal_transfer
            bonus_delta = transition.steal_bonus_delta
            new_streak = max(0, current_streak - deducted)
            actual_lost = deducted
            is_partial = current_streak < self.reducer.retro_steal_streak_cost
            self.player_manager.set_streak(thief_id, new_streak)
            if is_late_day and bonus_delta != 0:
                self.player_manager.update_score(thief_id, bonus_delta)
            if stealable_amount == 0:
                return (
                    f"<@{thief_id}> {self.emoji_stealing} You sacrificed {actual_lost} streak days "
                    f"to rob <@{target_id}>, but there was nothing to steal!"
                )
            self.player_manager.update_score(target_id, -stealable_amount)
            self.player_manager.update_score(thief_id, stealable_amount)
            if is_partial:
                return (
                    f"<@{thief_id}> {self.emoji_stealing} <@{target_id}> already answered! "
                    f"You only had {actual_lost}/{self.reducer.retro_steal_streak_cost} streak days — "
                    f"partial steal: swiped {stealable_amount} pts!"
                )
            return (
                f"<@{thief_id}> {self.emoji_stealing} <@{target_id}> already answered! "
                f"You paid {actual_lost} streak days and instantly swiped "
                f"{stealable_amount} pts!"
            )

        # --- Normal / forward daytime path ---
        # Engine: sets state flags, streak_delta, bonus recalc (if late-day).
        transition = self._reduce_powerup(
            PowerUpEvent(
                timestamp=None,
                user_id=thief_id,
                powerup_type="steal",
                target_user_id=target_id,
            ),
            initial_streak=engine_streak,
        )
        self._raise_for_rejected_powerup(transition, target_id)
        self.data_manager.log_powerup_usage(thief_id, "steal", target_id, question_id)
        deducted = transition.streak_deducted
        bonus_delta = transition.steal_bonus_delta
        new_streak = max(0, current_streak - deducted)
        actual_lost = deducted
        is_partial = current_streak < self.reducer.steal_streak_cost
        self.player_manager.set_streak(thief_id, new_streak)
        if is_late_day and bonus_delta != 0:
            self.player_manager.update_score(thief_id, bonus_delta)
        if is_partial:
            return (
                f"{self.emoji_stealing} Partial steal! You only had "
                f"{actual_lost}/{self.reducer.steal_streak_cost} streak days — "
                f"sacrificing all {actual_lost} to steal a proportional share of "
                f"<@{target_id}>'s bonuses if they answer correctly."
            )
        return (
            f"{self.emoji_stealing} You sacrificed {actual_lost} streak days "
            f"to rob <@{target_id}>! If they answer correctly, you'll steal their bonuses."
        )

    @serialize_game_action
    @_transactional_powerup_action
    def rest(
        self, player_id: str, question_id: int, question_answer: str
    ) -> tuple[str, str]:
        """
        Activate rest for a player. They opt out of today's scoring in exchange for
        a frozen streak and a rank-scaled multiplier on their next earned score
        (lower-ranked players get a larger boost).

        Args:
            player_id: The player resting.
            question_id: Today's active daily question ID.
            question_answer: The correct answer (disclosed privately).

        Returns:
            (public_msg, private_msg) — caller sends both.
        """
        if question_id is None:
            raise PowerUpError("There is no active question right now.")

        player = self.player_manager.get_player(player_id)
        if not player:
            raise PowerUpError("Invalid player.")

        # Must not have already answered correctly today
        if self._has_answered_today(player_id):
            raise PowerUpError(
                "You have already answered correctly today. You cannot rest."
            )

        state = self._get_daily_state(player_id)
        if state.is_resting:
            raise PowerUpError("You are already resting today.")

        transition = self._reduce_powerup(
            PowerUpEvent(
                timestamp=None,
                user_id=player_id,
                powerup_type="rest",
            ),
            rest_rank_fraction=self._rest_rank_fraction(player_id),
        )
        whiffed_jinx_id = transition.whiffed_jinx_id
        whiffed_steal_id = transition.whiffed_steal_id
        self.data_manager.log_powerup_usage(player_id, "rest", None, question_id)

        # Increment pending rest multiplier (stacking)
        self.data_manager.increment_pending_multiplier(
            player_id, transition.pending_rest_multiplier_increment
        )
        pending_mult = self.data_manager.get_pending_multiplier(player_id)
        multiplier_display = 1.0 + pending_mult

        current_season = self.data_manager.get_current_season()
        if current_season:
            self.data_manager.initialize_player_season_score(
                player_id, current_season.season_id
            )

        whiff_parts = []
        if whiffed_jinx_id:
            whiff_parts.append(
                f"{self.emoji_jinxed} <@{whiffed_jinx_id}>'s Jinx had no effect — <@{player_id}> is resting!"
            )
        if whiffed_steal_id:
            whiff_parts.append(
                f"{self.emoji_stealing} <@{whiffed_steal_id}>'s steal whiffed — "
                f"<@{player_id}> has nothing to steal while resting "
                f"(but the streak reset still stands)!"
            )

        public_parts = [
            f"{self.emoji_rest} <@{player_id}> is resting today. "
            f"Streak frozen. ×{multiplier_display:.2f} bonus on next correct answer."
        ]
        public_parts.extend(whiff_parts)
        public_msg = "\n".join(public_parts)

        private_msg = (
            f"{self.emoji_rest} You're resting today. The answer was: **{question_answer}**\n"
            "Your streak is frozen (not reset). "
            f"You'll earn a **×{multiplier_display:.2f} multiplier** on your base + bonuses the next day you answer correctly."
        )

        return public_msg, private_msg

    def get_valid_jinx_targets(
        self, attacker_id: str, question_id: int = None
    ) -> list[tuple[str, str]]:
        """
        Get a list of valid players who can be jinxed by the attacker.

        Returns a list of (player_id, player_name) tuples for eligible targets,
        sorted by score descending (highest score/top-ranked player first).

        Filters out:
        - The attacker themselves
        - Players already jinxed
        - Resting players
        - Players the attacker has been attacked by (retaliation block)

        Args:
            attacker_id: The player attempting to jinx
            question_id: The active question ID (used for preload checks)

        Returns:
            List of (player_id, player_name) tuples sorted by score descending
        """
        all_players = self.player_manager.get_all_players()
        pending_jinxed_targets: set[str] = set()
        pending_attackers_of_me: set[str] = set()
        if question_id is None:
            for row in self.data_manager.get_pending_powerups():
                if row["powerup_type"] == "jinx_preload" and row["target_user_id"]:
                    pending_jinxed_targets.add(str(row["target_user_id"]))
                if row["powerup_type"] in {"jinx_preload", "steal_preload"} and str(
                    row["target_user_id"]
                ) == str(attacker_id):
                    pending_attackers_of_me.add(str(row["user_id"]))

        valid_targets = []

        for player_id, player_obj in all_players.items():
            # Skip self
            if player_id == attacker_id:
                continue

            target_state = self._get_daily_state(player_id)

            # Skip already jinxed players (in-memory or persisted overnight preload)
            if target_state.jinxed_by or player_id in pending_jinxed_targets:
                continue

            # Skip resting players
            if target_state.is_resting:
                continue

            # Skip if attacker has been attacked by target (retaliation block)
            if (
                self.reducer.is_retaliation_blocked(
                    self.daily_state, attacker_id, player_id
                )
                or player_id in pending_attackers_of_me
            ):
                continue

            # Add to valid targets (include score for sorting)
            valid_targets.append((player_id, player_obj.name, player_obj.season_score))

        # Sort by score descending (highest score first = top ranked)
        valid_targets.sort(key=lambda x: x[2], reverse=True)

        # Return just (player_id, player_name) tuples without the score
        return [(pid, name) for pid, name, _ in valid_targets]

    def get_valid_steal_targets(
        self, thief_id: str, question_id: int = None
    ) -> list[tuple[str, str]]:
        """
        Get a list of valid players who can be stolen from by the thief.

        Returns a list of (player_id, player_name) tuples for eligible targets,
        sorted by score descending (highest score/top-ranked player first).

        Filters out:
        - The thief themselves
        - Players already targeted for steal
        - Resting players
        - Players the thief has been attacked by (retaliation block)

        Args:
            thief_id: The player attempting to steal
            question_id: The active question ID (used for preload checks)

        Returns:
            List of (player_id, player_name) tuples sorted by score descending
        """
        all_players = self.player_manager.get_all_players()
        thief_state = self._get_daily_state(thief_id)
        valid_targets = []

        for player_id, player_obj in all_players.items():
            # Skip self
            if player_id == thief_id:
                continue

            target_state = self._get_daily_state(player_id)

            # Skip players already targeted for steal
            if target_state.steal_attempt_by:
                continue

            # Skip resting players
            if target_state.is_resting:
                continue

            # Skip if thief has been attacked by target (retaliation block)
            if self.reducer.is_retaliation_blocked(
                self.daily_state, thief_id, player_id
            ):
                continue

            # Add to valid targets (include score for sorting)
            valid_targets.append((player_id, player_obj.name, player_obj.season_score))

        # Sort by score descending (highest score first = top ranked)
        valid_targets.sort(key=lambda x: x[2], reverse=True)

        # Return just (player_id, player_name) tuples without the score
        return [(pid, name) for pid, name, _ in valid_targets]
