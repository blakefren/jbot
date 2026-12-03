import unittest
from src.core.state import DailyPlayerState


class TestDailyPlayerState(unittest.TestCase):
    def test_initialization(self):
        """Test that the state initializes with default values."""
        state = DailyPlayerState()
        self.assertEqual(state.score_earned, 0)
        self.assertFalse(state.is_resting)
        self.assertFalse(state.attack_powerup_used_today)
        self.assertEqual(state.bonuses, {})

    def test_aliases(self):
        """Test that score_earned and bonuses fields work correctly."""
        state = DailyPlayerState()
        state.score_earned = 100
        state.bonuses = {"streak": 10}

        self.assertEqual(state.score_earned, 100)
        self.assertEqual(state.bonuses, {"streak": 10})

        # Test direct field assignment
        state.bonuses = {"fastest": 5}
        self.assertEqual(state.bonuses, {"fastest": 5})

    def test_resting_is_not_an_attack_powerup(self):
        state = DailyPlayerState()
        state.is_resting = True
        self.assertFalse(state.attack_powerup_used_today)

    def test_attack_powerup_used_today_jinxing(self):
        state = DailyPlayerState()
        # jinx_target set means this player USED a jinx on someone else
        state.jinx_target = "p2"
        self.assertTrue(state.attack_powerup_used_today)

    def test_attack_powerup_used_today_stealing(self):
        state = DailyPlayerState()
        # stealing_from set means this player USED a steal on someone else
        state.stealing_from = "p2"
        self.assertTrue(state.attack_powerup_used_today)

    def test_attack_powerup_used_today_insuring(self):
        state = DailyPlayerState()
        state.is_insured = True
        self.assertTrue(state.attack_powerup_used_today)

    def test_attack_powerup_used_today_passive_effects(self):
        """Test that passive effects (being attacked) do not count as using a powerup."""
        state = DailyPlayerState()

        # Being jinxed by someone else
        state.jinxed_by = "p2"
        self.assertFalse(state.attack_powerup_used_today)

        # Being stolen from
        state.steal_attempt_by = "p2"
        self.assertFalse(state.attack_powerup_used_today)
