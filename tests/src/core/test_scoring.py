import unittest
from unittest.mock import MagicMock
from src.core.scoring import ScoreCalculator


class TestScoreCalculator(unittest.TestCase):
    def setUp(self):
        self.config = MagicMock()

        # Default side effects matching standard config
        def config_side_effect(key, default=None):
            if key == "JBOT_BONUS_TRY_CSV":
                return "20,10,5"
            if key == "JBOT_BONUS_FASTEST_CSV":
                return "10,5,5"
            if key == "JBOT_BONUS_BEFORE_HINT":
                return 10
            if key == "JBOT_STREAK_MAX_BONUS":
                return "50"
            if key == "JBOT_STREAK_DECAY_K":
                return "0.12"
            if key == "JBOT_CROWD_WISDOM_DECAY_K":
                return "1.15"

            # Emoji defaults
            if key == "JBOT_EMOJI_FIRST_TRY":
                return "🎯"
            if key == "JBOT_EMOJI_BEFORE_HINT":
                return "🧠"
            if key == "JBOT_EMOJI_FASTEST":
                return "🥇"
            if key == "JBOT_EMOJI_FASTEST_CSV":
                return "🥇,🥈,🥉"
            if key == "JBOT_EMOJI_STREAK":
                return "🔥"

            return default

        self.config.get.side_effect = config_side_effect
        self.calculator = ScoreCalculator(self.config)

    def test_base_points_only(self):
        # guesses_count=4 to ensure no try bonus
        points, bonuses, msgs = self.calculator.calculate_points(
            question_value=100,
            guesses_count=4,
            is_before_hint=False,
            answer_rank=0,
        )
        self.assertEqual(points, 100)
        self.assertEqual(bonuses, {})
        self.assertEqual(msgs, [])

    def test_first_try_bonus(self):
        points, bonuses, msgs = self.calculator.calculate_points(
            question_value=100,
            guesses_count=1,
            is_before_hint=False,
            answer_rank=0,
        )
        self.assertEqual(points, 120)
        self.assertEqual(bonuses["try_1"], 20)
        self.assertTrue(any("First try" in m for m in msgs))

    def test_second_try_bonus(self):
        points, bonuses, msgs = self.calculator.calculate_points(
            question_value=100,
            guesses_count=2,
            is_before_hint=False,
            answer_rank=0,
        )
        self.assertEqual(points, 110)  # 100 + 10
        self.assertEqual(bonuses["try_2"], 10)
        self.assertTrue(any("Try #2" in m for m in msgs))

    def test_third_try_bonus(self):
        points, bonuses, msgs = self.calculator.calculate_points(
            question_value=100,
            guesses_count=3,
            is_before_hint=False,
            answer_rank=0,
        )
        self.assertEqual(points, 105)  # 100 + 5
        self.assertEqual(bonuses["try_3"], 5)
        self.assertTrue(any("Try #3" in m for m in msgs))

    def test_before_hint_bonus(self):
        points, bonuses, msgs = self.calculator.calculate_points(
            question_value=100,
            guesses_count=4,
            is_before_hint=True,
            answer_rank=0,
        )
        self.assertEqual(points, 110)
        self.assertEqual(bonuses["before_hint"], 10)
        self.assertTrue(any("Pre-hint" in m for m in msgs))

    def test_fastest_bonus(self):
        points, bonuses, msgs = self.calculator.calculate_points(
            question_value=100,
            guesses_count=4,
            is_before_hint=False,
            answer_rank=1,
        )
        self.assertEqual(points, 110)
        self.assertEqual(bonuses["fastest_1"], 10)
        self.assertTrue(any("Fastest" in m for m in msgs))

    def test_second_fastest_bonus(self):
        points, bonuses, msgs = self.calculator.calculate_points(
            question_value=100,
            guesses_count=4,
            is_before_hint=False,
            answer_rank=2,
        )
        self.assertEqual(points, 105)  # 100 + 5
        self.assertEqual(bonuses["fastest_2"], 5)
        self.assertTrue(any("2nd Fastest" in m for m in msgs))

    def test_streak_bonus(self):
        # Streak 1: No bonus
        points, bonuses, _ = self.calculator.calculate_points(
            question_value=100,
            guesses_count=4,
            is_before_hint=False,
            answer_rank=0,
            streak_length=1,
        )
        self.assertEqual(points, 100)
        self.assertNotIn("streak", bonuses)

        # Streak 2: round(50 * (1 - exp(-0.12 * 1))) = 6 points
        points, bonuses, msgs = self.calculator.calculate_points(
            question_value=100,
            guesses_count=4,
            is_before_hint=False,
            answer_rank=0,
            streak_length=2,
        )
        self.assertEqual(points, 106)
        self.assertEqual(bonuses["streak"], 6)
        self.assertTrue(any("streak" in m for m in msgs))

        # Streak 5: round(50 * (1 - exp(-0.12 * 4))) = 19 points
        points, bonuses, _ = self.calculator.calculate_points(
            question_value=100,
            guesses_count=4,
            is_before_hint=False,
            answer_rank=0,
            streak_length=5,
        )
        self.assertEqual(points, 119)
        self.assertEqual(bonuses["streak"], 19)

        # Streak 14: round(50 * (1 - exp(-0.12 * 13))) = 39 points
        points, bonuses, _ = self.calculator.calculate_points(
            question_value=100,
            guesses_count=4,
            is_before_hint=False,
            answer_rank=0,
            streak_length=14,
        )
        self.assertEqual(points, 139)
        self.assertEqual(bonuses["streak"], 39)

    def test_streak_bonus_approaches_asymptotic_max_with_diminishing_returns(self):
        """Long streaks grow monotonically with diminishing returns up to JBOT_STREAK_MAX_BONUS."""
        b7 = self.calculator.get_streak_bonus(7)
        b14 = self.calculator.get_streak_bonus(14)
        b28 = self.calculator.get_streak_bonus(28)
        b100 = self.calculator.get_streak_bonus(100)

        self.assertEqual((b7, b14, b28, b100), (26, 39, 48, 50))
        # Diminishing marginal gains across equal 7-day intervals
        self.assertGreater(b14 - b7, b28 - b14)

    def test_streak_bonus_config_fallbacks_and_zero_max(self):
        """Invalid or out-of-range streak config values fall back safely; max=0 disables bonus."""
        original = self.config.get.side_effect

        # Zero max bonus disables streak points
        self.config.get.side_effect = lambda key, default=None: (
            "0" if key == "JBOT_STREAK_MAX_BONUS" else original(key, default)
        )
        zero_calc = ScoreCalculator(self.config)
        self.assertEqual(zero_calc.get_streak_bonus(10), 0)

        # Negative values fall back to defaults (50, 0.12)
        def negative_vals(key, default=None):
            if key == "JBOT_STREAK_MAX_BONUS":
                return "-10"
            if key == "JBOT_STREAK_DECAY_K":
                return "-0.5"
            return original(key, default)

        self.config.get.side_effect = negative_vals
        neg_calc = ScoreCalculator(self.config)
        self.assertEqual(neg_calc.streak_max_bonus, 50)
        self.assertEqual(neg_calc.streak_decay_k, 0.12)

        # Non-numeric values fall back to defaults (50, 0.12)
        def invalid_vals(key, default=None):
            if key == "JBOT_STREAK_MAX_BONUS":
                return "not-an-int"
            if key == "JBOT_STREAK_DECAY_K":
                return "not-a-float"
            return original(key, default)

        self.config.get.side_effect = invalid_vals
        bad_calc = ScoreCalculator(self.config)
        self.assertEqual(bad_calc.streak_max_bonus, 50)
        self.assertEqual(bad_calc.streak_decay_k, 0.12)

    def test_all_bonuses(self):
        points, bonuses, _ = self.calculator.calculate_points(
            question_value=100,
            guesses_count=1,
            is_before_hint=True,
            answer_rank=1,
            streak_length=3,
        )
        # 100 + 20 (Try 1) + 10 (Hint) + 10 (Fastest 1) + 11 (Streak 3 -> round(50*(1-exp(-0.24)))) = 151
        self.assertEqual(points, 151)
        # Expected keys: try_1, first_try, before_hint, fastest_1, fastest, streak
        self.assertEqual(len(bonuses), 6)

    def test_crowd_wisdom_multiplier_x1(self):
        self.assertEqual(self.calculator.get_crowd_wisdom_multiplier(1, 5), 1.0)

    def test_crowd_wisdom_multiplier_x2(self):
        self.assertAlmostEqual(
            self.calculator.get_crowd_wisdom_multiplier(2, 5), 0.3166, places=3
        )

    def test_crowd_wisdom_multiplier_x3(self):
        self.assertAlmostEqual(
            self.calculator.get_crowd_wisdom_multiplier(3, 5), 0.1003, places=3
        )

    def test_crowd_wisdom_multiplier_xn(self):
        self.assertEqual(self.calculator.get_crowd_wisdom_multiplier(5, 5), 0.0)
