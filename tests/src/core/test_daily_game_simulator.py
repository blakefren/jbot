import unittest
from unittest.mock import MagicMock
from src.core.daily_game_simulator import DailyGameSimulator
from src.core.events import GuessEvent, PowerUpEvent
from src.core.player import Player
from data.readers.question import Question


class TestDailyGameSimulator(unittest.TestCase):
    def setUp(self):
        self.question = Question(
            question="What is 2+2?", answer="4", category="Math", clue_value=100
        )
        self.answers = ["4", "four"]
        self.hint_timestamp = "2023-01-01 12:00:00"
        self.config = MagicMock()

        # Common config side effect
        def config_side_effect(key, default=None):
            vals = {
                "JBOT_BONUS_TRY_CSV": "20,10,5",
                "JBOT_BONUS_FASTEST_CSV": "10,5,5",
                "JBOT_BONUS_BEFORE_HINT": 10,
                "JBOT_BONUS_STREAK_PER_DAY": 5,
                "JBOT_BONUS_STREAK_CAP": 25,
                "JBOT_EMOJI_FIRST_TRY": "🎯",
                "JBOT_EMOJI_BEFORE_HINT": "🧠",
                "JBOT_EMOJI_FASTEST": "🥇",
                "JBOT_EMOJI_FASTEST_CSV": "🥇,🥈,🥉",
                "JBOT_EMOJI_STREAK": "🔥",
                "JBOT_REINFORCE_COST": 25,
                "JBOT_EMOJI_JINXED": "🥶",
                "JBOT_EMOJI_SILENCED": "🤐",
                "JBOT_EMOJI_STOLEN_FROM": "💸",
                "JBOT_EMOJI_STEALING": "💰",
                "JBOT_EMOJI_REST": "😴",
            }
            return vals.get(key, default)

        self.config.get.side_effect = config_side_effect

        self.initial_states = {
            "p1": Player(id="p1", name="Player 1", score=100, answer_streak=2),
            "p2": Player(id="p2", name="Player 2", score=50, answer_streak=0),
            "p3": Player(id="p3", name="Player 3", score=200, answer_streak=5),
        }

    def test_basic_scoring(self):
        events = [
            GuessEvent(
                timestamp="2023-01-01 10:00:00",
                user_id="p1",
                guess_text="4",
            ),
            GuessEvent(
                timestamp="2023-01-01 10:05:00",
                user_id="p2",
                guess_text="5",
            ),
        ]

        simulator = DailyGameSimulator(
            self.question,
            self.answers,
            self.hint_timestamp,
            events,
            self.initial_states,
            self.config,
        )
        results = simulator.run()

        # P1: Correct.
        # Base: 100
        # First Try: 20
        # Before Hint: 10
        # Fastest: 10 (First correct)
        # Streak: 3 * 5 = 15 (Initial 2 + 1 = 3)
        # Crowd Wisdom (x=1 correct solver out of N=2 active participants): multiplier is 1.0,
        # so +100% of earned points = +155
        # Total: 310
        self.assertEqual(results["p1"]["score_earned"], 310)
        self.assertEqual(results["p1"]["bonuses"]["crowd_wisdom"], 155)
        self.assertEqual(results["p1"]["streak_delta"], 1)
        self.assertEqual(results["p1"]["final_score"], 410)
        self.assertEqual(results["p1"]["final_streak"], 3)

        # P2: Incorrect. 0 points.
        self.assertEqual(results["p2"]["score_earned"], 0)
        self.assertEqual(results["p2"]["streak_delta"], 0)

        # P3: Did not answer. Streak reset.
        self.assertEqual(results["p3"]["score_earned"], 0)
        self.assertEqual(results["p3"]["streak_delta"], -5)
        self.assertEqual(results["p3"]["final_streak"], 0)

    def test_rest_mechanic(self):
        """A resting player earns 0 points and has their streak frozen."""
        events = [
            PowerUpEvent(
                timestamp="2023-01-01 09:00:00",
                user_id="p1",
                powerup_type="rest",
                target_user_id=None,
            ),
        ]

        simulator = DailyGameSimulator(
            self.question,
            self.answers,
            self.hint_timestamp,
            events,
            self.initial_states,
            self.config,
        )
        results = simulator.run()

        # Player rested: 0 points, streak unchanged (delta = 0)
        self.assertEqual(results["p1"]["score_earned"], 0)
        self.assertEqual(results["p1"]["streak_delta"], 0)
        self.assertEqual(results["p1"]["final_streak"], 2)  # unchanged

    def test_corrected_answer_wakes_resting_player(self):
        events = [
            PowerUpEvent(
                timestamp="2023-01-01 09:00:00",
                user_id="p1",
                powerup_type="rest",
                target_user_id=None,
            ),
            GuessEvent(
                timestamp="2023-01-01 10:00:00",
                user_id="p1",
                guess_text="four",
            ),
        ]

        simulator = DailyGameSimulator(
            self.question,
            ["4"],
            self.hint_timestamp,
            events,
            self.initial_states,
            self.config,
        )
        results = simulator.run(apply_end_of_day=False)

        self.assertTrue(results["p1"]["score_earned"] > 0)
        self.assertEqual(results["p1"]["final_streak"], 3)
        self.assertFalse(simulator.daily_state["p1"].is_resting)
        self.assertTrue(simulator.daily_state["p1"].is_correct)

    def test_jinx_after_answer_correction_transfers_share_of_post_correction_score(
        self,
    ):
        events = [
            GuessEvent("2023-01-01 09:00:00", "p2", "wrong"),
            GuessEvent("2023-01-01 10:00:00", "p2", "new answer"),
            GuessEvent("2023-01-01 11:00:00", "p2", "old answer"),
            PowerUpEvent("2023-01-01 12:00:00", "p1", "jinx", "p2"),
        ]

        simulator = DailyGameSimulator(
            self.question,
            ["4", "new answer"],
            self.hint_timestamp,
            events,
            self.initial_states,
            self.config,
        )
        simulator.run(apply_end_of_day=False)

        self.assertEqual(simulator.daily_state["p2"].guesses_count, 2)
        # No wrong-guess penalty: p1 only receives the 25% share
        self.assertEqual(simulator.daily_state["p1"].score_earned, 32)

    def test_correct_answer_reports_pending_rest_multiplier_consumption(self):
        self.initial_states["p1"].pending_rest_multiplier = 0.2
        events = [
            GuessEvent(
                timestamp="2023-01-01 10:00:00",
                user_id="p1",
                guess_text="4",
            ),
        ]

        simulator = DailyGameSimulator(
            self.question,
            self.answers,
            self.hint_timestamp,
            events,
            self.initial_states,
            self.config,
        )
        results = simulator.run(apply_end_of_day=False)

        self.assertTrue(results["p1"]["consume_pending_rest_multiplier"])

    def test_jinx_success(self):
        """Forward jinx: attacker siphons 25% of target's score when target answers.
        Transfer fires immediately on target answer (no dependency on attacker answering).
        """
        events = [
            PowerUpEvent(
                timestamp="2023-01-01 09:00:00",
                user_id="p1",
                powerup_type="jinx",
                target_user_id="p3",
            ),
            # p3 answers first (before hint)
            GuessEvent(
                timestamp="2023-01-01 10:00:00",
                user_id="p3",
                guess_text="4",
            ),
            # p1 answers after hint (hint at 12:00); not muted by the jinx
            GuessEvent(
                timestamp="2023-01-01 13:00:00",
                user_id="p1",
                guess_text="4",
            ),
        ]
        simulator = DailyGameSimulator(
            self.question,
            self.answers,
            self.hint_timestamp,
            events,
            self.initial_states,
            self.config,
        )
        results = simulator.run()

        # P3: base=100, try_1=20, before_hint=10, fastest_1=10, streak(6)=25 → 165
        # Jinx transfer = 25% of 165 = 41 → p3 loses 41 → 124
        # Streak bonus is NOT stripped by new jinx
        self.assertIn("streak", results["p3"]["bonuses"])
        self.assertEqual(results["p3"]["score_earned"], 124)

        # P1: base=100, try_1=20, fastest_2=5, no before_hint (after hint) → 125
        # The jinx cost 2 streak days (2 -> 0), so there is no streak bonus
        # Plus jinx transfer: +41 → 166
        self.assertNotIn("streak", results["p1"]["bonuses"])
        self.assertEqual(results["p1"]["score_earned"], 166)

    def test_jinx_whiff_refunds_one_streak_day_at_end_of_day(self):
        events = [
            PowerUpEvent("2023-01-01 09:00:00", "p1", "jinx", "p2"),
            GuessEvent("2023-01-01 10:00:00", "p1", "4"),
        ]
        simulator = DailyGameSimulator(
            self.question,
            self.answers,
            self.hint_timestamp,
            events,
            self.initial_states,
            self.config,
        )
        results = simulator.run()

        # 2 - 2 (cost) + 1 (answer) + 1 (refund; p2 never answered)
        self.assertEqual(results["p1"]["final_streak"], 2)

    def test_jinx_on_solver_gets_no_refund(self):
        events = [
            PowerUpEvent("2023-01-01 09:00:00", "p1", "jinx", "p3"),
            GuessEvent("2023-01-01 10:00:00", "p3", "4"),
            GuessEvent("2023-01-01 10:05:00", "p1", "4"),
        ]
        simulator = DailyGameSimulator(
            self.question,
            self.answers,
            self.hint_timestamp,
            events,
            self.initial_states,
            self.config,
        )
        results = simulator.run()

        self.assertEqual(results["p1"]["final_streak"], 1)

    def test_steal_success(self):
        events = [
            PowerUpEvent(
                timestamp="2023-01-01 09:00:00",
                user_id="p1",
                powerup_type="steal",
                target_user_id="p3",
            ),
            GuessEvent(
                timestamp="2023-01-01 10:00:00",
                user_id="p3",
                guess_text="4",
            ),
            GuessEvent(
                timestamp="2023-01-01 10:01:00",
                user_id="p1",
                guess_text="4",
            ),
        ]

        # P3 answers first.
        # P3 Bonuses: First Try (20), Before Hint (10), Fastest (10), Streak (25).
        # Total P3 Score: 100 + 20 + 10 + 10 + 25 = 165.

        # P1 answers second (1st try for P1, 2nd fastest overall).
        # P1 effective streak after -2 cost: max(0, 2-2) = 0 → streak_length=1 (<2, no streak bonus)
        # P1 Bonuses: Try 1 (20), Fastest 2 (5), Before Hint (10).
        # Total P1 Score: 100 + 20 + 5 + 10 = 135.

        # Steal Logic (partial steal: P1 streak=2, cost=3 → ratio=2/3):
        # Stealable bonuses (all except streak; aliases skipped when canonical present):
        # try_1 (20) + fastest_1 (10) + before_hint (10) = 40.
        # Stolen = round(40 * 2/3) = 27.
        # P3 loses 27 -> 138.
        # P1 gains 27 -> 162.

        simulator = DailyGameSimulator(
            self.question,
            self.answers,
            self.hint_timestamp,
            events,
            self.initial_states,
            self.config,
        )
        results = simulator.run()

        self.assertEqual(results["p3"]["score_earned"], 138)
        self.assertEqual(results["p1"]["score_earned"], 162)

        # P1 streak cost: deducted=min(3,2)=2, handle_guess +1 → net -1
        self.assertEqual(results["p1"]["streak_delta"], -1)

    def test_wrong_guess_resets_streak(self):
        """A player who submits guesses but never gets the correct answer should
        have their streak reset to 0, not preserved."""
        events = [
            # p3 has streak=5 and submits a wrong answer
            GuessEvent(
                timestamp="2023-01-01 10:00:00",
                user_id="p3",
                guess_text="wrong answer",
            ),
        ]

        simulator = DailyGameSimulator(
            self.question,
            self.answers,
            self.hint_timestamp,
            events,
            self.initial_states,
            self.config,
        )
        results = simulator.run()

        # p3 guessed wrong: no points, streak must be reset
        self.assertEqual(results["p3"]["score_earned"], 0)
        self.assertEqual(results["p3"]["streak_delta"], -5)
        self.assertEqual(results["p3"]["final_streak"], 0)

    def test_wrong_guess_streak_reset_matches_no_guess(self):
        """A player who submits wrong guesses should have the same streak outcome
        as a player who didn't guess at all — both reset to 0."""
        events = [
            # p1 (streak=2) guesses wrong
            GuessEvent(
                timestamp="2023-01-01 10:00:00",
                user_id="p1",
                guess_text="wrong",
            ),
            # p3 (streak=5) doesn't guess at all
        ]

        simulator = DailyGameSimulator(
            self.question,
            self.answers,
            self.hint_timestamp,
            events,
            self.initial_states,
            self.config,
        )
        results = simulator.run()

        # p1 guessed wrong → streak reset
        self.assertEqual(results["p1"]["final_streak"], 0)
        self.assertEqual(results["p1"]["streak_delta"], -2)

        # p3 didn't guess → streak reset (same outcome)
        self.assertEqual(results["p3"]["final_streak"], 0)
        self.assertEqual(results["p3"]["streak_delta"], -5)

    def test_grace_period_preserves_streak_for_prev_day_keeper(self):
        """A player who missed today but is in prev_streak_keepers keeps their streak."""
        events = []  # p3 (streak=5) doesn't answer today

        simulator = DailyGameSimulator(
            self.question,
            self.answers,
            self.hint_timestamp,
            events,
            self.initial_states,
            self.config,
            prev_streak_keepers={"p3"},
        )
        results = simulator.run()

        # p3 missed today but answered yesterday → streak preserved (not in results
        # since no state was recorded for them; streak_delta implicitly 0)
        p3_result = results.get("p3", {})
        self.assertEqual(p3_result.get("streak_delta", 0), 0)
        self.assertEqual(
            p3_result.get("final_streak", self.initial_states["p3"].answer_streak), 5
        )

    def test_grace_period_resets_streak_when_not_in_keepers(self):
        """A player who missed today and was not in prev_streak_keepers gets reset."""
        events = []  # p3 (streak=5) doesn't answer today

        simulator = DailyGameSimulator(
            self.question,
            self.answers,
            self.hint_timestamp,
            events,
            self.initial_states,
            self.config,
            prev_streak_keepers=set(),  # p3 not in keepers
        )
        results = simulator.run()

        # p3 missed both days → streak reset
        self.assertEqual(results["p3"]["streak_delta"], -5)
        self.assertEqual(results["p3"]["final_streak"], 0)

    def test_grace_period_does_not_affect_correct_answerer(self):
        """A player who answers correctly today still increments their streak."""
        events = [
            GuessEvent(
                timestamp="2023-01-01 10:00:00",
                user_id="p3",
                guess_text="4",
            ),
        ]

        simulator = DailyGameSimulator(
            self.question,
            self.answers,
            self.hint_timestamp,
            events,
            self.initial_states,
            self.config,
            prev_streak_keepers={"p3"},
        )
        results = simulator.run()

        # p3 answered correctly — streak increments regardless
        self.assertEqual(results["p3"]["streak_delta"], 1)
        self.assertEqual(results["p3"]["final_streak"], 6)
