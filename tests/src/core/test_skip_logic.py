import unittest
import sqlite3
from datetime import date, timedelta
from unittest.mock import MagicMock, patch
from src.core.data_manager import DataManager
from src.core.guess_handler import GuessHandler
from src.core.player_manager import PlayerManager
from data.readers.question import Question
from db.database import Database
from tests.src.cogs._game_stack import build_game_stack


class TestSkipLogic(unittest.TestCase):
    def setUp(self):
        self.db = Database(":memory:")
        self.data_manager = DataManager(self.db)
        self.data_manager.initialize_database()
        self.player_manager = PlayerManager(self.data_manager)

        # Create a player
        self.player_id = "123"
        self.player_name = "TestPlayer"
        self.player_manager.get_or_create_player(self.player_id, self.player_name)

    def tearDown(self):
        self.db.close()

    def test_log_daily_question_force_new(self):
        # Log first question
        q1 = Question(
            question="Q1",
            answer="A1",
            category="C",
            clue_value=100,
            data_source="test",
            hint="h1",
        )
        dq_id1 = self.data_manager.log_daily_question(q1)

        # Log second question with force_new=True (Skip)
        q2 = Question(
            question="Q2",
            answer="A2",
            category="C",
            clue_value=100,
            data_source="test",
            hint="h2",
        )
        dq_id2 = self.data_manager.log_daily_question(q2, force_new=True)

        self.assertNotEqual(dq_id1, dq_id2)

        # Verify today's daily question is the new one
        today_q, today_dq_id, _ = self.data_manager.get_todays_daily_question()
        self.assertEqual(today_dq_id, dq_id2)
        self.assertEqual(today_q.question, "Q2")

    def test_log_daily_question_rolls_back_when_snapshot_insert_fails(self):
        question = Question(
            question="Snapshot failure Q",
            answer="A",
            category="C",
            clue_value=100,
            data_source="test",
            hint="h",
        )
        execute_update = self.db.execute_update

        def fail_snapshot_insert(query, params=()):
            if "INSERT INTO daily_player_states" in query:
                raise sqlite3.OperationalError("injected snapshot failure")
            return execute_update(query, params)

        with patch.object(self.db, "execute_update", side_effect=fail_snapshot_insert):
            with self.assertRaisesRegex(
                sqlite3.OperationalError, "injected snapshot failure"
            ):
                self.data_manager.log_daily_question(question)

        self.assertEqual(
            self.db.execute_query(
                "SELECT * FROM questions WHERE question_hash = ?",
                (str(question.id),),
            ),
            [],
        )
        self.assertEqual(
            self.db.execute_query(
                "SELECT * FROM daily_questions WHERE question_id NOT NULL"
            ),
            [],
        )
        self.assertEqual(self.db.execute_query("SELECT * FROM daily_player_states"), [])

    def test_guess_handler_streak_preservation_on_skip(self):
        # 1. Set up Q1
        q1 = Question(
            question="Q1",
            answer="A1",
            category="C",
            clue_value=100,
            data_source="test",
            hint="h1",
        )
        dq_id1 = self.data_manager.log_daily_question(q1)

        # 2. Player answers Q1 correctly
        gh1 = GuessHandler(self.data_manager, self.player_manager, q1, dq_id1, {})
        is_correct, _, _, _ = gh1.handle_guess(
            int(self.player_id), self.player_name, "A1"
        )
        self.assertTrue(is_correct)

        # Verify streak is 1
        player = self.player_manager.get_player(self.player_id)
        self.assertEqual(player.answer_streak, 1)

        # 3. Skip to Q2
        q2 = Question(
            question="Q2",
            answer="A2",
            category="C",
            clue_value=100,
            data_source="test",
            hint="h2",
        )
        dq_id2 = self.data_manager.log_daily_question(q2, force_new=True)

        # 4. Player answers Q2 correctly
        gh2 = GuessHandler(self.data_manager, self.player_manager, q2, dq_id2, {})
        is_correct, _, _, _ = gh2.handle_guess(
            int(self.player_id), self.player_name, "A2"
        )
        self.assertTrue(is_correct)

        # Verify streak is still 1 (not reset, not double incremented)
        player = self.player_manager.get_player(self.player_id)
        self.assertEqual(player.answer_streak, 1)

    def test_guess_handler_guess_count_reset_on_skip(self):
        # 1. Set up Q1
        q1 = Question(
            question="Q1",
            answer="A1",
            category="C",
            clue_value=100,
            data_source="test",
            hint="h1",
        )
        dq_id1 = self.data_manager.log_daily_question(q1)

        # 2. Player guesses incorrectly on Q1
        gh1 = GuessHandler(self.data_manager, self.player_manager, q1, dq_id1, {})
        gh1.handle_guess(int(self.player_id), self.player_name, "Wrong1")

        guesses = gh1.get_player_guesses(int(self.player_id))
        self.assertEqual(len(guesses), 1)

        # 3. Skip to Q2
        q2 = Question(
            question="Q2",
            answer="A2",
            category="C",
            clue_value=100,
            data_source="test",
            hint="h2",
        )
        dq_id2 = self.data_manager.log_daily_question(q2, force_new=True)

        # 4. Check guesses for Q2 (should be empty)
        gh2 = GuessHandler(self.data_manager, self.player_manager, q2, dq_id2, {})
        guesses = gh2.get_player_guesses(int(self.player_id))
        self.assertEqual(len(guesses), 0)


class TestAutoSkipAndReveal(unittest.TestCase):
    def test_auto_skip_replaces_unsolved_question_and_rolls_back_state(self):
        stack = build_game_stack(self, players=(("101", "Alice", 3), ("102", "Bob", 2)))
        old_id = stack.game.daily_question_id

        # Wrong guess and daytime rest before noon should not prevent auto-skip,
        # and should be rolled back to the morning snapshot.
        stack.game.handle_guess(101, "Alice", "wrong")
        stack.game.managers["powerup"].rest("102", old_id, stack.game.daily_q.answer)

        stack.question_selector.get_random_question.return_value = Question(
            "Noon replacement?", "NewAns", "History", 200
        )
        skipped = stack.game.auto_skip_if_unsolved()

        self.assertTrue(skipped)
        self.assertNotEqual(stack.game.daily_question_id, old_id)
        self.assertEqual(stack.game.daily_q.question, "Noon replacement?")
        # Bob's rest was rolled back and Alice's wrong guess does not carry over.
        self.assertTrue(stack.game.managers["powerup"].can_answer("102")[0])
        self.assertEqual(stack.game.guess_handler.get_player_guesses(101), [])

    def test_auto_skip_skips_when_someone_already_solved(self):
        stack = build_game_stack(self, players=(("101", "Alice"),))
        old_id = stack.game.daily_question_id
        stack.game.handle_guess(101, "Alice", "4")

        stack.question_selector.get_random_question.reset_mock()
        skipped = stack.game.auto_skip_if_unsolved()

        self.assertFalse(skipped)
        self.assertEqual(stack.game.daily_question_id, old_id)
        stack.question_selector.get_random_question.assert_not_called()

    def test_auto_skip_aborts_if_solved_during_hint_generation(self):
        stack = build_game_stack(self, players=(("101", "Alice"),))
        old_id = stack.game.daily_question_id
        stack.question_selector.get_random_question.return_value = Question(
            "Noon replacement?", "NewAns", "History", 200
        )

        # Simulate a player solving the active question while Gemini generates the hint.
        def solve_mid_hint(_question):
            stack.game.handle_guess(101, "Alice", "4")
            return "Generated hint"

        stack.question_selector.get_hint_from_gemini.side_effect = solve_mid_hint

        skipped = stack.game.auto_skip_if_unsolved()

        self.assertFalse(skipped)
        self.assertEqual(stack.game.daily_question_id, old_id)
        self.assertEqual(stack.game.daily_q.question, "What is 2 + 2?")
        self.assertEqual(
            stack.data_manager.get_daily_correct_solver_ids(old_id), ["101"]
        )

    def test_get_skip_reveal_message_includes_answer_and_alternatives(self):
        stack = build_game_stack(self, players=(("101", "Alice"),))
        stack.data_manager.add_alternative_answer(
            stack.game.question_db_id, "four", "admin"
        )

        manual_msg = stack.game.get_skip_reveal_message(auto=False)
        self.assertTrue(manual_msg.startswith("The daily question has been skipped.\n"))
        self.assertIn("Answer: ||**", manual_msg)
        self.assertIn("4", manual_msg)
        self.assertIn("||**four**||", manual_msg)

        auto_msg = stack.game.get_skip_reveal_message(auto=True)
        self.assertTrue(
            auto_msg.startswith(
                "No one has answered today's question correctly yet, so it has been automatically skipped!\n"
            )
        )
        self.assertIn("4", auto_msg)


if __name__ == "__main__":
    unittest.main()
