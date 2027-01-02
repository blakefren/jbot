"""Unit tests for Mystery Box reducer transitions, unified ordinary_points, and 8 PM settlement."""

import random
import unittest

from data.readers.question import Question
from src.core.daily_game_simulator import DailyGameSimulator
from src.core.events import GuessEvent, PowerUpEvent
from src.core.game_reducer import DailyGameReducer
from src.core.player import Player
from src.core.state import DailyPlayerState
from tests.src.core._powerup_helpers import make_config


class TestMysteryBoxReducer(unittest.TestCase):
    def setUp(self):
        self.config = make_config()
        self.reducer = DailyGameReducer(self.config)

    def _solve(
        self,
        daily_state,
        player_id,
        ordinary_points=100,
        pending_rest_multiplier=0.0,
    ):
        return self.reducer.reduce_guess(
            daily_state,
            player_id,
            is_correct=True,
            points_earned=ordinary_points,
            bonuses={"first_try": 20},
            pending_rest_multiplier=pending_rest_multiplier,
        )

    def _powerup(self, daily_state, user_id, ptype, target_id=None):
        return self.reducer.reduce_powerup(
            daily_state,
            PowerUpEvent(
                timestamp="2026-12-07 10:00:00",
                user_id=user_id,
                powerup_type=ptype,
                target_user_id=target_id,
            ),
        )

    # --- Freebie ---

    def test_freebie_credits_immediately_without_double_pay(self):
        # Early + Early -> each pays +10 immediately; Solve does not double-pay
        r1 = self._powerup({}, "p1", "freebie")
        self.assertEqual(r1.transition.self_score_delta, 10)
        r2 = self._powerup(r1.daily_state, "p1", "freebie")
        self.assertEqual(r2.transition.self_score_delta, 10)
        self.assertEqual(r2.daily_state["p1"].score_earned, 20)
        self.assertEqual(r2.daily_state["p1"].bonuses["freebie"], 20)

        res = self._solve(r2.daily_state, "p1", ordinary_points=100)
        self.assertEqual(res.daily_state["p1"].score_earned, 120)
        self.assertEqual(res.daily_state["p1"].ordinary_points, 100)
        self.assertEqual(res.daily_state["p1"].bonuses["freebie"], 20)

        # Early + Solve + Late Freebie -> +10 immediately on each Freebie, +0 at EoD
        st2 = self._powerup({}, "p1", "freebie").daily_state
        st2 = self._solve(st2, "p1", ordinary_points=100).daily_state
        res2 = self._powerup(st2, "p1", "freebie")
        self.assertEqual(res2.transition.self_score_delta, 10)
        self.assertEqual(res2.daily_state["p1"].score_earned, 120)
        eod2 = self.reducer.reduce_end_of_day(
            res2.daily_state,
            {"p1": Player(id="p1", name="P1")},
            apply_crowd_wisdom=False,
        )
        self.assertEqual(eod2.daily_state["p1"].score_earned, 120)
        self.assertEqual(eod2.daily_state["p1"].bonuses["freebie"], 20)

        # Late + Late -> +10 at each click, +0 at EoD
        st3 = self._solve({}, "p1", ordinary_points=100).daily_state
        res3a = self._powerup(st3, "p1", "freebie")
        res3b = self._powerup(res3a.daily_state, "p1", "freebie")
        self.assertEqual(res3a.transition.self_score_delta, 10)
        self.assertEqual(res3b.transition.self_score_delta, 10)
        eod3 = self.reducer.reduce_end_of_day(
            res3b.daily_state,
            {"p1": Player(id="p1", name="P1")},
            apply_crowd_wisdom=False,
        )
        self.assertEqual(eod3.daily_state["p1"].score_earned, 120)

    def test_freebie_unconditional_on_rest_miss_and_answer_correction(self):
        # Freebie -> Rest: Freebie already paid +10; Rest does not double-pay
        r_freebie = self._powerup({}, "p1", "freebie")
        self.assertEqual(r_freebie.transition.self_score_delta, 10)
        res_rest = self._powerup(r_freebie.daily_state, "p1", "rest")
        self.assertIsNone(res_rest.transition.rejection_reason)
        self.assertEqual(res_rest.transition.self_score_delta, 0)
        self.assertEqual(res_rest.daily_state["p1"].score_earned, 10)
        self.assertEqual(res_rest.daily_state["p1"].bonuses["freebie"], 10)

        # Freebie -> Rest -> Answer correction must NOT double-pay Freebie
        woken = self.reducer.reduce_guess(
            res_rest.daily_state,
            "p1",
            is_correct=True,
            points_earned=100,
            bonuses={"first_try": 20},
            allow_resting_correction=True,
        )
        self.assertEqual(woken.daily_state["p1"].score_earned, 110)
        self.assertEqual(woken.daily_state["p1"].bonuses["freebie"], 10)

        # Rest -> Freebie is allowed unconditionally and pays +10 immediately
        st_rest = self._powerup({}, "p2", "rest").daily_state
        after_rest = self._powerup(st_rest, "p2", "freebie")
        self.assertIsNone(after_rest.transition.rejection_reason)
        self.assertEqual(after_rest.transition.self_score_delta, 10)
        eod_rest = self.reducer.reduce_end_of_day(
            after_rest.daily_state,
            {"p2": Player(id="p2", name="P2")},
            apply_crowd_wisdom=False,
        )
        self.assertEqual(eod_rest.daily_state["p2"].score_earned, 10)

        # Freebie -> Miss: already paid +10 immediately, +0 at EoD
        st_miss = self._powerup({}, "p3", "freebie").daily_state
        eod_miss = self.reducer.reduce_end_of_day(
            st_miss,
            {"p3": Player(id="p3", name="P3")},
            apply_crowd_wisdom=False,
        )
        self.assertEqual(eod_miss.daily_state["p3"].score_earned, 10)

    # --- Boost & Superboost ---

    def test_boost_stacking_exact_early_late_rounding_parity(self):
        # Odd ordinary_points = 102 -> 25% = 25.5 (26), 50% = 51
        # Early + Early
        st = self._powerup({}, "p1", "boost").daily_state
        st = self._powerup(st, "p1", "boost").daily_state
        early_early = self._solve(st, "p1", ordinary_points=102)
        self.assertEqual(early_early.transition.item_boost_bonus, 51)
        self.assertEqual(early_early.daily_state["p1"].score_earned, 153)

        # Early + Late
        st2 = self._powerup({}, "p1", "boost").daily_state
        st2 = self._solve(st2, "p1", ordinary_points=102).daily_state
        self.assertEqual(st2["p1"].bonuses["item_boost"], 26)
        early_late = self._powerup(st2, "p1", "boost")
        self.assertEqual(early_late.transition.self_score_delta, 25)
        self.assertEqual(early_late.daily_state["p1"].score_earned, 153)
        self.assertEqual(early_late.daily_state["p1"].bonuses["item_boost"], 51)

        # Late + Late
        st3 = self._solve({}, "p1", ordinary_points=102).daily_state
        late_1 = self._powerup(st3, "p1", "boost")
        late_2 = self._powerup(late_1.daily_state, "p1", "boost")
        self.assertEqual(late_1.transition.self_score_delta, 26)
        self.assertEqual(late_2.transition.self_score_delta, 25)
        self.assertEqual(late_2.daily_state["p1"].score_earned, 153)

    def test_boost_plus_superboost_additive_with_rest_and_crowd_wisdom(self):
        st = self._powerup({}, "p1", "boost").daily_state
        st = self._powerup(st, "p1", "superboost").daily_state
        res = self._solve(st, "p1", ordinary_points=200, pending_rest_multiplier=0.20)
        # ordinary=200, rest=+40 (20%), boost+superboost=+120 (60%) -> 360
        self.assertEqual(res.daily_state["p1"].score_earned, 360)
        self.assertEqual(res.daily_state["p1"].bonuses["rest"], 40)
        self.assertEqual(res.daily_state["p1"].bonuses["item_boost"], 120)

        # Add a second active participant who misses -> Crowd Wisdom = +100% of ordinary_points (200)
        st_eod = self.reducer.reduce_guess(
            res.daily_state, "p2", is_correct=False
        ).daily_state
        eod = self.reducer.reduce_end_of_day(
            st_eod,
            {
                "p1": Player(id="p1", name="P1", answer_streak=1),
                "p2": Player(id="p2", name="P2", answer_streak=0),
            },
        )
        self.assertEqual(eod.transition.crowd_wisdom_bonuses["p1"], 200)
        self.assertEqual(eod.daily_state["p1"].score_earned, 560)
        # Superboost is Tier 2 -> NO Shield +10 EOD payout
        self.assertNotIn("p1", eod.transition.shield_bonuses)

    # --- Shield & Superboost Defense Hierarchy ---

    def test_shield_deflects_pickpocket_and_steal_no_eod_payout(self):
        for attack_type in ("pickpocket", "steal"):
            with self.subTest(attack_type=attack_type):
                st = self._powerup({}, "def", "shield").daily_state
                st = self._powerup(st, "atk", attack_type, "def").daily_state
                res = self._solve(st, "def", ordinary_points=200)
                self.assertTrue(res.transition.attack_deflected)
                self.assertFalse(res.transition.attack_pierced_shield)
                self.assertEqual(res.transition.attack_transfer, 0)
                self.assertEqual(res.daily_state["def"].score_earned, 200)
                self.assertEqual(res.daily_state["atk"].score_earned, 0)

                # Attacked shield gets no +10 EOD payout
                eod = self.reducer.reduce_end_of_day(
                    res.daily_state,
                    {"def": Player(id="def", name="D")},
                    apply_crowd_wisdom=False,
                )
                self.assertNotIn("def", eod.transition.shield_bonuses)

    def test_heist_pierces_shield_and_blocks_eod_payout(self):
        st = self._powerup({}, "def", "shield").daily_state
        st = self._powerup(st, "atk", "heist", "def").daily_state
        res = self._solve(st, "def", ordinary_points=200)
        self.assertFalse(res.transition.attack_deflected)
        self.assertTrue(res.transition.attack_pierced_shield)
        self.assertEqual(res.transition.attack_transfer, 60)
        self.assertEqual(res.daily_state["def"].score_earned, 140)
        self.assertEqual(res.daily_state["atk"].score_earned, 60)
        self.assertEqual(res.daily_state["atk"].score_stolen, 60)

        eod = self.reducer.reduce_end_of_day(
            res.daily_state,
            {"def": Player(id="def", name="D")},
            apply_crowd_wisdom=False,
        )
        self.assertNotIn("def", eod.transition.shield_bonuses)

    def test_superboost_shatters_heist_and_upgrades_shield(self):
        st = self._powerup({}, "def", "shield").daily_state
        st = self._powerup(st, "def", "superboost").daily_state
        self.assertEqual(st["def"].shield_tier, 2)

        # Duplicate shield after Superboost is blocked
        dup = self._powerup(st, "def", "shield")
        self.assertEqual(dup.transition.rejection_reason, "already_protected")

        # Retroactive Heist shatters against Superboost
        st = self._solve(st, "def", ordinary_points=200).daily_state
        res = self._powerup(st, "atk", "heist", "def")
        self.assertTrue(res.transition.attack_deflected)
        self.assertEqual(res.transition.attack_transfer, 0)
        self.assertEqual(res.daily_state["def"].score_earned, 270)
        self.assertEqual(res.daily_state["atk"].score_earned, 0)

    def test_unattacked_shield_eod_payout_and_idempotency(self):
        st = self._powerup({}, "p1", "shield").daily_state
        st = self._solve(st, "p1", ordinary_points=100).daily_state
        # Duplicate shield while already shielded is blocked
        dup = self._powerup(st, "p1", "shield")
        self.assertEqual(dup.transition.rejection_reason, "already_protected")

        eod = self.reducer.reduce_end_of_day(
            st, {"p1": Player(id="p1", name="P1")}, apply_crowd_wisdom=False
        )
        self.assertEqual(eod.transition.shield_bonuses, {"p1": 10})
        self.assertEqual(eod.daily_state["p1"].score_earned, 110)

        # Idempotent when already_awarded_shield includes p1
        eod2 = self.reducer.reduce_end_of_day(
            st,
            {"p1": Player(id="p1", name="P1")},
            apply_crowd_wisdom=False,
            already_awarded_shield={"p1"},
        )
        self.assertEqual(eod2.transition.shield_bonuses, {})

    def test_post_hit_shield_fraud_blocked_but_superboost_allowed(self):
        st = self._solve({}, "def", ordinary_points=200).daily_state
        st = self._powerup(st, "atk", "steal", "def").daily_state
        self.assertEqual(st["def"].score_earned, 150)
        self.assertTrue(self.reducer.is_shield_fraud(st, "def"))

        # Shield is blocked as fraud
        fraud = self._powerup(st, "def", "shield")
        self.assertEqual(fraud.transition.rejection_reason, "shield_fraud")

        # Superboost is allowed post-hit for its +35% personal boost; prior steal stands
        sb = self._powerup(st, "def", "superboost")
        self.assertIsNone(sb.transition.rejection_reason)
        self.assertEqual(sb.transition.self_score_delta, 70)
        self.assertEqual(sb.daily_state["def"].score_earned, 220)
        self.assertEqual(sb.daily_state["def"].shield_tier, 0)
        self.assertEqual(sb.daily_state["atk"].score_earned, 50)

    def test_shield_allowed_before_solving_with_secret_forward_attack(self):
        st = self._powerup({}, "atk", "steal", "def").daily_state
        self.assertFalse(self.reducer.is_shield_fraud(st, "def"))
        res_shield = self._powerup(st, "def", "shield")
        self.assertIsNone(res_shield.transition.rejection_reason)
        res_solve = self._solve(res_shield.daily_state, "def", ordinary_points=200)
        self.assertTrue(res_solve.transition.attack_deflected)
        self.assertEqual(res_solve.transition.attack_transfer, 0)

    # --- Attack Rules, Multi-Attack, Retaliation & Rest Whiff ---

    def test_steals_ignore_item_and_rest_bonuses(self):
        st = self._powerup({}, "def", "freebie").daily_state
        st = self._powerup(st, "def", "boost").daily_state
        st = self._solve(
            st, "def", ordinary_points=200, pending_rest_multiplier=0.50
        ).daily_state
        # score_earned = 200 + 100 (rest) + 10 (freebie) + 50 (boost) = 360
        self.assertEqual(st["def"].score_earned, 360)
        # Retroactive steal takes 25% of ordinary_points (200) = 50 only
        res = self._powerup(st, "atk", "steal", "def")
        self.assertEqual(res.transition.attack_transfer, 50)
        self.assertEqual(res.daily_state["def"].score_earned, 310)
        self.assertEqual(res.daily_state["atk"].score_earned, 50)

    def test_two_attacks_same_day_and_mutual_retaliation(self):
        st = self._solve({}, "p1", ordinary_points=200).daily_state
        st = self._solve(st, "p2", ordinary_points=200).daily_state
        st = self._solve(st, "p3", ordinary_points=100).daily_state

        # p1 fires Pickpocket on p2 (20% of 200 = 40) then Steal on p3 (25% of 100 = 25)
        r1 = self._powerup(st, "p1", "pickpocket", "p2")
        r2 = self._powerup(r1.daily_state, "p1", "steal", "p3")
        self.assertEqual(r1.transition.attack_transfer, 40)
        self.assertEqual(r2.transition.attack_transfer, 25)
        self.assertEqual(r2.daily_state["p1"].outgoing_targets, ["p2", "p3"])
        self.assertEqual(r2.daily_state["p1"].score_stolen, 65)

        # Second attack on p2 is blocked
        dup_target = self._powerup(r2.daily_state, "p3", "steal", "p2")
        self.assertEqual(
            dup_target.transition.rejection_reason, "target_already_attacked"
        )

        # Mutual retaliation: p2 steals back from p1 (25% of p1's ordinary_points=200 -> 50)
        retal = self._powerup(r2.daily_state, "p2", "steal", "p1")
        self.assertIsNone(retal.transition.rejection_reason)
        self.assertEqual(retal.transition.attack_transfer, 50)
        self.assertEqual(retal.daily_state["p1"].score_earned, 200 + 65 - 50)
        self.assertEqual(retal.daily_state["p2"].score_earned, 200 - 40 + 50)

    def test_rest_whiffs_unlanded_attack_and_rejects_post_solve_rest(self):
        st = self._powerup({}, "atk", "heist", "def").daily_state
        res = self._powerup(st, "def", "rest")
        self.assertEqual(res.transition.whiffed_attack_from, "atk")
        self.assertEqual(res.transition.whiffed_attack_type, "heist")
        self.assertIsNone(res.daily_state["def"].incoming_attack_from)
        self.assertIsNone(res.daily_state["def"].incoming_attack_type)

        # Targeting a resting player is blocked
        blocked = self._powerup(res.daily_state, "other", "steal", "def")
        self.assertEqual(blocked.transition.rejection_reason, "target_resting")

        # Post-solve rest is rejected
        solved = self._solve({}, "p1", ordinary_points=100).daily_state
        bad_rest = self._powerup(solved, "p1", "rest")
        self.assertEqual(bad_rest.transition.rejection_reason, "already_answered")

    def test_invalid_attack_targets_rejected(self):
        self.assertEqual(
            self._powerup({}, "p1", "steal", "p1").transition.rejection_reason,
            "invalid_target",
        )
        self.assertEqual(
            self._powerup({}, "p1", "steal", None).transition.rejection_reason,
            "invalid_target",
        )

    def test_audit_and_derived_events_are_noops_in_reducer_and_simulator(self):
        for ptype in (
            "discard:shield",
            "shield_bonus",
            "item_grant:heist",
            "admin_grant:heist",
        ):
            res = self._powerup({}, "p1", ptype)
            self.assertIsNone(res.transition.rejection_reason)

        q = Question("2+2?", "4", "Math", 100)
        sim = DailyGameSimulator(
            question=q,
            answers=["4"],
            hint_timestamp=None,
            events=[
                PowerUpEvent("2026-12-07 09:00:00", "p1", "discard:shield", None),
                PowerUpEvent("2026-12-07 09:30:00", "p1", "admin_grant:steal", None),
                GuessEvent("2026-12-07 10:00:00", "p1", "4"),
                PowerUpEvent("2026-12-07 20:00:00", "p1", "shield_bonus", None),
                PowerUpEvent("2026-12-07 20:00:01", "p1", "item_grant:boost", None),
            ],
            initial_player_states={"p1": Player(id="p1", name="P1", score=0)},
            config=self.config,
        )
        results = sim.run(apply_end_of_day=True)
        self.assertEqual(results["p1"]["score_earned"], 140)

    # --- Target Selection Helpers ---

    def test_resolve_heist_target_fallthrough_and_tiebreakers(self):
        players = {
            "leader": Player(id="leader", name="L", score=500, answer_streak=5),
            "tie_high": Player(id="tie_high", name="TH", score=400, answer_streak=4),
            "tie_low_b": Player(id="tie_low_b", name="TB", score=400, answer_streak=2),
            "tie_low_a": Player(id="tie_low_a", name="TA", score=400, answer_streak=2),
        }
        # Normal lock -> leader
        self.assertEqual(
            self.reducer.resolve_heist_target({}, "tie_low_a", players), "leader"
        )
        # Leader is attacker -> falls through to tie_high (higher streak at 400)
        self.assertEqual(
            self.reducer.resolve_heist_target({}, "leader", players), "tie_high"
        )
        # Leader resting, tie_high already attacked -> tie_low_a beats tie_low_b by id
        st = {
            "leader": DailyPlayerState(is_resting=True),
            "tie_high": DailyPlayerState(
                incoming_attack_from="x", incoming_attack_type="steal"
            ),
        }
        self.assertEqual(
            self.reducer.resolve_heist_target(st, "other", players), "tie_low_a"
        )

    def test_pick_pickpocket_target_prefers_acted_today_then_active_and_weights_by_score(
        self,
    ):
        rng = random.Random(7)
        # Tier 1: acted-today beats 3-day-active non-participants and dormant players.
        target = self.reducer.pick_pickpocket_target(
            daily_state={"p2": DailyPlayerState(guesses_count=1)},
            attacker_id="p1",
            candidate_ids=["p1", "p2", "p3_recent_only", "p4_dormant"],
            active_ids={"p3_recent_only"},
            scores={"p2": 50, "p3_recent_only": 9999, "p4_dormant": 9999},
            rng=rng,
        )
        self.assertEqual(target, "p2")

        # Tier 2: when nobody else acted today, prefers 3-day-active over dormant.
        recent_target = self.reducer.pick_pickpocket_target(
            daily_state={},
            attacker_id="p1",
            candidate_ids=["p1", "p3_recent_only", "p4_dormant"],
            active_ids={"p3_recent_only"},
            scores={"p3_recent_only": 100, "p4_dormant": 9999},
            rng=rng,
        )
        self.assertEqual(recent_target, "p3_recent_only")

        # Tier 3: falls back to eligible dormant players when no active player exists.
        fallback = self.reducer.pick_pickpocket_target(
            daily_state={},
            attacker_id="p1",
            candidate_ids=["p1", "p4_dormant"],
            active_ids=set(),
            rng=rng,
        )
        self.assertEqual(fallback, "p4_dormant")

        # Standings-score weighting: 900-pt leader is picked ~90% over 100-pt trailer,
        # and zero-score ties still resolve cleanly via max(1, score).
        sample_rng = random.Random(123)
        draws = [
            self.reducer.pick_pickpocket_target(
                daily_state={
                    "leader": DailyPlayerState(guesses_count=1),
                    "trailer": DailyPlayerState(guesses_count=1),
                },
                attacker_id="p1",
                candidate_ids=["p1", "leader", "trailer"],
                scores={"leader": 900, "trailer": 100},
                rng=sample_rng,
            )
            for _ in range(200)
        ]
        self.assertGreater(draws.count("leader"), 150)
        zero_draw = self.reducer.pick_pickpocket_target(
            daily_state={},
            attacker_id="p1",
            candidate_ids=["p1", "a", "b"],
            scores={"a": 0, "b": 0},
            rng=sample_rng,
        )
        self.assertIn(zero_draw, {"a", "b"})
        self.assertEqual(
            self.reducer.item_weights_front, (45.0, 30.0, 25.0, 0.0, 0.0, 0.0, 0.0)
        )

    # --- 3-Step 8:00 PM Mystery Box Settlement ---

    def test_settle_mystery_boxes_three_step_sequence_and_heist_cap(self):
        # Force 100% Heist weight in Back tier to stress-test the global cap of 1.
        cfg = make_config(
            item_weights_front="100,0,0,0,0,0,0",  # always freebie
            item_weights_mid="0,0,0,100,0,0,0",  # always steal
            item_weights_back="0,0,0,0,50,50,0",  # boost or heist
        )
        reducer = DailyGameReducer(cfg)

        # Standings: p1 (Front, r=0.0), p2 (Mid, r=0.33), p3 (Back, r=0.67->Mid),
        # p4 (Back, r=0.80), p5 (Back, r=1.0), p6 (absent broken streak), p7 (absent grace)
        standings = {
            "p1": 500,
            "p2": 400,
            "p3": 300,
            "p4": 100,
            "p5": 50,
            "p6": 200,
            "p7": 250,
        }
        initial_banks = {
            "p1": ["heist", "freebie"],  # Slot 1 Heist will rotate out in Step 2!
            "p2": ["freebie"],
            "p3": ["shield", "boost"],  # Wrong guesser whose streak breaks in Step 1
            "p4": [],
            "p5": [],
            "p6": ["heist"],  # Dormant broken streak -> cleared in Step 1!
            "p7": ["shield"],  # Absent on grace day -> untouched
        }
        daily_state = {
            "p1": DailyPlayerState(is_correct=True),
            "p2": DailyPlayerState(is_resting=True),
            "p3": DailyPlayerState(guesses_count=1),  # active wrong guesser
            "p4": DailyPlayerState(is_correct=True),
            "p5": DailyPlayerState(guesses_count=1),
        }

        # Use deterministic RNG that always picks the highest-weight / second item (heist)
        class AlwaysMaxRng:
            @staticmethod
            def choices(population, weights, k=1):
                # Prefer heist if its weight > 0, else first positive-weight item
                heist_i = population.index("heist")
                if weights[heist_i] > 0:
                    return ["heist"]
                for item, w in zip(population, weights):
                    if w > 0:
                        return [item]
                return [population[0]]

        settlement = reducer.settle_mystery_boxes(
            item_banks=initial_banks,
            daily_state=daily_state,
            streak_resets={"p3", "p6"},
            standings_scores=standings,
            rng=AlwaysMaxRng(),
        )

        # Step 1: p6 cleared to [] and did not participate -> stays []
        self.assertEqual(settlement.item_banks["p6"], [])
        self.assertIn("p6", settlement.cleared_banks)
        # Step 1 + Step 3: p3 cleared stale items then still rolled 1 fresh box
        self.assertIn("p3", settlement.cleared_banks)
        self.assertEqual(len(settlement.item_banks["p3"]), 1)
        # Grace-day absent p7 untouched
        self.assertEqual(settlement.item_banks["p7"], ["shield"])
        self.assertNotIn("p7", settlement.granted_items)
        # Step 2: p1 rotated out Slot 1 'heist', then rolled Front 'freebie'
        self.assertEqual(settlement.rotated_out["p1"], "heist")
        self.assertEqual(settlement.item_banks["p1"], ["freebie", "freebie"])
        # Step 3: Bottom-up! p5 (lowest score=50, Back) gets the single Heist;
        # p4 (score=100, Back) sees Heist already in circulation and gets Boost instead.
        self.assertEqual(settlement.granted_items["p5"], "heist")
        self.assertEqual(settlement.granted_items["p4"], "boost")
        total_heists = sum(b.count("heist") for b in settlement.item_banks.values())
        self.assertEqual(total_heists, 1)

        # Idempotency: already_granted skips re-granting
        settlement2 = reducer.settle_mystery_boxes(
            item_banks=settlement.item_banks,
            daily_state=daily_state,
            streak_resets={"p3", "p6"},
            standings_scores=standings,
            already_granted=set(settlement.granted_items.keys()),
            rng=AlwaysMaxRng(),
        )
        self.assertEqual(settlement2.granted_items, {})
        self.assertEqual(settlement2.item_banks["p5"], ["heist"])

    def test_settle_mystery_boxes_includes_item_users_without_guess_or_rest(self):
        cfg = make_config(item_weights_front="100,0,0,0,0,0,0")
        reducer = DailyGameReducer(cfg)
        standings = {
            "freebie_user": 100,
            "shield_user": 100,
            "boost_user": 100,
            "attacker": 100,
            "target_only": 100,
        }
        daily_state = {
            "freebie_user": DailyPlayerState(freebie_count=1),
            "shield_user": DailyPlayerState(shield_tier=1),
            "boost_user": DailyPlayerState(item_multiplier=0.25),
            "attacker": DailyPlayerState(outgoing_targets=["target_only"]),
            "target_only": DailyPlayerState(
                incoming_attack_from="attacker", incoming_attack_type="steal"
            ),
        }

        settlement = reducer.settle_mystery_boxes(
            item_banks={},
            daily_state=daily_state,
            standings_scores=standings,
        )

        self.assertEqual(
            set(settlement.granted_items.keys()),
            {"freebie_user", "shield_user", "boost_user", "attacker"},
        )
        self.assertNotIn("target_only", settlement.granted_items)

    def test_settle_mystery_boxes_clears_inactive_ids_and_frees_heist(self):
        cfg = make_config(
            item_weights_front="100,0,0,0,0,0,0",
            item_weights_back="0,0,0,0,0,100,0",
        )
        reducer = DailyGameReducer(cfg)
        standings = {"leader": 300, "dormant": 200, "trailer": 100}
        daily_state = {"trailer": DailyPlayerState(is_correct=True)}

        settlement = reducer.settle_mystery_boxes(
            item_banks={"dormant": ["heist"]},
            daily_state=daily_state,
            inactive_ids={"dormant"},
            standings_scores=standings,
        )

        self.assertEqual(settlement.item_banks["dormant"], [])
        self.assertIn("dormant", settlement.cleared_banks)
        self.assertEqual(settlement.granted_items["trailer"], "heist")
        self.assertEqual(settlement.item_banks["trailer"], ["heist"])

    def test_settle_mystery_boxes_clears_only_heist_after_one_missed_day(self):
        cfg = make_config(
            item_weights_front="100,0,0,0,0,0,0",
            item_weights_back="0,0,0,0,0,100,0",
        )
        reducer = DailyGameReducer(cfg)
        standings = {"leader": 400, "trailer": 100}
        # casual_combo missed 1 day (not in streak_resets or inactive_ids) holding
        # ["boost", "heist"]; only "heist" is stripped while "boost" remains.
        # active_holder played today holding ["heist"]; keeps it when Heist is
        # already held (tested separately below).
        settlement = reducer.settle_mystery_boxes(
            item_banks={
                "casual_combo": ["boost", "heist"],
                "grace_shield": ["shield"],
            },
            daily_state={
                "leader": DailyPlayerState(is_correct=True),
                "trailer": DailyPlayerState(guesses_count=1),
            },
            standings_scores=standings,
        )

        self.assertEqual(settlement.item_banks["casual_combo"], ["boost"])
        self.assertIn("casual_combo", settlement.cleared_banks)
        self.assertEqual(settlement.item_banks["grace_shield"], ["shield"])
        self.assertNotIn("grace_shield", settlement.cleared_banks)
        # Heist freed in Step 1 is immediately available for trailer in Step 3.
        self.assertEqual(settlement.granted_items["trailer"], "heist")
        self.assertEqual(settlement.item_banks["trailer"], ["heist"])

        # An active participant holding Heist in Slot 1 keeps it across tonight's roll
        # while Heist weight zeroes out and normalizes to remaining Back weights.
        reducer_with_fallback = DailyGameReducer(
            make_config(
                item_weights_front="100,0,0,0,0,0,0",
                item_weights_back="0,0,0,0,50,50,0",
            )
        )
        settlement_active = reducer_with_fallback.settle_mystery_boxes(
            item_banks={"trailer": ["heist"]},
            daily_state={
                "leader": DailyPlayerState(is_correct=True),
                "trailer": DailyPlayerState(is_resting=True),
            },
            standings_scores=standings,
        )
        self.assertEqual(settlement_active.item_banks["trailer"], ["heist", "boost"])


if __name__ == "__main__":
    unittest.main()
