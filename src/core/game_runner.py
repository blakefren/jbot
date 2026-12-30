import re
from contextlib import nullcontext

from collections import defaultdict
from datetime import datetime
from typing import Optional
from src.core.player_manager import PlayerManager
from src.core.subscriber import Subscriber
import logging
from src.core.data_manager import DataManager
from src.core.powerup import PowerUpManager
from data.readers.question_selector import QuestionSelector
from data.readers.question import Question
from src.core.guess_handler import GuessHandler
from src.cfg.main import ConfigReader
from src.core.scoring import ScoreCalculator
from src.core.daily_game_simulator import DailyGameSimulator
from src.core.events import GuessEvent, PowerUpEvent
from src.core.answer_checker import AnswerChecker
from src.core.base_manager import serialize_game_action
from src.core.utils import parse_timestamp
from src.core.season_manager import SeasonManager
from src.core.leaderboard import (
    LeaderboardRow,
    LeaderboardRenderer,
    compute_rank_deltas,
)


class _QuestionSetupFailed(Exception):
    pass


class _QuestionSetupAborted(Exception):
    pass


class GameRunner:
    """
    Base class to represent the game logic.
    Manages the subscribed players and interacts with the question selector.
    """

    def __init__(
        self,
        question_selector: QuestionSelector,
        data_manager: DataManager,
        player_manager: PlayerManager = None,
    ):
        self.question_selector = question_selector
        self.data_manager = data_manager
        self.player_manager = player_manager or PlayerManager(self.data_manager)
        self.subscribed_contexts = self.data_manager.get_all_subscribers()
        self.daily_q = None
        self.daily_question_id = None
        self.question_db_id = None  # Database ID from questions table
        self.managers = {}
        self.config = ConfigReader()
        self.reminder_time = None
        self.guess_handler = None
        self.answer_checker = AnswerChecker()

        # Initialize PowerUpManager (always enabled)
        self.managers["powerup"] = PowerUpManager(
            self.player_manager, self.data_manager
        )
        logging.info("PowerUpManager enabled.")

        # Initialize SeasonManager (enabled via config flag)
        self.season_manager = SeasonManager(self.data_manager, self.config)
        if self.season_manager.is_enabled():
            logging.info("SeasonManager enabled.")
        else:
            logging.info("SeasonManager disabled (JBOT_ENABLE_SEASONS=False).")

        # Pending season announcements to be broadcast on next morning message
        self.pending_season_announcements: list[str] = []
        # Short note to prepend to the morning message (e.g. season ending reminder)
        self.pending_morning_note: Optional[str] = None
        # Season announcements to be broadcast after the evening message
        self.pending_evening_announcements: list[str] = []
        self._crowd_wisdom_summary: dict | None = None

    def _get_valid_question(self) -> Question:
        """
        Helper method to find a valid question, retrying if necessary.
        Logs invalid questions as used.
        """
        used_hashes = self.data_manager.get_used_question_hashes()
        used_external_ids = self.data_manager.get_used_external_ids()
        today = self.data_manager.get_today()
        # Fetch configured days of answers to avoid duplicates in AI generation
        history_days = int(self.config.get("JBOT_RIDDLE_HISTORY_DAYS"))
        recent_answers = self.data_manager.get_recent_answers(limit=history_days)

        retries = int(self.config.get("JBOT_QUESTION_RETRIES"))

        for _ in range(retries):
            question = self.question_selector.get_random_question(
                exclude_hashes=used_hashes,
                previous_answers=recent_answers,
                exclude_external_ids=used_external_ids,
                target_date=today,
            )

            if not question:
                logging.warning("No questions available.")
                return None

            if not question.is_valid:
                logging.info(f"Skipping invalid question: {question.question}")
                # Log it as used so we don't pick it again
                # Append (Invalid) to source to distinguish in DB
                question.data_source += " (Invalid)"
                self.data_manager.log_daily_question(question, mark_as_used_only=True)
                used_hashes.add(str(question.id))
                if question.external_id:
                    used_external_ids.add(question.external_id)
                continue

            return question

        logging.warning(f"Could not find a valid question after {retries} attempts.")
        return None

    def _setup_new_question(
        self, force_new: bool = False, only_if_unsolved: bool = False
    ) -> bool:
        """
        Selects a question, generates a hint, logs it, and wires up game state.
        Shared by set_daily_question (fresh day) and reset_daily_question (skip).

        When force_new=True (skip scenario) and a question is already active,
        rolls back all DB-persisted state (scores, streaks, season stats,
        pending_rest_multiplier, item_bank) to the snapshot taken at the start
        of that question.

        When only_if_unsolved=True (auto-skip scenario), aborts without modifying
        state if a correct guess exists for the current question either before
        selection or by the time the transaction lock is acquired.

        Returns True on success, False if aborted, no valid question, or logging fails.
        """
        # Capture before anything overwrites self.daily_question_id.
        old_question_id = self.daily_question_id if force_new else None

        if (
            only_if_unsolved
            and old_question_id is not None
            and self.data_manager.get_daily_correct_solver_ids(old_question_id)
        ):
            logging.info(
                "Auto-skip skipped: question %s already has a correct solver.",
                old_question_id,
            )
            return False

        new_daily_q = self._get_valid_question()
        if not (new_daily_q and new_daily_q.is_valid):
            return False

        original_hint = new_daily_q.hint
        logging.info(f"Generating hint for question {new_daily_q.id}...")
        try:
            new_hint = self.question_selector.get_hint_from_gemini(new_daily_q)
            if new_hint:
                new_daily_q.hint = new_hint
                logging.info(
                    f"Successfully generated hint for question {new_daily_q.id}."
                )
            elif original_hint:
                logging.warning(
                    f"Hint generation returned empty result for question {new_daily_q.id}. Using original hint."
                )
            else:
                logging.warning(
                    f"Hint generation returned empty result for question {new_daily_q.id} and no original hint available."
                )
        except Exception as e:
            if original_hint:
                logging.error(
                    f"Error generating hint for question {new_daily_q.id}: {e}. Using original hint."
                )
            else:
                logging.error(
                    f"Error generating hint for question {new_daily_q.id}: {e}. No original hint available."
                )

        action_lock = getattr(self.data_manager, "game_action_lock", None)
        manager_snapshots = []
        with action_lock if action_lock is not None else nullcontext():
            for manager in self.managers.values():
                if getattr(type(manager), "snapshot_transaction_state", None):
                    manager_snapshots.append(
                        (manager, manager.snapshot_transaction_state())
                    )

            try:
                with self.data_manager.transaction():
                    if (
                        only_if_unsolved
                        and old_question_id is not None
                        and self.data_manager.get_daily_correct_solver_ids(
                            old_question_id
                        )
                    ):
                        raise _QuestionSetupAborted

                    if old_question_id is not None:
                        powerup_manager = self.managers.get("powerup")
                        if powerup_manager:
                            powerup_manager.rollback_to_snapshot(old_question_id)

                    new_daily_question_id = self.data_manager.log_daily_question(
                        new_daily_q, force_new=force_new
                    )
                    new_question_db_id = None
                    daily_question_data = self.data_manager.get_todays_daily_question()
                    if daily_question_data:
                        (
                            new_daily_q,
                            new_daily_question_id,
                            new_question_db_id,
                        ) = daily_question_data

                    if new_daily_question_id is None:
                        raise _QuestionSetupFailed

                    for manager in self.managers.values():
                        if hasattr(manager, "reset_daily_state"):
                            manager.reset_daily_state()
            except _QuestionSetupAborted:
                for manager, state_snapshot in manager_snapshots:
                    manager.restore_transaction_state(state_snapshot)
                logging.info(
                    "Auto-skip aborted: a correct guess was submitted for question %s before replacement completed.",
                    old_question_id,
                )
                return False
            except _QuestionSetupFailed:
                for manager, state_snapshot in manager_snapshots:
                    manager.restore_transaction_state(state_snapshot)
                logging.error("Failed to log new daily question.")
                return False
            except BaseException:
                for manager, state_snapshot in manager_snapshots:
                    manager.restore_transaction_state(state_snapshot)
                raise

        self.daily_q = new_daily_q
        self.daily_question_id = new_daily_question_id
        self.question_db_id = new_question_db_id
        self._crowd_wisdom_summary = None
        logging.info(f"Daily question set with ID: {self.daily_question_id}")

        self._build_guess_handler()
        return True

    def reset_daily_question(self) -> bool:
        """
        Resets the daily question by selecting a new one.
        This is intended for admin use to skip a problematic or unwanted question.
        Prior guesses/powerup state for the skipped question are not carried over.
        """
        logging.info("Admin triggered reset of daily question.")
        result = self._setup_new_question(force_new=True)
        if result:
            logging.info(f"Daily question reset to new ID: {self.daily_question_id}")
        return result

    def auto_skip_if_unsolved(self) -> bool:
        """
        Automatically skips the current daily question if no player has
        submitted a correct guess yet.

        Returns True if the question was skipped and replaced, False otherwise.
        """
        if not self.daily_q or self.daily_question_id is None:
            logging.warning("Auto-skip: No active daily question.")
            return False
        if self.data_manager.get_daily_correct_solver_ids(self.daily_question_id):
            logging.info(
                "Auto-skip skipped: question %s already has a correct solver.",
                self.daily_question_id,
            )
            return False

        logging.info(
            "Auto-skip triggered: no correct guesses for question %s.",
            self.daily_question_id,
        )
        result = self._setup_new_question(force_new=True, only_if_unsolved=True)
        if result:
            logging.info(
                f"Auto-skip replaced daily question with new ID: {self.daily_question_id}"
            )
        return result

    def get_skip_reveal_message(self, auto: bool = False) -> str:
        """
        Build the public answer-reveal message for the currently active question
        before it is replaced by a skip.
        """
        if not self.daily_q:
            return ""
        header = (
            "No one has answered today's question correctly yet, so it has been automatically skipped!"
            if auto
            else "The daily question has been skipped."
        )
        return f"{header}\n{self.format_answer(self.daily_q).rstrip()}"

    def regenerate_hint_if_missing(self) -> bool:
        """
        Tries to generate a hint if the current question has no hint set.

        Used by the reminder task to recover from a hint generation failure that
        occurred at morning preparation time. Persists the new hint to the DB on
        success.

        Note: This is a blocking call. Callers from async tasks should wrap it
        via asyncio.to_thread().

        Returns:
            True if the question already had a hint or a new one was generated.
            False if no hint could be generated.
        """
        if not self.daily_q:
            return False
        if self.daily_q.hint:
            return True  # Nothing to do

        logging.info(
            f"Attempting to regenerate missing hint for question {self.daily_q.id} at reminder time..."
        )
        try:
            new_hint = self.question_selector.get_hint_from_gemini(self.daily_q)
            if new_hint:
                self.daily_q.hint = new_hint
                if self.daily_question_id:
                    self.data_manager.update_daily_question_hint(
                        self.daily_question_id, new_hint
                    )
                logging.info(
                    f"Successfully regenerated hint for question {self.daily_q.id}."
                )
                return True
            else:
                logging.warning(
                    f"Hint regeneration at reminder time returned empty result "
                    f"for question {self.daily_q.id}."
                )
                return False
        except Exception as e:
            logging.error(
                f"Error regenerating hint at reminder time for question {self.daily_q.id}: {e}"
            )
            return False

    def set_daily_question(self):
        """
        Sets the daily question for today, generating a hint if needed.

        Note: Hint generation can block for 10+ seconds. Future improvement:
        make this async to prevent blocking Discord's event loop.
        """
        logging.debug(f"GameRunner.set_daily_question.")

        # Check for season transition (end old season, create new one if needed).
        # Must run before the question is set so scores are attributed to the
        # correct season from the start of the day.
        try:
            transitioned, season_msgs = self.season_manager.check_season_transition()
            self.pending_season_announcements.extend(season_msgs)

            # Check for season ending soon reminder (only when no transition today)
            if not transitioned:
                reminder = self.season_manager.get_reminder_announcement()
                if reminder:
                    self.pending_morning_note = reminder
        except Exception as e:
            logging.warning(f"Season transition check failed, skipping: {e}")

        # Check for an existing daily question ID for today
        daily_question_data = self.data_manager.get_todays_daily_question()
        if daily_question_data:
            (
                self.daily_q,
                self.daily_question_id,
                self.question_db_id,
            ) = daily_question_data
            logging.info(
                f"Daily question already set with ID: {self.daily_question_id}"
            )
            try:
                self.restore_game_state()
                logging.info(f"Game state restored")
            except Exception as e:
                logging.error(f"Failed to restore game state: {e}")
            self._build_guess_handler()
            return

        self._setup_new_question()

    @serialize_game_action
    def end_daily_game(self):
        """
        Ends the daily game by clearing the current question and resetting manager states.
        """
        logging.info("Ending daily game.")

        if self.daily_question_id:
            powerup_manager = self.managers.get("powerup")
            state_snapshot = (
                powerup_manager.snapshot_transaction_state()
                if powerup_manager
                else None
            )
            try:
                with self.data_manager.transaction():
                    if powerup_manager:
                        snapshot = self.data_manager.get_daily_snapshot(
                            self.daily_question_id
                        )
                        initial_players = (
                            snapshot
                            if snapshot is not None
                            else self.player_manager.get_all_players()
                        )
                        previous_question_id = (
                            self.data_manager.get_previous_daily_question_id(
                                self.daily_question_id
                            )
                        )
                        previous_keepers = (
                            self.data_manager.get_streak_keepers(previous_question_id)
                            if previous_question_id is not None
                            else set()
                        )
                        already_awarded_shield_ids = (
                            self.data_manager.get_shield_bonus_awarded_user_ids(
                                self.daily_question_id
                            )
                        )
                        transition = powerup_manager.reduce_end_of_day(
                            initial_players,
                            prev_streak_keepers=previous_keepers,
                            apply_crowd_wisdom=False,
                            already_awarded_shield=already_awarded_shield_ids,
                        )
                        for user_id in transition.streak_resets:
                            self.player_manager.reset_streak(user_id)
                        for user_id, bonus in transition.shield_bonuses.items():
                            self.player_manager.update_score(user_id, bonus)
                            self.data_manager.log_powerup_usage(
                                user_id, "shield_bonus", None, self.daily_question_id
                            )
                        powerup_manager.settle_mystery_boxes(
                            transition.streak_resets, self.daily_question_id
                        )
                    self.data_manager.clear_stale_rest_multipliers(
                        self.daily_question_id
                    )
            except BaseException:
                if powerup_manager:
                    powerup_manager.restore_transaction_state(state_snapshot)
                raise

        # Check for end-of-season announcement (fires on the last day, evening)
        try:
            end_msg = self.season_manager.get_season_end_announcement()
            if end_msg:
                self.pending_evening_announcements.append(end_msg)
        except Exception as e:
            logging.warning(f"Season end announcement check failed: {e}")

        self.daily_q = None
        self.daily_question_id = None
        self.question_db_id = None
        self.guess_handler = None
        self._crowd_wisdom_summary = None

        for manager in self.managers.values():
            if hasattr(manager, "reset_daily_state"):
                manager.reset_daily_state()

    def _build_guess_handler(self):
        """Constructs and caches the GuessHandler for the current question day."""
        self.guess_handler = GuessHandler(
            self.data_manager,
            self.player_manager,
            self.daily_q,
            self.daily_question_id,
            self.managers,
            reminder_time=self.reminder_time,
            config=self.config,
            answer_checker=self.answer_checker,
            season_manager=self.season_manager,
            question_db_id=self.question_db_id,
        )

    def add_subscriber(self, subscriber: Subscriber):
        self.data_manager.save_subscriber(subscriber)
        self.subscribed_contexts.add(subscriber)

    def remove_subscriber(self, subscriber: Subscriber):
        self.data_manager.delete_subscriber(subscriber)
        self.subscribed_contexts.discard(subscriber)

    def get_subscribed_users(self):
        return self.subscribed_contexts

    def _fetch_daily_events(self, daily_question_id: int) -> list:
        """
        Fetches and parses all game events (guesses and powerups) for a given daily question.
        """
        guesses = self.data_manager.get_guesses_for_daily_question(daily_question_id)
        powerups = self.data_manager.get_powerup_usages_for_question(daily_question_id)

        events = []
        for g in guesses:
            ts = parse_timestamp(g["guessed_at"])
            events.append(
                GuessEvent(
                    ts,
                    g["player_id"],
                    g["guess_text"],
                    event_sequence=g.get("event_sequence"),
                )
            )

        for p in powerups:
            ts = parse_timestamp(p["used_at"])
            target = p["target_user_id"]
            events.append(
                PowerUpEvent(
                    ts,
                    p["user_id"],
                    p["powerup_type"],
                    target,
                    event_sequence=p.get("event_sequence"),
                )
            )

        return sorted(
            events,
            key=lambda event: (
                event.event_sequence is not None,
                (
                    event.event_sequence
                    if event.event_sequence is not None
                    else event.timestamp
                ),
            ),
        )

    def restore_game_state(self):
        """
        Restores the game state from the database using DailyGameSimulator.
        """
        logging.info("Restoring game state from database...")
        if not self.daily_question_id:
            logging.warning("Cannot restore state without a daily question ID.")
            return

        # 1. Fetch all events for the day
        events = self._fetch_daily_events(self.daily_question_id)

        # Use the start-of-day snapshot so events are replayed against
        # pre-question scores and streaks. If no snapshot exists (e.g. very old
        # session), fall back to current player state.
        snapshot = self.data_manager.get_daily_snapshot(self.daily_question_id)
        initial_players = (
            snapshot if snapshot is not None else self.data_manager.get_all_players()
        )

        answers = [self.daily_q.answer] + self.data_manager.get_alternative_answers(
            self.question_db_id
        )
        hint_ts = parse_timestamp(
            self.data_manager.get_hint_sent_timestamp(self.daily_question_id)
        )

        simulator = DailyGameSimulator(
            self.daily_q,
            answers,
            hint_ts,
            events,
            initial_players,
            self.config,
            answer_checker=self.answer_checker,
        )

        # Run simulation (without end_of_day logic)
        simulator.run(apply_end_of_day=False)

        # Now restore state to PowerUpManager
        for player_id, state in simulator.daily_state.items():
            self.managers["powerup"].restore_daily_state(player_id, state)

    def handle_guess(
        self, player_id: int, player_name: str, guess: str
    ) -> tuple[bool, int, int, list[str]]:
        """
        Handles the answer submitted by a player by delegating to GuessHandler.

        Args:
            player_id (int): The Discord ID of the player.
            player_name (str): The Discord display name of the player.
            guess (str): The player's guess.

        Returns:
            tuple: (is_correct, num_guesses, points_earned, bonus_messages)

        Raises:
            AlreadyAnsweredCorrectlyError: If the player has already answered correctly.
        """
        if not self.daily_q:
            return False, 0, 0, []  # No active question

        if not self.guess_handler:
            self._build_guess_handler()
        return self.guess_handler.handle_guess(player_id, player_name, guess)

    def _build_daily_badges(
        self, daily_question_id: int, show_daily_bonuses: bool
    ) -> dict[str, list[str]]:
        """
        Queries the DB and assembles per-player badge emoji lists for the leaderboard.
        Badge order per player: first_try → before_hint → fastest → rest_wakeup → powerup.
        Returns a dict mapping player_id to a list of emoji strings.
        """
        result: dict[str, list[str]] = defaultdict(list)

        players_answered_correctly_today: set = set()

        if show_daily_bonuses and daily_question_id:
            all_guesses = self.data_manager.read_guess_history()
            daily_correct_guesses = [
                g
                for g in all_guesses
                if g.get("daily_question_id") == daily_question_id
                and g.get("is_correct")
            ]
            players_answered_correctly_today = {
                g["player_id"] for g in daily_correct_guesses
            }
            # Tie-break same-second guesses by insertion order, like replay does.
            daily_correct_guesses.sort(
                key=lambda x: (x.get("guessed_at"), x.get("id") or 0)
            )
            # Multiple correct guesses per player (e.g. after add_answer) must
            # only count once: keep each player's earliest correct guess.
            seen_players: set = set()
            unique_correct_guesses = []
            for g in daily_correct_guesses:
                if g["player_id"] not in seen_players:
                    seen_players.add(g["player_id"])
                    unique_correct_guesses.append(g)
            daily_correct_guesses = unique_correct_guesses

            emoji_first_try = self.config.get("JBOT_EMOJI_FIRST_TRY")
            first_try_solvers = self.data_manager.get_first_try_solvers(
                daily_question_id
            )
            for p in first_try_solvers:
                result[p["id"]].append(emoji_first_try)

            hint_timestamp_str = self.data_manager.get_hint_sent_timestamp(
                daily_question_id
            )
            emoji_before_hint = self.config.get("JBOT_EMOJI_BEFORE_HINT")
            for g in daily_correct_guesses:
                if hint_timestamp_str:
                    # Same-second guesses count as before the hint, as in replay.
                    if g.get("guessed_at") <= hint_timestamp_str:
                        result[g["player_id"]].append(emoji_before_hint)
                else:
                    result[g["player_id"]].append(emoji_before_hint)

            emoji_fastest = self.config.get("JBOT_EMOJI_FASTEST")
            emoji_fastest_csv_raw = self.config.get("JBOT_EMOJI_FASTEST_CSV", "")
            emoji_fastest_list = (
                [e.strip() for e in emoji_fastest_csv_raw.split(",") if e.strip()]
                if emoji_fastest_csv_raw
                else []
            )
            fastest_csv_raw = self.config.get("JBOT_BONUS_FASTEST_CSV", "")
            num_fastest_ranks = (
                len([x for x in fastest_csv_raw.split(",") if x.strip()])
                if fastest_csv_raw
                else 1
            )
            for rank, guess in enumerate(
                daily_correct_guesses[:num_fastest_ranks], start=1
            ):
                badge = (
                    emoji_fastest_list[rank - 1]
                    if 0 < rank <= len(emoji_fastest_list)
                    else emoji_fastest
                )
                result[guess["player_id"]].append(badge)

            emoji_rest_wakeup = self.config.get("JBOT_EMOJI_REST_WAKEUP")
            if daily_question_id:
                powerups_for_wakeup = self.data_manager.get_powerup_usages_for_question(
                    daily_question_id
                )
                for p in powerups_for_wakeup:
                    if p["powerup_type"] == "rest_wakeup":
                        result[p["user_id"]].append(emoji_rest_wakeup)

        # Powerup badges (shown regardless of show_daily_bonuses, but only rendered
        # when show_daily_bonuses=True — see leaderboard caller)
        if daily_question_id:
            emoji_rest = self.config.get("JBOT_EMOJI_REST", "😴")
            emoji_freebie = self.config.get("JBOT_EMOJI_FREEBIE", "🪙")
            emoji_shield = self.config.get("JBOT_EMOJI_SHIELD", "🛡️")
            emoji_shield_payout = self.config.get("JBOT_EMOJI_SHIELD_PAYOUT", "💰")
            emoji_whiff = self.config.get("JBOT_EMOJI_WHIFF", "💨")
            emoji_robbed = self.config.get("JBOT_EMOJI_ROBBED", "💸")
            emoji_boost = self.config.get("JBOT_EMOJI_BOOST", "🚀")
            emoji_superboost = self.config.get("JBOT_EMOJI_SUPERBOOST", "🌟")
            attack_emojis = {
                "pickpocket": self.config.get("JBOT_EMOJI_PICKPOCKET", "🎲"),
                "steal": self.config.get("JBOT_EMOJI_STEAL", "🥷"),
                "heist": self.config.get("JBOT_EMOJI_HEIST", "👑"),
            }

            powerups = self.data_manager.get_powerup_usages_for_question(
                daily_question_id
            )
            shield_payout_users = {
                p["user_id"] for p in powerups if p["powerup_type"] == "shield_bonus"
            }

            # Replay correct guesses and power-ups in canonical order to detect
            # attacks deflected by Shield (tier 1) or Superboost (tier 2), matching
            # GameReducer._resolve_attack and attack_already_landed semantics.
            deflected_attack_ids: set = set()
            if show_daily_bonuses and players_answered_correctly_today:

                def _is_deflected(attack_type: str, tier: int) -> bool:
                    return (attack_type in {"pickpocket", "steal"} and tier >= 1) or (
                        attack_type == "heist" and tier >= 2
                    )

                timeline = [
                    (
                        (
                            g.get("event_sequence") is not None,
                            (
                                g.get("event_sequence")
                                if g.get("event_sequence") is not None
                                else g.get("guessed_at") or ""
                            ),
                            0,
                            g.get("id") or 0,
                        ),
                        "guess",
                        g,
                    )
                    for g in daily_correct_guesses
                ] + [
                    (
                        (
                            p.get("event_sequence") is not None,
                            (
                                p.get("event_sequence")
                                if p.get("event_sequence") is not None
                                else p.get("used_at") or ""
                            ),
                            1,
                            p.get("id") or 0,
                        ),
                        "powerup",
                        p,
                    )
                    for p in powerups
                ]
                timeline.sort(key=lambda item: item[0])

                solved: set[str] = set()
                shield_tier: dict[str, int] = defaultdict(int)
                incoming_attack: dict[str, tuple[int | None, str]] = {}
                for _, kind, payload in timeline:
                    if kind == "guess":
                        pid = payload["player_id"]
                        solved.add(pid)
                        if pid in incoming_attack:
                            attack_row_id, attack_type = incoming_attack[pid]
                            if _is_deflected(attack_type, shield_tier[pid]):
                                deflected_attack_ids.add(attack_row_id)
                    else:
                        pt = payload["powerup_type"]
                        uid = payload["user_id"]
                        tid = payload["target_user_id"]
                        if pt == "shield":
                            if shield_tier[uid] < 1:
                                shield_tier[uid] = 1
                        elif pt == "superboost":
                            if not (uid in solved and uid in incoming_attack):
                                shield_tier[uid] = 2
                        elif pt in attack_emojis and tid:
                            attack_row_id = payload.get("id")
                            incoming_attack[tid] = (attack_row_id, pt)
                            if tid in solved and _is_deflected(pt, shield_tier[tid]):
                                deflected_attack_ids.add(attack_row_id)

            for p in powerups:
                p_type = p["powerup_type"]
                user_id = p["user_id"]
                target_id = p["target_user_id"]

                if p_type in attack_emojis:
                    attack_emoji = attack_emojis[p_type]
                    if show_daily_bonuses:
                        if (
                            target_id
                            and target_id in players_answered_correctly_today
                            and p.get("id") not in deflected_attack_ids
                        ):
                            result[user_id].append(attack_emoji)
                            result[target_id].append(emoji_robbed)
                        else:
                            result[user_id].append(emoji_whiff)
                    else:
                        result[user_id].append(attack_emoji)
                        if target_id:
                            result[target_id].append(emoji_robbed)
                elif p_type == "rest":
                    result[user_id].append(emoji_rest)
                elif p_type == "freebie":
                    result[user_id].append(emoji_freebie)
                elif p_type == "boost":
                    result[user_id].append(emoji_boost)
                elif p_type == "superboost":
                    result[user_id].append(emoji_superboost)
                elif p_type == "shield":
                    if show_daily_bonuses and user_id in shield_payout_users:
                        result[user_id].append(emoji_shield_payout)
                    else:
                        result[user_id].append(emoji_shield)

        return dict(result)

    def _resolve_guild_name(self, player_id: str, fallback: str, guild) -> str:
        """Return the guild display name for player_id, or fallback if unavailable."""
        if guild:
            try:
                member = guild.get_member(int(player_id))
                if member:
                    return member.nick if member.nick else member.display_name
            except Exception as e:
                logging.warning(f"Could not resolve player name for {player_id}: {e}")
        return fallback

    def get_scores_leaderboard(self, guild=None, show_daily_bonuses=False) -> str:
        """Returns the all-time leaderboard as a formatted code-block string."""
        player_scores = self.data_manager.get_player_scores()
        if not player_scores:
            return "No scores available yet."

        all_streaks = {
            s["id"]: s["answer_streak"] for s in self.data_manager.get_player_streaks()
        }
        # Only show broken-streak / grace indicators in the evening (show_daily_bonuses).
        # In the morning nobody has answered yet, so keepers would be empty and
        # every player would incorrectly appear to have a broken streak.
        if show_daily_bonuses and self.daily_question_id:
            keepers = self.data_manager.get_streak_keepers(self.daily_question_id)
            grace_players = self.data_manager.get_grace_period_players(
                self.daily_question_id
            )
            broken_streaks = {
                pid: s
                for pid, s in all_streaks.items()
                if pid not in keepers and pid not in grace_players
            }
            grace_streaks = {
                pid: s for pid, s in all_streaks.items() if pid in grace_players
            }
            streaks = {pid: s for pid, s in all_streaks.items() if pid in keepers}
        else:
            streaks = all_streaks
            broken_streaks = {}
            grace_streaks = {}

        badge_map = self._build_daily_badges(self.daily_question_id, show_daily_bonuses)

        rank_deltas: dict[str, int] = {}
        show_rank_changes = False
        if show_daily_bonuses and self.daily_question_id:
            snapshot = self.data_manager.get_daily_snapshot(self.daily_question_id)
            if snapshot:
                current_scores = {p["id"]: p["score"] for p in player_scores}
                previous_scores = {pid: p.score for pid, p in snapshot.items()}
                rank_deltas = compute_rank_deltas(current_scores, previous_scores)
                show_rank_changes = bool(rank_deltas)

        rows = []
        for player in player_scores:
            pid = player["id"]
            name = self._resolve_guild_name(pid, player["name"], guild)
            badges = "".join(badge_map.get(pid, [])) if show_daily_bonuses else ""
            rows.append(
                LeaderboardRow(
                    display_name=name,
                    score=player["score"],
                    streak=streaks.get(pid, 0),
                    broken_streak=broken_streaks.get(pid, 0),
                    grace_streak=grace_streaks.get(pid, 0),
                    badges=badges,
                    rank_delta=rank_deltas.get(pid, 0),
                )
            )

        rows.sort(key=lambda r: (-r.score, r.display_name))
        renderer = LeaderboardRenderer()
        return renderer.render(
            rows,
            show_badges=show_daily_bonuses,
            show_rank_changes=show_rank_changes,
            streak_emoji=self.config.get("JBOT_EMOJI_STREAK"),
            broken_streak_emoji=self.config.get("JBOT_EMOJI_STREAK_BROKEN", "💔"),
            grace_streak_emoji=self.config.get("JBOT_EMOJI_STREAK_GRACE", "🧊"),
        )

    def format_season_leaderboard(
        self, season, guild=None, show_daily_bonuses=False
    ) -> str:
        """Format a season's leaderboard as a display string."""
        current_day, total_days = self.season_manager.get_season_progress(season)
        entries = self.season_manager.get_season_leaderboard(season.season_id)
        season_header = (
            f"**-- {season.season_name} (Day {current_day}/{total_days}) --**"
        )
        if not entries:
            return f"{season_header}\nNo scores this season yet."

        # Only show broken-streak / grace indicators in the evening (show_daily_bonuses).
        keepers: set[str] = set()
        grace_players: set[str] = set()
        if show_daily_bonuses and self.daily_question_id:
            keepers = self.data_manager.get_streak_keepers(self.daily_question_id)
            grace_players = self.data_manager.get_grace_period_players(
                self.daily_question_id
            )

        badge_map = self._build_daily_badges(self.daily_question_id, show_daily_bonuses)

        rank_deltas: dict[str, int] = {}
        show_rank_changes = False
        if show_daily_bonuses and self.daily_question_id:
            snapshot = self.data_manager.get_daily_snapshot(self.daily_question_id)
            if snapshot:
                current_scores = {
                    score_entry.player_id: score_entry.points
                    for score_entry, _ in entries
                }
                previous_scores = {pid: p.season_score for pid, p in snapshot.items()}
                rank_deltas = compute_rank_deltas(current_scores, previous_scores)
                show_rank_changes = bool(rank_deltas)

        rows = []
        for score_entry, player_name in entries:
            name = self._resolve_guild_name(score_entry.player_id, player_name, guild)
            pid = score_entry.player_id
            in_keepers = pid in keepers or not show_daily_bonuses
            in_grace = pid in grace_players and show_daily_bonuses
            streak = score_entry.current_streak if in_keepers else 0
            grace = score_entry.current_streak if in_grace else 0
            broken = (
                score_entry.current_streak
                if not in_keepers and not in_grace and score_entry.current_streak > 0
                else 0
            )
            badges = "".join(badge_map.get(pid, [])) if show_daily_bonuses else ""
            rows.append(
                LeaderboardRow(
                    display_name=name,
                    score=score_entry.points,
                    streak=streak,
                    broken_streak=broken,
                    grace_streak=grace,
                    badges=badges,
                    rank_delta=rank_deltas.get(pid, 0),
                )
            )

        renderer = LeaderboardRenderer()
        lb_table = renderer.render(
            rows,
            show_badges=show_daily_bonuses,
            show_rank_changes=show_rank_changes,
            streak_emoji=self.config.get("JBOT_EMOJI_STREAK"),
            broken_streak_emoji=self.config.get("JBOT_EMOJI_STREAK_BROKEN", "💔"),
            grace_streak_emoji=self.config.get("JBOT_EMOJI_STREAK_GRACE", "🧊"),
        )
        return f"{season_header}\n{lb_table}"

    def get_alltime_season_leaderboard(self, guild=None) -> str:
        """Returns the all-time leaderboard (seasons enabled) with trophy badges."""
        entries = self.season_manager.get_all_time_leaderboard()
        if not entries:
            return "No scores yet."

        all_streaks = {
            s["id"]: s["answer_streak"] for s in self.data_manager.get_player_streaks()
        }

        rows = []
        for player_dict, player_name in entries:
            pid = player_dict["player_id"]
            name = self._resolve_guild_name(pid, player_name, guild)
            streak = all_streaks.get(pid, 0)

            counts = self.data_manager.get_trophy_counts(pid)
            trophy_parts = []
            if counts.get("gold"):
                trophy_parts.append(f"🥇×{counts['gold']}")
            if counts.get("silver"):
                trophy_parts.append(f"🥈×{counts['silver']}")
            if counts.get("bronze"):
                trophy_parts.append(f"🥉×{counts['bronze']}")

            rows.append(
                LeaderboardRow(
                    display_name=name,
                    score=player_dict["score"],
                    streak=streak,
                    badges=" ".join(trophy_parts),
                )
            )

        show_badges = any(r.badges for r in rows)
        renderer = LeaderboardRenderer()
        lb_table = renderer.render(
            rows,
            show_badges=show_badges,
            streak_emoji=self.config.get("JBOT_EMOJI_STREAK"),
        )
        return f"**-- All-Time Leaderboard --**\n{lb_table}"

    def get_active_leaderboard(
        self, guild=None, show_daily_bonuses=False, all_time=False
    ) -> str:
        """Return the appropriate leaderboard string based on season state and flags."""
        if self.season_manager.enabled:
            if all_time:
                return self.get_alltime_season_leaderboard(guild)
            current_season = self.season_manager.get_or_create_current_season()
            if current_season:
                return self.format_season_leaderboard(
                    current_season, guild, show_daily_bonuses
                )
        return self.get_scores_leaderboard(guild, show_daily_bonuses=show_daily_bonuses)

    def get_player_history(self, player_id: int, player_name: str) -> str:
        """Computes and formats the history/metrics string for a given player."""
        history = self.data_manager.read_guess_history(user_id=player_id)
        if not history:
            return f"No history found for {player_name}."

        total_guesses = len(history)
        correct_guesses = sum(1 for g in history if g["is_correct"])
        correct_rate = (
            (correct_guesses / total_guesses) * 100 if total_guesses > 0 else 0
        )

        player = self.player_manager.get_player(str(player_id))
        score = player.score if player else 0
        streak = player.answer_streak if player else 0
        pending_mult = player.pending_rest_multiplier if player else 0.0

        lines = [
            f"-- Your stats, {player_name} --",
            f"Score:         {score}",
            f"Streak:        {streak} day(s)",
            f"Correct:       {correct_guesses}/{total_guesses} ({correct_rate:.1f}%)",
        ]
        if pending_mult and pending_mult > 1.0:
            lines.append(f"Rest bonus:    ×{pending_mult} applies tomorrow")

        return "\n".join(lines)

    def format_question(self, question: Question) -> str:
        """Helper method to format a trivia question using standard format."""
        return self._format_full_message(
            "**--- Question! ---**",
            question,
            show_hint=False,
            show_answer=False,
        )

    def format_answer(self, question: Question) -> str:
        """Internal helper method to format a trivia answer."""
        min_display_size = 15
        pad_size = max(min_display_size - len(question.answer), 0) // 2
        padded_answer = question.answer.center(len(question.answer) + pad_size * 2, " ")
        base_msg = f"Answer: ||**{padded_answer}**||\n"

        if self.question_db_id is not None:
            alts = self.data_manager.get_alternative_answers(self.question_db_id)
            if alts:
                alts_str = ", ".join(f"||**{a}**||" for a in alts)
                base_msg += f"(Also accepted: {alts_str})\n"

        return base_msg

    def _format_full_message(
        self,
        header: str,
        question: Question,
        show_hint: bool = False,
        show_answer: bool = False,
        extra_content: str = "",
    ) -> str:
        """
        Unified helper to format game messages consistently.
        """
        msg = f"{header}\n\n"

        # Standard Question Block
        msg += f"Category: **{question.category}**\n"
        msg += f"Value: **${question.clue_value}**\n"
        msg += f"Question: **{question.question}**\n"

        if show_hint and question.hint:
            msg += f"Hint: ||**{question.hint}**||\n"

        if show_answer:
            msg += self.format_answer(question)

        if extra_content:
            msg += f"\n{extra_content}"

        return msg

    def get_morning_message_content(self) -> str:
        """Generates the text for the morning question announcement."""
        if not self.daily_q:
            return "No question available for today."
        return self.format_question(self.daily_q)

    def get_reminder_message_content(self, tag_unanswered: bool) -> str:
        """Generates the reminder message, including tagging players who haven't answered."""
        if not self.daily_q:
            return "No question to remind about."

        try:
            # Get players who have guessed
            all_guesses = self.data_manager.read_guess_history()
            daily_guesses = [
                g
                for g in all_guesses
                if g.get("daily_question_id") == self.daily_question_id
            ]
            player_ids_who_guessed = {g.get("player_id") for g in daily_guesses}
            all_players = self.player_manager.get_all_players()
            player_ids_all = set(k for k in all_players.keys())
            player_ids_not_guessed = player_ids_all - player_ids_who_guessed

            mentions = ""
            if tag_unanswered and player_ids_not_guessed:
                mentions = " ".join(
                    [f"<@{player_id}>" for player_id in player_ids_not_guessed]
                )

            return self._format_full_message(
                "Friendly reminder to get your guesses in!",
                self.daily_q,
                show_hint=True,
                show_answer=False,
                extra_content=mentions,
            )

        except Exception as e:
            logging.error(f"Error generating reminder message content: {e}")
            return f"Friendly reminder to get your guesses in!\nQuestion: {self.daily_q.question}"

    def _calculate_crowd_wisdom_summary(self) -> dict:
        """Compute today's crowd wisdom context."""
        if not self.daily_question_id:
            return {"multiplier": 0.0, "correct_solvers": 0, "active_participants": 0}

        score_calculator = ScoreCalculator(self.config)
        correct_solvers = len(
            self.data_manager.get_daily_correct_solver_ids(self.daily_question_id)
        )
        active_participants = self.data_manager.get_daily_active_participant_count(
            self.daily_question_id
        )
        multiplier = score_calculator.get_crowd_wisdom_multiplier(
            correct_solvers, active_participants
        )
        return {
            "multiplier": multiplier,
            "correct_solvers": correct_solvers,
            "active_participants": active_participants,
        }

    @serialize_game_action
    def apply_crowd_wisdom_bonus(self) -> dict:
        """
        Apply non-stealable crowd wisdom bonuses for today's correct solvers.
        Runs once per day at evening reveal time.
        """
        if not self.daily_question_id:
            summary = self._calculate_crowd_wisdom_summary()
            self._crowd_wisdom_summary = summary
            return summary

        powerup_manager = self.managers.get("powerup")
        if powerup_manager is None:
            summary = self._calculate_crowd_wisdom_summary()
            self._crowd_wisdom_summary = summary
            return summary

        state_snapshot = powerup_manager.snapshot_transaction_state()
        try:
            with self.data_manager.transaction():
                snapshot = self.data_manager.get_daily_snapshot(self.daily_question_id)
                initial_players = (
                    snapshot
                    if snapshot is not None
                    else self.player_manager.get_all_players()
                )
                already_awarded_user_ids = (
                    self.data_manager.get_crowd_wisdom_awarded_user_ids(
                        self.daily_question_id
                    )
                )
                already_awarded_shield_ids = (
                    self.data_manager.get_shield_bonus_awarded_user_ids(
                        self.daily_question_id
                    )
                )
                transition = powerup_manager.reduce_end_of_day(
                    initial_players,
                    apply_streak_resets=False,
                    apply_crowd_wisdom=True,
                    already_awarded_crowd_wisdom=already_awarded_user_ids,
                    already_awarded_shield=already_awarded_shield_ids,
                )
                for user_id, bonus in transition.shield_bonuses.items():
                    self.player_manager.update_score(user_id, bonus)
                    self.data_manager.log_powerup_usage(
                        user_id, "shield_bonus", None, self.daily_question_id
                    )
                for user_id, bonus in transition.crowd_wisdom_bonuses.items():
                    self.player_manager.update_score(user_id, bonus)
                    self.data_manager.log_powerup_usage(
                        user_id, "crowd_wisdom", None, self.daily_question_id
                    )
        except BaseException:
            powerup_manager.restore_transaction_state(state_snapshot)
            raise

        summary = {
            "multiplier": transition.crowd_wisdom_multiplier,
            "correct_solvers": transition.correct_solvers,
            "active_participants": transition.active_participants,
            "total_bonus_points": sum(transition.crowd_wisdom_bonuses.values()),
        }
        self._crowd_wisdom_summary = summary
        return summary

    def get_evening_message_content(self, guild=None) -> str:
        """Generates the evening message with answer and summary."""
        if not self.daily_q:
            return "No question to answer for today."

        all_guesses = self.data_manager.read_guess_history()
        daily_guesses = [
            g
            for g in all_guesses
            if g.get("daily_question_id") == self.daily_question_id
        ]

        player_answers = ""
        # Fallback calculation is used for preview/manual calls where evening-task
        # bonus application has not run yet (e.g., tests or direct method use).
        crowd_wisdom = (
            self._crowd_wisdom_summary or self._calculate_crowd_wisdom_summary()
        )
        crowd_wisdom_multiplier = crowd_wisdom.get("multiplier", 0.0)
        percent = round(crowd_wisdom_multiplier * 100)
        total_bonus_points = crowd_wisdom.get("total_bonus_points")
        if (
            crowd_wisdom_multiplier > 0
            and percent > 0
            and (total_bonus_points is None or total_bonus_points > 0)
        ):
            player_answers += (
                f"Crowd Wisdom Bonus: +{percent}% "
                f"(solvers {crowd_wisdom['correct_solvers']}/{crowd_wisdom['active_participants']})\n\n"
            )

        if daily_guesses:
            player_guesses_map = defaultdict(list)
            for g in daily_guesses:
                player_guesses_map[g["player_id"]].append(g)

            player_display_list = []

            for player_id, guesses in player_guesses_map.items():
                # Deduplicate guesses for each player, keeping track of correctness
                unique_guesses = {g["guess_text"]: g["is_correct"] for g in guesses}
                formatted_guesses = []
                for guess_text, is_correct in sorted(unique_guesses.items()):
                    if is_correct:
                        formatted_guesses.append(f"**{guess_text}**")
                    else:
                        formatted_guesses.append(guess_text)

                # Resolve player name using guild nickname if possible
                player_name = guesses[0]["player_name"]
                if guild:
                    try:
                        member = guild.get_member(int(player_id))
                        if member:
                            player_name = (
                                member.nick if member.nick else member.display_name
                            )
                    except Exception as e:
                        logging.warning(
                            f"Could not resolve player name for {player_id}: {e}"
                        )

                player_display_list.append((player_name, ", ".join(formatted_guesses)))

            player_display_list.sort(key=lambda x: x[0].lower())
            player_answers += "--Player answers--\n"
            for player_name, formatted_guesses_str in player_display_list:
                player_answers += f"**{player_name}**: {formatted_guesses_str}\n"

        return self._format_full_message(
            "Good evening players!\nHere is the answer to today's question:",
            self.daily_q,
            show_hint=True,
            show_answer=True,
            extra_content=player_answers,
        )

    def _mark_newly_correct_guesses(self, daily_question_id: str, new_answer: str):
        """
        Marks previously incorrect guesses as correct if they match the new answer.

        Args:
            daily_question_id: The ID of the daily question
            new_answer: The new alternative answer to check against
        """
        # Use DataManager to mark guesses as correct, using GuessHandler's matching logic
        num_updated = self.data_manager.mark_matching_guesses_as_correct(
            daily_question_id, new_answer, self.answer_checker.is_correct
        )

        if num_updated > 0:
            logging.info(
                f"Marked {num_updated} previously incorrect guesses as correct"
            )

    @serialize_game_action
    def recalculate_scores_for_new_answer(
        self, new_answer: str, admin_id: str, dry_run: bool = False
    ) -> dict:
        """
        Re-evaluates guesses for the current daily question against a new accepted answer.
        Returns a summary of changes.
        """
        # Use active question if available, otherwise fall back to most recent
        daily_q = self.daily_q
        daily_question_id = self.daily_question_id
        question_date = self.data_manager.get_today()

        if not daily_q or not daily_question_id:
            # Try to get the most recent daily question
            recent_question = self.data_manager.get_most_recent_daily_question()
            if not recent_question:
                return {"status": "error", "message": "No daily question found."}

            daily_q, daily_question_id, question_date = recent_question
            logging.info(
                f"Using most recent daily question from {question_date} (ID: {daily_question_id})"
            )

        # 1. Get Data
        hint_ts = self.data_manager.get_hint_sent_timestamp(daily_question_id)
        if daily_question_id == self.daily_question_id and self.question_db_id:
            question_db_id = self.question_db_id
        else:
            question_info = self.data_manager.get_daily_question_by_id(
                daily_question_id
            )
            if not question_info:
                return {
                    "status": "error",
                    "message": "Daily question not found.",
                }
            daily_q, question_db_id = question_info

        existing_alts = self.data_manager.get_alternative_answers(question_db_id)
        old_answers = [daily_q.answer] + existing_alts
        new_answers = old_answers + [new_answer]

        events = self._fetch_daily_events(daily_question_id)

        # Try to get snapshot first
        snapshot = self.data_manager.get_daily_snapshot(daily_question_id)
        if snapshot:
            initial_states = snapshot
        else:
            players = self.player_manager.get_all_players()
            initial_states = players

        # For an active (today's) question, skip end-of-day logic in the simulation.
        # With apply_end_of_day=True, the old sim resets non-answerers' streaks (-N)
        # and the new sim increments newly-correct players' streaks (+1), making the
        # diff N+1 instead of 1 and over-crediting streaks in the DB.
        is_active_question = daily_question_id == self.daily_question_id
        apply_eod = not is_active_question

        # When replaying a settled question with end-of-day logic, include yesterday's
        # streak keepers so grace-period players are not treated as streak-reset in
        # scorer_old (which would over-credit their streak by +N on top of +1).
        prev_streak_keepers: set[str] | None = None
        if apply_eod:
            prev_dq_id = self.data_manager.get_previous_daily_question_id(
                daily_question_id
            )
            prev_streak_keepers = (
                self.data_manager.get_streak_keepers(prev_dq_id)
                if prev_dq_id is not None
                else set()
            )

        # 2. Run Scorer (Old)
        scorer_old = DailyGameSimulator(
            daily_q,
            old_answers,
            hint_ts,
            events,
            initial_states,
            self.config,
            answer_checker=self.answer_checker,
            prev_streak_keepers=prev_streak_keepers,
        )
        results_old = scorer_old.run(apply_end_of_day=apply_eod)

        # 3. Run Scorer (New)
        scorer_new = DailyGameSimulator(
            daily_q,
            new_answers,
            hint_ts,
            events,
            initial_states,
            self.config,
            answer_checker=self.answer_checker,
            prev_streak_keepers=prev_streak_keepers,
        )
        results_new = scorer_new.run(apply_end_of_day=apply_eod)

        # 4. Diff and Apply
        updated_players = 0
        total_refunded = 0
        details = []
        pending_multiplier_clear_ids: set[str] = set()
        player_updates = []

        # Check if correcting an old question
        days_old = (self.data_manager.get_today() - question_date).days
        age_warning = ""
        if days_old > 0:
            age_warning = f" (Warning: This question is {days_old} day(s) old)"

        for user_id, new_res in results_new.items():
            old_res = results_old.get(user_id, {"score_earned": 0, "streak_delta": 0})

            score_diff = new_res["score_earned"] - old_res["score_earned"]
            streak_diff = new_res["streak_delta"] - old_res["streak_delta"]
            if new_res.get(
                "consume_pending_rest_multiplier", False
            ) and not old_res.get("consume_pending_rest_multiplier", False):
                pending_multiplier_clear_ids.add(user_id)

            if score_diff != 0 or streak_diff != 0:
                if not dry_run:
                    new_streak = None
                    if streak_diff != 0:
                        current_player = self.player_manager.get_player(user_id)
                        if current_player:
                            new_streak = max(
                                0, current_player.answer_streak + streak_diff
                            )
                    player_updates.append((user_id, score_diff, new_streak))

                total_refunded += score_diff
                updated_players += 1

                # Add to details
                player_name = (
                    initial_states[user_id].name
                    if user_id in initial_states
                    else user_id
                )
                old_bonus_keys = set(old_res.get("bonuses", {}).keys())
                new_bonus_keys = set(new_res.get("bonuses", {}).keys())
                newly_gained_keys = new_bonus_keys - old_bonus_keys
                details.append(
                    {
                        "user_id": user_id,
                        "name": player_name,
                        "score_before": new_res["initial_score"]
                        + old_res["score_earned"],
                        "score_after": new_res["final_score"],
                        "season_score_before": new_res["initial_season_score"]
                        + old_res["score_earned"],
                        "season_score_after": new_res["final_season_score"],
                        "diff": score_diff,
                        "badges": scorer_new._get_badges(newly_gained_keys),
                    }
                )

        # Detect resting players whose guess now matches the new answer.
        # Their pending rest multiplier should be cleared since they effectively answered.
        rest_cleared_players = []
        seen_resting: set[str] = set()
        for event in events:
            if not isinstance(event, GuessEvent):
                continue
            uid = event.user_id
            if uid in seen_resting:
                continue
            state = scorer_old.daily_state.get(uid)
            if (
                state
                and state.is_resting
                and self.answer_checker.is_correct(event.guess_text, new_answer)
            ):
                player_name = initial_states[uid].name if uid in initial_states else uid
                rest_cleared_players.append({"user_id": uid, "name": player_name})
                seen_resting.add(uid)
                pending_multiplier_clear_ids.add(uid)

        if not dry_run:
            with self.data_manager.transaction():
                self.data_manager.add_alternative_answer(
                    question_db_id, new_answer, admin_id
                )
                self._mark_newly_correct_guesses(daily_question_id, new_answer)

                for user_id, score_diff, new_streak in player_updates:
                    if score_diff != 0:
                        self.player_manager.update_score(user_id, score_diff)
                    if new_streak is not None:
                        self.player_manager.set_streak(user_id, new_streak)
                    self.data_manager.log_score_adjustment(
                        user_id,
                        admin_id,
                        score_diff,
                        f"Correction for answer: {new_answer}",
                    )

                for user_id in pending_multiplier_clear_ids:
                    self.data_manager.clear_pending_multiplier(user_id)

            powerup_manager = self.managers.get("powerup")
            if powerup_manager:
                for user_id, player_state in scorer_new.daily_state.items():
                    powerup_manager.daily_state[user_id] = player_state

        return {
            "status": "success",
            "updated_players": updated_players,
            "total_refunded": total_refunded,
            "details": details,
            "age_warning": age_warning,
            "rest_cleared_players": rest_cleared_players,
            "daily_state_new": scorer_new.daily_state if not dry_run else {},
        }

    def verify_daily_play(self, daily_question_id: int) -> list[dict] | None:
        """
        Verifies that the database end state for a completed day matches what the
        DailyGameSimulator would predict from the recorded events and the start-of-day
        snapshot.

        Should be called AFTER end_daily_game() so that streak resets have been applied
        to the database.

        Returns:
            A list of dicts, one per player with discrepancies.  Each dict has:
                player_id, player_name, diffs (dict of field → {expected, actual})
            Returns None when verification cannot run, an empty list when all
            checked players match, or a list of player discrepancies.
        """
        snapshot = self.data_manager.get_daily_snapshot(daily_question_id)
        if not snapshot:
            logging.warning(
                "verify_daily_play: no snapshot found for daily_question_id=%d, skipping.",
                daily_question_id,
            )
            return None

        question_info = self.data_manager.get_daily_question_by_id(daily_question_id)
        if not question_info:
            logging.warning(
                "verify_daily_play: daily question %d not found in DB, skipping.",
                daily_question_id,
            )
            return None
        daily_q, question_db_id = question_info

        answers = [daily_q.answer] + self.data_manager.get_alternative_answers(
            question_db_id
        )
        hint_ts = self.data_manager.get_hint_sent_timestamp(daily_question_id)
        events = self._fetch_daily_events(daily_question_id)

        prev_dq_id = self.data_manager.get_previous_daily_question_id(daily_question_id)
        prev_streak_keepers = (
            self.data_manager.get_streak_keepers(prev_dq_id) if prev_dq_id else set()
        )

        simulator = DailyGameSimulator(
            daily_q,
            answers,
            hint_ts,
            events,
            snapshot,
            self.config,
            answer_checker=self.answer_checker,
            prev_streak_keepers=prev_streak_keepers,
        )
        sim_results = simulator.run(apply_end_of_day=True)

        season_id = self.data_manager.get_snapshot_season_id(daily_question_id)

        all_players = self.data_manager.get_all_players()

        # Phase 1: Diagnostic logging for score verification
        logging.info(
            f"[VERIFY Q{daily_question_id}] Starting verification with {len(snapshot)} snapshotted players"
        )
        logging.info(
            f"[VERIFY Q{daily_question_id}] Simulator produced results for {len(sim_results)} players"
        )

        diffs = []
        for user_id, expected in sim_results.items():
            actual_player = all_players.get(user_id)
            if not actual_player:
                continue

            player_diffs = {}

            # Log the comparison for all players (not just those with diffs)
            logging.debug(
                f"[VERIFY Q{daily_question_id}] {actual_player.name} ({user_id}): "
                f"sim_score={expected['final_score']}, db_score={actual_player.score}, "
                f"sim_earned={expected.get('score_earned', '?')}, "
                f"sim_streak={expected['final_streak']}, db_streak={actual_player.answer_streak}"
            )

            if expected["final_score"] != actual_player.score:
                player_diffs["score"] = {
                    "expected": expected["final_score"],
                    "actual": actual_player.score,
                }
                logging.error(
                    f"[VERIFY Q{daily_question_id}] ❌ SCORE MISMATCH for {actual_player.name}: "
                    f"expected {expected['final_score']}, got {actual_player.score}, "
                    f"diff={expected['final_score'] - actual_player.score}"
                )

            if expected["final_streak"] != actual_player.answer_streak:
                player_diffs["streak"] = {
                    "expected": expected["final_streak"],
                    "actual": actual_player.answer_streak,
                }
                logging.error(
                    f"[VERIFY Q{daily_question_id}] ❌ STREAK MISMATCH for {actual_player.name}: "
                    f"expected {expected['final_streak']}, got {actual_player.answer_streak}, "
                    f"diff={expected['final_streak'] - actual_player.answer_streak}"
                )

            if season_id is not None:
                snapshot_player = snapshot.get(user_id)
                initial_season_score = (
                    snapshot_player.season_score if snapshot_player else 0
                )
                expected_season_score = initial_season_score + expected["score_earned"]
                season_entry = self.data_manager.get_player_season_score(
                    user_id, season_id
                )
                actual_season_score = season_entry.points if season_entry else 0
                if expected_season_score != actual_season_score:
                    player_diffs["season_score"] = {
                        "expected": expected_season_score,
                        "actual": actual_season_score,
                    }
                    logging.error(
                        f"[VERIFY Q{daily_question_id}] ❌ SEASON SCORE MISMATCH for {actual_player.name}: "
                        f"expected {expected_season_score}, got {actual_season_score}, "
                        f"diff={expected_season_score - actual_season_score}"
                    )

            if player_diffs:
                player_name = snapshot[user_id].name if user_id in snapshot else user_id
                diffs.append(
                    {
                        "player_id": user_id,
                        "player_name": player_name,
                        "diffs": player_diffs,
                    }
                )

        if diffs:
            logging.warning(
                f"[VERIFY Q{daily_question_id}] ⚠️  Found {len(diffs)} player(s) with discrepancies"
            )
        else:
            logging.info(
                f"[VERIFY Q{daily_question_id}] ✓ All players verified successfully"
            )

        return diffs

    @staticmethod
    def format_verify_report(daily_question_id: int, diffs: list[dict]) -> str:
        """
        Formats a list of verification diffs (from verify_daily_play) into a
        human-readable admin alert message.
        """
        lines = [
            f"⚠️ **Score Verification Alert** (question ID: {daily_question_id})",
            f"Discrepancies found for {len(diffs)} player(s):",
        ]
        for entry in diffs:
            name = entry["player_name"]
            lines.append(f"\n**{name}** (ID: {entry['player_id']})")
            for field, vals in entry["diffs"].items():
                exp = vals["expected"]
                act = vals["actual"]
                diff = exp - act
                sign = "+" if diff > 0 else ""
                lines.append(
                    f"  {field}: expected {exp}, actual {act} (diff: {sign}{diff})"
                )
        return "\n".join(lines)
