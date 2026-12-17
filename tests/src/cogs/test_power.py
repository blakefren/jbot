import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from src.cogs.power import Power
from src.cogs.quick_actions import PowerUpHubView
from tests.src.cogs._game_stack import build_game_stack


class TestPowerCog(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.stack = build_game_stack(
            self, players=(("123", "Attacker"), ("456", "Target"))
        )
        self.game = self.stack.game
        self.data_manager = self.stack.data_manager
        self.player_manager = self.stack.player_manager
        self.player_manager.set_streak("123", 8)
        self.powerups = self.game.managers["powerup"]

        self.bot = SimpleNamespace(game=self.game, send_message=AsyncMock())
        self.cog = Power(self.bot)
        self.ctx = AsyncMock()
        self.ctx.interaction = MagicMock()
        self.ctx.author.id = 123
        self.ctx.author.display_name = "Attacker"

    def _usages(self):
        return [
            (row["user_id"], row["powerup_type"], row["target_user_id"])
            for row in self.data_manager.get_powerup_usages_for_question(
                self.game.daily_question_id
            )
        ]

    async def test_rest_no_active_question(self):
        stack = build_game_stack(self, players=(("123", "Attacker"),), start_day=False)
        bot = SimpleNamespace(game=stack.game, send_message=AsyncMock())
        cog = Power(bot)

        await cog.rest.callback(cog, self.ctx)

        bot.send_message.assert_awaited_once_with(
            "There is no active question right now.",
            interaction=self.ctx.interaction,
            ephemeral=True,
        )
        self.assertEqual(stack.db.execute_query("SELECT * FROM powerup_usage"), [])

    async def test_rest_enabled(self):
        await self.cog.rest.callback(self.cog, self.ctx)

        self.assertEqual(self._usages(), [("123", "rest", None)])
        self.assertTrue(self.powerups.daily_state["123"].is_resting)
        self.assertGreater(self.data_manager.get_pending_multiplier("123"), 0)
        self.assertEqual(self.bot.send_message.await_count, 2)
        public_call, private_call = self.bot.send_message.await_args_list
        self.assertEqual(public_call.kwargs, {"interaction": self.ctx.interaction})
        self.assertEqual(
            private_call.kwargs,
            {"interaction": self.ctx.interaction, "ephemeral": True},
        )
        self.assertIn("4", private_call.args[0])

    async def test_rest_error_is_ephemeral(self):
        """Exception from rest (e.g. PowerUpError) is sent back as an ephemeral reply."""
        await self.cog.rest.callback(self.cog, self.ctx)
        self.bot.send_message.reset_mock()

        await self.cog.rest.callback(self.cog, self.ctx)

        self.ctx.channel.send.assert_not_awaited()
        self.assertEqual(self._usages(), [("123", "rest", None)])
        self.bot.send_message.assert_awaited_once_with(
            "You are already resting today.",
            interaction=self.ctx.interaction,
            ephemeral=True,
        )

    async def test_rest_text_command_sends_dm(self):
        """When invoked as a text command (no interaction), private reveal goes to DM."""
        self.ctx.interaction = None

        await self.cog.rest.callback(self.cog, self.ctx)

        self.assertEqual(self._usages(), [("123", "rest", None)])
        self.ctx.channel.send.assert_awaited_once()
        self.ctx.author.send.assert_awaited_once()
        self.assertIn("4", self.ctx.author.send.await_args.args[0])
        self.bot.send_message.assert_not_awaited()

    async def test_power_group(self):
        """Test the power group command sends help."""
        self.ctx.invoked_subcommand = None
        await self.cog.power.callback(self.cog, self.ctx)
        self.ctx.send_help.assert_awaited_once_with(self.ctx.command)

    async def test_items_opens_private_hub_view(self):
        self.player_manager.set_item_bank("123", ["freebie", "steal"])

        await self.cog.items.callback(self.cog, self.ctx)

        call = self.bot.send_message.await_args
        self.assertIn("▶ **Active:** 🪙 Freebie", call.args[0])
        self.assertIn("⏳ **On Deck:** 🥷 Steal", call.args[0])
        self.assertTrue(call.kwargs["ephemeral"])
        self.assertIsInstance(call.kwargs["view"], PowerUpHubView)

    async def test_items_text_command_dms_bank_without_buttons(self):
        self.ctx.interaction = None
        self.player_manager.set_item_bank("123", ["boost"])

        await self.cog.items.callback(self.cog, self.ctx)

        self.assertIn("🚀 Boost", self.ctx.author.send.await_args.args[0])
        self.bot.send_message.assert_not_awaited()

    async def test_use_private_outcome_is_ephemeral(self):
        self.player_manager.set_item_bank("123", ["steal", "boost"])
        target = SimpleNamespace(id=456)

        await self.cog.use.callback(self.cog, self.ctx, target=target)

        self.assertEqual(self._usages(), [("123", "steal", "456")])
        self.assertEqual(self.player_manager.get_item_bank("123"), ["boost"])
        message = self.bot.send_message.await_args
        self.assertIn("**Steal** set on Target!", message.args[0])
        self.assertTrue(message.kwargs["ephemeral"])

    async def test_use_public_outcome_is_announced(self):
        self.game.handle_guess(456, "Target", "4")
        self.player_manager.set_item_bank("123", ["steal"])

        await self.cog.use.callback(self.cog, self.ctx, target=SimpleNamespace(id=456))

        message = self.bot.send_message.await_args
        self.assertIn("<@123>'s **Steal** landed on <@456>!", message.args[0])
        self.assertNotIn("ephemeral", message.kwargs)

        # Text commands announce public items in the channel and DM private ones.
        self.ctx.interaction = None
        self.player_manager.set_item_bank("123", ["freebie", "boost"])
        await self.cog.use.callback(self.cog, self.ctx)
        self.assertIn(
            "<@123> popped **Freebie**! (+10 pts)",
            self.ctx.channel.send.await_args.args[0],
        )
        await self.cog.use.callback(self.cog, self.ctx)
        self.assertIn("**Boost** activated!", self.ctx.author.send.await_args.args[0])

    async def test_use_errors_are_private(self):
        self.player_manager.set_item_bank("123", ["steal"])

        await self.cog.use.callback(self.cog, self.ctx)

        self.assertIn(
            "/power use target:@player", self.bot.send_message.await_args.args[0]
        )
        self.assertEqual(self.player_manager.get_item_bank("123"), ["steal"])
        self.assertEqual(self._usages(), [])

        self.bot.send_message.reset_mock()
        self.player_manager.set_item_bank("123", ["heist"])
        await self.cog.use.callback(self.cog, self.ctx, target=SimpleNamespace(id=456))
        self.assertIn(
            "does not take a target", self.bot.send_message.await_args.args[0]
        )
        self.assertTrue(self.bot.send_message.await_args.kwargs["ephemeral"])
        self.assertEqual(self.player_manager.get_item_bank("123"), ["heist"])
        self.assertEqual(self._usages(), [])

        self.ctx.interaction = None
        self.ctx.channel.send = AsyncMock()
        self.player_manager.set_item_bank("123", [])
        await self.cog.use.callback(self.cog, self.ctx)
        self.assertIn("empty", self.ctx.author.send.await_args.args[0])
        self.ctx.channel.send.assert_not_awaited()

    async def test_use_and_discard_blocked_overnight(self):
        stack = build_game_stack(self, players=(("123", "Attacker"),), start_day=False)
        bot = SimpleNamespace(game=stack.game, send_message=AsyncMock())
        cog = Power(bot)
        stack.player_manager.set_item_bank("123", ["freebie"])

        await cog.use.callback(cog, self.ctx)
        await cog.discard.callback(cog, self.ctx)

        for call in bot.send_message.await_args_list:
            self.assertEqual(call.args[0], "There is no active question right now.")
        self.assertEqual(stack.player_manager.get_item_bank("123"), ["freebie"])

    async def test_discard_pops_slot_one_privately(self):
        self.player_manager.set_item_bank("123", ["shield", "heist"])

        await self.cog.discard.callback(self.cog, self.ctx)

        self.assertEqual(self.player_manager.get_item_bank("123"), ["heist"])
        self.assertEqual(self._usages(), [("123", "discard:shield", None)])
        message = self.bot.send_message.await_args
        self.assertIn("Discarded 🛡️ **Shield**", message.args[0])
        self.assertTrue(message.kwargs["ephemeral"])

    async def test_power_commands_report_missing_manager(self):
        with patch.dict(self.game.managers, {}, clear=True):
            for command in (self.cog.items, self.cog.use, self.cog.discard):
                self.bot.send_message.reset_mock()
                await command.callback(self.cog, self.ctx)
                self.bot.send_message.assert_awaited_once_with(
                    "Power-ups are not available.",
                    interaction=self.ctx.interaction,
                    ephemeral=True,
                )

    async def test_setup(self):
        """Test the setup function."""
        from src.cogs.power import setup

        mock_bot = MagicMock()
        mock_bot.add_cog = AsyncMock()
        await setup(mock_bot)
        mock_bot.add_cog.assert_called_once()


if __name__ == "__main__":
    unittest.main()
