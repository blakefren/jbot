"""
Tests for overnight powerup pre-loading (Feature A) and retroactive targeting (Feature B).
"""

import unittest
from datetime import datetime

from data.readers.question import Question
from src.core.daily_game_simulator import DailyGameSimulator
from src.core.events import GuessContext, GuessEvent, PowerUpEvent
from src.core.player import Player
from src.core.powerup import PowerUpError, PowerUpManager
from src.core.state import DailyPlayerState
from tests.src.core._powerup_helpers import make_config as _make_config
from tests.src.core._powerup_helpers import make_stack


def _make_manager(test_case):
    """Build a PowerUpManager on a real in-memory database (attacker, target, third)."""
    stack = make_stack(
        test_case,
        [
            ("attacker", "Attacker", 100, 5),
            ("target", "Target", 100, 4),
            ("third", "Third", 100, 3),
        ],
    )
    manager = PowerUpManager(stack.player_manager, stack.data_manager, _make_config())
    return manager, stack


# ---------------------------------------------------------------------------
# Feature A: Overnight pre-loading
# ---------------------------------------------------------------------------


class TestOvernightJinx(unittest.TestCase):
    def test_overnight_jinx_logs_preload_type(self):
        manager, stack = _make_manager(self)
        result = manager.jinx("attacker", "target", question_id=None)
        self.assertEqual(stack.usages(), [("attacker", "jinx_preload", "target", None)])
        self.assertIn("queued for tomorrow", result)

    def test_overnight_jinx_does_not_pay_streak_until_hydration(self):
        manager, stack = _make_manager(self)
        manager.jinx("attacker", "target", question_id=None)
        self.assertEqual(stack.players["attacker"].answer_streak, 5)
        self.assertTrue(manager._get_daily_state("attacker").attack_powerup_used_today)

    def test_overnight_jinx_requires_enough_streak(self):
        manager, stack = _make_manager(self)
        stack.data_manager.update_lifetime_stats("attacker", answer_streak=1)
        with self.assertRaises(PowerUpError):
            manager.jinx("attacker", "target", question_id=None)
        self.assertEqual(stack.usages(), [])

    def test_overnight_jinx_blocks_if_already_queued(self):
        manager, stack = _make_manager(self)
        stack.data_manager.log_powerup_usage("attacker", "jinx_preload", "third", None)
        with self.assertRaises(PowerUpError) as cm:
            manager.jinx("attacker", "target", question_id=None)
        self.assertIn("already have a powerup queued", str(cm.exception))
        self.assertEqual(len(stack.usages()), 1)

    def test_overnight_jinx_blocks_duplicate_target(self):
        manager, stack = _make_manager(self)
        stack.data_manager.log_powerup_usage("third", "jinx_preload", "target", None)
        with self.assertRaises(PowerUpError) as cm:
            manager.jinx("attacker", "target", question_id=None)
        self.assertIn("already being targeted", str(cm.exception))
        self.assertEqual(len(stack.usages()), 1)

    def test_overnight_jinx_blocks_retaliation_after_restart(self):
        manager, stack = _make_manager(self)
        manager.jinx("attacker", "target", question_id=None)
        manager.reset_daily_state()
        with self.assertRaises(PowerUpError) as cm:
            manager.jinx("target", "attacker", question_id=None)
        self.assertIn("retaliate", str(cm.exception))
        self.assertEqual(stack.usages(), [("attacker", "jinx_preload", "target", None)])


class TestHydration(unittest.TestCase):
    def test_hydrate_jinx_preload_sets_flags(self):
        manager, stack = _make_manager(self)
        stack.data_manager.log_powerup_usage("attacker", "jinx_preload", "target", None)
        next_day_id = stack.new_question_day()
        manager.hydrate_pending_powerups(question_id=next_day_id)
        self.assertTrue(manager._get_daily_state("attacker").attack_powerup_used_today)
        self.assertEqual(manager._get_daily_state("target").jinxed_by, "attacker")
        # Streak cost paid at hydration time: 5 - 2 = 3
        self.assertEqual(stack.players["attacker"].answer_streak, 3)
        # The queued row is promoted to the new question day
        self.assertEqual(
            stack.usages(), [("attacker", "jinx_preload", "target", next_day_id)]
        )

    def test_hydrate_empty_pending_is_noop(self):
        manager, stack = _make_manager(self)
        manager.hydrate_pending_powerups(question_id=stack.new_question_day())
        # No state changes
        self.assertFalse(manager._get_daily_state("attacker").attack_powerup_used_today)
        self.assertEqual(stack.usages(), [])
        self.assertEqual(stack.players["attacker"].answer_streak, 5)

    def test_hydrate_drops_preloads_when_streak_reset_overnight(self):
        """Season rollover resetting streaks to 0 drops jinx/insure preloads instead of granting free ones."""
        manager, stack = _make_manager(self)
        manager.jinx("attacker", "target", question_id=None)
        manager.insure("third", question_id=None)
        manager.reset_daily_state()
        # Simulate monthly season rollover resetting streaks before hydration.
        stack.player_manager.set_streak("attacker", 0)
        stack.player_manager.set_streak("third", 0)

        next_day_id = stack.new_question_day()
        manager.hydrate_pending_powerups(question_id=next_day_id)

        self.assertFalse(manager._get_daily_state("attacker").attack_powerup_used_today)
        self.assertIsNone(manager._get_daily_state("target").jinxed_by)
        self.assertFalse(manager._get_daily_state("third").is_insured)
        self.assertEqual(stack.usages(), [])

    def test_hydrate_skips_and_deletes_conflicting_preloads_without_aborting(self):
        """Conflicting jinx preloads are discarded cleanly while valid jinx and insure preloads hydrate."""
        manager, stack = _make_manager(self)
        # 1. Valid jinx: attacker -> target
        stack.data_manager.log_powerup_usage("attacker", "jinx_preload", "target", None)
        # 2. Conflicting retaliatory jinx: target -> attacker
        stack.data_manager.log_powerup_usage("target", "jinx_preload", "attacker", None)
        # 3. Valid insure: target insures even though attacker preloaded a jinx
        stack.data_manager.log_powerup_usage("target", "insure_preload", None, None)
        # 4. Valid insure: third insures
        stack.data_manager.log_powerup_usage("third", "insure_preload", None, None)

        next_day_id = stack.new_question_day()
        manager.hydrate_pending_powerups(question_id=next_day_id)

        self.assertEqual(manager._get_daily_state("target").jinxed_by, "attacker")
        self.assertTrue(manager._get_daily_state("target").is_insured)
        self.assertIsNone(manager._get_daily_state("attacker").jinxed_by)
        self.assertTrue(manager._get_daily_state("third").is_insured)
        self.assertEqual(stack.players["target"].answer_streak, 3)
        self.assertEqual(stack.players["third"].answer_streak, 2)
        self.assertEqual(
            stack.usages(),
            [
                ("attacker", "jinx_preload", "target", next_day_id),
                ("target", "insure_preload", None, next_day_id),
                ("third", "insure_preload", None, next_day_id),
            ],
        )


# ---------------------------------------------------------------------------
# Feature B: Retroactive targeting
# ---------------------------------------------------------------------------


class TestRetroactiveJinx(unittest.TestCase):
    def _setup_with_answered_target(self, score_earned=100):
        """Set up a target that has already answered correctly with the given score."""
        manager, stack = _make_manager(self)
        target_state = manager._get_daily_state("target")
        target_state.is_correct = True
        target_state.score_earned = score_earned
        target_state.bonuses = {
            "streak": 20
        }  # streak stays with target in new mechanic
        return manager, stack

    def test_retro_jinx_transfers_share_of_score(self):
        """Retroactive jinx transfers 25% of target's total score_earned."""
        manager, stack = self._setup_with_answered_target(score_earned=100)
        manager.jinx("attacker", "target", question_id=stack.question_id)
        # 25% of 100 = 25 transferred
        self.assertEqual(stack.players["attacker"].score, 125)
        self.assertEqual(stack.players["target"].score, 75)

    def test_retro_jinx_pays_streak_days_without_silencing(self):
        manager, stack = self._setup_with_answered_target(score_earned=100)
        manager.jinx("attacker", "target", question_id=stack.question_id)
        self.assertEqual(stack.players["attacker"].answer_streak, 3)
        self.assertTrue(manager._get_daily_state("attacker").attack_powerup_used_today)

    def test_retro_jinx_marks_target_jinxed_by(self):
        manager, stack = self._setup_with_answered_target(score_earned=100)
        manager.jinx("attacker", "target", question_id=stack.question_id)
        self.assertEqual(manager._get_daily_state("target").jinxed_by, "attacker")

    def test_retro_jinx_logs_normal_jinx_type(self):
        manager, stack = self._setup_with_answered_target(score_earned=100)
        manager.jinx("attacker", "target", question_id=stack.question_id)
        self.assertEqual(
            stack.usages(), [("attacker", "jinx", "target", stack.question_id)]
        )

    def test_retro_jinx_zero_score_no_transfer(self):
        """Retro jinx on target with 0 score_earned: no points transferred, no error."""
        manager, stack = self._setup_with_answered_target(score_earned=0)
        manager.jinx("attacker", "target", question_id=stack.question_id)
        # No transfer; attacker still counts as having attacked today
        self.assertEqual(stack.players["attacker"].score, 100)
        self.assertEqual(stack.players["target"].score, 100)
        self.assertTrue(manager._get_daily_state("attacker").attack_powerup_used_today)

    def test_retro_jinx_rounds_down(self):
        """int(7 * 0.25) = 1 (truncates, not rounds)."""
        manager, stack = self._setup_with_answered_target(score_earned=7)
        manager.jinx("attacker", "target", question_id=stack.question_id)
        self.assertEqual(stack.players["attacker"].score, 101)
        self.assertEqual(stack.players["target"].score, 99)

    def test_normal_jinx_not_triggered_when_target_unanswered(self):
        """Normal path: target hasn't answered, no immediate resolution."""
        manager, stack = _make_manager(self)
        manager.jinx("attacker", "target", question_id=stack.question_id)
        # No score changes yet
        self.assertEqual(stack.players["attacker"].score, 100)
        self.assertEqual(stack.players["target"].score, 100)
        self.assertEqual(manager._get_daily_state("target").jinxed_by, "attacker")

    def test_retro_jinx_triggered_after_on_guess(self):
        """Regression: on_guess must set is_correct so jinx sees it retroactively."""
        manager, stack = _make_manager(self)

        # Target answers correctly through the normal on_guess path
        manager.on_guess(
            GuessContext(
                player_id="target",
                player_name="Target",
                guess="answer",
                is_correct=True,
                points_earned=100,
                bonus_values={"streak": 20},
                question_id=stack.question_id,
            )
        )

        # Attacker jinxes after target has already answered
        result = manager.jinx("attacker", "target", question_id=stack.question_id)

        # Retroactive: 25% of 100 = 25 transferred
        self.assertEqual(stack.players["attacker"].score, 125)
        self.assertEqual(stack.players["target"].score, 75)
        self.assertIn("already answered", result)


# ---------------------------------------------------------------------------
# DailyGameSimulator — overnight and retroactive
# ---------------------------------------------------------------------------


def _make_question():
    return Question("Q?", "correct", "Test", 100)


def _ts(hour, minute=0):
    """Helper: datetime for today at given time."""
    return datetime.now().replace(hour=hour, minute=minute, second=0, microsecond=0)


class TestSimulatorRetroactiveJinx(unittest.TestCase):
    def test_retro_jinx_transfers_share_immediately(self):
        """Retro jinx (target already answered) transfers 25% of score_earned at once."""
        config = _make_config()
        attacker = Player(id="A", name="A", score=0, answer_streak=1)
        target = Player(id="T", name="T", score=0, answer_streak=5)
        initial_states = {"A": attacker, "T": target}

        # Target answers at 9 AM, attacker jinxes at 9:30 AM (retroactive)
        events = [
            GuessEvent(_ts(9), "T", "correct"),
            PowerUpEvent(_ts(9, 30), "A", "jinx", "T"),
        ]
        sim = DailyGameSimulator(
            _make_question(), ["correct"], None, events, initial_states, config
        )
        results = sim.run(apply_end_of_day=False)

        attacker_state = sim.daily_state["A"]
        target_state = sim.daily_state["T"]

        # Retro transfer fires immediately: attacker gets positive score_earned
        self.assertGreater(attacker_state.score_earned, 0)
        # Streak bonus is NOT stripped from target by the new jinx
        self.assertIn("streak", target_state.bonuses)

    def test_forward_jinx_transfers_on_target_answer(self):
        """Forward jinx: transfer fires when the target answers, regardless of whether
        the attacker has answered. No dependency on attacker's answer.
        """
        config = _make_config()
        attacker = Player(id="A", name="A", score=0, answer_streak=2)
        target = Player(id="T", name="T", score=0, answer_streak=5)
        initial_states = {"A": attacker, "T": target}

        # Jinx fires BEFORE target answers; attacker never answers in this test
        events = [
            PowerUpEvent(_ts(8, 30), "A", "jinx", "T"),
            GuessEvent(_ts(9), "T", "correct"),
        ]
        sim = DailyGameSimulator(
            _make_question(), ["correct"], None, events, initial_states, config
        )
        sim.run(apply_end_of_day=False)

        attacker_state = sim.daily_state["A"]
        target_state = sim.daily_state["T"]

        # T: base=100, try_1=20, before_hint=10, fastest_1=10, streak(6)=25 = 165
        # Transfer: 25% of 165 = 41
        self.assertEqual(attacker_state.score_earned, 41)
        self.assertEqual(target_state.score_earned, 124)
        # Streak bonus stays with target (new jinx doesn't strip it)
        self.assertIn("streak", target_state.bonuses)
        # The jinx link stays on the attacker as the "used jinx today" marker
        self.assertEqual(attacker_state.jinx_target, "T")
        self.assertEqual(attacker_state.streak_delta, -2)


class TestSimulatorJinxPreload(unittest.TestCase):
    """jinx_preload simulator events: flags are set, no scores change."""

    ANSWER = "correct"

    def _make_simulator(self, initial_states, events):
        q = Question("Q?", self.ANSWER, "Test", 100)
        return DailyGameSimulator(
            q, [self.ANSWER], None, events, initial_states, _make_config()
        )

    def test_simulator_jinx_preload_sets_flags_and_pays_cost(self):
        """jinx_preload sets jinxed_by and the streak cost but earns no score."""
        attacker = Player(id="A", name="A", score=0, answer_streak=2)
        target = Player(id="T", name="T", score=0, answer_streak=5)
        events = [PowerUpEvent(_ts(2), "A", "jinx_preload", "T")]
        sim = self._make_simulator({"A": attacker, "T": target}, events)
        sim.run(apply_end_of_day=False)
        self.assertTrue(sim.daily_state["A"].attack_powerup_used_today)
        self.assertEqual(sim.daily_state["A"].streak_delta, -2)
        self.assertEqual(sim.daily_state["T"].jinxed_by, "A")
        self.assertEqual(sim.daily_state["A"].score_earned, 0)
        self.assertEqual(sim.daily_state["T"].score_earned, 0)


# ---------------------------------------------------------------------------
# Simulator — REST event and rest_wakeup handling
# ---------------------------------------------------------------------------


class TestSimulatorRest(unittest.TestCase):
    """Simulator dispatches rest events correctly and skips rest_wakeup."""

    ANSWER = "correct"

    def _make_sim(self, initial_states, events):
        return DailyGameSimulator(
            _make_question(),
            [self.ANSWER],
            None,
            events,
            initial_states,
            _make_config(),
        )

    def test_rest_cancels_pending_jinx(self):
        """When target rests after a forward jinx, jinxed_by is cleared."""
        attacker = Player(id="A", name="A", score=0, answer_streak=2)
        target = Player(id="T", name="T", score=0, answer_streak=5)
        events = [
            PowerUpEvent(_ts(8), "A", "jinx", "T"),
            PowerUpEvent(_ts(9), "T", "rest", None),
        ]
        sim = self._make_sim({"A": attacker, "T": target}, events)
        sim.run(apply_end_of_day=False)
        self.assertIsNone(sim.daily_state["T"].jinxed_by)
        self.assertTrue(sim.daily_state["T"].is_resting)

    def test_rest_wakeup_is_no_op(self):
        """rest_wakeup events are skipped — no bonus applied inside the simulator."""
        player = Player(id="P", name="P", score=0, answer_streak=2)
        events = [
            GuessEvent(_ts(9), "P", self.ANSWER),
            # rest_wakeup logged by live game; simulator must ignore it
            PowerUpEvent(_ts(9, 1), "P", "rest_wakeup", None),
        ]
        sim = self._make_sim({"P": player}, events)
        sim.run(apply_end_of_day=False)
        # No "rest" entry in simulator bonuses — multiplier is a DB concern, not replay
        self.assertNotIn("rest", sim.daily_state["P"].bonuses)
        # Score is correct (no double-application of any multiplier)
        self.assertTrue(sim.daily_state["P"].is_correct)


if __name__ == "__main__":
    unittest.main()
