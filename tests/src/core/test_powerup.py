import random
import unittest

from src.core.events import GuessContext, PowerUpOutcome, RestOutcome
from src.core.state import DailyPlayerState
from src.core.powerup import (
    ALREADY_PROTECTED_MESSAGE,
    PowerUpError,
    PowerUpManager,
    RESTING_ITEM_MESSAGE,
    SHIELD_FRAUD_MESSAGE,
)
from tests.src.core._powerup_helpers import make_config, make_stack


class TestPowerUpManager(unittest.TestCase):
    def setUp(self):
        self.stack = make_stack(
            self,
            [
                ("p1", "Alice", 500, 4),
                ("p2", "Bob", 300, 3),
                ("p3", "Carol", 100, 2),
            ],
        )
        self.config = make_config()
        self.pm = PowerUpManager(
            self.stack.player_manager, self.stack.data_manager, self.config
        )
        self.qid = self.stack.question_id

    def _solve(self, player_id: str, points: int = 100, bonuses: dict | None = None):
        ctx = GuessContext(
            player_id=player_id,
            player_name=player_id,
            guess="4",
            is_correct=True,
            points_earned=points,
            bonus_values=bonuses if bonuses is not None else {},
            question_id=self.qid,
            guess_number=1,
        )
        self.stack.player_manager.update_score(player_id, points)
        msgs = self.pm.on_guess(ctx)
        return ctx, msgs

    def test_item_emoji_and_label_helpers(self):
        self.assertEqual(self.pm.item_emoji("freebie"), "🪙")
        self.assertEqual(self.pm.item_emoji("shield"), "🛡️")
        self.assertEqual(self.pm.item_emoji("pickpocket"), "🎲")
        self.assertEqual(self.pm.item_emoji("steal"), "🥷")
        self.assertEqual(self.pm.item_emoji("boost"), "🚀")
        self.assertEqual(self.pm.item_emoji("heist"), "👑")
        self.assertEqual(self.pm.item_emoji("superboost"), "🌟")
        self.assertEqual(self.pm.item_emoji("unknown"), "❓")
        self.assertEqual(self.pm.item_label("superboost"), "Superboost")
        self.assertEqual(self.pm.item_label(None), "Item")

    def test_item_descriptions_follow_config(self):
        expected = {
            "freebie": "+10 pts",
            "shield": "+10 pts",
            "pickpocket": "20%",
            "steal": "25%",
            "boost": "+25%",
            "heist": "30%",
            "superboost": "+35%",
        }
        for item, fragment in expected.items():
            with self.subTest(item=item):
                self.assertIn(fragment, self.pm.item_description(item))
        self.assertEqual(self.pm.item_description("mystery"), "Unknown item.")
        self.assertEqual(self.pm.item_name("heist"), "👑 Heist")

    def test_format_item_hub_and_confirmations(self):
        # Over-capacity banks (e.g. a lowered JBOT_ITEM_BANK_CAPACITY) still render.
        self.stack.player_manager.set_item_bank("p3", ["pickpocket", "boost", "shield"])
        hub = self.pm.format_item_hub("p3", question_active=True)
        self.assertIn("(3/2", hub)
        self.assertIn("**Queued:** 🛡️ Shield", hub)
        self.assertNotIn("unlock", hub)

        self.assertIn(
            "random active player", self.pm.format_item_confirmation("p3", "pickpocket")
        )
        self.assertIn(
            "Fire 👑 **Heist** on **Alice**?",
            self.pm.format_item_confirmation("p3", "heist"),
        )
        self.assertIn(
            "Use 🚀 **Boost**?", self.pm.format_item_confirmation("p3", "boost")
        )
        self.assertIn("gone for good", self.pm.format_discard_confirmation("boost"))

        # With no eligible players, the Heist prompt falls back to a generic label.
        for pid in ("p1", "p2"):
            self.pm.rest(pid, self.qid, "4")
        self.assertIn(
            "the available leader", self.pm.format_item_confirmation("p3", "heist")
        )

    def test_format_item_hub_shows_pending_delayed_attacks(self):
        self.stack.player_manager.set_item_bank("p3", ["steal", "heist"])

        # Steal on p2 (Bob) before Bob answers -> shown under Pending Today.
        outcome = self.pm.use_active_item("p3", self.qid, target_id="p2")
        self.assertIn("25% of their daily points if they solve today.", outcome)
        hub = self.pm.format_item_hub("p3", question_active=True)
        self.assertIn("**Pending Today:**", hub)
        self.assertIn("🥷 **Steal** on **Bob**", hub)
        self.assertIn("25% of their daily points if they solve today.", hub)

        # Second delayed attack in the same day (Heist on p1 / Alice).
        self.pm.use_active_item("p3", self.qid)
        hub = self.pm.format_item_hub("p3", question_active=True)
        self.assertIn("🥷 **Steal** on **Bob**", hub)
        self.assertIn("👑 **Heist** on **Alice**", hub)
        self.assertIn("30% of their daily points if they solve today.", hub)

        # Once Bob solves, Steal resolves and leaves Pending Today; Heist remains.
        self._solve("p2", points=100)
        hub = self.pm.format_item_hub("p3", question_active=True)
        self.assertNotIn("**Steal**", hub)
        self.assertIn("👑 **Heist** on **Alice**", hub)

        # Once Alice rests, Heist whiffs and Pending Today disappears.
        self.pm.rest("p1", self.qid, "4")
        hub = self.pm.format_item_hub("p3", question_active=True)
        self.assertNotIn("**Pending Today:**", hub)
        self.assertNotIn("**Heist**", hub)

    def test_format_item_hub_shows_active_shield_and_early_boost_effects(self):
        # Active Shield (tier 1)
        self.stack.player_manager.set_item_bank("p1", ["shield"])
        self.pm.use_active_item("p1", self.qid)
        hub1 = self.pm.format_item_hub("p1", question_active=True)
        self.assertIn("**Pending Today:**", hub1)
        self.assertIn("🛡️ **Shield** active", hub1)

        # Early Boost -> shows multiplier before solve, disappears after solve
        self.stack.player_manager.set_item_bank("p2", ["boost"])
        boost_out = self.pm.use_active_item("p2", self.qid)
        self.assertIn("+25% on your daily points", boost_out)
        hub2 = self.pm.format_item_hub("p2", question_active=True)
        self.assertIn("🚀 **Item Boost** (+25%)", hub2)
        self.assertIn("daily points when you solve today", hub2)
        self._solve("p2", points=100)
        hub2_after = self.pm.format_item_hub("p2", question_active=True)
        self.assertNotIn("**Pending Today:**", hub2_after)

        # Early Superboost -> shows both protection (tier 2) and waiting multiplier;
        # after solve, protection stays while waiting multiplier clears.
        self.stack.player_manager.set_item_bank("p3", ["superboost"])
        self.pm.use_active_item("p3", self.qid)
        hub3 = self.pm.format_item_hub("p3", question_active=True)
        self.assertIn("🌟 **Superboost Protection** active", hub3)
        self.assertIn("🚀 **Item Boost** (+35%)", hub3)
        self._solve("p3", points=100)
        hub3_after = self.pm.format_item_hub("p3", question_active=True)
        self.assertIn("🌟 **Superboost Protection** active", hub3_after)
        self.assertNotIn("**Item Boost**", hub3_after)

    def test_expected_item_rejects_stale_slot(self):
        self.stack.player_manager.set_item_bank("p1", ["freebie", "boost"])
        with self.assertRaisesRegex(PowerUpError, "Slot 1 item changed"):
            self.pm.use_active_item("p1", self.qid, expected_item="boost")
        with self.assertRaisesRegex(PowerUpError, "Slot 1 item changed"):
            self.pm.discard_active_item("p1", self.qid, expected_item="boost")
        with self.assertRaisesRegex(PowerUpError, "no active question"):
            self.pm.discard_active_item("p1", None)
        self.assertEqual(
            self.stack.player_manager.get_item_bank("p1"), ["freebie", "boost"]
        )
        self.assertEqual(self.stack.usages(), [])

    def test_can_answer_and_can_rest(self):
        self.assertEqual(self.pm.can_answer("p1"), (True, ""))
        self.assertEqual(self.pm.can_rest("p1"), (True, ""))
        self.assertFalse(self.pm.can_rest("unknown")[0])

        self.pm.rest("p1", self.qid, "4")
        self.assertFalse(self.pm.can_answer("p1")[0])
        self.assertFalse(self.pm.can_rest("p1")[0])

        self._solve("p2")
        self.assertFalse(self.pm.can_rest("p2")[0])

    def test_can_use_active_item_validation(self):
        self.assertFalse(self.pm.can_use_active_item("p1", None)[0])
        self.assertFalse(self.pm.can_use_active_item("unknown", self.qid)[0])
        self.assertFalse(self.pm.can_use_active_item("p1", self.qid)[0])

        self.stack.player_manager.set_item_bank("p1", ["freebie"])
        self.assertEqual(self.pm.can_use_active_item("p1", self.qid), (True, ""))

        self.stack.player_manager.set_item_bank("p1", ["shield"])
        self.assertEqual(self.pm.can_use_active_item("p1", self.qid), (True, ""))

        self.stack.player_manager.set_item_bank("p1", ["boost"])
        self.assertEqual(self.pm.can_use_active_item("p1", self.qid), (True, ""))

        self.stack.player_manager.set_item_bank("p1", ["steal"])
        self.assertEqual(self.pm.can_use_active_item("p1", self.qid), (True, ""))

        self.stack.player_manager.set_item_bank("p1", ["mystery_unknown"])
        self.assertFalse(self.pm.can_use_active_item("p1", self.qid)[0])

    def test_can_use_active_item_while_resting(self):
        self.pm.rest("p1", self.qid, "4")

        # Freebie is allowed unconditionally, even while resting.
        self.stack.player_manager.set_item_bank("p1", ["freebie"])
        self.assertEqual(self.pm.can_use_active_item("p1", self.qid), (True, ""))

        # Shield, Boost, Superboost are blocked while resting.
        for item in ("shield", "boost", "superboost"):
            self.stack.player_manager.set_item_bank("p1", [item])
            ok, reason = self.pm.can_use_active_item("p1", self.qid)
            self.assertFalse(ok)
            self.assertEqual(reason, RESTING_ITEM_MESSAGE)

        # Attacks are allowed while resting if eligible targets exist.
        self.stack.player_manager.set_item_bank("p1", ["steal"])
        self.assertEqual(self.pm.can_use_active_item("p1", self.qid), (True, ""))

    def test_can_use_shield_fraud_and_already_protected(self):
        self.stack.player_manager.set_item_bank("p2", ["steal"])
        self._solve("p1")
        self.pm.use_active_item("p2", self.qid, target_id="p1")

        self.stack.player_manager.set_item_bank("p1", ["shield"])
        ok, reason = self.pm.can_use_active_item("p1", self.qid)
        self.assertFalse(ok)
        self.assertEqual(reason, SHIELD_FRAUD_MESSAGE)
        with self.assertRaisesRegex(PowerUpError, "Too late"):
            self.pm.use_active_item("p1", self.qid)

        # Already protected check
        self.stack.player_manager.set_item_bank("p3", ["shield", "shield"])
        self.pm.use_active_item("p3", self.qid)
        ok, reason = self.pm.can_use_active_item("p3", self.qid)
        self.assertFalse(ok)
        self.assertEqual(reason, ALREADY_PROTECTED_MESSAGE)
        with self.assertRaisesRegex(PowerUpError, "already protected today"):
            self.pm.use_active_item("p3", self.qid)

    def test_get_valid_steal_targets_and_resolve_heist_target(self):
        # All-time standings: p1 (500) > p2 (300) > p3 (100)
        self.assertEqual(
            self.pm.get_valid_steal_targets("p3"), [("p1", "Alice"), ("p2", "Bob")]
        )
        self.assertEqual(self.pm.resolve_heist_target("p3"), ("p1", "Alice"))

        # Resting #1 skips to #2
        self.pm.rest("p1", self.qid, "4")
        self.assertEqual(self.pm.get_valid_steal_targets("p3"), [("p2", "Bob")])
        self.assertEqual(self.pm.resolve_heist_target("p3"), ("p2", "Bob"))

        # Resting #2 leaves no eligible targets
        self.pm.rest("p2", self.qid, "4")
        self.assertEqual(self.pm.get_valid_steal_targets("p3"), [])
        self.assertIsNone(self.pm.resolve_heist_target("p3"))
        self.stack.player_manager.set_item_bank("p3", ["heist"])
        self.assertFalse(self.pm.can_use_active_item("p3", self.qid)[0])
        with self.assertRaisesRegex(PowerUpError, "No eligible targets"):
            self.pm.use_active_item("p3", self.qid)

    def test_standings_scores_uses_season_when_enabled(self):
        self.config.is_seasons_enabled.return_value = True
        sid = self.stack.data_manager.create_season("S1", "2026-01-01", "2026-01-31")
        self.stack.data_manager.update_season_score("p3", sid, points=900)
        self.stack.data_manager.update_season_score("p2", sid, points=400)
        # In season standings, p3 (900) > p2 (400) > p1 (0)
        self.assertEqual(self.pm.resolve_heist_target("p1"), ("p3", "Carol"))

    def test_freebie_pays_immediately_and_fifo_promotion(self):
        self.stack.player_manager.set_item_bank("p1", ["freebie", "boost"])
        outcome = self.pm.use_active_item("p1", self.qid)
        self.assertIsInstance(outcome, PowerUpOutcome)
        self.assertTrue(outcome.public)
        self.assertIn("<@p1> popped **Freebie**! (+10 pts)", outcome)
        self.assertEqual(self.pm.get_player_bank("p1"), ["boost"])
        # Credited immediately on use
        self.assertEqual(self.stack.players["p1"].score, 510)

        # Pop Slot 1 again (now boost) before solving
        boost_out = self.pm.use_active_item("p1", self.qid)
        self.assertFalse(boost_out.public)
        self.assertEqual(self.pm.get_player_bank("p1"), [])

        ctx, msgs = self._solve("p1", points=100)
        # 100 ordinary + 25 boost = 125 on solve; +10 freebie already paid = 635 total
        self.assertEqual(ctx.points_earned, 125)
        self.assertEqual(self.stack.players["p1"].score, 635)
        self.assertFalse(any("Freebie" in m for m in msgs))
        self.assertTrue(any("Item Boost" in m for m in msgs))

    def test_freebie_then_rest_does_not_double_pay(self):
        self.stack.player_manager.set_item_bank("p2", ["freebie"])
        freebie_out = self.pm.use_active_item("p2", self.qid)
        self.assertTrue(freebie_out.public)
        self.assertEqual(self.stack.players["p2"].score, 310)
        outcome = self.pm.rest("p2", self.qid, "4")
        self.assertIsInstance(outcome, RestOutcome)
        self.assertNotIn("Freebie", outcome.public_message)
        self.assertEqual(self.stack.players["p2"].score, 310)

    def test_discard_active_item_and_errors(self):
        with self.assertRaisesRegex(PowerUpError, "Invalid player"):
            self.pm.discard_active_item("unknown", self.qid)
        with self.assertRaisesRegex(PowerUpError, "empty"):
            self.pm.discard_active_item("p1", self.qid)

        self.stack.player_manager.set_item_bank("p1", ["pickpocket", "shield"])
        outcome = self.pm.discard_active_item("p1", self.qid)
        self.assertFalse(outcome.public)
        self.assertIn("Discarded", outcome)
        self.assertEqual(self.pm.get_player_bank("p1"), ["shield"])
        self.assertEqual(
            self.stack.usages(), [("p1", "discard:pickpocket", None, self.qid)]
        )

    def test_use_active_item_error_paths(self):
        with self.assertRaisesRegex(PowerUpError, "no active question"):
            self.pm.use_active_item("p1", None)
        with self.assertRaisesRegex(PowerUpError, "Invalid player"):
            self.pm.use_active_item("unknown", self.qid)
        with self.assertRaisesRegex(PowerUpError, "empty"):
            self.pm.use_active_item("p1", self.qid)

        self.stack.player_manager.set_item_bank("p1", ["steal"])
        with self.assertRaisesRegex(PowerUpError, "Choose a player to steal from"):
            self.pm.use_active_item("p1", self.qid)
        with self.assertRaisesRegex(PowerUpError, "Invalid target"):
            self.pm.use_active_item("p1", self.qid, target_id="ghost")
        with self.assertRaisesRegex(PowerUpError, "target yourself"):
            self.pm.use_active_item("p1", self.qid, target_id="p1")

        self.pm.rest("p2", self.qid, "4")
        with self.assertRaisesRegex(PowerUpError, "resting"):
            self.pm.use_active_item("p1", self.qid, target_id="p2")

        # Bank untouched on every rejected call
        self.assertEqual(self.pm.get_player_bank("p1"), ["steal"])

        # Non-steal items reject an explicit target_id without consuming Slot 1
        for non_steal in ("freebie", "heist"):
            self.stack.player_manager.set_item_bank("p1", [non_steal])
            with self.assertRaisesRegex(PowerUpError, "does not take a target"):
                self.pm.use_active_item("p1", self.qid, target_id="p2")
            self.assertEqual(self.pm.get_player_bank("p1"), [non_steal])

    def test_pickpocket_uses_recent_active_pool_and_heist_pierces_shield(self):
        self.stack.player_manager.set_item_bank("p1", ["shield"])
        self.pm.use_active_item("p1", self.qid)

        self.stack.player_manager.set_item_bank("p3", ["heist"])
        heist_out = self.pm.use_active_item("p3", self.qid)
        self.assertFalse(heist_out.public)
        self.assertIn("Alice", heist_out)

        ctx, msgs = self._solve("p1", points=100)
        # Heist pierces Tier-1 Shield: 30% of 100 = 30 stolen
        self.assertEqual(ctx.points_earned, 70)
        self.assertEqual(self.stack.players["p1"].score, 570)
        self.assertEqual(self.stack.players["p3"].score, 130)
        self.assertTrue(any("pierced" in m for m in msgs))

        # Pickpocket prefers active players (p3 acted today; p2 has not)
        self.stack.player_manager.set_item_bank("p1", ["pickpocket"])
        pp_out = self.pm.use_active_item("p1", self.qid, rng=random.Random(1))
        self.assertFalse(pp_out.public)
        self.assertIn("Carol", pp_out)

    def test_rest_whiffs_incoming_attack(self):
        self.stack.player_manager.set_item_bank("p2", ["steal"])
        self.pm.use_active_item("p2", self.qid, target_id="p1")
        outcome = self.pm.rest("p1", self.qid, "4")
        self.assertIn("whiffed", outcome.public_message)
        self.assertIn("💨", outcome.public_message)

    def test_settle_mystery_boxes_persists_banks_and_is_idempotent(self):
        # p1 solves, p2 rests, p3 misses (streak reset)
        self.stack.player_manager.set_item_bank("p1", ["freebie", "shield"])
        self.stack.player_manager.set_item_bank("p3", ["heist"])
        self._solve("p1", points=100)
        self.pm.rest("p2", self.qid, "4")

        settlement = self.pm.settle_mystery_boxes(
            streak_resets={"p3": 2},
            daily_question_id=self.qid,
            rng=random.Random(42),
        )
        # p3 broken streak -> bank cleared
        self.assertEqual(self.pm.get_player_bank("p3"), [])
        self.assertIn("p3", settlement.cleared_banks)
        # p1 was 2/2 -> rotated out Slot 1 ("freebie"), kept "shield", appended 1 new item
        self.assertEqual(settlement.rotated_out["p1"], "freebie")
        self.assertEqual(len(self.pm.get_player_bank("p1")), 2)
        self.assertEqual(self.pm.get_player_bank("p1")[0], "shield")
        # p2 rested -> got 1 item
        self.assertEqual(len(self.pm.get_player_bank("p2")), 1)

        # Second call is idempotent (already_granted skips p1 and p2)
        banks_after_first = self.stack.data_manager.get_all_item_banks()
        second = self.pm.settle_mystery_boxes(
            streak_resets={"p3": 2},
            daily_question_id=self.qid,
            rng=random.Random(42),
        )
        self.assertEqual(second.granted_items, {})
        self.assertEqual(
            self.stack.data_manager.get_all_item_banks(), banks_after_first
        )

    def test_settle_mystery_boxes_clears_inactive_heist_and_keeps_recent_holder(self):
        # Configure 100% Heist for back of pack so we prove Heist is freed.
        cfg = make_config(
            item_weights_front="100,0,0,0,0,0,0",
            item_weights_mid="100,0,0,0,0,0,0",
            item_weights_back="0,0,0,0,0,100,0",
            item_bank_inactive_days=3,
        )
        pm = PowerUpManager(
            self.stack.player_manager, self.stack.data_manager, config=cfg
        )
        # p1 (300) active leader, p2 (200) recently active holder (0 streak),
        # p3 (100) dormant 0-streak Heist holder, p4 (50) trailing participant today.
        self.stack.player_manager.get_or_create_player("p4", "Dave")
        self.stack.player_manager.update_score("p4", 50)
        self.stack.player_manager.set_streak("p2", 0)
        self.stack.player_manager.set_streak("p3", 0)
        self.stack.player_manager.set_item_bank("p2", ["shield"])
        self.stack.player_manager.set_item_bank("p3", ["heist"])

        # p2 had a guess 1 day ago (recent); p3 had a guess 5 days ago (inactive).
        self.stack.data_manager.log_player_guess("p2", "Bob", self.qid, "wrong", False)
        self.stack.data_manager.log_player_guess(
            "p3", "Carol", self.qid, "wrong", False
        )
        self.stack.db.execute_update(
            "UPDATE guesses SET guessed_at = datetime('now', '-1 day') WHERE player_id = ?",
            ("p2",),
        )
        self.stack.db.execute_update(
            "UPDATE guesses SET guessed_at = datetime('now', '-5 days') WHERE player_id = ?",
            ("p3",),
        )

        # p4 participates today (no streak resets at all).
        pm.daily_state["p4"] = DailyPlayerState(is_correct=True, guesses_count=1)

        settlement = pm.settle_mystery_boxes(
            streak_resets={},
            daily_question_id=self.qid,
            rng=random.Random(1),
        )
        self.assertEqual(pm.get_player_bank("p3"), [])
        self.assertIn("p3", settlement.cleared_banks)
        self.assertEqual(pm.get_player_bank("p2"), ["shield"])
        self.assertEqual(pm.get_player_bank("p4"), ["heist"])

        # Idempotent on re-run.
        banks_after = self.stack.data_manager.get_all_item_banks()
        second = pm.settle_mystery_boxes(
            streak_resets={},
            daily_question_id=self.qid,
            rng=random.Random(1),
        )
        self.assertEqual(second.cleared_banks, [])
        self.assertEqual(second.granted_items, {})
        self.assertEqual(self.stack.data_manager.get_all_item_banks(), banks_after)

    def test_roll_powerups_clears_inactive_heist_and_narrows_active_season(self):
        cfg = make_config(
            seasons_enabled=True,
            item_weights_front="100,0,0,0,0,0,0",
            item_weights_mid="100,0,0,0,0,0,0",
            item_weights_back="0,0,0,0,0,100,0",
            item_bank_inactive_days=3,
        )
        pm = PowerUpManager(
            self.stack.player_manager, self.stack.data_manager, config=cfg
        )
        today = self.stack.data_manager.get_today()
        season_id = self.stack.data_manager.create_season(
            "Test Season",
            today.isoformat(),
            today.isoformat(),
        )
        for pid in ("p1", "p2", "p3"):
            self.stack.data_manager.initialize_player_season_score(pid, season_id)
        self.stack.data_manager.update_season_score("p1", season_id, points=300)
        self.stack.data_manager.update_season_score("p2", season_id, points=200)
        self.stack.data_manager.update_season_score("p3", season_id, points=100)
        # p1 & p3 active recently; p2 inactive with a stuck Heist.
        self.stack.data_manager.log_player_guess("p1", "Alice", self.qid, "a", False)
        self.stack.data_manager.log_player_guess("p3", "Carol", self.qid, "a", False)
        self.stack.player_manager.set_item_bank("p2", ["heist"])

        result = pm.roll_powerups(
            scope="active_season",
            daily_question_id=self.qid,
            rng=random.Random(1),
        )
        # p2 excluded from active_season and its stuck Heist cleared; p3 rolls Heist.
        self.assertEqual(result["eligible"], 2)
        self.assertEqual(pm.get_player_bank("p2"), [])
        self.assertEqual(pm.get_player_bank("p3"), ["heist"])
        self.assertEqual(pm.get_player_bank("p1"), ["freebie"])

    def test_settle_mystery_boxes_excludes_dormant_players_from_season_rank_tiers(self):
        cfg = make_config(
            seasons_enabled=True,
            item_weights_front="100,0,0,0,0,0,0",
            item_weights_mid="0,100,0,0,0,0,0",
            item_weights_back="0,0,0,0,0,100,0",
        )
        pm = PowerUpManager(
            self.stack.player_manager, self.stack.data_manager, config=cfg
        )
        # 6 dormant players with high lifetime scores from before the season started
        # (no season_scores rows). If included in the rank denominator, p4 would be
        # 4th/10 (r=0.333, MID) instead of 4th/4 (r=1.0, BACK).
        for idx in range(6):
            dpid = f"dormant_{idx}"
            self.stack.player_manager.get_or_create_player(dpid, f"Dormant{idx}")
            self.stack.player_manager.update_score(dpid, 9999)

        today = self.stack.data_manager.get_today()
        season_id = self.stack.data_manager.create_season(
            "Test Season",
            today.isoformat(),
            today.isoformat(),
        )
        # 4 active season players: p1 (400), p2 (300), p3 (200), p4 (100).
        self.stack.player_manager.get_or_create_player("p4", "Dave")
        for pid, pts in (("p1", 400), ("p2", 300), ("p3", 200), ("p4", 100)):
            self.stack.data_manager.initialize_player_season_score(pid, season_id)
            self.stack.data_manager.update_season_score(pid, season_id, points=pts)

        # Heist targeting must still pick p1 (400 season pts), not a dormant player.
        self.assertEqual(pm.resolve_heist_target("p4"), ("p1", "Alice"))

        # p1 and p4 participate today; p4 must land in BACK and roll Heist.
        pm.daily_state["p1"] = DailyPlayerState(is_correct=True, guesses_count=1)
        pm.daily_state["p4"] = DailyPlayerState(is_correct=True, guesses_count=1)

        settlement = pm.settle_mystery_boxes(
            streak_resets={},
            daily_question_id=self.qid,
            rng=random.Random(1),
        )
        self.assertEqual(settlement.granted_items["p1"], "freebie")
        self.assertEqual(settlement.granted_items["p4"], "heist")

    def test_settle_mystery_boxes_includes_first_time_participant_without_season_row(
        self,
    ):
        cfg = make_config(
            seasons_enabled=True,
            item_weights_front="100,0,0,0,0,0,0",
            item_weights_mid="0,100,0,0,0,0,0",
            item_weights_back="0,0,0,0,100,0,0",
        )
        pm = PowerUpManager(
            self.stack.player_manager, self.stack.data_manager, config=cfg
        )
        today = self.stack.data_manager.get_today()
        season_id = self.stack.data_manager.create_season(
            "Test Season",
            today.isoformat(),
            today.isoformat(),
        )
        self.stack.data_manager.initialize_player_season_score("p1", season_id)
        self.stack.data_manager.update_season_score("p1", season_id, points=400)
        # p2 participated today (e.g. wrong guess) with no season_scores row yet.
        pm.daily_state["p1"] = DailyPlayerState(is_correct=True, guesses_count=1)
        pm.daily_state["p2"] = DailyPlayerState(guesses_count=1)

        settlement = pm.settle_mystery_boxes(
            streak_resets={},
            daily_question_id=self.qid,
            rng=random.Random(1),
        )
        self.assertEqual(settlement.granted_items["p1"], "freebie")
        self.assertEqual(settlement.granted_items["p2"], "boost")

    def test_settle_mystery_boxes_ranks_only_todays_participants(self):
        cfg = make_config(
            seasons_enabled=True,
            item_weights_front="100,0,0,0,0,0,0",  # freebie
            item_weights_mid="0,100,0,0,0,0,0",  # shield
            item_weights_back="0,0,0,0,100,0,0",  # boost
        )
        pm = PowerUpManager(
            self.stack.player_manager, self.stack.data_manager, config=cfg
        )
        today = self.stack.data_manager.get_today()
        season_id = self.stack.data_manager.create_season(
            "Test Season",
            today.isoformat(),
            today.isoformat(),
        )
        # 6 season players exist, including 3 absent bottom-of-table casuals
        # (c1..c3) who would push p3 into Mid (r=2/5=0.40) if ranked over all
        # season_scores rows instead of today's participants (p1, p2, p3 -> r=1.0).
        for idx in range(1, 4):
            cid = f"c{idx}"
            self.stack.player_manager.get_or_create_player(cid, f"Casual{idx}")
            self.stack.data_manager.initialize_player_season_score(cid, season_id)
            self.stack.data_manager.update_season_score(cid, season_id, points=10 * idx)
        for pid, pts in (("p1", 500), ("p2", 300), ("p3", 100)):
            self.stack.data_manager.initialize_player_season_score(pid, season_id)
            self.stack.data_manager.update_season_score(pid, season_id, points=pts)
            pm.daily_state[pid] = DailyPlayerState(is_correct=True, guesses_count=1)

        settlement = pm.settle_mystery_boxes(
            streak_resets={},
            daily_question_id=self.qid,
            rng=random.Random(1),
        )
        self.assertEqual(settlement.granted_items["p1"], "freebie")
        self.assertEqual(settlement.granted_items["p2"], "shield")
        self.assertEqual(settlement.granted_items["p3"], "boost")

    def test_rest_rank_fraction_excludes_inactive_season_anchors(self):
        cfg = make_config(
            seasons_enabled=True,
            rest_multiplier=0.1,
            rest_multiplier_bottom=0.5,
            item_bank_inactive_days=3,
        )
        pm = PowerUpManager(
            self.stack.player_manager, self.stack.data_manager, config=cfg
        )
        today = self.stack.data_manager.get_today()
        season_id = self.stack.data_manager.create_season(
            "Test Season",
            today.isoformat(),
            today.isoformat(),
        )
        # Seed 3 inactive low-score season players from >3 days ago.
        for idx in range(1, 4):
            cid = f"c{idx}"
            self.stack.player_manager.get_or_create_player(cid, f"Casual{idx}")
            self.stack.data_manager.initialize_player_season_score(cid, season_id)
            self.stack.data_manager.update_season_score(cid, season_id, points=10 * idx)
            self.stack.data_manager.log_player_guess(cid, cid, self.qid, "old", False)
            self.stack.db.execute_update(
                "UPDATE guesses SET guessed_at = datetime('now', '-6 days') "
                "WHERE player_id = ?",
                (cid,),
            )

        for pid, pts in (("p1", 500), ("p2", 300), ("p3", 100)):
            self.stack.data_manager.initialize_player_season_score(pid, season_id)
            self.stack.data_manager.update_season_score(pid, season_id, points=pts)

        # p1, p2, and p3 were all active recently; none have acted yet today.
        for pid, name in (("p1", "Alice"), ("p2", "Bob"), ("p3", "Carol")):
            self.stack.data_manager.log_player_guess(pid, name, self.qid, "x", False)
        self.stack.db.execute_update(
            "UPDATE guesses SET guessed_at = datetime('now', '-1 day') "
            "WHERE player_id IN ('p1', 'p2', 'p3')"
        )

        # Among active cohort {p1: 500, p2: 300, p3: 100}, p3 is last (r=1.0 -> +0.5),
        # whereas p2 resting would be middle (r=0.5 -> +0.3).
        self.assertAlmostEqual(pm._rest_rank_fraction("p3"), 1.0)
        self.assertAlmostEqual(pm._rest_rank_fraction("p2"), 0.5)
        self.assertAlmostEqual(pm._rest_rank_fraction("p1"), 0.0)
        pm.rest("p3", self.qid, "4")
        self.assertAlmostEqual(
            self.stack.data_manager.get_pending_multiplier("p3"), 0.5
        )

    def test_heist_expires_after_one_missed_day_at_eod_but_not_midday_admin_roll(self):
        cfg = make_config(
            item_weights_front="100,0,0,0,0,0,0",
            item_weights_mid="0,100,0,0,0,0,0",
            item_weights_back="0,0,0,0,0,100,0",
            item_bank_inactive_days=3,
        )
        pm = PowerUpManager(
            self.stack.player_manager, self.stack.data_manager, config=cfg
        )
        # p2 was active yesterday (within 3-day window, 0 streak) holding
        # ["boost", "heist"], and hasn't acted yet today.
        self.stack.player_manager.set_streak("p2", 0)
        self.stack.player_manager.set_item_bank("p2", ["boost", "heist"])
        self.stack.data_manager.log_player_guess("p2", "Bob", self.qid, "x", False)
        self.stack.db.execute_update(
            "UPDATE guesses SET guessed_at = datetime('now', '-1 day') "
            "WHERE player_id = 'p2'"
        )

        # Mid-day out-of-band admin roll for p1 (force=True) must NOT strip p2's Heist.
        pm.roll_powerups(
            player_id="p1",
            daily_question_id=self.qid,
            force=True,
            rng=random.Random(1),
        )
        self.assertEqual(pm.get_player_bank("p2"), ["boost", "heist"])

        # At 8 PM EOD settlement, p1 and p3 played today while p2 missed today:
        # p2 loses only "heist" (keeping "boost"), freeing "heist" for p3.
        pm.daily_state["p1"] = DailyPlayerState(is_correct=True, guesses_count=1)
        pm.daily_state["p3"] = DailyPlayerState(guesses_count=1)
        settlement = pm.settle_mystery_boxes(
            streak_resets={},
            daily_question_id=self.qid,
            rng=random.Random(1),
        )
        self.assertEqual(pm.get_player_bank("p2"), ["boost"])
        self.assertEqual(settlement.granted_items["p3"], "heist")
        self.assertEqual(pm.get_player_bank("p3"), ["heist"])


if __name__ == "__main__":
    unittest.main()
