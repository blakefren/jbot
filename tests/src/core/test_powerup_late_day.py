"""
Tests for late-day jinx — when the attacker has already answered correctly today.
"""

import unittest

from data.readers.question import Question
from src.core.daily_game_simulator import DailyGameSimulator
from src.core.events import GuessEvent, PowerUpEvent
from src.core.player import Player
from src.core.powerup import PowerUpError, PowerUpManager
from tests.src.core._powerup_helpers import make_config as _make_config
from tests.src.core._powerup_helpers import make_stack


def _make_manager(test_case, players, answered_today=()):
    """
    Build a PowerUpManager on a real in-memory database.
    `players` is a list of (id, name, score, answer_streak) tuples.
    `answered_today` lists player ids with a persisted correct guess today
    (late-day mode); everyone else last answered on an earlier day.
    """
    stack = make_stack(test_case, players)
    for player_id in answered_today:
        stack.mark_answered_today(player_id)
    manager = PowerUpManager(stack.player_manager, stack.data_manager, _make_config())
    return manager, stack


# ---------------------------------------------------------------------------
# Live-game tests - PowerUpManager
# ---------------------------------------------------------------------------


class TestJinxLateDay(unittest.TestCase):
    """Late-day jinx: attacker already answered correctly today."""

    def _setup(self):
        self.manager, self.stack = _make_manager(
            self,
            [("attacker", "A", 200, 3), ("target", "T", 150, 5)],
            answered_today=["attacker"],
        )
        self.players = self.stack.players
        self.qid = self.stack.question_id
        # Attacker's in-memory state after answering today
        a_state = self.manager._get_daily_state("attacker")
        a_state.is_correct = True
        a_state.score_earned = 140
        a_state.bonuses = {"before_hint": 10, "fastest_1": 10, "streak": 15}
        # target hasn't answered yet by default
        return a_state

    def test_late_jinx_allowed(self):
        """Attacker who answered today can still use jinx - no error raised."""
        self._setup()
        result = self.manager.jinx("attacker", "target", question_id=self.qid)
        self.assertIsNotNone(result)

    def test_late_jinx_keeps_before_hint_and_fastest(self):
        """The jinx cost is streak days; non-streak bonuses are not stripped."""
        a_state = self._setup()
        self.manager.jinx("attacker", "target", question_id=self.qid)
        self.assertIn("before_hint", a_state.bonuses)
        self.assertIn("fastest_1", a_state.bonuses)

    def test_late_jinx_pays_streak_days_and_recalculates_bonus(self):
        """Paying 2 streak days (3 -> 1) drops the attacker's streak bonus (15 -> 0)."""
        a_state = self._setup()
        initial_score = self.players["attacker"].score  # 200
        self.manager.jinx("attacker", "target", question_id=self.qid)
        self.assertEqual(self.players["attacker"].answer_streak, 1)
        self.assertEqual(self.players["attacker"].score, initial_score - 15)
        self.assertNotIn("streak", a_state.bonuses)

    def test_late_jinx_no_score_change_when_no_streak_bonus(self):
        """If the attacker has no streak bonus, only the streak days are paid."""
        self._setup()
        a_state = self.manager._get_daily_state("attacker")
        a_state.bonuses = {"before_hint": 10}
        initial_score = self.players["attacker"].score
        self.manager.jinx("attacker", "target", question_id=self.qid)
        self.assertEqual(self.players["attacker"].score, initial_score)
        self.assertEqual(self.players["attacker"].answer_streak, 1)

    def test_late_jinx_logs_jinx_type(self):
        """DB records canonical 'jinx' even when the attacker already answered."""
        self._setup()
        self.manager.jinx("attacker", "target", question_id=self.qid)
        self.assertEqual(
            self.stack.usages(), [("attacker", "jinx", "target", self.qid)]
        )

    def test_late_jinx_forward_sets_jinxed_by_on_target(self):
        """When target hasn't answered yet, target.jinxed_by is set."""
        self._setup()
        self.manager.jinx("attacker", "target", question_id=self.qid)
        t_state = self.manager._get_daily_state("target")
        self.assertEqual(t_state.jinxed_by, "attacker")

    def test_late_jinx_retro_transfers_share_of_total_score(self):
        """When target already answered, share of their total points is transferred."""
        self._setup()
        t_state = self.manager._get_daily_state("target")
        t_state.is_correct = True
        t_state.score_earned = 100

        initial_attacker = self.players["attacker"].score  # 200
        initial_target = self.players["target"].score  # 150

        self.manager.jinx("attacker", "target", question_id=self.qid)

        # 25% of 100 = 25 transferred; attacker's streak bonus drops 15 -> 0
        self.assertEqual(self.players["attacker"].score, initial_attacker - 15 + 25)
        self.assertEqual(self.players["target"].score, initial_target - 25)

    def test_late_jinx_retro_zero_target_points_no_transfer(self):
        """When target answered with 0 points, no transfer occurs but jinx still succeeds."""
        self._setup()
        t_state = self.manager._get_daily_state("target")
        t_state.is_correct = True
        t_state.score_earned = 0

        initial_target = self.players["target"].score
        try:
            self.manager.jinx("attacker", "target", question_id=self.qid)
        except PowerUpError:
            self.fail("jinx raised PowerUpError with 0-point target")
        self.assertEqual(self.players["target"].score, initial_target)
        # The attacker still counts as having jinxed today
        self.assertTrue(
            self.manager._get_daily_state("attacker").attack_powerup_used_today
        )

    def test_powerup_used_today_blocks_second_jinx(self):
        """A second jinx attempt by the same attacker is blocked."""
        self._setup()
        self.manager.jinx("attacker", "target", question_id=self.qid)
        with self.assertRaises(PowerUpError):
            self.manager.jinx("attacker", "target", question_id=self.qid)
        self.assertEqual(len(self.stack.usages()), 1)

    def test_normal_jinx_logs_plain_jinx_type(self):
        """Regression: the normal path logs 'jinx', not 'jinx_late'."""
        self.manager, self.stack = _make_manager(
            self, [("attacker", "A", 200, 3), ("target", "T", 150, 5)]
        )
        result = self.manager.jinx(
            "attacker", "target", question_id=self.stack.question_id
        )
        self.assertEqual(
            self.stack.usages(),
            [("attacker", "jinx", "target", self.stack.question_id)],
        )
        self.assertIn("Paid 2 streak days", result)

    def test_late_jinx_cost_not_refunded_when_target_rests(self):
        """Resting by the target does not give the attacker an immediate refund."""
        manager, stack = _make_manager(
            self,
            [("attacker", "A", 200, 3), ("target", "T", 150, 5)],
            answered_today=["attacker"],
        )
        a_state = manager._get_daily_state("attacker")
        a_state.is_correct = True
        a_state.score_earned = 140
        a_state.bonuses = {"before_hint": 10, "fastest_1": 10, "streak": 15}
        manager.jinx("attacker", "target", question_id=stack.question_id)
        score_after_jinx = stack.players["attacker"].score
        manager.rest("target", stack.question_id, "Ans")
        self.assertIsNone(manager._get_daily_state("target").jinxed_by)
        self.assertEqual(stack.players["attacker"].score, score_after_jinx)
        self.assertEqual(stack.players["attacker"].answer_streak, 1)

    def test_late_jinx_forward_target_never_answers_cost_stays_until_eod(self):
        """Forward jinx where target never answers: cost stands until end-of-day refund."""
        self._setup()
        self.manager.jinx("attacker", "target", question_id=self.qid)
        self.assertEqual(self.players["attacker"].answer_streak, 1)
        self.assertEqual(self.manager._get_daily_state("target").jinxed_by, "attacker")


# ---------------------------------------------------------------------------
# Simulator tests — DailyGameSimulator
# ---------------------------------------------------------------------------


class TestSimulatorJinxLate(unittest.TestCase):
    """Simulator handles jinx_late events correctly."""

    ANSWER = "apple"

    def _make_simulator(self, initial_states, events):
        question = Question(
            question="Q?", answer=self.ANSWER, category="Test", clue_value=100
        )
        config = _make_config()
        return DailyGameSimulator(
            question=question,
            answers=[self.ANSWER],
            hint_timestamp="2023-01-01 12:00:00",
            events=events,
            initial_player_states=initial_states,
            config=config,
        )

    def test_jinx_late_keeps_before_hint_and_pays_streak_days(self):
        """jinx_late keeps attacker's before_hint/fastest bonuses but costs streak days."""
        initial_states = {
            "A": Player(id="A", name="Attacker", score=100, answer_streak=2),
            "T": Player(id="T", name="Target", score=100, answer_streak=0),
        }
        events = [
            # Attacker answers first (before hint)
            GuessEvent(
                timestamp="2023-01-01 10:00:00",
                user_id="A",
                guess_text=self.ANSWER,
            ),
            # Target answers
            GuessEvent(
                timestamp="2023-01-01 10:05:00",
                user_id="T",
                guess_text=self.ANSWER,
            ),
            # Attacker then jinxes (late-day, logged as canonical 'jinx')
            PowerUpEvent(
                timestamp="2023-01-01 10:10:00",
                user_id="A",
                powerup_type="jinx",
                target_user_id="T",
            ),
        ]
        sim = self._make_simulator(initial_states, events)
        results = sim.run()

        # A: base=100, try1=20, before_hint=10, fastest_1=10, streak(3)=15 → 155
        # jinx_late pays 2 streak days (3 -> 1): streak bonus 15 -> 0 → 140
        # T already answered (retro): T scored base=100, try1=20, before_hint=10, fastest_2=5 → 135
        # 25% of 135 = 33 transferred to A → A = 140 + 33 = 173
        self.assertEqual(results["A"]["score_earned"], 173)
        # T loses 33 to the transfer
        self.assertEqual(results["T"]["score_earned"], 102)

    def test_jinx_late_forward_target_answers_after_jinx(self):
        """jinx_late on a target who hasn't answered yet: when target answers, share is transferred."""
        initial_states = {
            "A": Player(id="A", name="Attacker", score=100, answer_streak=2),
            "T": Player(id="T", name="Target", score=100, answer_streak=5),
        }
        events = [
            # Attacker answers
            GuessEvent(
                timestamp="2023-01-01 10:00:00",
                user_id="A",
                guess_text=self.ANSWER,
            ),
            # Attacker uses late jinx on T (T hasn't answered yet)
            PowerUpEvent(
                timestamp="2023-01-01 10:05:00",
                user_id="A",
                powerup_type="jinx",
                target_user_id="T",
            ),
            # T answers after being jinxed
            GuessEvent(
                timestamp="2023-01-01 10:10:00",
                user_id="T",
                guess_text=self.ANSWER,
            ),
        ]
        sim = self._make_simulator(initial_states, events)
        results = sim.run()

        # T streak=5 → streak_length=6 → bonus=23. Streak is NOT stripped by new jinx.
        self.assertIn("streak", sim.daily_state["T"].bonuses)
        # A already answered → transfer fires when T answers
        # T scored: base=100, try1=20, before_hint=10, fastest_2=5, streak=23 → 158
        # A: base=100, try1=20, before_hint=10, fastest_1=10, streak(3)=11 → 151
        # jinx_late pays 2 streak days (3 -> 1): streak bonus 11 -> 0 → A = 140
        # Transfer = 25% of 158 = 39 → A = 179, T = 119
        self.assertEqual(results["A"]["score_earned"], 179)
        self.assertEqual(results["T"]["score_earned"], 119)

    def test_legacy_jinx_late_retro_transfers_share_to_attacker(self):
        """Legacy 'jinx_late' rows in DB continue to replay identically to 'jinx'."""
        initial_states = {
            "A": Player(id="A", name="Attacker", score=100, answer_streak=2),
            "T": Player(id="T", name="Target", score=100, answer_streak=6),
        }
        events = [
            # Target answers first
            GuessEvent(
                timestamp="2023-01-01 10:00:00",
                user_id="T",
                guess_text=self.ANSWER,
            ),
            # Attacker answers
            GuessEvent(
                timestamp="2023-01-01 10:05:00",
                user_id="A",
                guess_text=self.ANSWER,
            ),
            # Attacker uses late jinx on T (already answered)
            PowerUpEvent(
                timestamp="2023-01-01 10:10:00",
                user_id="A",
                powerup_type="jinx_late",
                target_user_id="T",
            ),
        ]
        sim = self._make_simulator(initial_states, events)
        results = sim.run()

        # T streak=6 → streak_length=7 → bonus = 26
        # T scored: base=100, try1=20, before_hint=10, fastest_1=10, streak=26 → 166
        # A: base=100, try1=20, before_hint=10, fastest_2=5, streak(3)=11 → 146
        # jinx_late pays 2 streak days (3 -> 1): streak bonus 11 -> 0 → A = 135
        # Retro: 25% of 166 = 41 transferred → A = 176, T = 125
        self.assertEqual(results["A"]["score_earned"], 176)
        self.assertEqual(results["T"]["score_earned"], 125)


if __name__ == "__main__":
    unittest.main()
