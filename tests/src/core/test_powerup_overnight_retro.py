"""Tests for retroactive and forward Mystery Box attacks (Pickpocket, Steal, Heist)."""

import unittest

from data.readers.question import Question
from src.core.daily_game_simulator import DailyGameSimulator
from src.core.events import GuessContext, GuessEvent, PowerUpEvent
from src.core.player import Player
from src.core.powerup import PowerUpManager
from tests.src.core._powerup_helpers import make_config, make_stack


class TestRetroactiveMysteryBoxAttacks(unittest.TestCase):
    def setUp(self):
        self.stack = make_stack(
            self,
            [
                ("attacker", "Attacker", 100, 4),
                ("target", "Target", 400, 5),
            ],
        )
        self.config = make_config()
        self.pm = PowerUpManager(
            self.stack.player_manager, self.stack.data_manager, self.config
        )
        self.qid = self.stack.question_id

    def _solve(self, pid: str, points: int = 100):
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

    def test_retro_steal_transfers_immediately_and_is_public(self):
        self._solve("target", points=103)
        self.stack.player_manager.set_item_bank("attacker", ["steal"])

        outcome = self.pm.use_active_item("attacker", self.qid, target_id="target")
        self.assertTrue(outcome.public)
        # int(103 * 0.25) = 25 (rounds down)
        self.assertIn("25 pts", outcome)
        self.assertEqual(self.stack.players["attacker"].score, 125)
        self.assertEqual(self.stack.players["target"].score, 400 + 103 - 25)

    def test_retro_steal_zero_points_no_transfer(self):
        self._solve("target", points=0)
        self.stack.player_manager.set_item_bank("attacker", ["steal"])

        outcome = self.pm.use_active_item("attacker", self.qid, target_id="target")
        self.assertTrue(outcome.public)
        self.assertIn("no points to steal", outcome)
        self.assertEqual(self.stack.players["attacker"].score, 100)
        self.assertEqual(self.stack.players["target"].score, 400)

    def test_retro_steal_bounces_off_tier1_shield(self):
        self.stack.player_manager.set_item_bank("target", ["shield"])
        self.pm.use_active_item("target", self.qid)
        self._solve("target", points=100)

        self.stack.player_manager.set_item_bank("attacker", ["steal"])
        outcome = self.pm.use_active_item("attacker", self.qid, target_id="target")
        self.assertTrue(outcome.public)
        self.assertIn("bounced off", outcome)
        self.assertEqual(self.stack.players["attacker"].score, 100)
        self.assertEqual(self.stack.players["target"].score, 500)

    def test_retro_heist_pierces_tier1_shield_but_blocked_by_superboost(self):
        # Tier-1 Shield pierced by Heist
        self.stack.player_manager.set_item_bank("target", ["shield"])
        self.pm.use_active_item("target", self.qid)
        self._solve("target", points=100)

        self.stack.player_manager.set_item_bank("attacker", ["heist"])
        outcome = self.pm.use_active_item("attacker", self.qid)
        self.assertTrue(outcome.public)
        self.assertIn("pierced", outcome)
        self.assertEqual(self.stack.players["attacker"].score, 130)
        self.assertEqual(self.stack.players["target"].score, 470)

        # Fresh day: Tier-2 Superboost blocks Heist
        qid2 = self.stack.new_question_day()
        self.pm.reset_daily_state()
        self.stack.player_manager.set_item_bank("target", ["superboost"])
        self.pm.use_active_item("target", qid2)
        ctx = GuessContext(
            player_id="target",
            player_name="Target",
            guess="4",
            is_correct=True,
            points_earned=100,
            bonus_values={},
            question_id=qid2,
            guess_number=1,
        )
        self.stack.player_manager.update_score("target", 100)
        self.pm.on_guess(ctx)
        before_target = self.stack.players["target"].score
        before_attacker = self.stack.players["attacker"].score

        self.stack.player_manager.set_item_bank("attacker", ["heist"])
        blocked = self.pm.use_active_item("attacker", qid2)
        self.assertTrue(blocked.public)
        self.assertIn("bounced off", blocked)
        self.assertEqual(self.stack.players["target"].score, before_target)
        self.assertEqual(self.stack.players["attacker"].score, before_attacker)

    def test_resting_attacker_can_launch_attack(self):
        self.pm.rest("attacker", self.qid, "4")
        self._solve("target", points=100)
        self.stack.player_manager.set_item_bank("attacker", ["steal"])

        outcome = self.pm.use_active_item("attacker", self.qid, target_id="target")
        self.assertTrue(outcome.public)
        self.assertEqual(self.stack.players["attacker"].score, 125)
        self.assertEqual(self.stack.players["target"].score, 475)

    def test_simulator_forward_and_retroactive_steal_and_rest_whiff(self):
        q = Question("Q?", "4", "Math", 100)
        players = {
            "attacker": Player(id="attacker", name="A", score=0, answer_streak=0),
            "target": Player(id="target", name="T", score=0, answer_streak=0),
        }
        fwd = DailyGameSimulator(
            q,
            ["4"],
            None,
            [
                PowerUpEvent("2025-01-01 09:00:00", "attacker", "steal", "target"),
                GuessEvent("2025-01-01 10:00:00", "target", "4"),
            ],
            players,
            self.config,
        ).run(apply_end_of_day=False)
        retro = DailyGameSimulator(
            q,
            ["4"],
            None,
            [
                GuessEvent("2025-01-01 10:00:00", "target", "4"),
                PowerUpEvent("2025-01-01 11:00:00", "attacker", "steal", "target"),
            ],
            players,
            self.config,
        ).run(apply_end_of_day=False)
        self.assertEqual(
            fwd["attacker"]["final_score"], retro["attacker"]["final_score"]
        )
        self.assertEqual(fwd["target"]["final_score"], retro["target"]["final_score"])
        self.assertGreater(fwd["attacker"]["final_score"], 0)

        # Rest whiffs pending attack
        whiff = DailyGameSimulator(
            q,
            ["4"],
            None,
            [
                PowerUpEvent("2025-01-01 09:00:00", "attacker", "steal", "target"),
                PowerUpEvent("2025-01-01 09:30:00", "target", "rest", None),
            ],
            players,
            self.config,
        )
        whiff.run(apply_end_of_day=False)
        self.assertIsNone(whiff.daily_state["target"].incoming_attack_from)
        self.assertEqual(whiff.daily_state["attacker"].score_earned, 0)


if __name__ == "__main__":
    unittest.main()
