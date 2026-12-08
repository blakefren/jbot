import unittest
from src.core.state import DailyPlayerState


class TestDailyPlayerState(unittest.TestCase):
    def test_initialization(self):
        """Test that the state initializes with default values."""
        state = DailyPlayerState()
        self.assertEqual(state.ordinary_points, 0)
        self.assertEqual(state.score_earned, 0)
        self.assertFalse(state.is_resting)
        self.assertEqual(state.bonuses, {})
        self.assertEqual(state.freebie_count, 0)
        self.assertEqual(state.item_multiplier, 0.0)
        self.assertEqual(state.shield_tier, 0)
        self.assertIsNone(state.incoming_attack_from)
        self.assertIsNone(state.incoming_attack_type)
        self.assertEqual(state.outgoing_targets, [])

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
