"""
Unit tests for PowerUpManager - live-game orchestration layer.

Every test runs against a real in-memory SQLite database (see
``_powerup_helpers.RealStack``); assertions inspect persisted player scores,
streaks, pending rest multipliers and powerup_usage rows.

Tests are organised by feature area so each class has a single, clear concern:

    TestRestBehavior              - REST: freeze streak, multiplier, cancel attacks
    TestJinxBehavior              - JINX mechanics: streak cost, share, no silence
    TestInsureBehavior            - INSURE: streak cost, jinx mitigation, fraud guard
    TestStealBehavior             - STEAL forward (early-attacker) mechanics
    TestGuards                    - Blocking rules: one per day, invalid players,
                                    duplicate targets, overnight vs. active question
    TestCanAnswer                 - Answer gating (resting only)
    TestDailyStateManagement      - State reset and simulator-state restore
    TestStealEnforcementAndScaling - Zero-streak rejection and partial-steal scaling
                                     (owns its own fixture with different players)
"""

import unittest
from unittest.mock import patch

from src.core.events import GuessContext
from src.core.powerup import (
    INSURANCE_FRAUD_MESSAGE,
    PowerUpError,
    PowerUpManager,
    RESTING_INSURE_MESSAGE,
)
from src.core.state import DailyPlayerState
from tests.src.core._powerup_helpers import make_config as _make_config
from tests.src.core._powerup_helpers import make_stack

# ---------------------------------------------------------------------------
# Shared fixture
# ---------------------------------------------------------------------------


class _PowerUpManagerTests(unittest.TestCase):
    """
    Base class providing a common three-player fixture on a real in-memory
    database and a fresh PowerUpManager (self.manager) for each test.

    Players:
      "1" - P1, score=100, streak=3
      "2" - P2, score=100, streak=5
      "3" - P3, score=100, streak=0  (useful for no-streak edge cases)

    ``self.players[pid]`` loads the persisted player on every access, so
    assertions always see what is stored in the database.
    """

    def setUp(self):
        self.stack = make_stack(
            self,
            [("1", "P1", 100, 3), ("2", "P2", 100, 5), ("3", "P3", 100, 0)],
        )
        self.player_manager = self.stack.player_manager
        self.data_manager = self.stack.data_manager
        self.players = self.stack.players
        self.qid = self.stack.question_id
        self.manager = PowerUpManager(
            self.player_manager, self.data_manager, _make_config()
        )


# ---------------------------------------------------------------------------
# REST
# ---------------------------------------------------------------------------


class TestRestBehavior(_PowerUpManagerTests):
    """REST: freeze streak, store multiplier for next day, cancel incoming attacks."""

    def test_rest_basic(self):
        """Rest marks player as resting, stores the multiplier, reveals answer privately."""
        public_msg, private_msg = self.manager.rest("1", self.qid, "Correct Answer")
        self.assertIn("resting", public_msg)
        self.assertIn("Correct Answer", private_msg)
        self.assertTrue(self.manager._get_daily_state("1").is_resting)
        self.assertEqual(
            self.data_manager.get_pending_multiplier("1"),
            self.manager.rest_multiplier,
        )
        self.assertEqual(self.stack.usages(), [("1", "rest", None, self.qid)])

    def test_rest_already_answered(self):
        """Rest is blocked when the player has already answered correctly today."""
        self.stack.mark_answered_today("1")
        with self.assertRaises(PowerUpError) as cm:
            self.manager.rest("1", self.qid, "Correct Answer")
        self.assertIn("already answered correctly", str(cm.exception))
        self.assertEqual(self.data_manager.get_pending_multiplier("1"), 0.0)
        self.assertEqual(self.stack.usages(), [])

    def test_rest_blocks_guesses(self):
        """A resting player cannot submit guesses."""
        self.manager._get_daily_state("1").is_resting = True
        can_answer, reason = self.manager.can_answer("1")
        self.assertFalse(can_answer)
        self.assertIn("resting", reason)

    def test_rest_cancels_incoming_steal(self):
        """Rest cancels a pending steal; steal_attempt_by is cleared."""
        self.manager._get_daily_state("2").steal_attempt_by = "1"
        public_msg, _ = self.manager.rest("2", self.qid, "Ans")
        self.assertIn("whiffed", public_msg)
        self.assertIsNone(self.manager._get_daily_state("2").steal_attempt_by)

    def test_rest_cancels_incoming_jinx(self):
        """Rest cancels a pending jinx; jinxed_by is cleared."""
        self.manager._get_daily_state("2").jinxed_by = "1"
        public_msg, _ = self.manager.rest("2", self.qid, "Ans")
        self.assertIn("no effect", public_msg)
        self.assertIsNone(self.manager._get_daily_state("2").jinxed_by)

    def test_rest_next_day_multiplier(self):
        """1.2x rest multiplier is applied to the player's next correct answer."""
        self.data_manager.update_lifetime_stats("1", pending_rest_multiplier=0.2)
        ctx = GuessContext(
            1, "P1", "ans", True, points_earned=100, question_id=self.qid
        )
        msgs = self.manager.on_guess(ctx)
        self.assertTrue(any("Rest bonus" in m for m in msgs))
        self.assertEqual(self.players["1"].score, 120)
        self.assertEqual(self.data_manager.get_pending_multiplier("1"), 0.0)
        self.assertEqual(self.stack.usages(), [("1", "rest_wakeup", None, self.qid)])

    def test_configured_rest_multiplier_is_applied(self):
        """A non-default documented rest multiplier affects live scoring."""
        config = _make_config(rest_multiplier=0.35)
        manager = PowerUpManager(self.player_manager, self.data_manager, config)

        manager.rest("1", self.qid, "Correct Answer")
        self.assertEqual(self.data_manager.get_pending_multiplier("1"), 0.35)

        manager.reset_daily_state()
        messages = manager.on_guess(
            GuessContext(1, "P1", "ans", True, points_earned=100, question_id=self.qid)
        )

        self.assertEqual(self.players["1"].score, 135)
        self.assertTrue(any("+35" in message for message in messages))

    def _rank_scaled_manager(self, **config_kwargs):
        """Manager with a 0.1 (1st) to 0.5 (last) rest range."""
        config = _make_config(
            rest_multiplier=0.1, rest_multiplier_bottom=0.5, **config_kwargs
        )
        return PowerUpManager(self.player_manager, self.data_manager, config)

    def _seed_all_time_ranks(self, scores):
        """Give each player a score and recent activity so they are on the board."""
        for player_id, score in scores.items():
            self.data_manager.update_lifetime_stats(player_id, score=score)
            self.stack.answer_on_earlier_day(player_id)

    def test_rest_multiplier_scales_with_all_time_rank(self):
        """First place earns the top increment, last place the bottom, middle between."""
        self._seed_all_time_ranks({"1": 300, "2": 200, "3": 100})
        manager = self._rank_scaled_manager()

        for player_id in ("1", "2", "3"):
            manager.rest(player_id, self.qid, "Ans")

        self.assertAlmostEqual(self.data_manager.get_pending_multiplier("1"), 0.1)
        self.assertAlmostEqual(self.data_manager.get_pending_multiplier("2"), 0.3)
        self.assertAlmostEqual(self.data_manager.get_pending_multiplier("3"), 0.5)

    def test_rest_multiplier_ties_share_better_rank_and_stack(self):
        """Tied players get the better rank's increment; consecutive rests add up."""
        self._seed_all_time_ranks({"1": 300, "2": 100, "3": 100})
        manager = self._rank_scaled_manager()

        manager.rest("2", self.qid, "Ans")
        self.assertAlmostEqual(self.data_manager.get_pending_multiplier("2"), 0.3)

        manager.reset_daily_state()
        manager.rest("2", self.qid, "Ans")
        self.assertAlmostEqual(self.data_manager.get_pending_multiplier("2"), 0.6)

    def test_rest_multiplier_uses_season_score_when_season_active(self):
        """With seasons on, season points (not all-time score) decide the rank."""
        self._seed_all_time_ranks({"1": 500, "2": 100, "3": 300})
        season_id = self.data_manager.create_season("S", "2000-01-01", "2999-12-31")
        for player_id, points in {"1": 10, "2": 50, "3": 30}.items():
            self.data_manager.update_season_score(player_id, season_id, points=points)
        manager = self._rank_scaled_manager(seasons_enabled=True)

        manager.rest("1", self.qid, "Ans")

        self.assertAlmostEqual(self.data_manager.get_pending_multiplier("1"), 0.5)

    def test_rest_multiplier_sole_player_gets_top_increment(self):
        """A lone player has no meaningful rank and gets the top increment."""
        stack = make_stack(self, [("9", "Solo", 50, 0)])
        manager = PowerUpManager(
            stack.player_manager,
            stack.data_manager,
            _make_config(rest_multiplier=0.1, rest_multiplier_bottom=0.5),
        )

        manager.rest("9", stack.question_id, "Ans")

        self.assertAlmostEqual(stack.data_manager.get_pending_multiplier("9"), 0.1)

    def test_rest_jinx_cost_not_refunded_immediately(self):
        """A jinx cancelled by the target resting keeps its cost until end-of-day refund."""
        self.manager.jinx("1", "2", self.qid)
        self.manager.rest("2", self.qid, "Ans")
        self.assertIsNone(self.manager._get_daily_state("2").jinxed_by)
        self.assertEqual(self.players["1"].answer_streak, 1)
        self.assertEqual(self.manager._get_daily_state("1").jinx_target, "2")

    def test_rest_steal_cost_not_refunded(self):
        """When a steal is cancelled by the target resting, the thief's streak is not restored."""
        self.manager.steal("1", "2", self.qid)
        post_steal_streak = self.players["1"].answer_streak
        self.manager.rest("2", self.qid, "Ans")
        self.assertEqual(self.players["1"].answer_streak, post_steal_streak)


# ---------------------------------------------------------------------------
# JINX
# ---------------------------------------------------------------------------


class TestJinxBehavior(_PowerUpManagerTests):
    """JINX mechanics: attacker pays streak days, siphons a share of the target's points."""

    def test_jinx_pays_streak_cost_and_does_not_silence(self):
        """Activating jinx persists the 2-day streak cost and leaves the attacker free to answer."""
        self.manager.jinx("1", "2", self.qid)
        self.assertEqual(self.players["1"].answer_streak, 1)
        self.assertTrue(self.manager.can_answer("1")[0])

    def test_jinx_requires_enough_streak(self):
        """An attacker below the jinx streak cost cannot jinx and nothing is logged."""
        with self.assertRaises(PowerUpError) as cm:
            self.manager.jinx("3", "2", self.qid)
        self.assertIn("2 streak days", str(cm.exception))
        self.assertEqual(self.players["3"].answer_streak, 0)
        self.assertEqual(self.stack.usages(), [])

    def test_jinx_streak_cost_never_goes_below_zero(self):
        """A streak exactly equal to the cost is spent down to zero."""
        self.data_manager.update_lifetime_stats("3", answer_streak=2)
        self.manager.jinx("3", "2", self.qid)
        self.assertEqual(self.players["3"].answer_streak, 0)

    def test_jinx_marks_target(self):
        """Activating jinx records jinxed_by on the target."""
        self.manager.jinx("1", "2", self.qid)
        self.assertEqual(self.manager._get_daily_state("2").jinxed_by, "1")

    def test_jinx_sets_jinx_target_on_attacker(self):
        """Activating jinx records jinx_target on the attacker."""
        self.manager.jinx("1", "2", self.qid)
        self.assertEqual(self.manager._get_daily_state("1").jinx_target, "2")

    def test_jinx_no_immediate_score_change(self):
        """Activating jinx does not immediately change scores."""
        self.manager.jinx("1", "2", self.qid)
        self.assertEqual(self.players["1"].score, 100)
        self.assertEqual(self.players["2"].score, 100)
        self.assertEqual(self.stack.usages(), [("1", "jinx", "2", self.qid)])

    def test_jinx_transfers_share_when_target_answers(self):
        """Transfer fires when the target answers, regardless of whether attacker has answered."""
        self.manager.jinx("1", "2", self.qid)
        # Target answers; attacker (P1) has NOT answered
        ctx = GuessContext(2, "P2", "ans", True, points_earned=100, bonus_values={})
        msgs = self.manager.on_guess(ctx)
        # Transfer fires immediately: 25% of 100 = 25
        self.assertEqual(self.players["1"].score, 125)  # attacker gains 25
        self.assertEqual(self.players["2"].score, 75)  # target loses 25
        self.assertTrue(any("25" in m for m in msgs))

    def test_jinx_transfers_share_when_target_answers_after_attacker(self):
        """Transfer fires when the target answers, if the attacker has already answered."""
        self.manager.jinx("1", "2", self.qid)
        # Mark attacker as already answered with 80 pts
        att_state = self.manager._get_daily_state("1")
        att_state.is_correct = True
        att_state.score_earned = 80
        # Target answers - should transfer now
        ctx = GuessContext(2, "P2", "ans", True, points_earned=100, bonus_values={})
        msgs = self.manager.on_guess(ctx)
        # 25% of 100 = 25 transferred
        self.assertEqual(self.players["1"].score, 125)  # attacker gains 25
        self.assertEqual(self.players["2"].score, 75)  # target loses 25
        self.assertEqual(ctx.points_earned, 75)  # ctx reflects net
        self.assertTrue(any("25" in m for m in msgs))

    def test_jinx_no_transfer_if_neither_answers(self):
        """If neither player answers, no points move."""
        self.manager.jinx("1", "2", self.qid)
        self.assertEqual(self.players["1"].score, 100)
        self.assertEqual(self.players["2"].score, 100)

    def test_jinx_no_wrong_guess_penalty(self):
        """Wrong guesses by the target no longer cost the attacker points."""
        self.manager.jinx("1", "2", self.qid)
        for _ in range(3):
            msgs = self.manager.on_guess(
                GuessContext(2, "P2", "wrong", False, points_earned=0)
            )
            self.assertEqual(msgs, [])
        self.assertEqual(self.players["1"].score, 100)
        self.assertEqual(self.manager._get_daily_state("1").score_earned, 0)

    def test_jinx_streak_bonus_kept_by_target(self):
        """New jinx no longer steals the target's streak bonus - it stays with the target."""
        self.manager.jinx("1", "2", self.qid)
        att_state = self.manager._get_daily_state("1")
        att_state.is_correct = True
        att_state.score_earned = 80
        ctx = GuessContext(
            2, "P2", "ans", True, points_earned=125, bonus_values={"streak": 25}
        )
        self.manager.on_guess(ctx)
        # Streak bonus is still in the target's bonus dict
        tgt_state = self.manager._get_daily_state("2")
        self.assertIn("streak", tgt_state.bonuses)

    def test_jinx_resolution_messages(self):
        """Resolution message names both players and the transferred amount."""
        self.manager.jinx("1", "2", self.qid)
        att_state = self.manager._get_daily_state("1")
        att_state.is_correct = True
        att_state.score_earned = 80
        msgs = self.manager.on_guess(
            GuessContext(2, "P2", "ans", True, points_earned=100, bonus_values={})
        )
        self.assertTrue(any("25" in m for m in msgs))

    def test_duplicate_jinx_on_same_target_blocked(self):
        """A second jinx on the same target is blocked and the attempt is not logged."""
        self.data_manager.update_lifetime_stats("3", answer_streak=4)
        self.manager.jinx("1", "2", self.qid)
        self.assertEqual(len(self.stack.usages()), 1)
        with self.assertRaises(PowerUpError) as cm:
            self.manager.jinx("3", "2", self.qid)
        self.assertIn("already been jinxed", str(cm.exception))
        self.assertEqual(self.stack.usages(), [("1", "jinx", "2", self.qid)])
        self.assertEqual(self.players["3"].answer_streak, 4)

    def test_jinx_share_excludes_rest_bonus(self):
        """Live jinx excludes the target's rest bonus from theft."""
        config = _make_config(jinx_share_ratio=0.25)
        manager = PowerUpManager(self.player_manager, self.data_manager, config)
        self.data_manager.update_lifetime_stats("2", pending_rest_multiplier=0.2)

        manager.jinx("1", "2", self.qid)
        manager.on_guess(
            GuessContext(
                2,
                "P2",
                "ans",
                True,
                points_earned=100,
                bonus_values={},
                question_id=self.qid,
            )
        )

        # P2 earns 100 + 20 (rest bonus) = 120, but jinx only takes 25% of 100 = 25
        # So P1 gets 25, P2 ends with 95
        self.assertEqual(self.players["1"].score, 125)
        self.assertEqual(self.players["2"].score, 95)

    def test_retroactive_jinx_excludes_rest_bonus(self):
        """A retroactive jinx also leaves the target's rest bonus untouched."""
        config = _make_config(jinx_share_ratio=0.25)
        manager = PowerUpManager(self.player_manager, self.data_manager, config)
        self.data_manager.update_lifetime_stats("2", pending_rest_multiplier=0.2)
        manager.on_guess(
            GuessContext(
                2,
                "P2",
                "ans",
                True,
                points_earned=100,
                bonus_values={},
                question_id=self.qid,
            )
        )

        manager.jinx("1", "2", self.qid)

        self.assertEqual(self.players["1"].score, 125)
        self.assertEqual(self.players["2"].score, 95)

    def test_retroactive_jinx_ignores_prior_wrong_guesses(self):
        """A retroactive jinx takes 25% and no longer charges for prior wrong guesses."""
        config = _make_config(jinx_share_ratio=0.25)
        manager = PowerUpManager(self.player_manager, self.data_manager, config)
        target = manager._get_daily_state("2")
        target.is_correct = True
        target.score_earned = 100
        target.guesses_count = 3
        manager.jinx("1", "2", self.qid)

        self.assertEqual(self.players["1"].score, 125)
        self.assertEqual(self.players["2"].score, 75)
        self.assertEqual(self.players["1"].answer_streak, 1)

    def test_retroactive_jinx_message_reports_transfer_and_cost(self):
        """Retroactive jinx message names the target, the siphoned points and the cost."""
        target = self.manager._get_daily_state("2")
        target.is_correct = True
        target.score_earned = 100

        message = self.manager.jinx("1", "2", self.qid)

        self.assertIn("<@2>", message)
        self.assertIn("25 pts", message)
        self.assertIn("2 streak days", message)

    def test_late_retroactive_jinx_logs_late_usage(self):
        """A jinx by an attacker who already answered is logged as jinx_late."""
        self.stack.mark_answered_today("1")
        target = self.manager._get_daily_state("2")
        target.is_correct = True
        target.score_earned = 100

        self.manager.jinx("1", "2", self.qid)

        self.assertEqual(self.stack.usages()[-1], ("1", "jinx_late", "2", self.qid))

    def test_jinx_early_forward_target_never_answers(self):
        """Early-forward jinx: target never answers, so no points move and the cost stands."""
        self.manager.jinx("1", "2", self.qid)
        self.assertEqual(self.players["1"].answer_streak, 1)
        self.assertEqual(self.players["1"].score, 100)
        self.assertEqual(self.players["2"].score, 100)

    def test_jinx_retroactive_target_already_answered(self):
        """When target already answered, jinx immediately transfers share of their points."""
        # Target answered with 100 pts
        tgt_state = self.manager._get_daily_state("2")
        tgt_state.is_correct = True
        tgt_state.score_earned = 100
        # Attacker places jinx retroactively
        self.manager.jinx("1", "2", self.qid)
        # 25% of 100 = 25 transferred immediately
        self.assertEqual(self.players["1"].score, 125)
        self.assertEqual(self.players["2"].score, 75)

    def test_jinx_retroactive_no_score_blocked_no_longer(self):
        """Retroactive jinx on target with 0 points is no longer blocked (valid link)."""
        tgt_state = self.manager._get_daily_state("2")
        tgt_state.is_correct = True
        tgt_state.score_earned = 0
        # Should not raise even when target has 0 points
        try:
            self.manager.jinx("1", "2", self.qid)
        except PowerUpError:
            self.fail("jinx raised PowerUpError with 0-point target")


# ---------------------------------------------------------------------------
# INSURE
# ---------------------------------------------------------------------------


class TestInsureBehavior(_PowerUpManagerTests):
    """INSURE: pay a streak day to halve an incoming jinx or earn a flat bonus."""

    def test_insure_pays_streak_cost_and_marks_state(self):
        msg = self.manager.insure("1", self.qid)
        self.assertIn("insured", msg)
        self.assertTrue(self.manager._get_daily_state("1").is_insured)
        self.assertEqual(self.players["1"].answer_streak, 2)
        self.assertEqual(self.players["1"].score, 100)
        self.assertEqual(self.stack.usages(), [("1", "insure", None, self.qid)])

    def test_insure_requires_streak(self):
        with self.assertRaises(PowerUpError) as cm:
            self.manager.insure("3", self.qid)
        self.assertIn("streak", str(cm.exception))
        self.assertEqual(self.stack.usages(), [])

    def test_insure_blocked_after_jinx_and_vice_versa(self):
        self.manager.insure("1", self.qid)
        with self.assertRaises(PowerUpError) as cm:
            self.manager.jinx("1", "2", self.qid)
        self.assertIn("already used a combat power-up", str(cm.exception))

        self.manager.jinx("2", "3", self.qid)
        with self.assertRaises(PowerUpError) as cm:
            self.manager.insure("2", self.qid)
        self.assertIn("already used a combat power-up", str(cm.exception))
        self.assertEqual(len(self.stack.usages()), 2)

    def test_insure_twice_blocked(self):
        self.manager.insure("1", self.qid)
        with self.assertRaises(PowerUpError) as cm:
            self.manager.insure("1", self.qid)
        self.assertIn("already used a combat power-up", str(cm.exception))
        self.assertEqual(self.players["1"].answer_streak, 2)

    def test_insure_does_not_block_rest(self):
        self.manager.insure("1", self.qid)
        self.assertTrue(self.manager.can_rest("1")[0])
        self.manager.rest("1", self.qid, "Ans")
        self.assertTrue(self.manager._get_daily_state("1").is_resting)

    def test_insure_blocked_after_resting(self):
        self.manager.rest("1", self.qid, "Ans")
        can_insure, reason = self.manager.can_insure("1", self.qid)
        self.assertFalse(can_insure)
        self.assertEqual(reason, RESTING_INSURE_MESSAGE)
        with self.assertRaises(PowerUpError) as cm:
            self.manager.insure("1", self.qid)
        self.assertEqual(str(cm.exception), RESTING_INSURE_MESSAGE)
        self.assertFalse(self.manager._get_daily_state("1").is_insured)
        self.assertEqual(self.players["1"].answer_streak, 3)

    def test_insurance_fraud_after_being_jinxed(self):
        self.manager.jinx("1", "2", self.qid)
        with self.assertRaises(PowerUpError) as cm:
            self.manager.insure("2", self.qid)
        self.assertEqual(str(cm.exception), INSURANCE_FRAUD_MESSAGE)
        self.assertIn("fraud", str(cm.exception).lower())
        self.assertFalse(self.manager._get_daily_state("2").is_insured)
        self.assertEqual(self.players["2"].answer_streak, 5)
        self.assertEqual(len(self.stack.usages()), 1)

    def test_insurance_fraud_still_applies_after_resting_away_the_jinx(self):
        self.manager.jinx("1", "2", self.qid)
        self.manager.rest("2", self.qid, "Ans")
        with self.assertRaises(PowerUpError) as cm:
            self.manager.insure("2", self.qid)
        self.assertEqual(str(cm.exception), INSURANCE_FRAUD_MESSAGE)

    def test_insure_before_jinx_halves_forward_transfer(self):
        self.manager.insure("2", self.qid)
        self.manager.jinx("1", "2", self.qid)
        msgs = self.manager.on_guess(
            GuessContext(2, "P2", "ans", True, points_earned=100, bonus_values={})
        )
        # 12.5% of 100, rounded down to whole points
        self.assertEqual(self.players["1"].score, 112)
        self.assertEqual(self.players["2"].score, 88)
        self.assertTrue(any("12.5" in m for m in msgs))

    def test_insure_before_jinx_halves_retroactive_transfer(self):
        self.manager.insure("2", self.qid)
        target = self.manager._get_daily_state("2")
        target.is_correct = True
        target.score_earned = 100

        message = self.manager.jinx("1", "2", self.qid)

        self.assertIn("12.5", message)
        self.assertEqual(self.players["1"].score, 112)
        self.assertEqual(self.players["2"].score, 88)

    def test_late_day_insure_recomputes_streak_bonus(self):
        self.data_manager.update_lifetime_stats("1", answer_streak=4)
        self.stack.mark_answered_today("1")
        self.manager.insure("1", self.qid)
        self.assertEqual(self.players["1"].answer_streak, 3)
        self.assertTrue(self.manager._get_daily_state("1").is_insured)

    def test_insure_overnight_is_queued_then_paid_on_hydration(self):
        msg = self.manager.insure("1", None)
        self.assertIn("queued", msg)
        self.assertEqual(self.players["1"].answer_streak, 3)
        self.assertEqual(self.stack.usages(), [("1", "insure_preload", None, None)])

        self.manager.reset_daily_state()
        self.manager.hydrate_pending_powerups(self.qid)

        self.assertEqual(self.players["1"].answer_streak, 2)
        self.assertTrue(self.manager._get_daily_state("1").is_insured)

    def test_overnight_insure_blocked_with_other_pending_powerup(self):
        self.manager.insure("1", None)
        with self.assertRaises(PowerUpError) as cm:
            self.manager.insure("1", None)
        self.assertIn("already have a powerup queued", str(cm.exception))

    def test_overnight_insure_fraud_when_jinx_preloaded_against_player(self):
        self.manager.jinx("1", "2", None)
        with self.assertRaises(PowerUpError) as cm:
            self.manager.insure("2", None)
        self.assertEqual(str(cm.exception), INSURANCE_FRAUD_MESSAGE)

    def test_hydrated_overnight_jinx_blocks_daytime_insure(self):
        self.manager.jinx("1", "2", None)
        self.manager.reset_daily_state()
        self.manager.hydrate_pending_powerups(self.qid)
        with self.assertRaises(PowerUpError) as cm:
            self.manager.insure("2", self.qid)
        self.assertEqual(str(cm.exception), INSURANCE_FRAUD_MESSAGE)

    def test_insure_rolls_back_when_persistence_fails(self):
        before = self.manager.snapshot_transaction_state()
        with patch.object(
            self.data_manager,
            "log_powerup_usage",
            side_effect=RuntimeError("injected failure"),
        ):
            with self.assertRaisesRegex(RuntimeError, "injected failure"):
                self.manager.insure("1", self.qid)

        self.assertEqual(self.players["1"].answer_streak, 3)
        self.assertEqual(self.stack.usages(), [])
        self.assertEqual(self.manager.daily_state, before)
        self.assertFalse(self.manager._get_daily_state("1").is_insured)


# ---------------------------------------------------------------------------
# STEAL
# ---------------------------------------------------------------------------


class TestStealBehavior(_PowerUpManagerTests):
    """STEAL forward mechanics: deduct streak upfront, transfer non-streak bonuses on answer."""

    def test_steal_deducts_streak_immediately(self):
        """Steal immediately deducts streak days from the thief."""
        self.manager.steal("1", "2", self.qid)
        expected = max(0, 3 - self.manager.reducer.steal_streak_cost)
        self.assertEqual(self.players["1"].answer_streak, expected)
        self.assertEqual(self.stack.usages(), [("1", "steal", "2", self.qid)])

    def test_steal_forward_target_never_answers(self):
        """Forward steal: target never answers. Thief's streak is deducted; no bonuses transferred."""
        self.manager.steal("1", "2", self.qid)
        expected_streak = max(0, 3 - self.manager.reducer.steal_streak_cost)
        self.assertEqual(self.players["1"].answer_streak, expected_streak)
        # Target never answers - no score changes for either player
        self.assertEqual(self.players["1"].score, 100)
        self.assertEqual(self.players["2"].score, 100)

    def test_steal_transfers_bonuses_on_target_answer(self):
        """Non-streak bonuses are transferred to the thief when the target answers correctly."""
        self.manager.steal("1", "2", self.qid)
        ctx = GuessContext(
            2, "P2", "ans", True, points_earned=100, bonus_values={"fastest": 10}
        )
        msgs = self.manager.on_guess(ctx)
        self.assertTrue(any("stole 10 pts" in m for m in msgs))
        self.assertEqual(self.players["1"].score, 110)
        self.assertEqual(self.players["2"].score, 90)

    def test_steal_no_stealable_bonuses(self):
        """Forward steal: target answers with only a streak bonus (not stealable); no transfer occurs."""
        self.manager.steal("1", "2", self.qid)
        msgs = self.manager.on_guess(
            GuessContext(
                "2",
                "P2",
                "ans",
                True,
                points_earned=100,
                bonus_values={"fastest": 20},
                question_id=self.qid,
            )
        )
        # steal resolved - steal_attempt_by still set (not cleared), blocking further steals
        self.assertEqual(self.manager._get_daily_state("2").steal_attempt_by, "1")
        # p3 tries to retro steal from p2 - must be blocked
        with self.assertRaises(PowerUpError) as cm:
            self.manager.steal("3", "2", self.qid)
        self.assertIn("already being targeted for theft", str(cm.exception))


# ---------------------------------------------------------------------------
# Guards (blocking / enforcement)
# ---------------------------------------------------------------------------


class TestGuards(_PowerUpManagerTests):
    """
    Blocking rules: one power-up per player per day, invalid players,
    duplicate targets, and overnight vs. active-question constraints.
    """

    # --- one power-up per day ---

    def test_second_jinx_by_same_attacker_blocked(self):
        """A player cannot use jinx twice in one day."""
        self.manager.jinx("1", "2", self.qid)
        with self.assertRaises(PowerUpError) as cm:
            self.manager.jinx("1", "3", self.qid)
        self.assertIn("already used a combat power-up", str(cm.exception))
        self.assertEqual(len(self.stack.usages()), 1)

    def test_second_steal_by_same_attacker_blocked(self):
        """A player cannot use steal twice in one day."""
        self.manager.steal("1", "2", self.qid)
        with self.assertRaises(PowerUpError) as cm:
            self.manager.steal("1", "3", self.qid)
        self.assertIn("already used a combat power-up", str(cm.exception))
        self.assertEqual(len(self.stack.usages()), 1)

    def test_steal_blocked_after_jinx(self):
        """A player who already jinxed cannot then steal."""
        self.manager.jinx("1", "2", self.qid)
        with self.assertRaises(PowerUpError) as cm:
            self.manager.steal("1", "3", self.qid)
        self.assertIn("already used a combat power-up", str(cm.exception))
        self.assertEqual(self.players["1"].answer_streak, 1)

    def test_jinx_blocked_after_steal(self):
        """A player who already stole cannot then jinx."""
        self.manager.steal("1", "2", self.qid)
        with self.assertRaises(PowerUpError) as cm:
            self.manager.jinx("1", "3", self.qid)
        self.assertIn("already used a combat power-up", str(cm.exception))
        self.assertEqual(len(self.stack.usages()), 1)

    def test_jinx_allowed_after_rest(self):
        """A player who already rested CAN still jinx (rest is independent)."""
        self.manager.rest("1", self.qid, "Ans")
        # Should not raise
        msg = self.manager.jinx("1", "2", self.qid)
        self.assertIn("jinx", msg.lower())

    # --- invalid players ---

    def test_jinx_invalid_attacker(self):
        """Jinx raises PowerUpError when the attacker is not a registered player."""
        with self.assertRaises(PowerUpError) as cm:
            self.manager.jinx("999", "1", self.qid)
        self.assertIn("Invalid player", str(cm.exception))

    def test_jinx_invalid_target(self):
        """Jinx raises PowerUpError when the target is not a registered player."""
        with self.assertRaises(PowerUpError) as cm:
            self.manager.jinx("1", "999", self.qid)
        self.assertIn("Invalid player", str(cm.exception))

    def test_steal_invalid_target(self):
        """Steal raises PowerUpError when the target is not a registered player."""
        with self.assertRaises(PowerUpError) as cm:
            self.manager.steal("1", "999", self.qid)
        self.assertIn("Invalid player", str(cm.exception))

    def test_steal_invalid_attacker(self):
        """Steal raises PowerUpError when the attacker is not a registered player."""
        with self.assertRaises(PowerUpError) as cm:
            self.manager.steal("999", "1", self.qid)
        self.assertIn("Invalid player", str(cm.exception))

    # --- overnight / no active question ---

    def test_overnight_jinx_queued_without_active_question(self):
        """Jinx with question_id=None queues an overnight pre-load for the next day."""
        result = self.manager.jinx("1", "2", None)
        self.assertIn("queued for tomorrow", result)
        self.assertEqual(self.stack.usages(), [("1", "jinx_preload", "2", None)])

    def test_overnight_steal_queued_without_active_question(self):
        """Steal with question_id=None queues an overnight pre-load for the next day."""
        result = self.manager.steal("1", "2", None)
        self.assertIn("queued", result)
        self.assertEqual(self.stack.usages(), [("1", "steal_preload", "2", None)])

    def test_rest_requires_active_question(self):
        """Rest raises PowerUpError when no question is active."""
        with self.assertRaises(PowerUpError) as cm:
            self.manager.rest("1", None, "Ans")
        self.assertEqual(str(cm.exception), "There is no active question right now.")

    # --- self-targeting ---

    def test_jinx_self_target_blocked(self):
        """Jinx raises PowerUpError when attacker and target are the same player."""
        with self.assertRaises(PowerUpError) as cm:
            self.manager.jinx("1", "1", self.qid)
        self.assertIn("yourself", str(cm.exception))

    def test_steal_self_target_blocked(self):
        """Steal raises PowerUpError when thief and target are the same player."""
        with self.assertRaises(PowerUpError) as cm:
            self.manager.steal("1", "1", self.qid)
        self.assertIn("yourself", str(cm.exception))

    def test_retaliatory_jinx_is_rejected_without_persisting_an_event(self):
        """A rejection from the shared service is surfaced before event logging."""
        self.manager.jinx("2", "1", self.qid)
        usages_before = self.stack.usages()

        with self.assertRaises(PowerUpError) as cm:
            self.manager.jinx("1", "2", self.qid)

        self.assertIn("can't retaliate", str(cm.exception))
        self.assertEqual(self.stack.usages(), usages_before)

    # --- rest is independent from attack power-ups ---

    def test_rest_allowed_after_jinx(self):
        """A player who already jinxed CAN still rest (rest is independent)."""
        self.manager.jinx("1", "2", self.qid)
        # Should not raise
        msg, _ = self.manager.rest("1", self.qid, "Ans")
        self.assertIn("resting", msg.lower())

    def test_rest_allowed_after_steal(self):
        """A player who already stole CAN still rest (rest is independent)."""
        self.manager.steal("1", "2", self.qid)
        # Should not raise
        msg, _ = self.manager.rest("1", self.qid, "Ans")
        self.assertIn("resting", msg.lower())

    def test_steal_allowed_after_rest(self):
        """A player who already rested CAN still steal (rest is independent)."""
        self.manager.rest("1", self.qid, "Ans")
        # Should not raise
        msg = self.manager.steal("1", "2", self.qid)
        self.assertIn("steal", msg.lower())

    # --- resting target cannot be attacked ---

    def test_jinx_blocked_when_target_is_resting(self):
        """Jinx raises PowerUpError when the target is currently resting."""
        self.manager._get_daily_state("2").is_resting = True
        with self.assertRaises(PowerUpError) as cm:
            self.manager.jinx("1", "2", self.qid)
        self.assertIn("resting", str(cm.exception))

    def test_steal_blocked_when_target_is_resting(self):
        """Steal raises PowerUpError when the target is currently resting."""
        self.manager._get_daily_state("2").is_resting = True
        with self.assertRaises(PowerUpError) as cm:
            self.manager.steal("1", "2", self.qid)
        self.assertIn("resting", str(cm.exception))


# ---------------------------------------------------------------------------
# Can-answer / silence gating
# ---------------------------------------------------------------------------


class TestCanAnswer(_PowerUpManagerTests):
    """Answer gating: only resting blocks answers; jinx no longer silences."""

    def test_jinx_attacker_can_answer_before_hint(self):
        """The jinx attacker is free to answer before the hint is sent."""
        self.manager.jinx("1", "2", self.qid)
        can_answer, reason = self.manager.can_answer("1", hint_sent=False)
        self.assertTrue(can_answer)
        self.assertEqual(reason, "")

    def test_jinxed_target_can_answer(self):
        """The jinx target is not blocked from answering."""
        self.manager.jinx("1", "2", self.qid)
        self.assertTrue(self.manager.can_answer("2")[0])

    def test_on_guess_correct_returns_list(self):
        msgs = self.manager.on_guess(
            GuessContext("1", "P1", "guess", True, points_earned=100)
        )
        self.assertIsInstance(msgs, list)

    def test_on_guess_incorrect_returns_empty_list(self):
        msgs = self.manager.on_guess(GuessContext("1", "P1", "guess", False))
        self.assertIsInstance(msgs, list)
        self.assertEqual(len(msgs), 0)


# ---------------------------------------------------------------------------
# Attack power-up availability gating
# ---------------------------------------------------------------------------


class TestCanUseAttackPowerup(_PowerUpManagerTests):
    """Early validation: check if player can use attack power-ups."""

    def test_can_use_attack_powerup_initially(self):
        """A player who hasn't used an attack power-up yet can use one."""
        can_use, _ = self.manager.can_use_attack_powerup("1")
        self.assertTrue(can_use)

    def test_cannot_use_after_jinx(self):
        """After jinxing, a player cannot use another attack power-up."""
        self.manager.jinx("1", "2", self.qid)
        can_use, reason = self.manager.can_use_attack_powerup("1")
        self.assertFalse(can_use)
        self.assertIn("already used a combat power-up", reason)

    def test_cannot_use_after_steal(self):
        """After stealing, a player cannot use another attack power-up."""
        self.manager.steal("1", "2", self.qid)
        can_use, reason = self.manager.can_use_attack_powerup("1")
        self.assertFalse(can_use)
        self.assertIn("already used a combat power-up", reason)

    def test_can_use_after_rest(self):
        """After resting, a player can still use an attack power-up (rest is independent)."""
        self.manager.rest("1", self.qid, "Ans")
        can_use, _ = self.manager.can_use_attack_powerup("1")
        self.assertTrue(can_use)

    def test_different_player_can_use(self):
        """When one player uses an attack, another player can still use one."""
        self.manager.jinx("1", "2", self.qid)
        can_use, _ = self.manager.can_use_attack_powerup("3")
        self.assertTrue(can_use)

    def test_overnight_restart_checks_persisted_pending_powerups(self):
        """After an overnight restart (empty daily_state), pending DB rows block duplicate/fraud use."""
        self.manager.jinx("1", "2", None)
        self.manager.reset_daily_state()

        can_use, reason = self.manager.can_use_attack_powerup("1", question_id=None)
        self.assertFalse(can_use)
        self.assertIn("already have a powerup queued", reason)

        can_insure, fraud_reason = self.manager.can_insure("2", question_id=None)
        self.assertFalse(can_insure)
        self.assertEqual(fraud_reason, INSURANCE_FRAUD_MESSAGE)


# ---------------------------------------------------------------------------
# Rest availability gating
# ---------------------------------------------------------------------------


class TestCanRest(_PowerUpManagerTests):
    """Early validation: check if player can use rest power-up."""

    def test_can_rest_initially(self):
        """A player who hasn't rested can rest."""
        can_rest, _ = self.manager.can_rest("1")
        self.assertTrue(can_rest)

    def test_cannot_rest_already_resting(self):
        """A player who is already resting cannot rest again."""
        self.manager.rest("1", self.qid, "Ans")
        can_rest, reason = self.manager.can_rest("1")
        self.assertFalse(can_rest)
        self.assertIn("already resting", reason)

    def test_cannot_rest_after_correct_answer(self):
        """A player who has answered correctly cannot rest."""
        # Mark player as having answered correctly
        self.manager._get_daily_state("1").is_correct = True
        can_rest, reason = self.manager.can_rest("1")
        self.assertFalse(can_rest)
        self.assertIn("already answered correctly", reason)

    def test_can_rest_after_attack(self):
        """A player can rest after using an attack power-up."""
        self.manager.jinx("1", "2", self.qid)
        can_rest, _ = self.manager.can_rest("1")
        self.assertTrue(can_rest)

    def test_different_player_can_rest(self):
        """When one player rests, another player can still rest."""
        self.manager.rest("1", self.qid, "Ans")
        can_rest, _ = self.manager.can_rest("3")
        self.assertTrue(can_rest)


# ---------------------------------------------------------------------------
# Daily state management
# ---------------------------------------------------------------------------


class TestDailyStateManagement(_PowerUpManagerTests):
    """State reset (end of day) and state restore (simulator hand-off)."""

    def test_on_guess_uses_persisted_guess_number(self):
        self.manager.on_guess(GuessContext("1", "P1", "wrong", False, guess_number=4))

        self.assertEqual(self.manager._get_daily_state("1").guesses_count, 4)

    def test_reset_clears_all_state(self):
        """reset_daily_state clears jinx_target, attack_powerup_used_today, and jinxed_by."""
        self.manager.jinx("1", "2", self.qid)
        self.assertEqual(self.manager._get_daily_state("1").jinx_target, "2")
        self.assertTrue(self.manager._get_daily_state("1").attack_powerup_used_today)

        self.manager.reset_daily_state()

        state = self.manager._get_daily_state("1")
        self.assertIsNone(state.jinx_target)
        self.assertFalse(state.attack_powerup_used_today)
        self.assertIsNone(state.jinxed_by)

    def test_restore_copies_state_fields(self):
        """restore_daily_state copies all fields from a simulated DailyPlayerState."""
        simulated = DailyPlayerState(
            jinxed_by="p2", score_earned=100, bonuses={"first_try": 20}
        )
        self.manager.restore_daily_state("p1", simulated)
        state = self.manager._get_daily_state("p1")
        self.assertEqual(state.jinxed_by, "p2")
        self.assertFalse(state.is_resting)
        self.assertEqual(state.score_earned, 100)
        self.assertEqual(state.bonuses, {"first_try": 20})

    def test_restore_attack_powerup_used_when_jinxing(self):
        """attack_powerup_used_today is True when the restored state has jinx_target set (jinx attacker)."""
        simulated = DailyPlayerState(jinx_target="p2")
        self.manager.restore_daily_state("p1", simulated)
        self.assertTrue(self.manager._get_daily_state("p1").attack_powerup_used_today)

    def test_restore_attack_powerup_used_when_stealing(self):
        """attack_powerup_used_today is True when the restored state has stealing_from set (steal attacker)."""
        simulated = DailyPlayerState(stealing_from="p2")
        self.manager.restore_daily_state("p1", simulated)
        self.assertTrue(self.manager._get_daily_state("p1").attack_powerup_used_today)

    def test_restore_powerup_not_used_when_no_powerup(self):
        """attack_powerup_used_today is False when the restored state has no active power-up."""
        simulated = DailyPlayerState()
        self.manager.restore_daily_state("p1", simulated)
        self.assertFalse(self.manager._get_daily_state("p1").attack_powerup_used_today)


# ---------------------------------------------------------------------------
# Steal enforcement and partial-steal scaling  (own fixture - different players)
# ---------------------------------------------------------------------------


class TestStealEnforcementAndScaling(unittest.TestCase):
    """
    Steal enforcement (zero-streak rejection) and partial-steal bonus scaling.

    Uses a dedicated fixture with three specialised players:
      "zero"    - streak=0 (cannot steal anything)
      "partial" - streak=2 (below default cost of 3; triggers partial steal)
      "target"  - streak=5 (normal target)
    """

    def setUp(self):
        self.stack = make_stack(
            self,
            [
                ("zero", "Zero", 100, 0),
                ("partial", "Partial", 100, 2),
                ("target", "Target", 100, 5),
            ],
        )
        self.player_manager = self.stack.player_manager
        self.data_manager = self.stack.data_manager
        self.players = self.stack.players
        self.qid = self.stack.question_id

    def _make_manager(self):
        return PowerUpManager(self.player_manager, self.data_manager, _make_config())

    # --- zero-streak enforcement ---

    def test_zero_streak_daytime_forward_rejected(self):
        """A player with 0 streak cannot initiate a forward daytime steal."""
        m = self._make_manager()
        with self.assertRaises(PowerUpError) as cm:
            m.steal("zero", "target", self.qid)
        self.assertIn("streak days", str(cm.exception))
        self.assertIsNone(m._get_daily_state("target").steal_attempt_by)
        self.assertEqual(self.stack.usages(), [])

    def test_zero_streak_daytime_retro_rejected(self):
        """A player with 0 streak cannot steal retroactively after the target answers."""
        m = self._make_manager()
        m._get_daily_state("target").is_correct = True
        m._get_daily_state("target").bonuses = {"before_hint": 10}
        with self.assertRaises(PowerUpError) as cm:
            m.steal("zero", "target", self.qid)
        self.assertIn("streak days", str(cm.exception))
        self.assertIn("before_hint", m._get_daily_state("target").bonuses)

    def test_zero_streak_overnight_rejected(self):
        """A player with 0 streak cannot queue an overnight steal."""
        m = self._make_manager()
        with self.assertRaises(PowerUpError) as cm:
            m.steal("zero", "target", None)
        self.assertIn("streak days", str(cm.exception))
        self.assertEqual(self.stack.usages(), [])

    def test_zero_streak_does_not_block_other_thieves(self):
        """A failed zero-streak steal attempt does not consume the target's steal slot."""
        m = self._make_manager()
        with self.assertRaises(PowerUpError):
            m.steal("zero", "target", self.qid)
        self.stack.set_streak("partial", 3)
        msg = m.steal("partial", "target", self.qid)
        self.assertIn("streak days", msg)

    # --- partial steal (forward) ---

    def test_partial_steal_forward_steals_fraction(self):
        """Forward steal with 2 streak days (cost 3) transfers round(bonuses x 2/3)."""
        m = self._make_manager()
        cost = m.reducer.steal_streak_cost  # default 3
        m.steal("partial", "target", self.qid)
        self.assertAlmostEqual(m._get_daily_state("partial").steal_ratio, 2 / cost)

        ctx = GuessContext(
            "target",
            "Target",
            "ans",
            True,
            points_earned=130,
            bonus_values={"before_hint": 10, "fastest_1": 20},
        )
        msgs = m.on_guess(ctx)
        expected_stolen = round(30 * (2 / cost))
        self.assertTrue(any(f"stole {expected_stolen} pts" in msg for msg in msgs))
        self.assertEqual(self.players["partial"].score, 100 + expected_stolen)
        self.assertEqual(self.players["target"].score, 100 - expected_stolen)

    def test_partial_steal_forward_resolution_note(self):
        """Forward steal resolution message includes '(partial steal)' when streak < cost."""
        m = self._make_manager()
        cost = m.reducer.steal_streak_cost
        # Force streak=1 which is always below any valid cost (minimum cost is 2).
        self.stack.set_streak("partial", 1)
        m.steal("partial", "target", self.qid)
        self.assertLess(m._get_daily_state("partial").steal_ratio, 1.0)

        ctx = GuessContext(
            "target",
            "Target",
            "ans",
            True,
            points_earned=130,
            bonus_values={"before_hint": 10, "fastest_1": 20},
        )
        msgs = m.on_guess(ctx)
        expected_stolen = round(30 * (1 / cost))
        self.assertTrue(any(f"stole {expected_stolen} pts" in msg for msg in msgs))
        self.assertTrue(any("partial steal" in msg for msg in msgs))

    def test_partial_steal_forward_clears_target_bonuses(self):
        """After a partial forward steal resolves, the target's bonus dict is empty."""
        m = self._make_manager()
        m.steal("partial", "target", self.qid)
        m.on_guess(
            GuessContext(
                "target",
                "Target",
                "ans",
                True,
                points_earned=120,
                bonus_values={"before_hint": 10, "fastest_1": 10},
            )
        )
        self.assertEqual(m._get_daily_state("target").bonuses, {})
        # steal_attempt_by is NOT cleared after resolution - it permanently records the steal
        self.assertEqual(m._get_daily_state("target").steal_attempt_by, "partial")

    # --- partial steal (retroactive) ---

    def test_partial_steal_retro_steals_fraction(self):
        """Retro steal with 2 streak days (cost 5) transfers round(bonuses x 2/5) immediately."""
        m = self._make_manager()
        retro_cost = m.reducer.retro_steal_streak_cost  # default 5
        tgt = m._get_daily_state("target")
        tgt.is_correct = True
        tgt.score_earned = 130
        tgt.bonuses = {"before_hint": 10, "fastest_1": 20}
        m.steal("partial", "target", self.qid)
        expected_stolen = round(30 * (2 / retro_cost))
        self.assertEqual(self.players["partial"].score, 100 + expected_stolen)
        self.assertEqual(self.players["target"].score, 100 - expected_stolen)

    def test_partial_steal_retro_clears_target_bonuses(self):
        """After a retroactive partial steal, the target's bonus dict is cleared."""
        m = self._make_manager()
        tgt = m._get_daily_state("target")
        tgt.is_correct = True
        tgt.score_earned = 110
        tgt.bonuses = {"before_hint": 10}
        m.steal("partial", "target", self.qid)
        self.assertEqual(m._get_daily_state("target").bonuses, {})


# ---------------------------------------------------------------------------
# Interaction matrix
# ---------------------------------------------------------------------------


class TestInteractionMatrix(unittest.TestCase):
    """
    Multi-player combination tests from the interaction matrix in the spec.

    Players:
      "A" - jinxer / retro-jinxer, streak=3
      "B" - primary target,        streak=5
      "C" - thief,                  streak=6
      "D" - secondary target for C, streak=4
    """

    def setUp(self):
        self.stack = make_stack(
            self,
            [
                ("A", "PlayerA", 100, 3),
                ("B", "PlayerB", 100, 5),
                ("C", "PlayerC", 100, 6),
                ("D", "PlayerD", 100, 4),
            ],
        )
        self.player_manager = self.stack.player_manager
        self.data_manager = self.stack.data_manager
        self.players = self.stack.players
        self.qid = self.stack.question_id
        self.manager = PowerUpManager(
            self.player_manager, self.data_manager, _make_config()
        )

    # --- Gap 5.1: simultaneous jinx + steal on same target ---

    def test_jinx_and_steal_coexist_on_same_target(self):
        """A forward-jinxes B, C forward-steals B.
        When B answers: jinx transfer fires immediately (25% of total), then steal
        resolves (C gets non-streak bonuses). No dependency on A answering.

        Note: on_guess only processes power-up effects, not the base answer points.
        """
        self.manager.jinx("A", "B", self.qid)
        self.manager.steal("C", "B", self.qid)

        # B answers
        ctx = GuessContext(
            "B",
            "PlayerB",
            "ans",
            True,
            points_earned=130,
            bonus_values={"streak": 25, "before_hint": 10},
        )
        self.manager.on_guess(ctx)

        # Jinx fires first: 25% of 130 = 32 transferred to A.
        self.assertEqual(self.players["A"].score, 132)  # 100 + 32
        self.assertEqual(self.players["B"].score, 58)  # 100 - 32 (jinx) - 10 (steal)
        # Steal resolves: C gets before_hint=10 (streak not stealable).
        self.assertEqual(self.players["C"].score, 110)  # 100 + 10

    def test_retro_jinx_and_steal_coexist_on_same_target(self):
        """A retro-jinxes B (target already answered), then C retro-steals B.
        Retro jinx transfers 25% of total score immediately (no attacker answer needed).
        Steal then gets B's remaining non-streak bonuses.
        """
        b_state = self.manager._get_daily_state("B")
        b_state.is_correct = True
        b_state.score_earned = 130
        b_state.bonuses = {"streak": 20, "before_hint": 10}

        # A retro-jinxes B: 25% of 130 = 32 transferred immediately
        self.manager.jinx("A", "B", self.qid)
        # C retro-steals B: stealable = before_hint=10 (streak not stealable)
        self.manager.steal("C", "B", self.qid)

        self.assertEqual(self.players["A"].score, 132)  # 100 + 32
        self.assertEqual(self.players["C"].score, 110)  # 100 + 10
        self.assertEqual(self.players["B"].score, 58)  # 100 - 32 - 10

    # --- Gap 5.2: A forward-steals B, B early-jinxes a third player ---

    def test_forward_steal_target_jinxes_another_player(self):
        """C steals from B (forward). B jinxes D (B pays streak days, not points).
        B answers with limited bonuses; C only gets what B actually earned.
        """
        self.manager.steal("C", "B", self.qid)
        self.manager.jinx("B", "D", self.qid)  # B pays 2 streak days

        # B answers after hint: no before_hint bonus earned
        ctx = GuessContext(
            "B",
            "PlayerB",
            "ans",
            True,
            points_earned=110,
            bonus_values={"fastest": 10},
        )
        msgs = self.manager.on_guess(ctx)

        self.assertTrue(any("stole 10 pts" in m for m in msgs))
        self.assertEqual(self.players["C"].score, 110)  # 100 + 10
        self.assertEqual(self.players["B"].score, 90)  # 100 - 10

    # --- Gap 5.3: A retro-steals B who had jinxed someone ---

    def test_retro_steal_target_had_early_jinxed(self):
        """B early-jinxes D. B answers. C retro-steals B.
        C gets B's non-streak bonuses. B's streak bonus is not stealable.
        """
        self.manager.jinx("B", "D", self.qid)  # B jinxes D

        # B answers - bonuses set in DailyPlayerState via on_guess
        ctx = GuessContext(
            "B",
            "PlayerB",
            "ans",
            True,
            points_earned=125,
            bonus_values={"fastest": 10, "streak": 15},
        )
        self.manager.on_guess(ctx)

        # C retro-steals B (B already answered)
        self.manager.steal("C", "B", self.qid)

        self.assertEqual(self.players["C"].score, 110)  # 100 + 10 fastest
        self.assertEqual(self.players["B"].score, 90)  # 100 - 10

    def test_retro_steal_target_had_late_jinxed(self):
        """B answers (late-day) then late-jinxes D. The jinx no longer strips B's bonuses,
        so C's retro-steal can still take B's non-streak bonuses.
        """
        self.stack.mark_answered_today("B")
        b_state = self.manager._get_daily_state("B")
        b_state.is_correct = True
        b_state.score_earned = 140
        b_state.bonuses = {"before_hint": 10, "fastest": 10, "streak": 15}

        # B late-jinxes D: pays 2 streak days; streak bonus 15 -> 10 (streak 4 -> 2)
        self.manager.jinx("B", "D", self.qid)
        self.assertEqual(self.players["B"].score, 95)
        self.assertIn("before_hint", b_state.bonuses)
        self.assertIn("fastest", b_state.bonuses)

        # C retro-steals B: before_hint + fastest are still stealable
        self.manager.steal("C", "B", self.qid)

        self.assertEqual(self.players["B"].score, 75)
        self.assertEqual(self.players["C"].score, 120)

    # --- Gap 5.4: A jinxes B who also steals from someone ---

    def test_forward_jinx_target_also_steals(self):
        """A forward-jinxes B. B steals from C (paying streak cost).
        B answers: jinx transfer fires immediately (25% of B's score_earned).
        Steal on C deferred until C answers - not tested here.

        Note: on_guess only processes power-up effects, not the base answer points.
        """
        self.manager.jinx("A", "B", self.qid)  # link A->B; A pays 2 streak days
        self.manager.steal("B", "C", self.qid)  # B pays streak cost: streak 5->2

        # B answers. Jinx fires immediately; steal on C deferred (C hasn't answered).
        ctx = GuessContext(
            "B",
            "PlayerB",
            "ans",
            True,
            points_earned=115,
            bonus_values={"streak": 15, "fastest": 10},
        )
        self.manager.on_guess(ctx)

        # Jinx fires: 25% of B.score_earned (115) = 28 transferred to A
        self.assertEqual(self.players["A"].score, 128)  # 100 + 28
        self.assertEqual(self.players["B"].score, 72)  # 100 - 28

    # --- Row 7: A forward-steals B -> B answers -> B late-jinxes C ---

    def test_row7_forward_steal_then_late_jinx_recalculates_streak_bonus(self):
        """Row 7: A forward-steals B -> B answers -> B late-jinxes C.
        Steal resolution takes B's non-streak bonuses; B's late jinx then pays 2
        streak days and its streak bonus is recalculated for the shorter streak.
        """
        # A steals B forward: streak 3-3=0
        self.manager.steal("A", "B", self.qid)

        # B answers; steal resolves (A gets before_hint+fastest=20; B keeps streak)
        ctx = GuessContext(
            "B",
            "PlayerB",
            "ans",
            True,
            points_earned=145,
            bonus_values={"before_hint": 10, "fastest_1": 10, "streak": 25},
        )
        self.manager.on_guess(ctx)
        b_score_after_answer = self.players["B"].score  # 100 - 20 = 80

        # B is now late-day
        self.stack.mark_answered_today("B")
        self.manager.jinx("B", "C", self.qid)

        # Streak 5 (incl. today's answer) -> 3: streak bonus 25 -> 15
        self.assertEqual(self.players["B"].score, b_score_after_answer - 10)
        self.assertEqual(self.players["B"].answer_streak, 3)

    # --- Row 11: A forward-jinxes B -> B answers -> B late-steals C ---

    def test_row11_forward_jinx_target_answers_late_steals(self):
        """Row 11: A forward-jinxes B -> B answers (jinx transfer fires) -> B late-steals C.
        B's streak recalculates for late steal.

        B.answer_streak=5: engine_streak=4, effective=5, cost=3, new_streak=2,
        streak_bonus 25->10, delta=-15.
        Note: on_guess only processes power-up effects, not the base answer points.
        Uses explicit steal_cost=3 to make arithmetic self-contained.
        """
        cfg = _make_config(steal_cost=3)
        manager = PowerUpManager(self.player_manager, self.data_manager, cfg)

        # A jinxes B forward (link pending)
        manager.jinx("A", "B", self.qid)

        # B answers: jinx fires immediately - 25% of 120 = 30 transferred to A.
        ctx = GuessContext(
            "B",
            "PlayerB",
            "ans",
            True,
            points_earned=120,
            bonus_values={"before_hint": 10, "fastest_1": 10, "streak": 25},
        )
        manager.on_guess(ctx)
        self.assertEqual(self.players["A"].score, 130)  # 100 + 30 (jinx transfer)
        self.assertEqual(self.players["B"].score, 70)  # 100 - 30 (jinx transfer)

        # B is now late-day
        self.stack.mark_answered_today("B")
        b_score_before_steal = self.players["B"].score  # 70

        # B late-steals C: engine_streak=4, effective=5, cost=3 -> new_streak=2.
        # streak_bonus recalculates: 25->10, delta=-15.
        manager.steal("B", "C", self.qid)
        self.assertEqual(self.players["B"].score, b_score_before_steal - 15)  # 55
        self.assertEqual(self.players["B"].answer_streak, 2)  # 5 - 3

        # A answers - jinx already resolved; no further transfer
        ctx_a = GuessContext(
            "A", "PlayerA", "ans", True, points_earned=0, bonus_values={}
        )
        msgs_a = manager.on_guess(ctx_a)

        self.assertEqual(self.players["A"].score, 130)  # unchanged
        self.assertEqual(self.players["B"].score, 55)  # unchanged
        # No jinx-related message on A's answer (link already resolved)
        self.assertFalse(any(manager.emoji_jinxed in m for m in msgs_a))

    # --- Row 12: B early-steals C -> B answers -> A retro-jinxes B ---

    def test_row12_early_steal_then_retro_jinx(self):
        """Row 12: B early-steals C -> B answers -> A retro-jinxes B.
        B pays steal cost (streak 5->2 with cost=3). B earns reduced streak bonus
        (streak_len=3 -> 15 pts). A retro-jinxes: 25% of total score (135) = 33 transferred.

        Uses explicit steal_cost=3 to make arithmetic self-contained.
        """
        cfg = _make_config(steal_cost=3)
        manager = PowerUpManager(self.player_manager, self.data_manager, cfg)

        # B early-steals C (forward cost=3): streak 5->2
        manager.steal("B", "C", self.qid)
        self.assertEqual(self.players["B"].answer_streak, 2)

        # B answers with reduced streak bonus (streak_len=3 -> 15 pts)
        ctx = GuessContext(
            "B",
            "PlayerB",
            "ans",
            True,
            points_earned=135,
            bonus_values={"streak": 15, "try_1": 20, "before_hint": 10},
        )
        manager.on_guess(ctx)
        b_score_after_answer = self.players["B"].score

        # A retro-jinxes B (B already answered): 25% of 135 = 33 transferred immediately
        a_initial = self.players["A"].score
        manager.jinx("A", "B", self.qid)
        self.assertEqual(self.players["A"].score, a_initial + 33)
        self.assertEqual(self.players["B"].score, b_score_after_answer - 33)

    # --- Row 13: B answers -> B late-steals C -> A retro-jinxes B ---

    def test_row13_late_steal_then_retro_jinx(self):
        """Row 13: B answers (late) -> B late-steals C -> A retro-jinxes B.
        Full streak bonus (25) earned at answer. Steal (cost=3) recalculates to 15 (delta=-10).
        Retro-jinx takes 25% of 135 = 33.

        Uses explicit steal_cost=3 to make arithmetic self-contained.
        """
        cfg = _make_config(steal_cost=3)
        manager = PowerUpManager(self.player_manager, self.data_manager, cfg)

        # B is late-day (already answered correctly today)
        # Set answer_streak=6 to reflect that increment_streak has already run today
        self.stack.set_streak("B", 6)
        self.stack.mark_answered_today("B")
        # Manually set B's in-memory state as if they already answered
        b_state = manager._get_daily_state("B")
        b_state.is_correct = True
        b_state.score_earned = 145
        b_state.bonuses = {"streak": 25, "before_hint": 10, "try_1": 20}

        # B late-steals C (forward: C hasn't answered)
        # effective=6, cost=3, new_bonus_streak=3, new_bonus=15, delta=-10
        b_score_initial = self.players["B"].score  # 100
        manager.steal("B", "C", self.qid)
        self.assertEqual(self.players["B"].score, b_score_initial - 10)
        self.assertEqual(b_state.bonuses.get("streak"), 15)

        # A retro-jinxes B (B.score_earned=135 now): 25% of 135 = 33 transferred
        a_initial = self.players["A"].score  # 100
        b_after_steal = self.players["B"].score  # 90
        manager.jinx("A", "B", self.qid)
        self.assertEqual(self.players["A"].score, a_initial + 33)
        self.assertEqual(self.players["B"].score, b_after_steal - 33)


class TestValidJinxTargetsFiltering(_PowerUpManagerTests):
    """Test the get_valid_jinx_targets filtering method."""

    def test_filters_self(self):
        """Attacker should not be in their own valid targets."""
        valid_targets = self.manager.get_valid_jinx_targets("1")
        target_ids = [pid for pid, _ in valid_targets]
        self.assertNotIn("1", target_ids)
        # Should only have 2 and 3
        self.assertIn("2", target_ids)
        self.assertIn("3", target_ids)

    def test_filters_already_jinxed(self):
        """Already-jinxed players should not appear in valid targets."""
        self.manager.jinx("1", "2", self.qid)
        valid_targets = self.manager.get_valid_jinx_targets("3")
        target_ids = [pid for pid, _ in valid_targets]
        self.assertNotIn("2", target_ids)  # 2 is already jinxed - filtered out
        self.assertNotIn("3", target_ids)  # 3 is the attacker - filtered out
        self.assertIn("1", target_ids)  # 1 is valid

    def test_filters_resting_players(self):
        """Resting players should not appear in valid targets."""
        self.manager.rest("2", self.qid, "Answer")
        valid_targets = self.manager.get_valid_jinx_targets("1")
        target_ids = [pid for pid, _ in valid_targets]
        self.assertNotIn("2", target_ids)  # 2 is resting - filtered out
        self.assertNotIn("1", target_ids)  # 1 is the attacker - filtered out
        self.assertIn("3", target_ids)  # 3 is valid

    def test_woken_correct_player_is_targetable(self):
        """A player awakened by answer correction can be targeted again."""
        self.manager.restore_daily_state(
            "2", DailyPlayerState(is_correct=True, is_resting=False)
        )

        valid_targets = self.manager.get_valid_jinx_targets("1")
        target_ids = [pid for pid, _ in valid_targets]

        self.assertIn("2", target_ids)

    def test_filters_retaliatory_attacks(self):
        """Players who have attacked the attacker should not be valid targets."""
        # Player 2 jinxes player 1
        self.manager.jinx("2", "1", self.qid)
        # Now player 1 tries to get valid targets - 2 should be filtered out
        valid_targets = self.manager.get_valid_jinx_targets("1")
        target_ids = [pid for pid, _ in valid_targets]
        self.assertNotIn("2", target_ids)
        self.assertIn("3", target_ids)

    def test_returns_player_names(self):
        """Valid targets should return tuples with player IDs and names."""
        valid_targets = self.manager.get_valid_jinx_targets("1")
        self.assertTrue(len(valid_targets) > 0)
        for player_id, name in valid_targets:
            self.assertIsInstance(player_id, str)
            self.assertIsInstance(name, str)
            # Names should match the persisted players
            self.assertEqual(name, self.players[player_id].name)

    def test_sorted_by_score_descending(self):
        """Valid targets should be sorted by season score descending (top-ranked first)."""
        self.data_manager.update_lifetime_stats("2", season_score=300)
        self.data_manager.update_lifetime_stats("3", season_score=500)
        valid_targets = self.manager.get_valid_jinx_targets("1")
        self.assertEqual([pid for pid, _ in valid_targets], ["3", "2"])

    def test_overnight_restart_filters_pending_jinx_target_and_attacker(self):
        """After an overnight restart, persisted jinx_preload rows filter targets and retaliation."""
        self.manager.jinx("1", "2", None)
        self.manager.reset_daily_state()

        # Player 3 cannot also target Player 2 overnight
        targets_for_3 = [
            pid for pid, _ in self.manager.get_valid_jinx_targets("3", question_id=None)
        ]
        self.assertEqual(targets_for_3, ["1"])

        # Player 2 cannot retaliate against Player 1 overnight
        targets_for_2 = [
            pid for pid, _ in self.manager.get_valid_jinx_targets("2", question_id=None)
        ]
        self.assertEqual(targets_for_2, ["3"])


class TestValidStealTargetsFiltering(_PowerUpManagerTests):
    """Test the get_valid_steal_targets filtering method."""

    def test_filters_self(self):
        """Thief should not be in their own valid targets."""
        valid_targets = self.manager.get_valid_steal_targets("1")
        target_ids = [pid for pid, _ in valid_targets]
        self.assertNotIn("1", target_ids)
        # Should only have 2 and 3
        self.assertIn("2", target_ids)
        self.assertIn("3", target_ids)

    def test_filters_already_stolen_from(self):
        """Already-targeted players should not appear in valid targets."""
        self.manager.steal("1", "2", self.qid)
        valid_targets = self.manager.get_valid_steal_targets("3")
        target_ids = [pid for pid, _ in valid_targets]
        self.assertNotIn("2", target_ids)  # 2 is already targeted - filtered out
        self.assertNotIn("3", target_ids)  # 3 is the thief - filtered out
        self.assertIn("1", target_ids)  # 1 is valid

    def test_filters_resting_players(self):
        """Resting players should not appear in valid targets."""
        self.manager.rest("2", self.qid, "Answer")
        valid_targets = self.manager.get_valid_steal_targets("1")
        target_ids = [pid for pid, _ in valid_targets]
        self.assertNotIn("2", target_ids)  # 2 is resting - filtered out
        self.assertNotIn("1", target_ids)  # 1 is the thief - filtered out
        self.assertIn("3", target_ids)  # 3 is valid

    def test_woken_correct_player_is_targetable(self):
        """A player awakened by answer correction can be targeted again."""
        self.manager.restore_daily_state(
            "2", DailyPlayerState(is_correct=True, is_resting=False)
        )

        valid_targets = self.manager.get_valid_steal_targets("1")
        target_ids = [pid for pid, _ in valid_targets]

        self.assertIn("2", target_ids)

    def test_filters_retaliatory_attacks(self):
        """Players who have attacked the thief should not be valid targets."""
        # Player 2 steals from player 1
        self.manager.steal("2", "1", self.qid)
        # Now player 1 tries to get valid targets - 2 should be filtered out
        valid_targets = self.manager.get_valid_steal_targets("1")
        target_ids = [pid for pid, _ in valid_targets]
        self.assertNotIn("2", target_ids)
        self.assertIn("3", target_ids)

    def test_returns_player_names(self):
        """Valid targets should return tuples with player IDs and names."""
        valid_targets = self.manager.get_valid_steal_targets("1")
        self.assertTrue(len(valid_targets) > 0)
        for player_id, name in valid_targets:
            self.assertIsInstance(player_id, str)
            self.assertIsInstance(name, str)
            # Names should match the persisted players
            self.assertEqual(name, self.players[player_id].name)

    def test_sorted_by_score_descending(self):
        """Valid targets should be sorted by season score descending (top-ranked first)."""
        self.data_manager.update_lifetime_stats("2", season_score=300)
        self.data_manager.update_lifetime_stats("3", season_score=500)
        valid_targets = self.manager.get_valid_steal_targets("1")
        self.assertEqual([pid for pid, _ in valid_targets], ["3", "2"])

    def test_combined_filters(self):
        """Multiple filtering conditions should work together."""
        # Player 2 attacks player 1
        self.manager.steal("2", "1", self.qid)
        # Player 3 rests
        self.manager.rest("3", self.qid, "Answer")
        # Player 1 tries to get valid targets
        # - 2 is filtered (attacked 1)
        # - 3 is filtered (resting)
        # - Result should be empty or only include themselves (which is also filtered)
        valid_targets = self.manager.get_valid_steal_targets("1")
        target_ids = [pid for pid, _ in valid_targets]
        self.assertEqual(len(target_ids), 0, "No valid targets when all filtered")


if __name__ == "__main__":
    unittest.main()
