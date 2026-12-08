"""
Integration test: Rest bonus + retroactive steal isolation.
Proves that DailyGameSimulator excludes rest bonus from steal transfers.
"""

import unittest
from datetime import datetime, timedelta

from data.readers.question import Question
from src.core.daily_game_simulator import DailyGameSimulator
from src.core.events import GuessEvent, PowerUpEvent
from src.core.player import Player
from tests.src.core._powerup_helpers import make_config


class TestRestBonusStealIntegration(unittest.TestCase):
    def test_rest_bonus_excluded_from_retroactive_steal(self):
        config = make_config(rest_multiplier=0.2, steal_ratio=0.25)
        player_a = Player(
            id="player_a",
            name="PlayerA",
            score=0,
            season_score=0,
            answer_streak=1,
            pending_rest_multiplier=0.2,
        )
        player_b = Player(
            id="player_b",
            name="PlayerB",
            score=0,
            season_score=0,
            answer_streak=0,
            pending_rest_multiplier=0.0,
        )
        question = Question(
            question="Test question",
            answer="correct_answer",
            category="TEST",
            clue_value=200,
        )

        now = datetime.now()
        guess_time = now.strftime("%Y-%m-%d %H:%M:%S")
        steal_time = (now + timedelta(hours=2)).strftime("%Y-%m-%d %H:%M:%S")

        events = [
            GuessEvent(
                timestamp=guess_time,
                user_id="player_a",
                guess_text="correct_answer",
            ),
            PowerUpEvent(
                timestamp=steal_time,
                user_id="player_b",
                powerup_type="steal",
                target_user_id="player_a",
            ),
        ]

        simulator = DailyGameSimulator(
            question=question,
            answers=["correct_answer"],
            hint_timestamp=None,
            events=events,
            initial_player_states={"player_a": player_a, "player_b": player_b},
            config=config,
        )
        results = simulator.run(apply_end_of_day=False)

        # Ordinary points: 200 base + 20 try_1 + 10 before_hint + 10 fastest_1 + 6 streak(2) = 246
        # Rest bonus: round(246 * 0.2) = 49 -> 295 total before steal
        # Steal: int(246 * 0.25) = 61 (rest bonus is immune)
        self.assertEqual(results["player_a"]["final_score"], 246 + 49 - 61)
        self.assertEqual(results["player_b"]["final_score"], 61)


if __name__ == "__main__":
    unittest.main()
