"""Parity contracts for the live game workflow and DailyGameSimulator.

These tests use the production GuessHandler, PowerUpManager, and GameRunner
against a real SQLite database, and replay persisted events through
DailyGameSimulator to verify exact live == replay parity and atomic rollbacks.
"""

import copy
import os
import random
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from unittest.mock import MagicMock, patch

from data.readers.question import Question
from db.database import Database
from src.core.daily_game_simulator import DailyGameSimulator
from src.core.data_manager import DataManager
from src.core.events import PowerUpEvent
from src.core.game_runner import GameRunner
from src.core.guess_handler import GuessHandler
from src.core.player import Player
from src.core.player_manager import PlayerManager
from src.core.powerup import PowerUpError, PowerUpManager
from src.core.state import DailyPlayerState
from tests.src.core._powerup_helpers import make_config


class TestLiveReplayParity(unittest.TestCase):
    """Contract tests for equivalent live and replay game-event processing."""

    def setUp(self):
        self.config = make_config()
        self.question = Question(
            question="What is 2 + 2?",
            answer="4",
            category="Math",
            clue_value=100,
        )
        self.db = Database(":memory:")
        self.data_manager = DataManager(self.db)
        self.player_manager = PlayerManager(self.data_manager)
        for player_id, name, score, streak in (
            ("1", "Attacker", 300, 3),
            ("2", "Target", 200, 2),
            ("3", "Third", 100, 4),
        ):
            self.data_manager.create_player(player_id, name)
            self.data_manager.update_lifetime_stats(
                player_id, score=score, answer_streak=streak
            )
        self.powerup_manager = PowerUpManager(
            self.player_manager, self.data_manager, self.config
        )
        self._start_question_day()
        self.messages: list[str] = []

    def tearDown(self):
        self.db.close()

    def _start_question_day(self) -> None:
        self.question_id = self.data_manager.log_daily_question(
            self.question, force_new=True
        )
        _, _, self.question_db_id = self.data_manager.get_todays_daily_question()
        self._refresh_initial_players()
        self.powerup_manager.reset_daily_state()
        self.guess_handler = GuessHandler(
            data_manager=self.data_manager,
            player_manager=self.player_manager,
            daily_question=self.question,
            daily_question_id=self.question_id,
            managers={"powerup": self.powerup_manager},
            config=self.config,
            question_db_id=self.question_db_id,
        )

    def _refresh_initial_players(self) -> None:
        self.initial_players = copy.deepcopy(self.data_manager.get_all_players())

    @property
    def events(self) -> list:
        runner = object.__new__(GameRunner)
        runner.data_manager = self.data_manager
        return runner._fetch_daily_events(self.question_id)

    def _player(self, player_id: str) -> Player:
        return self.player_manager.get_player(player_id)

    def _guess(self, player_id: str, guess: str) -> None:
        _, _, _, messages = self.guess_handler.handle_guess(
            player_id, self._player(player_id).name, guess
        )
        self.messages.extend(messages)

    def _use_item(
        self,
        user_id: str,
        item: str,
        target_id: str | None = None,
        rng=None,
    ) -> None:
        bank = self.player_manager.get_item_bank(user_id)
        self.player_manager.set_item_bank(user_id, [item, *bank])
        outcome = self.powerup_manager.use_active_item(
            user_id, self.question_id, target_id=target_id, rng=rng
        )
        self.messages.append(outcome)

    def _rest(self, user_id: str) -> None:
        outcome = self.powerup_manager.rest(
            user_id, self.question_id, self.question.answer
        )
        self.messages.append(outcome.public_message)

    def _set_pending_rest_multiplier(self, player_id: str, multiplier: float) -> None:
        self.data_manager.update_lifetime_stats(
            player_id, pending_rest_multiplier=multiplier
        )
        self._refresh_initial_players()

    def _assert_live_replay_parity(self, apply_end_of_day: bool = False) -> None:
        simulator = DailyGameSimulator(
            question=self.question,
            answers=[
                self.question.answer,
                *self.data_manager.get_alternative_answers(self.question_db_id),
            ],
            hint_timestamp=None,
            events=self.events,
            initial_player_states=copy.deepcopy(self.initial_players),
            config=self.config,
        )
        results = simulator.run(apply_end_of_day=apply_end_of_day)

        for player_id in self.initial_players:
            with self.subTest(player_id=player_id):
                live_player = self._player(player_id)
                live_state = self.powerup_manager.daily_state.get(
                    player_id, DailyPlayerState()
                )
                sim_state = simulator.daily_state.get(player_id, DailyPlayerState())
                expected_score = (
                    results[player_id]["final_score"]
                    if player_id in results
                    else self.initial_players[player_id].score
                )
                expected_streak = (
                    results[player_id]["final_streak"]
                    if player_id in results
                    else self.initial_players[player_id].answer_streak
                )
                self.assertEqual(live_player.score, expected_score)
                self.assertEqual(live_player.answer_streak, expected_streak)
                self.assertEqual(live_state.is_correct, sim_state.is_correct)
                self.assertEqual(live_state.is_resting, sim_state.is_resting)
                self.assertEqual(live_state.ordinary_points, sim_state.ordinary_points)
                self.assertEqual(live_state.score_earned, sim_state.score_earned)
                self.assertEqual(live_state.score_stolen, sim_state.score_stolen)
                self.assertEqual(live_state.freebie_count, sim_state.freebie_count)
                self.assertAlmostEqual(
                    live_state.item_multiplier, sim_state.item_multiplier
                )
                self.assertEqual(live_state.shield_tier, sim_state.shield_tier)
                self.assertEqual(
                    live_state.incoming_attack_from, sim_state.incoming_attack_from
                )
                self.assertEqual(
                    live_state.incoming_attack_type, sim_state.incoming_attack_type
                )
                self.assertEqual(live_state.bonuses, sim_state.bonuses)

    def test_correct_guess_without_powerups_matches_replay(self):
        self._guess("2", "4")
        self._assert_live_replay_parity()

    def test_incorrect_guess_without_powerups_matches_replay(self):
        self._guess("2", "wrong")
        self._assert_live_replay_parity()

    def test_consecutive_rests_carry_over_to_next_question_day(self):
        self._rest("2")
        self._assert_live_replay_parity()
        self._start_question_day()
        self._rest("2")
        self._assert_live_replay_parity()
        self._start_question_day()
        self._guess("2", "4")
        self._assert_live_replay_parity()
        self.assertEqual(self.data_manager.get_pending_multiplier("2"), 0.0)

    def test_freebie_bundled_on_solve_and_rest_matches_replay(self):
        self._use_item("1", "freebie")
        self._use_item("2", "freebie")
        self._guess("1", "4")
        self._rest("2")
        self._assert_live_replay_parity()

    def test_boost_and_superboost_early_and_late_match_replay(self):
        self._use_item("1", "boost")
        self._use_item("1", "superboost")
        self._guess("1", "4")

        self._guess("2", "4")
        self._use_item("2", "boost")
        self._use_item("2", "superboost")
        self._assert_live_replay_parity()

    def test_forward_and_retroactive_attacks_match_replay(self):
        self._use_item("1", "steal", target_id="2")
        self._guess("2", "4")
        self._guess("1", "4")
        self._use_item("3", "heist")
        self._assert_live_replay_parity()

    def test_shield_deflection_and_heist_pierce_and_superboost_block_match_replay(self):
        self._use_item("1", "shield")
        self._use_item("2", "superboost")
        self._use_item(
            "3", "heist"
        )  # locks onto #1 (score 300) and pierces Tier-1 Shield
        self._guess("1", "4")
        self._use_item("1", "steal", target_id="2")  # deflected by Tier-2 Superboost
        self._guess("2", "4")
        self._assert_live_replay_parity()

    def test_pickpocket_matches_replay(self):
        self._use_item("1", "pickpocket", rng=random.Random(7))
        self._guess("2", "4")
        self._guess("3", "4")
        self._assert_live_replay_parity()

    def test_steal_excludes_rest_bonus_in_live_and_replay(self):
        self._set_pending_rest_multiplier("2", 0.2)
        self._use_item("1", "steal", target_id="2")
        self._guess("2", "4")
        self._assert_live_replay_parity()

    def test_rest_whiffs_pending_attack_and_resting_attacker_can_attack(self):
        self._use_item("1", "steal", target_id="2")
        self._rest("2")
        self._use_item("2", "steal", target_id="3")
        self._guess("3", "4")
        self._assert_live_replay_parity()

    def test_rejected_replay_shield_after_landed_attack_changes_nothing(self):
        self._guess("2", "4")
        self._use_item("1", "steal", target_id="2")
        # Inject a fraudulent shield row directly into DB; simulator must reject it.
        self.data_manager.log_powerup_usage("2", "shield", None, self.question_id)
        with self.assertLogs(level="WARNING"):
            self._assert_live_replay_parity()

    def test_answer_correction_revokes_rest_and_allows_retroactive_steal(self):
        runner = GameRunner(
            MagicMock(), self.data_manager, player_manager=self.player_manager
        )
        runner.config = self.config
        runner.managers["powerup"] = self.powerup_manager
        runner.daily_q = self.question
        runner.daily_question_id = self.question_id
        runner.question_db_id = self.question_db_id

        self._guess("2", "quatre")
        self._rest("2")
        self._guess("3", "4")

        result = runner.recalculate_scores_for_new_answer("quatre", "admin")
        self.assertEqual(result["status"], "success")
        self.assertFalse(self.powerup_manager.daily_state["2"].is_resting)
        self.assertTrue(self.powerup_manager.daily_state["2"].is_correct)

        self._use_item("1", "steal", target_id="2")
        self._assert_live_replay_parity()


class TestMysteryBoxSettlementAndRollbacks(unittest.TestCase):
    """End-of-day Shield/Freebie/Crowd Wisdom/Mystery Box settlement & DB rollback tests."""

    def setUp(self):
        self.config = make_config()
        self.question = Question("What is 2 + 2?", "4", "Math", 100)
        self.db = Database(":memory:")
        self.data_manager = DataManager(self.db)
        self.player_manager = PlayerManager(self.data_manager)
        for pid, name, score, streak in (
            ("1", "Alice", 300, 3),
            ("2", "Bob", 200, 2),
            ("3", "Carol", 100, 4),
        ):
            self.data_manager.create_player(pid, name)
            self.data_manager.update_lifetime_stats(
                pid, score=score, answer_streak=streak
            )

        with patch(
            "src.core.game_runner.ConfigReader", return_value=self.config
        ), patch("src.core.powerup.ConfigReader", return_value=self.config):
            self.runner = GameRunner(
                MagicMock(), self.data_manager, player_manager=self.player_manager
            )
        self.powerups = self.runner.managers["powerup"]
        self.qid = self.data_manager.log_daily_question(self.question)
        _, _, self.question_db_id = self.data_manager.get_todays_daily_question()
        self.runner.daily_q = self.question
        self.runner.daily_question_id = self.qid
        self.runner.question_db_id = self.question_db_id
        self.runner._build_guess_handler()

    def tearDown(self):
        self.db.close()

    def test_shield_freebie_and_crowd_wisdom_settled_without_double_pay_and_match_replay(
        self,
    ):
        # p1: Shield + solves (unattacked -> +10 shield_bonus at EoD)
        # p2: Freebie only, never solves or rests (-> +10 silent freebie_bonus at EoD)
        # p3: Shield + misses (-> no shield_bonus, streak resets, bank cleared)
        self.player_manager.set_item_bank("1", ["shield"])
        self.player_manager.set_item_bank("2", ["freebie"])
        self.player_manager.set_item_bank("3", ["shield", "heist"])

        self.powerups.use_active_item("1", self.qid)
        self.powerups.use_active_item("2", self.qid)
        self.powerups.use_active_item("3", self.qid)
        self.runner.handle_guess("1", "Alice", "4")

        # Evening: apply_crowd_wisdom_bonus settles shield_bonus, freebie_bonus, crowd_wisdom
        self.runner.apply_crowd_wisdom_bonus()
        p1_after_cw = self.player_manager.get_player("1").score
        p2_after_cw = self.player_manager.get_player("2").score

        # Calling end_daily_game afterwards must NOT double-pay shield_bonus or freebie_bonus
        self.runner.end_daily_game()
        self.assertEqual(self.player_manager.get_player("1").score, p1_after_cw)
        self.assertEqual(self.player_manager.get_player("2").score, p2_after_cw)
        self.assertEqual(self.player_manager.get_player("3").answer_streak, 0)
        # p3 had broken streak -> stale bank cleared in Step 1, then rolled 1 fresh item
        self.assertEqual(len(self.player_manager.get_item_bank("3")), 1)
        # p1 solved -> received 1 Mystery Box item
        self.assertEqual(len(self.player_manager.get_item_bank("1")), 1)

        # Replay via verify_daily_play must produce zero diffs!
        diffs = self.runner.verify_daily_play(self.qid)
        self.assertEqual(diffs, [])

    def test_use_active_item_db_failure_rolls_back_bank_usage_score_and_daily_state(
        self,
    ):
        self.runner.handle_guess("2", "Bob", "4")
        self.player_manager.set_item_bank("1", ["steal", "boost"])
        score_1_before = self.player_manager.get_player("1").score
        score_2_before = self.player_manager.get_player("2").score

        original_log = self.data_manager.log_powerup_usage

        def fail_on_log(*args, **kwargs):
            original_log(*args, **kwargs)
            raise sqlite3.OperationalError("injected powerup failure")

        with patch.object(
            self.data_manager, "log_powerup_usage", side_effect=fail_on_log
        ):
            with self.assertRaisesRegex(
                sqlite3.OperationalError, "injected powerup failure"
            ):
                self.powerups.use_active_item("1", self.qid, target_id="2")

        self.assertEqual(self.player_manager.get_item_bank("1"), ["steal", "boost"])
        self.assertEqual(self.player_manager.get_player("1").score, score_1_before)
        self.assertEqual(self.player_manager.get_player("2").score, score_2_before)
        self.assertIsNone(self.powerups.daily_state["2"].incoming_attack_from)
        self.assertEqual(
            self.data_manager.get_powerup_usages_for_question(self.qid), []
        )

    def test_discard_active_item_db_failure_rolls_back_bank_and_usage(self):
        self.player_manager.set_item_bank("1", ["freebie", "shield"])
        with patch.object(
            self.data_manager,
            "log_powerup_usage",
            side_effect=sqlite3.OperationalError("injected discard failure"),
        ):
            with self.assertRaisesRegex(
                sqlite3.OperationalError, "injected discard failure"
            ):
                self.powerups.discard_active_item("1", self.qid)

        self.assertEqual(self.player_manager.get_item_bank("1"), ["freebie", "shield"])
        self.assertEqual(
            self.data_manager.get_powerup_usages_for_question(self.qid), []
        )

    def test_apply_crowd_wisdom_bonus_failure_rolls_back_bonuses_and_daily_state(self):
        self.player_manager.set_item_bank("1", ["shield"])
        self.player_manager.set_item_bank("2", ["freebie"])
        self.powerups.use_active_item("1", self.qid)
        self.powerups.use_active_item("2", self.qid)
        self.runner.handle_guess("1", "Alice", "4")

        p1_before = self.player_manager.get_player("1").score
        p2_before = self.player_manager.get_player("2").score
        original_log = self.data_manager.log_powerup_usage

        def fail_on_freebie_log(user_id, powerup_type, *args, **kwargs):
            original_log(user_id, powerup_type, *args, **kwargs)
            if powerup_type == "freebie_bonus":
                raise sqlite3.OperationalError("injected eod bonus failure")

        with patch.object(
            self.data_manager, "log_powerup_usage", side_effect=fail_on_freebie_log
        ):
            with self.assertRaisesRegex(
                sqlite3.OperationalError, "injected eod bonus failure"
            ):
                self.runner.apply_crowd_wisdom_bonus()

        self.assertEqual(self.player_manager.get_player("1").score, p1_before)
        self.assertEqual(self.player_manager.get_player("2").score, p2_before)
        self.assertNotIn("shield", self.powerups.daily_state["1"].bonuses)
        self.assertNotIn("freebie", self.powerups.daily_state["2"].bonuses)
        self.assertEqual(
            self.data_manager.get_shield_bonus_awarded_user_ids(self.qid), set()
        )
        self.assertEqual(
            self.data_manager.get_freebie_bonus_awarded_user_ids(self.qid), set()
        )

    def test_end_daily_game_failure_rolls_back_streaks_and_mystery_box_banks(self):
        self.player_manager.set_item_bank("3", ["heist"])
        self.runner.handle_guess("1", "Alice", "4")

        with patch.object(
            self.data_manager,
            "clear_stale_rest_multipliers",
            side_effect=sqlite3.OperationalError("injected settlement failure"),
        ):
            with self.assertRaisesRegex(
                sqlite3.OperationalError, "injected settlement failure"
            ):
                self.runner.end_daily_game()

        self.assertEqual(self.player_manager.get_player("3").answer_streak, 4)
        self.assertEqual(self.player_manager.get_item_bank("3"), ["heist"])
        self.assertEqual(self.player_manager.get_item_bank("1"), [])
        self.assertEqual(self.data_manager.get_item_grant_user_ids(self.qid), set())

    def test_skip_setup_failure_restores_old_question_and_item_bank(self):
        self.player_manager.set_item_bank("1", ["steal"])
        self.qid = self.data_manager.log_daily_question(self.question, force_new=True)
        self.runner.daily_question_id = self.qid
        self.powerups.use_active_item("1", self.qid, target_id="2")
        self.assertEqual(self.player_manager.get_item_bank("1"), [])

        replacement = Question("New?", "5", "Math", 100)
        self.runner.question_selector.get_random_question.return_value = replacement
        self.runner.question_selector.get_hint_from_gemini.return_value = None

        with patch.object(
            self.data_manager,
            "log_daily_question",
            side_effect=sqlite3.OperationalError("injected skip failure"),
        ):
            with self.assertRaisesRegex(
                sqlite3.OperationalError, "injected skip failure"
            ):
                self.runner.reset_daily_question()

        self.assertEqual(self.runner.daily_question_id, self.qid)
        self.assertEqual(self.player_manager.get_item_bank("1"), [])
        self.assertEqual(self.powerups.daily_state["2"].incoming_attack_from, "1")


class TestSQLiteConcurrencyAndRestart(unittest.TestCase):
    """File-backed SQLite concurrency, event_sequence ordering, and restart tests."""

    def setUp(self):
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp_dir.cleanup)
        self.db_path = os.path.join(self.tmp_dir.name, "test.db")
        self.db = Database(self.db_path)
        self.addCleanup(self.db.close)
        self.data_manager = DataManager(self.db)
        self.player_manager = PlayerManager(self.data_manager)
        self.config = make_config()

        for pid, name, score, streak in (
            ("1", "Alice", 200, 3),
            ("2", "Bob", 150, 2),
        ):
            self.data_manager.create_player(pid, name)
            self.data_manager.update_lifetime_stats(
                pid, score=score, answer_streak=streak
            )

        self.question = Question("What is 2 + 2?", "4", "Math", 100)
        self.qid = self.data_manager.log_daily_question(self.question)
        _, _, self.question_db_id = self.data_manager.get_todays_daily_question()
        self.powerups = PowerUpManager(
            self.player_manager, self.data_manager, self.config
        )
        self.guess_handler = GuessHandler(
            data_manager=self.data_manager,
            player_manager=self.player_manager,
            daily_question=self.question,
            daily_question_id=self.qid,
            managers={"powerup": self.powerups},
            config=self.config,
            question_db_id=self.question_db_id,
        )

    def test_use_active_item_and_guess_are_serialized_across_threads(self):
        self.player_manager.set_item_bank("1", ["steal"])
        entered = Event()
        release = Event()
        original_log = self.data_manager.log_powerup_usage

        def slow_log(*args, **kwargs):
            entered.set()
            release.wait(timeout=2)
            return original_log(*args, **kwargs)

        with patch.object(self.data_manager, "log_powerup_usage", side_effect=slow_log):
            with ThreadPoolExecutor(max_workers=2) as pool:
                f_attack = pool.submit(
                    self.powerups.use_active_item, "1", self.qid, "2"
                )
                self.assertTrue(entered.wait(timeout=2))
                f_guess = pool.submit(self.guess_handler.handle_guess, "2", "Bob", "4")
                release.set()
                f_attack.result(timeout=5)
                f_guess.result(timeout=5)

        # Replay via GameRunner.verify_daily_play must match live DB state exactly.
        with patch("src.core.game_runner.ConfigReader", return_value=self.config):
            runner = GameRunner(
                MagicMock(), self.data_manager, player_manager=self.player_manager
            )
        runner.daily_q = self.question
        runner.daily_question_id = self.qid
        runner.question_db_id = self.question_db_id
        # End-of-day settlement not run yet, so compare via DailyGameSimulator(apply_end_of_day=False)
        events = runner._fetch_daily_events(self.qid)
        self.assertEqual([e.event_sequence for e in events], [1, 2])
        sim = DailyGameSimulator(
            self.question,
            ["4"],
            None,
            events,
            self.data_manager.get_daily_snapshot(self.qid),
            self.config,
        )
        results = sim.run(apply_end_of_day=False)
        for pid in ("1", "2"):
            self.assertEqual(
                self.player_manager.get_player(pid).score, results[pid]["final_score"]
            )

    def test_midday_restart_restore_and_evening_settlement(self):
        self.player_manager.set_item_bank("1", ["shield", "boost"])
        self.powerups.use_active_item("1", self.qid)
        self.powerups.use_active_item("1", self.qid)
        self.guess_handler.handle_guess("1", "Alice", "4")

        # Simulate full process restart: new GameRunner + PowerUpManager reading DB
        with patch(
            "src.core.game_runner.ConfigReader", return_value=self.config
        ), patch("src.core.powerup.ConfigReader", return_value=self.config):
            restarted = GameRunner(
                MagicMock(), self.data_manager, player_manager=self.player_manager
            )
        restarted.daily_q = self.question
        restarted.daily_question_id = self.qid
        restarted.question_db_id = self.question_db_id
        restarted.restore_game_state()

        restarted.apply_crowd_wisdom_bonus()
        restarted.end_daily_game()

        self.assertEqual(restarted.verify_daily_play(self.qid), [])
        self.assertEqual(len(self.player_manager.get_item_bank("1")), 1)


if __name__ == "__main__":
    unittest.main()
