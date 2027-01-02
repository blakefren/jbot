"""
Mystery Box & Rest power-up logic for jbot trivia game.
Implements Mystery Box FIFO bank actions (use, discard, 8:00 PM settlement) and rest.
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
from src.core.game_reducer import (
    ATTACK_ITEMS,
    DailyGameReducer,
    MysteryBoxSettlement,
)
from src.core.player_manager import PlayerManager
from src.core.state import DailyPlayerState


def _transactional_powerup_action(method):
    @wraps(method)
    def wrapped(self, *args, **kwargs):
        state_snapshot = self.snapshot_transaction_state()
        try:
            with self.data_manager.transaction():
                result = method(self, *args, **kwargs)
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


SHIELD_FRAUD_MESSAGE = (
    "🚨 Too late! An attack has already landed on you today — you can't pop "
    "Shield retroactively."
)
RESTING_ITEM_MESSAGE = "You are resting today — you can't use that item while resting."
ALREADY_PROTECTED_MESSAGE = (
    "You're already protected today — save it for tomorrow or 🗑️ Discard it "
    "to reach Slot 2."
)
NO_ACTIVE_QUESTION_MESSAGE = "There is no active question right now."
EMPTY_BANK_MESSAGE = "Your Mystery Box bank is empty."
STALE_SLOT_MESSAGE = (
    "Your Slot 1 item changed — reopen Power-ups to see your current bank."
)
DISCARD_EMOJI = "🗑️"
SLOT_NAMES: tuple[str, ...] = ("▶ **Active:**", "⏳ **On Deck:**")

ITEM_LABELS: dict[str, str] = {
    "freebie": "Freebie",
    "shield": "Shield",
    "pickpocket": "Pickpocket",
    "steal": "Steal",
    "boost": "Boost",
    "heist": "Heist",
    "superboost": "Superboost",
}


class PowerUpManager(BaseManager):
    """
    Manages Mystery Box power-ups and Rest for jbot trivia game.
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
        # Config-driven emojis
        self.emoji_rest = _config.get("JBOT_EMOJI_REST", "😴")
        self.emoji_rest_wakeup = _config.get("JBOT_EMOJI_REST_WAKEUP", "⏰")
        self.emoji_streak = _config.get("JBOT_EMOJI_STREAK", "🔥")
        self.emoji_item_box = _config.get("JBOT_EMOJI_ITEM_BOX", "❓")
        self.emoji_freebie = _config.get("JBOT_EMOJI_FREEBIE", "🪙")
        self.emoji_shield = _config.get("JBOT_EMOJI_SHIELD", "🛡️")
        self.emoji_shield_payout = _config.get("JBOT_EMOJI_SHIELD_PAYOUT", "💰")
        self.emoji_pickpocket = _config.get("JBOT_EMOJI_PICKPOCKET", "🎲")
        self.emoji_steal = _config.get("JBOT_EMOJI_STEAL", "🥷")
        self.emoji_heist = _config.get("JBOT_EMOJI_HEIST", "👑")
        self.emoji_whiff = _config.get("JBOT_EMOJI_WHIFF", "💨")
        self.emoji_boost = _config.get("JBOT_EMOJI_BOOST", "🚀")
        self.emoji_superboost = _config.get("JBOT_EMOJI_SUPERBOOST", "🌟")
        self.rest_multiplier = self.reducer.rest_multiplier
        self.item_bank_inactive_days = int(
            _config.get("JBOT_ITEM_BANK_INACTIVE_DAYS", "3") or "3"
        )
        # Transient state for the day
        self.daily_state: dict[str, DailyPlayerState] = {}

    def item_emoji(self, item_type: str | None) -> str:
        """Return the configured emoji for a Mystery Box item."""
        mapping = {
            "freebie": self.emoji_freebie,
            "shield": self.emoji_shield,
            "pickpocket": self.emoji_pickpocket,
            "steal": self.emoji_steal,
            "boost": self.emoji_boost,
            "heist": self.emoji_heist,
            "superboost": self.emoji_superboost,
        }
        return mapping.get(item_type or "", self.emoji_item_box)

    @staticmethod
    def item_label(item_type: str | None) -> str:
        """Return the player-facing display name for a Mystery Box item."""
        if not item_type:
            return "Item"
        return ITEM_LABELS.get(item_type, item_type.capitalize())

    def item_description(self, item_type: str | None) -> str:
        """Return a one-line, config-driven description of a Mystery Box item."""
        reducer = self.reducer

        def pct(value: float) -> str:
            return f"{value * 100:g}%"

        descriptions = {
            "freebie": f"+{reducer.freebie_bonus} pts immediately (non-stealable).",
            "shield": (
                f"Blocks Pickpocket & Steal today ({self.emoji_heist} Heist "
                f"pierces it). Solve unattacked for "
                f"+{reducer.shield_unattacked_bonus} pts."
            ),
            "pickpocket": (
                f"Steals {pct(reducer.pickpocket_ratio)} of a random active "
                "player's daily points."
            ),
            "steal": (
                f"Steals {pct(reducer.steal_ratio)} of the daily points of a "
                "player you choose."
            ),
            "boost": (
                f"+{pct(reducer.boost_multiplier)} on your daily points when you "
                "solve today."
            ),
            "heist": (
                "Locks onto the available leader — steals "
                f"{pct(reducer.heist_ratio)} and pierces {self.emoji_shield} Shield!"
            ),
            "superboost": (
                f"+{pct(reducer.superboost_multiplier)} on your daily points and "
                "blocks every attack today (even Heist)."
            ),
        }
        return descriptions.get(item_type or "", "Unknown item.")

    def item_name(self, item_type: str | None) -> str:
        """Return the emoji-prefixed display name for a Mystery Box item."""
        return f"{self.item_emoji(item_type)} {self.item_label(item_type)}"

    def get_pending_attacks(self, player_id: str) -> list[tuple[str, str, str]]:
        """Return pending (item_type, target_id, target_name) tuples for today."""
        pid = str(player_id)
        player_state = self.daily_state.get(pid)
        if not player_state or not player_state.outgoing_targets:
            return []
        pending: list[tuple[str, str, str]] = []
        for target_id in player_state.outgoing_targets:
            target_state = self.daily_state.get(target_id)
            if (
                target_state is None
                or target_state.is_correct
                or target_state.incoming_attack_from != pid
                or not target_state.incoming_attack_type
            ):
                continue
            target_player = self.player_manager.get_player(target_id)
            target_name = target_player.name if target_player else target_id
            pending.append((target_state.incoming_attack_type, target_id, target_name))
        return pending

    def format_item_hub(self, player_id: str, question_active: bool) -> str:
        """Format the private FIFO bank HUD shown by the Power-ups menu."""
        bank = self.get_player_bank(str(player_id))
        capacity = self.reducer.item_bank_capacity
        header = f"{self.emoji_item_box} **Your Power-Ups** ({len(bank)}/{capacity})"
        if capacity > 0 and len(bank) >= capacity:
            header += (
                " — if you play today, an unused Slot 1 rotates out at the "
                "answer reveal"
            )
        lines = [header, ""]
        if not bank:
            lines.append(
                "Your bank is empty. Play today's question (guess or rest) to "
                "earn a Mystery Box at the answer reveal."
            )
        for index, item in enumerate(bank):
            slot = SLOT_NAMES[index] if index < len(SLOT_NAMES) else "**Queued:**"
            lines.append(f"{slot} {self.item_name(item)}")
            lines.append(f"-# {self.item_description(item)}")
        pending_lines: list[str] = []
        player_state = self.daily_state.get(str(player_id))
        if player_state is not None:
            if player_state.shield_tier == 1:
                pending_lines.append(f"{self.emoji_shield} **Shield** active")
                pending_lines.append(
                    f"-# Blocks Pickpocket & Steal today ({self.emoji_heist} Heist "
                    f"pierces it). Solve unattacked for "
                    f"+{self.reducer.shield_unattacked_bonus} pts."
                )
            elif player_state.shield_tier >= 2:
                pending_lines.append(
                    f"{self.emoji_superboost} **Superboost Protection** active"
                )
                pending_lines.append(
                    f"-# Blocks every attack today (even {self.emoji_heist} Heist)."
                )
            if player_state.item_multiplier > 0 and not player_state.is_correct:
                mult_pct = f"{player_state.item_multiplier * 100:g}"
                pending_lines.append(
                    f"{self.emoji_boost} **Item Boost** (+{mult_pct}%)"
                )
                pending_lines.append(
                    f"-# Adds +{mult_pct}% to your daily points when you solve today."
                )
        for item_type, _target_id, target_name in self.get_pending_attacks(player_id):
            pct = self._attack_pct_str(item_type)
            pending_lines.append(
                f"{self.item_emoji(item_type)} **{self.item_label(item_type)}** "
                f"on **{target_name}**"
            )
            pending_lines.append(
                f"-# Steals {pct}% of their daily points if they solve today."
            )
        if pending_lines:
            lines.append("")
            lines.append("**Pending Today:**")
            lines.extend(pending_lines)
        if bank and not question_active:
            lines.append("")
            lines.append("_Items unlock when the next question posts._")
        return "\n".join(lines)

    def format_item_confirmation(self, player_id: str, item: str) -> str:
        """Format the one-line prompt shown before firing a Slot 1 item."""
        name = f"{self.item_emoji(item)} **{self.item_label(item)}**"
        if item == "steal":
            pct = self._attack_pct_str(item)
            return (
                f"{name} — choose a player to take {pct}% of their daily points from:"
            )
        if item == "heist":
            target = self.resolve_heist_target(str(player_id))
            target_name = target[1] if target else "the available leader"
            return (
                f"Fire {name} on **{target_name}**? " f"{self.item_description(item)}"
            )
        if item == "pickpocket":
            return (
                f"Fire {name} at a random active player? {self.item_description(item)}"
            )
        return f"Use {name}? {self.item_description(item)}"

    def format_post_guess_bank_notice(self, player_id: str) -> str:
        """Return a 1-line bank reminder for private guess feedback, or '' if empty."""
        bank = self.get_player_bank(str(player_id))
        if not bank:
            return ""
        capacity = self.reducer.item_bank_capacity
        slot_prefixes = ("▶", "⏳")
        slots = [
            f"{slot_prefixes[i] if i < len(slot_prefixes) else '•'} "
            f"{self.item_emoji(item)} **{self.item_label(item)}**"
            for i, item in enumerate(bank)
        ]
        line = (
            f"{self.emoji_item_box} **Power-ups ({len(bank)}/{capacity}):** "
            + " · ".join(slots)
        )
        if capacity > 0 and len(bank) >= capacity:
            line += " _(unused Slot 1 rotates out tonight)_"
        return line

    def format_discard_confirmation(self, item: str) -> str:
        """Format the prompt shown before permanently discarding Slot 1."""
        return (
            f"{DISCARD_EMOJI} Discard {self.item_emoji(item)} "
            f"**{self.item_label(item)}** from Slot 1? It's gone for good — "
            "no points and no replacement until the next Mystery Box.\n"
            "-# Tip: Using Slot 1 also promotes On Deck immediately so you can "
            "use both today."
        )

    def _get_daily_state(self, player_id: str) -> DailyPlayerState:
        pid = str(player_id)
        if pid not in self.daily_state:
            self.daily_state[pid] = DailyPlayerState()
        return self.daily_state[pid]

    def _has_answered_today(self, player_id: str) -> bool:
        """Return whether reducer state or persisted history says the player answered."""
        pid = str(player_id)
        state = self._get_daily_state(pid)
        if state.is_correct:
            return True
        return (
            self.data_manager.get_last_correct_guess_date(pid)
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
        streaks, season stats, pending_rest_multiplier, and item_bank all restored).
        """
        self.data_manager.rollback_question_day(old_question_id)
        self.reset_daily_state()
        logging.info(
            "PowerUpManager: rolled back to snapshot for question_id=%d",
            old_question_id,
        )

    def restore_daily_state(self, player_id: str, simulated_state: DailyPlayerState):
        """Restores the daily state for a player from the simulator."""
        if isinstance(simulated_state, DailyPlayerState):
            self.daily_state[str(player_id)] = simulated_state

    def snapshot_transaction_state(self) -> dict[str, DailyPlayerState]:
        return deepcopy(self.daily_state)

    def restore_transaction_state(self, snapshot: dict[str, DailyPlayerState]) -> None:
        self._adopt_daily_state(snapshot)

    def get_player_bank(self, player_id: str) -> list[str]:
        """Return the player's persisted Mystery Box FIFO item bank."""
        return self.player_manager.get_item_bank(str(player_id))

    def _standings_scores(self, all_players: dict | None = None) -> dict[str, int]:
        """Return standings scores for all players (season if active, else all-time)."""
        players = (
            all_players
            if all_players is not None
            else self.player_manager.get_all_players()
        )
        if self.config.is_seasons_enabled():
            season = self.data_manager.get_current_season()
            if season:
                season_scores = self.data_manager.get_season_scores(
                    season.season_id, limit=1000
                )
                score_map = {str(s.player_id): s.points for s in season_scores}
                return {str(pid): score_map.get(str(pid), 0) for pid in players.keys()}
        return {str(pid): p.score for pid, p in players.items()}

    def get_valid_steal_targets(self, attacker_id: str) -> list[tuple[str, str]]:
        """Return eligible (player_id, player_name) targets sorted by standings."""
        all_players = self.player_manager.get_all_players()
        eligible_ids = self.reducer.eligible_attack_targets(
            self.daily_state, str(attacker_id), all_players.keys()
        )
        scores = self._standings_scores(all_players)
        eligible_ids.sort(
            key=lambda pid: (
                -scores.get(pid, 0),
                -getattr(all_players[pid], "answer_streak", 0),
                pid,
            )
        )
        return [(pid, all_players[pid].name) for pid in eligible_ids]

    def resolve_heist_target(self, attacker_id: str) -> tuple[str, str] | None:
        """Return (player_id, player_name) for the highest-ranked eligible Heist target."""
        all_players = self.player_manager.get_all_players()
        scores = self._standings_scores(all_players)
        target_id = self.reducer.resolve_heist_target(
            self.daily_state, str(attacker_id), all_players, scores=scores
        )
        if not target_id or target_id not in all_players:
            return None
        return target_id, all_players[target_id].name

    def can_answer(self, player_id: str) -> tuple[bool, str]:
        """Check if a player is allowed to answer. Returns (bool, reason)."""
        state = self._get_daily_state(player_id)
        if state.is_resting:
            return False, "You are resting today. You cannot submit any guesses."
        return True, ""

    def can_rest(self, player_id: str) -> tuple[bool, str]:
        """Check if a player can use the rest power-up. Returns (bool, reason)."""
        pid = str(player_id)
        state = self._get_daily_state(pid)
        if state.is_resting:
            return False, "You are already resting today."
        if self._has_answered_today(pid):
            return False, "You have already answered correctly today. You cannot rest."
        if not self.player_manager.get_player(pid):
            return False, "Invalid player."
        return True, ""

    def can_use_active_item(
        self, player_id: str, question_id: int | None = None
    ) -> tuple[bool, str]:
        """Check if the player's Slot-1 Mystery Box item can be used right now."""
        if question_id is None:
            return False, NO_ACTIVE_QUESTION_MESSAGE
        pid = str(player_id)
        if not self.player_manager.get_player(pid):
            return False, "Invalid player."
        bank = self.get_player_bank(pid)
        if not bank:
            return False, EMPTY_BANK_MESSAGE

        item = bank[0]
        state = self._get_daily_state(pid)

        if item == "freebie":
            return True, ""
        if item == "shield":
            if state.is_resting:
                return False, RESTING_ITEM_MESSAGE
            if self.reducer.is_shield_fraud(self.daily_state, pid):
                return False, SHIELD_FRAUD_MESSAGE
            if state.shield_tier >= 1:
                return False, ALREADY_PROTECTED_MESSAGE
            return True, ""
        if item in {"boost", "superboost"}:
            if state.is_resting:
                return False, RESTING_ITEM_MESSAGE
            return True, ""
        if item in ATTACK_ITEMS:
            if not self.get_valid_steal_targets(pid):
                return False, "No eligible targets available right now."
            return True, ""
        return False, f"Unknown item: {item}"

    def on_guess(self, ctx: GuessContext) -> list[str]:
        pid = str(ctx.player_id)
        messages: list[str] = []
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

        if transition.item_boost_bonus > 0:
            self.player_manager.update_score(pid, transition.item_boost_bonus)
            messages.append(
                f"{self.emoji_boost} Item Boost! (+{transition.item_boost_bonus})"
            )

        if transition.attack_transfer > 0 and transition.attack_attacker_id:
            self.player_manager.update_score(pid, -transition.attack_transfer)
            self.player_manager.update_score(
                transition.attack_attacker_id, transition.attack_transfer
            )

        if ctx.is_correct:
            ctx.points_earned = transition.points_earned
            msg = self._format_forward_attack_message(pid, transition)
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

    def _active_participant_scores(
        self,
        all_players: dict | None = None,
        include_ids: set[str] | None = None,
    ) -> dict[str, int]:
        """Return standings scores scoped to active participants.

        Uses current-season points when seasons are enabled with an active
        season (otherwise lifetime scores), narrowed to players who participated
        today or within ``item_bank_inactive_days`` days (plus ``include_ids``).
        Falls back to the full season/all-time table only when <= 1 active
        player exists (e.g. the very first action of a new season).
        """
        included = {str(pid) for pid in (include_ids or ())}
        base_scores: dict[str, int] | None = None
        default_scores: dict[str, int] = {}

        if self.config.is_seasons_enabled():
            season = self.data_manager.get_current_season()
            if season:
                season_scores = self.data_manager.get_season_scores(
                    season.season_id, limit=10000
                )
                if season_scores:
                    base_scores = {str(s.player_id): s.points for s in season_scores}

        if base_scores is None:
            if all_players is not None:
                base_scores = {str(pid): p.score for pid, p in all_players.items()}
            else:
                base_scores = {
                    str(row["id"]): row["score"]
                    for row in self.data_manager.get_player_scores()
                }
            for pid in included:
                if pid not in base_scores:
                    player = (
                        all_players.get(pid)
                        if all_players is not None
                        else self.player_manager.get_player(pid)
                    )
                    default_scores[pid] = player.score if player else 0

        for pid in included:
            base_scores.setdefault(pid, default_scores.get(pid, 0))

        active_ids = self._today_participant_ids() | included
        if self.item_bank_inactive_days > 0:
            active_ids |= self.data_manager.get_recent_active_player_ids(
                days=self.item_bank_inactive_days
            )
        filtered = {pid: base_scores[pid] for pid in active_ids if pid in base_scores}
        if len(filtered) > 1:
            return filtered
        return base_scores

    def _rest_rank_fraction(self, player_id: str) -> float:
        """Return 0.0 (1st) to 1.0 (last) for the player's active-pool standing."""
        pid = str(player_id)
        scores = self._active_participant_scores(include_ids={pid})
        return DailyGameReducer.compute_rank_fractions(scores).get(pid, 0.0)

    def reduce_end_of_day(
        self,
        initial_player_states: dict[str, object],
        prev_streak_keepers: set[str] | None = None,
        apply_streak_resets: bool = True,
        apply_crowd_wisdom: bool = True,
        already_awarded_crowd_wisdom: set[str] | None = None,
        apply_shield_bonus: bool = True,
        already_awarded_shield: set[str] | None = None,
    ):
        """Apply the shared end-of-day settlement and retain its next state."""
        result = self.reducer.reduce_end_of_day(
            self.daily_state,
            initial_player_states,
            prev_streak_keepers=prev_streak_keepers,
            apply_streak_resets=apply_streak_resets,
            apply_crowd_wisdom=apply_crowd_wisdom,
            already_awarded_crowd_wisdom=already_awarded_crowd_wisdom,
            apply_shield_bonus=apply_shield_bonus,
            already_awarded_shield=already_awarded_shield,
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

    def _attack_pct_str(self, attack_type: str | None) -> str:
        ratio = self.reducer._attack_ratio(attack_type or "")
        return f"{ratio * 100:g}"

    def _format_forward_attack_message(self, player_id: str, transition) -> str:
        """Format the public result of a forward Mystery Box attack resolving on Solve."""
        attacker_id = transition.attack_attacker_id
        attack_type = transition.attack_type
        if not attacker_id or not attack_type:
            return ""
        emoji = self.item_emoji(attack_type)
        label = self.item_label(attack_type)
        if transition.attack_deflected:
            return (
                f"{self.emoji_shield} <@{player_id}>'s Shield deflected "
                f"<@{attacker_id}>'s **{label}**!"
            )
        if transition.attack_transfer <= 0:
            return ""
        pct = self._attack_pct_str(attack_type)
        if transition.attack_pierced_shield:
            return (
                f"{emoji} <@{attacker_id}>'s **{label}** pierced "
                f"<@{player_id}>'s Shield! Stole {transition.attack_transfer} pts "
                f"({pct}%)."
            )
        return (
            f"{emoji} <@{attacker_id}>'s **{label}** pays off! "
            f"Stole {transition.attack_transfer} pts ({pct}%) from <@{player_id}>."
        )

    @staticmethod
    def _raise_for_rejected_powerup(transition, target_id: str | None = None) -> None:
        """Raise a player-facing error for a rejected shared power-up transition."""
        reason = transition.rejection_reason
        if not reason:
            return
        if reason == "already_resting":
            raise PowerUpError(RESTING_ITEM_MESSAGE)
        if reason == "shield_fraud":
            raise PowerUpError(SHIELD_FRAUD_MESSAGE)
        if reason == "already_protected":
            raise PowerUpError(ALREADY_PROTECTED_MESSAGE)
        if reason == "invalid_target":
            raise PowerUpError("You cannot target yourself or an invalid player.")
        if reason == "target_resting":
            raise PowerUpError(
                f"<@{target_id}> is resting today — you can't attack a resting player!"
            )
        if reason == "target_already_attacked":
            raise PowerUpError(f"<@{target_id}> has already been targeted today!")
        if reason == "already_answered":
            raise PowerUpError(
                "You have already answered correctly today. You cannot rest."
            )
        raise PowerUpError(f"Power-up could not be used ({reason}).")

    @serialize_game_action
    @_transactional_powerup_action
    def use_active_item(
        self,
        player_id: str,
        question_id: int | None,
        target_id: str | None = None,
        rng=None,
        expected_item: str | None = None,
    ) -> PowerUpOutcome:
        """Consume and activate Slot 1 of the player's Mystery Box item bank.

        `expected_item` lets interactive menus reject a stale confirmation if
        Slot 1 changed after the prompt was shown.
        """
        if question_id is None:
            raise PowerUpError(NO_ACTIVE_QUESTION_MESSAGE)

        pid = str(player_id)
        player = self.player_manager.get_player(pid)
        if not player:
            raise PowerUpError("Invalid player.")

        bank = self.get_player_bank(pid)
        if not bank:
            raise PowerUpError(EMPTY_BANK_MESSAGE)

        item = bank[0]
        if expected_item is not None and item != expected_item:
            raise PowerUpError(STALE_SLOT_MESSAGE)
        if target_id is not None and item != "steal":
            raise PowerUpError(
                f"{self.item_name(item)} does not take a target — only "
                f"{self.item_name('steal')} lets you choose a player."
            )
        resolved_target_id: str | None = None
        target_name = ""

        if item == "steal":
            if not target_id:
                raise PowerUpError(
                    "Choose a player to steal from (e.g. `/power use target:@player`)."
                )
            resolved_target_id = str(target_id)
            target_player = self.player_manager.get_player(resolved_target_id)
            if not target_player:
                raise PowerUpError("Invalid target player.")
            target_name = target_player.name
        elif item == "heist":
            heist_target = self.resolve_heist_target(pid)
            if not heist_target:
                raise PowerUpError("No eligible targets available for Heist.")
            resolved_target_id, target_name = heist_target
        elif item == "pickpocket":
            all_players = self.player_manager.get_all_players()
            active_ids = self.data_manager.get_recent_active_player_ids(days=3)
            scores = self._standings_scores(all_players)
            resolved_target_id = self.reducer.pick_pickpocket_target(
                self.daily_state,
                pid,
                all_players.keys(),
                active_ids=active_ids,
                scores=scores,
                rng=rng,
            )
            if not resolved_target_id:
                raise PowerUpError("No eligible targets available for Pickpocket.")
            target_name = all_players[resolved_target_id].name

        transition = self._reduce_powerup(
            PowerUpEvent(
                timestamp=None,
                user_id=pid,
                powerup_type=item,
                target_user_id=resolved_target_id,
            )
        )
        self._raise_for_rejected_powerup(transition, resolved_target_id)

        # Pop Slot 1 and persist bank + event + score deltas in the same transaction.
        self.player_manager.set_item_bank(pid, bank[1:])
        self.data_manager.log_powerup_usage(pid, item, resolved_target_id, question_id)

        if transition.self_score_delta != 0:
            self.player_manager.update_score(pid, transition.self_score_delta)
        if transition.attack_transfer > 0 and resolved_target_id:
            self.player_manager.update_score(
                resolved_target_id, -transition.attack_transfer
            )
            self.player_manager.update_score(pid, transition.attack_transfer)

        return self._format_item_outcome(
            pid, item, resolved_target_id, target_name, transition
        )

    def _format_item_outcome(
        self,
        player_id: str,
        item: str,
        target_id: str | None,
        target_name: str,
        transition,
    ) -> PowerUpOutcome:
        emoji = self.item_emoji(item)
        label = self.item_label(item)
        player_state = self._get_daily_state(player_id)

        if item == "freebie":
            return PowerUpOutcome(
                f"{emoji} <@{player_id}> popped **{label}**! "
                f"(+{transition.self_score_delta} pts)",
                public=True,
            )

        if item == "shield":
            return PowerUpOutcome(
                f"{emoji} **{label}** activated! Blocks Pickpocket & Steal today "
                f"(Heist pierces). Solve unattacked for "
                f"+{self.reducer.shield_unattacked_bonus} pts at end of day.",
                public=False,
            )

        if item in {"boost", "superboost"}:
            mult = (
                self.reducer.superboost_multiplier
                if item == "superboost"
                else self.reducer.boost_multiplier
            )
            pct = f"{mult * 100:g}"
            if player_state.is_correct:
                extra = (
                    f" {self.emoji_shield} Unpierceable Shield active!"
                    if item == "superboost" and player_state.shield_tier >= 2
                    else ""
                )
                return PowerUpOutcome(
                    f"{emoji} <@{player_id}> popped **{label}**! "
                    f"(+{transition.self_score_delta} pts){extra}",
                    public=True,
                )
            shield_note = (
                f" Also grants {self.emoji_shield} unpierceable Shield (blocks Heist)."
                if item == "superboost"
                else ""
            )
            return PowerUpOutcome(
                f"{emoji} **{label}** activated! +{pct}% on your daily points "
                f"when you solve today.{shield_note}",
                public=False,
            )

        # Attack items (pickpocket, steal, heist)
        pct = self._attack_pct_str(item)
        target_state = self._get_daily_state(target_id) if target_id else None
        if target_state and target_state.is_correct:
            if transition.attack_deflected:
                return PowerUpOutcome(
                    f"{self.emoji_shield} <@{player_id}>'s **{label}** bounced off "
                    f"<@{target_id}>'s Shield!",
                    public=True,
                )
            if transition.attack_transfer > 0:
                if transition.attack_pierced_shield:
                    return PowerUpOutcome(
                        f"{emoji} <@{player_id}>'s **{label}** pierced "
                        f"<@{target_id}>'s Shield! Stole "
                        f"{transition.attack_transfer} pts ({pct}%).",
                        public=True,
                    )
                return PowerUpOutcome(
                    f"{emoji} <@{player_id}>'s **{label}** landed on "
                    f"<@{target_id}>! Stole {transition.attack_transfer} pts ({pct}%).",
                    public=True,
                )
            return PowerUpOutcome(
                f"{emoji} <@{player_id}>'s **{label}** landed on <@{target_id}>, "
                f"but they had no points to steal.",
                public=True,
            )

        return PowerUpOutcome(
            f"{emoji} **{label}** set on {target_name}! You'll steal {pct}% of "
            f"their daily points if they solve today.",
            public=False,
        )

    @serialize_game_action
    @_transactional_powerup_action
    def discard_active_item(
        self,
        player_id: str,
        question_id: int | None,
        expected_item: str | None = None,
    ) -> PowerUpOutcome:
        """Discard Slot 1 of the player's Mystery Box item bank."""
        if question_id is None:
            raise PowerUpError(NO_ACTIVE_QUESTION_MESSAGE)
        pid = str(player_id)
        if not self.player_manager.get_player(pid):
            raise PowerUpError("Invalid player.")
        bank = self.get_player_bank(pid)
        if not bank:
            raise PowerUpError(EMPTY_BANK_MESSAGE)

        discarded = bank[0]
        if expected_item is not None and discarded != expected_item:
            raise PowerUpError(STALE_SLOT_MESSAGE)
        self.player_manager.set_item_bank(pid, bank[1:])
        self.data_manager.log_powerup_usage(
            pid, f"discard:{discarded}", None, question_id
        )
        return PowerUpOutcome(
            f"{DISCARD_EMOJI} Discarded {self.item_emoji(discarded)} "
            f"**{self.item_label(discarded)}** from Slot 1.",
            public=False,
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

        Returns:
            (public_msg, private_msg) — wrapped in RestOutcome by decorator.
        """
        if question_id is None:
            raise PowerUpError("There is no active question right now.")

        pid = str(player_id)
        player = self.player_manager.get_player(pid)
        if not player:
            raise PowerUpError("Invalid player.")

        if self._has_answered_today(pid):
            raise PowerUpError(
                "You have already answered correctly today. You cannot rest."
            )

        state = self._get_daily_state(pid)
        if state.is_resting:
            raise PowerUpError("You are already resting today.")

        transition = self._reduce_powerup(
            PowerUpEvent(
                timestamp=None,
                user_id=pid,
                powerup_type="rest",
            ),
            rest_rank_fraction=self._rest_rank_fraction(pid),
        )
        self.data_manager.log_powerup_usage(pid, "rest", None, question_id)

        self.data_manager.increment_pending_multiplier(
            pid, transition.pending_rest_multiplier_increment
        )
        pending_mult = self.data_manager.get_pending_multiplier(pid)
        multiplier_display = 1.0 + pending_mult

        current_season = self.data_manager.get_current_season()
        if current_season:
            self.data_manager.initialize_player_season_score(
                pid, current_season.season_id
            )

        rest_line = (
            f"{self.emoji_rest} <@{pid}> is resting today. "
            f"Streak frozen. ×{multiplier_display:.2f} bonus on next correct answer."
        )

        public_parts = [rest_line]
        if transition.whiffed_attack_from:
            attack_label = self.item_label(transition.whiffed_attack_type)
            public_parts.append(
                f"{self.emoji_whiff} <@{transition.whiffed_attack_from}>'s "
                f"{attack_label} whiffed — <@{pid}> is resting!"
            )
        public_msg = "\n".join(public_parts)

        private_msg = (
            f"{self.emoji_rest} You're resting today. The answer was: "
            f"**{question_answer}**\n"
            "Your streak is frozen (not reset). "
            f"You'll earn a **×{multiplier_display:.2f} multiplier** on your "
            "base + bonuses the next day you answer correctly."
        )

        return public_msg, private_msg

    def _today_participant_ids(self) -> set[str]:
        """Return player IDs who have participated in today's round."""
        return {
            str(pid)
            for pid, st in self.daily_state.items()
            if self.reducer.has_acted_today(st)
        }

    def _inactive_bank_holder_ids(
        self,
        banks: dict[str, list[str]],
        *,
        recent_active_ids: set[str] | None = None,
    ) -> set[str]:
        """Return non-empty bank holders who have been inactive for >= N days."""
        if self.item_bank_inactive_days <= 0:
            return set()
        if recent_active_ids is None:
            recent_active_ids = self.data_manager.get_recent_active_player_ids(
                days=self.item_bank_inactive_days
            )
        active = recent_active_ids | self._today_participant_ids()
        return {
            str(pid) for pid, bank in banks.items() if bank and str(pid) not in active
        }

    def _participant_standings_scores(
        self,
        participant_ids: set[str],
        all_players: dict,
    ) -> dict[str, int]:
        """Return standings scores scoped strictly to ``participant_ids``.

        Ranking Mystery Box tiers over today's participants prevents absent
        casual or dormant accounts from anchoring the bottom of the table and
        compressing active trailing players out of the Back tier. When at most
        one player participated today, falls back to the active-participant
        cohort so a lone trailing participant isn't forced to ``r = 0.0``.
        """
        if len(participant_ids) <= 1:
            return self._active_participant_scores(
                all_players, include_ids=participant_ids
            )
        standings = self._standings_scores(all_players)
        return {str(pid): standings.get(str(pid), 0) for pid in participant_ids}

    def settle_mystery_boxes(
        self,
        streak_resets,
        daily_question_id: int,
        rng=None,
    ) -> MysteryBoxSettlement:
        """Persist the 8:00 PM 3-step Mystery Box settlement inside the caller's tx."""
        all_players = self.player_manager.get_all_players()
        banks = self.data_manager.get_all_item_banks()
        scores = self._participant_standings_scores(
            self._today_participant_ids(), all_players
        )
        already_granted = self.data_manager.get_item_grant_user_ids(daily_question_id)
        inactive_ids = self._inactive_bank_holder_ids(banks)

        settlement = self.reducer.settle_mystery_boxes(
            banks,
            self.daily_state,
            streak_resets=streak_resets,
            inactive_ids=inactive_ids,
            standings_scores=scores,
            already_granted=already_granted,
            rng=rng,
        )

        for pid, new_bank in settlement.item_banks.items():
            if new_bank != banks.get(pid, []):
                self.player_manager.set_item_bank(pid, new_bank)

        for pid, item in settlement.granted_items.items():
            self.data_manager.log_powerup_usage(
                pid, f"item_grant:{item}", None, daily_question_id
            )

        return settlement

    def _resolve_roll_powerups_targets(
        self,
        *,
        scope: str,
        daily_question_id: int | None,
        player_id: str | None,
        force: bool,
    ) -> dict:
        """Resolve eligible targets and bank state for an admin Mystery Box roll."""
        all_players = self.player_manager.get_all_players()
        recent_active_ids = (
            self.data_manager.get_recent_active_player_ids(
                days=self.item_bank_inactive_days
            )
            if self.item_bank_inactive_days > 0
            else None
        )
        if player_id is not None:
            pid = str(player_id)
            if pid not in all_players:
                return {"status": "error", "message": f"Player {pid} not found."}
            target_ids = {pid}
        else:
            valid_scopes = {"active_season", "today_participants", "all_players"}
            if scope not in valid_scopes:
                return {"status": "error", "message": f"Invalid scope: {scope}"}

            if scope == "active_season":
                season = self.data_manager.get_current_season()
                if season is None:
                    return {"status": "error", "message": "No active season found."}
                season_scores = self.data_manager.get_season_scores(
                    season.season_id, limit=10000
                )
                target_ids = {str(s.player_id) for s in season_scores}
                if recent_active_ids is not None:
                    target_ids &= recent_active_ids | self._today_participant_ids()
            elif scope == "today_participants":
                if daily_question_id is None:
                    return {"status": "error", "message": "No active daily question."}
                target_ids = self._today_participant_ids()
            else:
                target_ids = {str(pid) for pid in all_players.keys()}

        banks = self.data_manager.get_all_item_banks()
        inactive_ids = self._inactive_bank_holder_ids(
            banks, recent_active_ids=recent_active_ids
        )
        already_granted = (
            set()
            if force
            else {
                str(pid)
                for pid, bank in banks.items()
                if bank and str(pid) not in inactive_ids
            }
        )
        will_skip = len(target_ids & already_granted)
        return {
            "status": "ok",
            "all_players": all_players,
            "target_ids": target_ids,
            "banks": banks,
            "inactive_ids": inactive_ids,
            "already_granted": already_granted,
            "eligible": len(target_ids),
            "will_grant": len(target_ids) - will_skip,
            "skipped": will_skip,
        }

    def preview_roll_powerups(
        self,
        scope: str = "active_season",
        daily_question_id: int | None = None,
        player_id: str | None = None,
        force: bool = False,
    ) -> dict:
        """Return scope and eligible player counts without rolling any items."""
        resolved = self._resolve_roll_powerups_targets(
            scope=scope,
            daily_question_id=daily_question_id,
            player_id=player_id,
            force=force,
        )
        if resolved.get("status") == "error":
            return resolved
        return {
            "status": "ok",
            "scope": scope,
            "player_id": player_id,
            "force": force,
            "eligible": resolved["eligible"],
            "will_grant": resolved["will_grant"],
            "skipped": resolved["skipped"],
        }

    @serialize_game_action
    def roll_powerups(
        self,
        scope: str = "active_season",
        daily_question_id: int | None = None,
        player_id: str | None = None,
        force: bool = False,
        rng=None,
    ) -> dict:
        """Roll and save 1 Mystery Box for eligible players (or a single player_id).

        By default skips players who already hold an item; pass force=True to
        roll anyway (rotating full banks via the reducer).
        """
        resolved = self._resolve_roll_powerups_targets(
            scope=scope,
            daily_question_id=daily_question_id,
            player_id=player_id,
            force=force,
        )
        if resolved.get("status") == "error":
            return resolved

        target_ids = resolved["target_ids"]
        if not target_ids:
            return {
                "status": "ok",
                "scope": scope,
                "player_id": player_id,
                "force": force,
                "eligible": 0,
                "granted": {},
                "rotated_out": {},
                "skipped": 0,
            }

        all_players = resolved["all_players"]
        banks = resolved["banks"]
        inactive_ids = resolved["inactive_ids"]
        already_granted = resolved["already_granted"]
        scores = (
            self._active_participant_scores(all_players, include_ids=target_ids)
            if player_id is not None
            else self._participant_standings_scores(target_ids, all_players)
        )
        synthetic_state = {pid: DailyPlayerState(guesses_count=1) for pid in target_ids}

        settlement = self.reducer.settle_mystery_boxes(
            banks,
            synthetic_state,
            streak_resets=(),
            inactive_ids=inactive_ids,
            standings_scores=scores,
            already_granted=already_granted,
            rng=rng,
            expire_unacted_heist=False,
        )

        if settlement.granted_items or settlement.cleared_banks:
            with self.data_manager.transaction():
                for pid, new_bank in settlement.item_banks.items():
                    if new_bank == banks.get(pid, []):
                        continue
                    self.player_manager.set_item_bank(pid, new_bank)
                    if daily_question_id is not None:
                        self.data_manager.update_daily_snapshot_item_bank(
                            daily_question_id, pid, new_bank
                        )
                for pid, item in settlement.granted_items.items():
                    self.data_manager.log_powerup_usage(
                        pid, f"admin_grant:{item}", None, daily_question_id
                    )

        return {
            "status": "ok",
            "scope": scope,
            "player_id": player_id,
            "force": force,
            "eligible": len(target_ids),
            "granted": settlement.granted_items,
            "rotated_out": settlement.rotated_out,
            "skipped": len(target_ids) - len(settlement.granted_items),
        }


def format_roll_powerups_result(
    result: dict,
    *,
    target_label: str | None = None,
) -> str:
    """Format the counts-only summary of a ``PowerUpManager.roll_powerups`` call."""
    if result.get("status") == "error":
        return f"Error: {result['message']}"

    granted = result["granted"]
    target_line = (
        f"Target: {target_label}"
        if target_label is not None
        else f"Scope: `{result['scope']}`"
    )
    if result.get("force"):
        target_line += " (force: True)"
    lines = [
        "✅ **Mystery Boxes rolled & saved**",
        target_line,
        f"Eligible: {result['eligible']} | Granted: {len(granted)} | Skipped (non-empty): {result['skipped']}",
    ]
    if result["rotated_out"]:
        lines.append(f"Rotated out (full bank): {len(result['rotated_out'])}")
    return "\n".join(lines)
