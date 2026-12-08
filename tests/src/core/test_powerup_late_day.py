"""Tests for late-day Mystery Box item usage (Boost, Superboost, Attacks after solving)."""

import unittest

from data.readers.question import Question
from src.core.daily_game_simulator import DailyGameSimulator
from src.core.events import GuessContext, GuessEvent, PowerUpEvent
from src.core.player import Player
from src.core.powerup import PowerUpManager
from tests.src.core._powerup_helpers import make_config, make_stack


class TestLateDayMysteryBox(unittest.TestCase):
    def setUp(self):
        self.stack = make_stack(
            self,
            [
                ("p1", "Alice", 500, 5),
                ("p2", "Bob", 300, 3),
            ],
        )
        self.config = make_config()
        self.pm = PowerUpManager(
            self.stack.player_manager, self.stack.data_manager, self.config
        )
        self.qid = self.stack.question_id

    def _solve(self, pid: str, points: int = 123):
        ctx = GuessContext(
            player_id=pid,
            player_name=pid,
            guess="4",
            is_correct=True,
            points_earned=points,
            bonus_values={},
            question_id=self.qid,
            guess_number=1,
        )
        self.stack.player_manager.update_score(pid, points)
        return self.pm.on_guess(ctx)

    def test_late_boost_is_public_and_matches_early_boost_exact_score(self):
        # Early Boost on p1
        self.stack.player_manager.set_item_bank("p1", ["boost"])
        early_out = self.pm.use_active_item("p1", self.qid)
        self.assertFalse(early_out.public)
        self._solve("p1", points=123)

        # Late Boost on p2
        self._solve("p2", points=123)
        self.stack.player_manager.set_item_bank("p2", ["boost"])
        late_out = self.pm.use_active_item("p2", self.qid)
        self.assertTrue(late_out.public)
        self.assertIn("Boost", late_out)

        # Exact Early == Late parity: round(123 * 0.25) = 31
        self.assertEqual(self.stack.players["p1"].score - 500, 154)
        self.assertEqual(self.stack.players["p2"].score - 300, 154)

    def test_stacked_early_and_late_boost_superboost_exact_rounding_parity(self):
        # Early boost + superboost on p1: round(123 * 0.60) = 74
        self.stack.player_manager.set_item_bank("p1", ["boost", "superboost"])
        self.pm.use_active_item("p1", self.qid)
        self.pm.use_active_item("p1", self.qid)
        self._solve("p1", points=123)

        # Solve first, then late boost (+31), then late superboost (+43) -> total +74
        self._solve("p2", points=123)
        self.stack.player_manager.set_item_bank("p2", ["boost", "superboost"])
        self.pm.use_active_item("p2", self.qid)
        self.pm.use_active_item("p2", self.qid)

        self.assertEqual(self.stack.players["p1"].score - 500, 123 + 74)
        self.assertEqual(self.stack.players["p2"].score - 300, 123 + 74)

    def test_late_superboost_after_landed_attack_grants_points_without_tier2_shield(
        self,
    ):
        self._solve("p1", points=100)
        self.stack.player_manager.set_item_bank("p2", ["steal"])
        self.pm.use_active_item("p2", self.qid, target_id="p1")

        self.stack.player_manager.set_item_bank("p1", ["superboost"])
        out = self.pm.use_active_item("p1", self.qid)
        self.assertTrue(out.public)
        self.assertEqual(self.pm.daily_state["p1"].shield_tier, 0)
        # 500 + 100 - 25 (steal) + 35 (superboost) = 610
        self.assertEqual(self.stack.players["p1"].score, 610)

    def test_late_attack_after_attacker_already_solved_succeeds(self):
        self._solve("p1", points=100)
        self.stack.player_manager.set_item_bank("p1", ["steal"])
        out = self.pm.use_active_item("p1", self.qid, target_id="p2")
        self.assertFalse(out.public)

        self._solve("p2", points=100)
        self.assertEqual(self.stack.players["p1"].score, 625)
        self.assertEqual(self.stack.players["p2"].score, 375)

    def test_simulator_late_boost_matches_early_boost(self):
        q = Question("Q?", "4", "Math", 100)
        base_players = {
            "p1": Player(id="p1", name="Alice", score=0, answer_streak=0),
        }
        early_sim = DailyGameSimulator(
            q,
            ["4"],
            None,
            [
                PowerUpEvent("2025-01-01 09:00:00", "p1", "boost", None),
                GuessEvent("2025-01-01 10:00:00", "p1", "4"),
            ],
            base_players,
            self.config,
        )
        late_sim = DailyGameSimulator(
            q,
            ["4"],
            None,
            [
                GuessEvent("2025-01-01 10:00:00", "p1", "4"),
                PowerUpEvent("2025-01-01 11:00:00", "p1", "boost", None),
            ],
            base_players,
            self.config,
        )
        self.assertEqual(
            early_sim.run()["p1"]["final_score"],
            late_sim.run()["p1"]["final_score"],
        )


if __name__ == "__main__":
    unittest.main()
