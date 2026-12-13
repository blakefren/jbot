"""Tests for Mystery Box targeting rules: mutual attacks allowed, pile-ons blocked."""

import unittest

from src.core.powerup import PowerUpError, PowerUpManager
from tests.src.core._powerup_helpers import make_config, make_stack


class TestMysteryBoxTargetingRules(unittest.TestCase):
    def setUp(self):
        self.stack = make_stack(
            self,
            [
                ("p1", "Alice", 300, 3),
                ("p2", "Bob", 200, 3),
                ("p3", "Carol", 100, 3),
            ],
        )
        self.pm = PowerUpManager(
            self.stack.player_manager, self.stack.data_manager, make_config()
        )
        self.qid = self.stack.question_id

    def test_mutual_targeting_is_allowed(self):
        """A -> B and B -> A are both legal in Mystery Box."""
        self.stack.player_manager.set_item_bank("p1", ["steal"])
        self.stack.player_manager.set_item_bank("p2", ["steal"])

        self.pm.use_active_item("p1", self.qid, target_id="p2")
        self.pm.use_active_item("p2", self.qid, target_id="p1")

        self.assertEqual(self.pm.daily_state["p2"].incoming_attack_from, "p1")
        self.assertEqual(self.pm.daily_state["p1"].incoming_attack_from, "p2")

    def test_pile_on_same_target_is_blocked(self):
        """At most one incoming attack per victim per day."""
        self.stack.player_manager.set_item_bank("p1", ["steal"])
        self.stack.player_manager.set_item_bank("p3", ["steal"])

        self.pm.use_active_item("p1", self.qid, target_id="p2")
        self.assertNotIn(
            "p2", [pid for pid, _ in self.pm.get_valid_steal_targets("p3")]
        )

        with self.assertRaisesRegex(PowerUpError, "already been targeted"):
            self.pm.use_active_item("p3", self.qid, target_id="p2")
        # p3's item was not consumed on rejection
        self.assertEqual(self.pm.get_player_bank("p3"), ["steal"])


if __name__ == "__main__":
    unittest.main()
