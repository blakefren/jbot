"""
Unit tests for PowerUpManager - live-game orchestration layer.

Every test runs against a real in-memory SQLite database (see
``_powerup_helpers.RealStack``); assertions inspect persisted player scores,
streaks, pending rest multipliers and powerup_usage rows.

Tests are organised by feature area so each class has a single, clear concern:

    TestRestBehavior              - REST: freeze streak, multiplier, cancel attacks
    TestJinxBehavior              - JINX mechanics: streak cost, share, no silence
    TestInsureBehavior            - INSURE: streak cost, jinx mitigation, fraud guard
    TestGuards                    - Blocking rules: one per day, invalid players,
                                    duplicate targets, overnight vs. active question
    TestCanAnswer                 - Answer gating (resting only)
    TestDailyStateManagement      - State reset and simulator-state restore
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

    def test_insure_allowed_after_unlanded_forward_jinx_halves_transfer(self):
        self.manager.jinx("1", "2", self.qid)
        # Wrong guess still hasn't landed the jinx publicly.
        self.manager.on_guess(
            GuessContext(2, "P2", "wrong", False, points_earned=0, bonus_values={})
        )
        self.assertTrue(self.manager.can_insure("2", self.qid)[0])

        msg = self.manager.insure("2", self.qid)
        self.assertIn("insured", msg)
        self.assertTrue(self.manager._get_daily_state("2").is_insured)
        self.assertEqual(self.players["2"].answer_streak, 4)

        msgs = self.manager.on_guess(
            GuessContext(2, "P2", "ans", True, points_earned=100, bonus_values={})
        )
        # 12.5% of 100, rounded down to whole points
        self.assertEqual(self.players["1"].score, 112)
        self.assertEqual(self.players["2"].score, 88)
        self.assertTrue(any("12.5" in m for m in msgs))

    def test_insurance_fraud_after_forward_jinx_lands(self):
        self.manager.jinx("1", "2", self.qid)
        self.manager.on_guess(
            GuessContext(2, "P2", "ans", True, points_earned=100, bonus_values={})
        )
        can_insure, reason = self.manager.can_insure("2", self.qid)
        self.assertFalse(can_insure)
        self.assertEqual(reason, INSURANCE_FRAUD_MESSAGE)
        with self.assertRaises(PowerUpError) as cm:
            self.manager.insure("2", self.qid)
        self.assertEqual(str(cm.exception), INSURANCE_FRAUD_MESSAGE)
        self.assertIn("fraud", str(cm.exception).lower())
        self.assertFalse(self.manager._get_daily_state("2").is_insured)
        self.assertEqual(self.players["2"].answer_streak, 5)
        self.assertEqual(len(self.stack.usages()), 1)

    def test_insurance_fraud_after_retroactive_jinx_lands(self):
        self.manager.on_guess(
            GuessContext(2, "P2", "ans", True, points_earned=100, bonus_values={})
        )
        self.manager.jinx("1", "2", self.qid)
        can_insure, reason = self.manager.can_insure("2", self.qid)
        self.assertFalse(can_insure)
        self.assertEqual(reason, INSURANCE_FRAUD_MESSAGE)
        with self.assertRaises(PowerUpError) as cm:
            self.manager.insure("2", self.qid)
        self.assertEqual(str(cm.exception), INSURANCE_FRAUD_MESSAGE)
        self.assertFalse(self.manager._get_daily_state("2").is_insured)

    def test_insure_blocked_as_resting_after_resting_away_jinx(self):
        self.manager.jinx("1", "2", self.qid)
        self.manager.rest("2", self.qid, "Ans")
        with self.assertRaises(PowerUpError) as cm:
            self.manager.insure("2", self.qid)
        self.assertEqual(str(cm.exception), RESTING_INSURE_MESSAGE)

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

    def test_overnight_jinx_and_insure_preload_both_take_effect_either_order(self):
        for jinx_first in (True, False):
            with self.subTest(jinx_first=jinx_first):
                self.setUp()
                if jinx_first:
                    self.manager.jinx("1", "2", None)
                    msg = self.manager.insure("2", None)
                    self.assertIn("queued", msg)
                else:
                    msg = self.manager.insure("2", None)
                    self.assertIn("queued", msg)
                    self.manager.jinx("1", "2", None)

                self.manager.reset_daily_state()
                self.manager.hydrate_pending_powerups(self.qid)

                self.assertEqual(self.manager._get_daily_state("2").jinxed_by, "1")
                self.assertTrue(self.manager._get_daily_state("2").is_insured)
                self.assertEqual(self.players["1"].answer_streak, 1)
                self.assertEqual(self.players["2"].answer_streak, 4)

                msgs = self.manager.on_guess(
                    GuessContext(
                        2, "P2", "ans", True, points_earned=100, bonus_values={}
                    )
                )
                # Both preloads took effect: 12.5% mitigated share
                self.assertEqual(self.players["1"].score, 112)
                self.assertEqual(self.players["2"].score, 88)
                self.assertTrue(any("12.5" in m for m in msgs))

    def test_hydrated_overnight_jinx_allows_daytime_insure_before_answering(self):
        self.manager.jinx("1", "2", None)
        self.manager.reset_daily_state()
        self.manager.hydrate_pending_powerups(self.qid)

        msg = self.manager.insure("2", self.qid)
        self.assertIn("insured", msg)
        self.assertTrue(self.manager._get_daily_state("2").is_insured)
        self.assertEqual(self.players["2"].answer_streak, 4)

        self.manager.on_guess(
            GuessContext(2, "P2", "ans", True, points_earned=100, bonus_values={})
        )
        self.assertEqual(self.players["1"].score, 112)
        self.assertEqual(self.players["2"].score, 88)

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

    # --- overnight / no active question ---

    def test_overnight_jinx_queued_without_active_question(self):
        """Jinx with question_id=None queues an overnight pre-load for the next day."""
        result = self.manager.jinx("1", "2", None)
        self.assertIn("queued for tomorrow", result)
        self.assertEqual(self.stack.usages(), [("1", "jinx_preload", "2", None)])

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

    # --- resting target cannot be attacked ---

    def test_jinx_blocked_when_target_is_resting(self):
        """Jinx raises PowerUpError when the target is currently resting."""
        self.manager._get_daily_state("2").is_resting = True
        with self.assertRaises(PowerUpError) as cm:
            self.manager.jinx("1", "2", self.qid)
        self.assertIn("resting", str(cm.exception))


# ---------------------------------------------------------------------------
# Can-answer gating
# ---------------------------------------------------------------------------


class TestCanAnswer(_PowerUpManagerTests):
    """Answer gating: only resting blocks answers; jinx no longer silences."""

    def test_jinx_attacker_can_answer(self):
        """The jinx attacker is free to answer."""
        self.manager.jinx("1", "2", self.qid)
        can_answer, reason = self.manager.can_answer("1")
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

    def test_can_use_after_rest(self):
        """After resting, a player can still use an attack power-up (rest is independent)."""
        self.manager.rest("1", self.qid, "Ans")
        can_use, _ = self.manager.can_use_attack_powerup("1")
        self.assertTrue(can_use)

    def test_can_jinx_checks_player_streak_and_combat_limit(self):
        can_jinx, reason = self.manager.can_jinx("1", self.qid)
        self.assertTrue(can_jinx)
        self.assertEqual(reason, "")

        can_jinx, reason = self.manager.can_jinx("unknown", self.qid)
        self.assertFalse(can_jinx)
        self.assertEqual(reason, "Invalid player.")

        self.player_manager.set_streak("1", 1)
        can_jinx, reason = self.manager.can_jinx("1", self.qid)
        self.assertFalse(can_jinx)
        self.assertIn("Jinx costs 2 streak days", reason)

        self.player_manager.set_streak("1", 3)
        self.manager.insure("1", self.qid)
        can_jinx, reason = self.manager.can_jinx("1", self.qid)
        self.assertFalse(can_jinx)
        self.assertIn("already used a combat power-up", reason)

    def test_can_insure_checks_player_and_streak(self):
        can_insure, reason = self.manager.can_insure("unknown", self.qid)
        self.assertFalse(can_insure)
        self.assertEqual(reason, "Invalid player.")

        self.player_manager.set_streak("1", 0)
        can_insure, reason = self.manager.can_insure("1", self.qid)
        self.assertFalse(can_insure)
        self.assertIn("Insure costs 1 streak day(s)", reason)

    def test_different_player_can_use(self):
        """When one player uses an attack, another player can still use one."""
        self.manager.jinx("1", "2", self.qid)
        can_use, _ = self.manager.can_use_attack_powerup("3")
        self.assertTrue(can_use)

    def test_overnight_restart_checks_persisted_pending_powerups(self):
        """After an overnight restart (empty daily_state), pending DB rows still block duplicate use."""
        self.manager.jinx("1", "2", None)
        self.manager.reset_daily_state()

        can_use, reason = self.manager.can_use_attack_powerup("1", question_id=None)
        self.assertFalse(can_use)
        self.assertIn("already have a powerup queued", reason)

        # Unlanded overnight jinx does not block the target from preloading insurance.
        can_insure, _ = self.manager.can_insure("2", question_id=None)
        self.assertTrue(can_insure)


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

    def test_cannot_rest_when_player_missing(self):
        can_rest, reason = self.manager.can_rest("unknown")
        self.assertFalse(can_rest)
        self.assertEqual(reason, "Invalid player.")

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

    def test_restore_attack_powerup_used_when_insured(self):
        """attack_powerup_used_today is True when the restored state has is_insured set."""
        simulated = DailyPlayerState(is_insured=True)
        self.manager.restore_daily_state("p1", simulated)
        self.assertTrue(self.manager._get_daily_state("p1").attack_powerup_used_today)

    def test_restore_powerup_not_used_when_no_powerup(self):
        """attack_powerup_used_today is False when the restored state has no active power-up."""
        simulated = DailyPlayerState()
        self.manager.restore_daily_state("p1", simulated)
        self.assertFalse(self.manager._get_daily_state("p1").attack_powerup_used_today)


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

    def test_combined_filters(self):
        """Multiple filtering conditions should work together."""
        # Player 2 attacks player 1
        self.manager.jinx("2", "1", self.qid)
        # Player 3 rests
        self.manager.rest("3", self.qid, "Answer")
        # Player 1 tries to get valid targets
        # - 2 is filtered (attacked 1)
        # - 3 is filtered (resting)
        # - Result should be empty
        valid_targets = self.manager.get_valid_jinx_targets("1")
        target_ids = [pid for pid, _ in valid_targets]
        self.assertEqual(len(target_ids), 0, "No valid targets when all filtered")


if __name__ == "__main__":
    unittest.main()
