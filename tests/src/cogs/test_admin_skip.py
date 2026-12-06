import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from data.readers.question import Question
from src.cogs.admin import Admin
from src.cogs.quick_actions import GameActionView
from tests.src.cogs._game_stack import build_game_stack


class TestAdminCog(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.stack = build_game_stack(self, players=(("101", "Alice"),))
        self.bot = MagicMock()
        self.bot.game = self.stack.game
        self.bot.config = self.stack.config
        self.bot.get_player_role_mention.return_value = "<@&999>\n"

    async def test_skip_command_success(self):
        self.stack.question_selector.get_random_question.return_value = Question(
            "Replacement question?", "NewAnswer", "Misc", 200
        )
        mock_ctx = MagicMock()
        mock_ctx.defer = AsyncMock()
        mock_ctx.send = AsyncMock()

        admin_cog = Admin(self.bot)
        await admin_cog.skip.callback(admin_cog, mock_ctx)

        mock_ctx.defer.assert_called_once_with()
        self.assertEqual(mock_ctx.send.await_count, 2)

        reveal_call, new_q_call = mock_ctx.send.await_args_list
        self.assertIn("The daily question has been skipped.", reveal_call.args[0])
        self.assertIn("||**", reveal_call.args[0])
        self.assertIn("4", reveal_call.args[0])

        self.assertTrue(
            new_q_call.args[0].startswith("<@&999>\nThe new question is:\n")
        )
        self.assertIn("Replacement question?", new_q_call.args[0])
        self.assertIsInstance(new_q_call.kwargs["view"], GameActionView)
        self.assertEqual(self.stack.game.daily_q.question, "Replacement question?")

    async def test_skip_command_no_active_question(self):
        self.stack.game.daily_q = None
        mock_ctx = MagicMock()
        mock_ctx.defer = AsyncMock()
        mock_ctx.send = AsyncMock()

        admin_cog = Admin(self.bot)
        await admin_cog.skip.callback(admin_cog, mock_ctx)

        mock_ctx.defer.assert_called_once_with()
        mock_ctx.send.assert_called_once_with("There is no active question to skip.")

    async def test_skip_command_reset_fails_does_not_reveal_answer(self):
        self.stack.question_selector.get_random_question.return_value = None
        mock_ctx = MagicMock()
        mock_ctx.defer = AsyncMock()
        mock_ctx.send = AsyncMock()

        admin_cog = Admin(self.bot)
        await admin_cog.skip.callback(admin_cog, mock_ctx)

        mock_ctx.defer.assert_called_once_with()
        mock_ctx.send.assert_called_once_with(
            "Failed to skip the daily question. Check the logs."
        )
        self.assertEqual(self.stack.game.daily_q.question, "What is 2 + 2?")


if __name__ == "__main__":
    unittest.main()
