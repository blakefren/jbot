"""Parity contracts for slash-command and Quick Action workflows."""

import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from data.readers.question import Question
from db.database import Database
from src.cogs.admin import Admin
from src.cogs.power import Power
from src.cogs.quick_actions import (
    AddAnswerConfirmationView,
    AddAnswerModal,
    AnswerModal,
    ItemConfirmView,
    RefundModal,
    RestConfirmationView,
    SkipConfirmationView,
    StealTargetSelectView,
)
from src.cogs.trivia import Trivia
from src.core.data_manager import DataManager
from src.core.game_runner import GameRunner
from src.core.player_manager import PlayerManager
from src.core.state import DailyPlayerState
from tests.src.cogs._game_stack import build_game_stack
from tests.src.core._powerup_helpers import make_config


class TestCommandAndButtonParity(unittest.IsolatedAsyncioTestCase):
    def _make_stack(self):
        db = Database(":memory:")
        data_manager = DataManager(db)
        player_manager = PlayerManager(data_manager)

        for player_id, name in (
            ("100", "Admin"),
            ("101", "Attacker"),
            ("202", "Target"),
        ):
            player_manager.get_or_create_player(player_id, name)
        player_manager.set_streak("101", 8)
        player_manager.set_streak("202", 3)

        question = Question("What is 2 + 2?", "4", "Math", 100)
        daily_question_id = data_manager.log_daily_question(question)
        _, _, question_db_id = data_manager.get_todays_daily_question()
        config = make_config()
        config.is_seasons_enabled.return_value = False

        with patch("src.core.game_runner.ConfigReader", return_value=config), patch(
            "src.core.powerup.ConfigReader", return_value=config
        ):
            game = GameRunner(MagicMock(), data_manager, player_manager)

        game.daily_q = question
        game.daily_question_id = daily_question_id
        game.question_db_id = question_db_id
        game._build_guess_handler()
        return db, data_manager, player_manager, game

    @staticmethod
    def _interaction(user_id: int):
        interaction = MagicMock()
        interaction.user.id = user_id
        interaction.user.display_name = "Target" if user_id == 202 else "Attacker"
        interaction.user.mention = f"<@{user_id}>"
        interaction.response.defer = AsyncMock()
        interaction.response.edit_message = AsyncMock()
        interaction.response.send_message = AsyncMock()
        interaction.response.send_modal = AsyncMock()
        interaction.followup.send = AsyncMock()
        interaction.channel.send = AsyncMock()
        interaction.edit_original_response = AsyncMock()
        return interaction

    @staticmethod
    def _game_snapshot(data_manager, player_manager, game):
        players = {
            player_id: (
                player_manager.get_player(player_id).score,
                player_manager.get_player(player_id).season_score,
                player_manager.get_player(player_id).answer_streak,
                player_manager.get_player(player_id).pending_rest_multiplier,
            )
            for player_id in ("100", "101", "202")
        }
        guesses = tuple(
            (row["player_id"], row["guess_text"], row["is_correct"])
            for row in data_manager.get_guesses_for_daily_question(
                game.daily_question_id
            )
        )
        powerups = tuple(
            (
                row["user_id"],
                row["powerup_type"],
                row["target_user_id"],
                row["question_id"],
                row["event_sequence"],
            )
            for row in data_manager.get_powerup_usages_for_question(
                game.daily_question_id
            )
        )
        daily_state = {
            player_id: state
            for player_id, state in game.managers["powerup"]
            .snapshot_transaction_state()
            .items()
            if state != DailyPlayerState()
        }
        alternatives = tuple(data_manager.get_alternative_answers(game.question_db_id))
        adjustments = tuple(
            (row["player_id"], row["amount"], row["reason"])
            for row in data_manager._db.execute_query(
                "SELECT player_id, amount, reason FROM score_adjustments ORDER BY id"
            )
        )
        return players, guesses, powerups, daily_state, alternatives, adjustments

    async def _run_answer(self, use_button: bool, guess: str, bank=None):
        db, data_manager, player_manager, game = self._make_stack()
        if bank:
            player_manager.set_item_bank("202", list(bank))
        bot = SimpleNamespace(game=game)
        try:
            if use_button:
                interaction = self._interaction(202)
                modal = AnswerModal(bot, game.daily_q.question, 202)
                modal.answer_input._value = guess
                await modal.on_submit(interaction)
                private = [
                    call.args[0] for call in interaction.followup.send.call_args_list
                ]
                has_views = [
                    "view" in call.kwargs
                    for call in interaction.followup.send.call_args_list
                ]
                public = [
                    call.args[0] for call in interaction.channel.send.call_args_list
                ]
                interaction.response.defer.assert_awaited_once_with(ephemeral=True)
            else:
                cog = Trivia(bot)
                ctx = MagicMock()
                ctx.author.id = 202
                ctx.author.display_name = "Target"
                ctx.author.mention = "<@202>"
                ctx.interaction.response.defer = AsyncMock()
                ctx.interaction.followup.send = AsyncMock()
                ctx.channel.send = AsyncMock()
                await cog.answer.callback(cog, ctx, guess=guess)
                private = [
                    call.args[0]
                    for call in ctx.interaction.followup.send.call_args_list
                ]
                has_views = [
                    "view" in call.kwargs
                    for call in ctx.interaction.followup.send.call_args_list
                ]
                public = [call.args[0] for call in ctx.channel.send.call_args_list]
                ctx.interaction.response.defer.assert_awaited_once_with(ephemeral=True)

            return (
                private,
                has_views,
                public,
                self._game_snapshot(data_manager, player_manager, game),
            )
        finally:
            db.close()

    async def test_answer_slash_and_modal_have_matching_outcomes(self):
        for guess, bank in (
            ("wrong", None),
            ("4", None),
            ("wrong", ["steal", "boost"]),
            ("4", ["boost"]),
        ):
            with self.subTest(guess=guess, bank=bank):
                slash = await self._run_answer(False, guess, bank=bank)
                button = await self._run_answer(True, guess, bank=bank)
                self.assertEqual(button, slash)
                self.assertEqual(slash[1], [bool(bank)])

    async def _run_rest(self, route: str):
        db, data_manager, player_manager, game = self._make_stack()
        bot = SimpleNamespace(game=game, send_message=AsyncMock())
        try:
            if route == "slash":
                cog = Power(bot)
                ctx = MagicMock()
                ctx.author.id = 101
                ctx.interaction = MagicMock()
                await cog.rest.callback(cog, ctx)
                messages = [
                    (call.args[0], not call.kwargs.get("ephemeral", False))
                    for call in bot.send_message.await_args_list
                ]
            else:
                view = RestConfirmationView(bot)
                button = next(
                    child
                    for child in view.children
                    if getattr(child, "custom_id", None) == "rest_confirm"
                )
                interaction = self._interaction(101)
                await button.callback(interaction)
                messages = [
                    (interaction.channel.send.call_args.args[0], True),
                    (interaction.followup.send.call_args.args[0], False),
                ]

            return messages, self._game_snapshot(data_manager, player_manager, game)
        finally:
            db.close()

    async def test_rest_slash_and_button_outcomes_match(self):
        slash = await self._run_rest("slash")
        button = await self._run_rest("button")
        self.assertEqual(button, slash)

    async def _run_use_steal(self, route: str):
        db, data_manager, player_manager, game = self._make_stack()
        game.handle_guess(202, "Target", "4")
        player_manager.set_item_bank("101", ["steal", "boost"])
        bot = SimpleNamespace(game=game, send_message=AsyncMock())
        try:
            if route == "slash":
                cog = Power(bot)
                ctx = MagicMock()
                ctx.author.id = 101
                ctx.interaction = MagicMock()
                await cog.use.callback(cog, ctx, target=SimpleNamespace(id=202))
                public = [
                    call.args[0]
                    for call in bot.send_message.await_args_list
                    if not call.kwargs.get("ephemeral", False)
                ]
            else:
                view = StealTargetSelectView(
                    bot,
                    "101",
                    game.managers["powerup"].get_valid_steal_targets("101"),
                )
                select = next(
                    child
                    for child in view.children
                    if getattr(child, "custom_id", None) == "powerups:steal_select"
                )
                select._values = ["202"]
                interaction = self._interaction(101)
                await select.callback(interaction)
                public = [
                    call.args[0] for call in interaction.channel.send.await_args_list
                ]

            return (
                public,
                player_manager.get_item_bank("101"),
                self._game_snapshot(data_manager, player_manager, game),
            )
        finally:
            db.close()

    async def test_use_slash_and_power_ups_menu_outcomes_match(self):
        slash = await self._run_use_steal("slash")
        button = await self._run_use_steal("button")
        self.assertEqual(button, slash)
        self.assertEqual(len(slash[0]), 1)
        self.assertIn("**Steal** landed on <@202>", slash[0][0])
        self.assertEqual(slash[1], ["boost"])

    async def _run_item_confirm(
        self, route: str, action: str, bank: list[str], actor_answered: bool = False
    ):
        db, data_manager, player_manager, game = self._make_stack()
        if actor_answered:
            game.handle_guess(101, "Attacker", "4")
        player_manager.set_item_bank("101", list(bank))
        bot = SimpleNamespace(game=game, send_message=AsyncMock())
        try:
            if route == "slash":
                cog = Power(bot)
                ctx = MagicMock()
                ctx.author.id = 101
                ctx.interaction = MagicMock()
                if action == "discard":
                    await cog.discard.callback(cog, ctx)
                else:
                    await cog.use.callback(cog, ctx)
                public = [
                    call.args[0]
                    for call in bot.send_message.await_args_list
                    if not call.kwargs.get("ephemeral", False)
                ]
            else:
                view = ItemConfirmView(bot, "101", bank[0], action=action)
                button = next(
                    child
                    for child in view.children
                    if getattr(child, "custom_id", None) == "powerups:confirm"
                )
                interaction = self._interaction(101)
                await button.callback(interaction)
                public = [
                    call.args[0] for call in interaction.channel.send.await_args_list
                ]

            return (
                public,
                player_manager.get_item_bank("101"),
                self._game_snapshot(data_manager, player_manager, game),
            )
        finally:
            db.close()

    async def test_use_item_confirm_slash_and_menu_outcomes_match(self):
        for item, actor_answered, expected_public in (
            ("shield", False, 0),
            ("boost", True, 1),
        ):
            with self.subTest(item=item, actor_answered=actor_answered):
                slash = await self._run_item_confirm(
                    "slash", "use", [item, "freebie"], actor_answered=actor_answered
                )
                button = await self._run_item_confirm(
                    "button", "use", [item, "freebie"], actor_answered=actor_answered
                )
                self.assertEqual(button, slash)
                self.assertEqual(len(slash[0]), expected_public)
                self.assertEqual(slash[1], ["freebie"])

    async def test_discard_slash_and_menu_outcomes_match(self):
        slash = await self._run_item_confirm("slash", "discard", ["shield", "heist"])
        button = await self._run_item_confirm("button", "discard", ["shield", "heist"])
        self.assertEqual(button, slash)
        self.assertEqual(slash[0], [])
        self.assertEqual(slash[1], ["heist"])

    async def _run_refund(self, use_button: bool):
        db, data_manager, player_manager, game = self._make_stack()
        bot = SimpleNamespace(
            game=game, data_manager=data_manager, player_manager=player_manager
        )
        member = SimpleNamespace(id=202, display_name="Target", mention="<@202>")
        try:
            if use_button:
                modal = RefundModal(bot, member)
                modal.amount_input._value = "25"
                modal.streak_input._value = "4"
                modal.reason_input._value = "Correction"
                interaction = self._interaction(100)
                await modal.on_submit(interaction)
                public = interaction.channel.send.call_args.args[0]
            else:
                cog = Admin(bot)
                ctx = MagicMock()
                ctx.author.id = 100
                ctx.send = AsyncMock()
                await cog.refund.callback(cog, ctx, member, 25, 4, reason="Correction")
                public = ctx.send.call_args.args[0]

            return public, self._game_snapshot(data_manager, player_manager, game)
        finally:
            db.close()

    async def test_refund_slash_and_modal_have_matching_persistence(self):
        slash_message, slash_state = await self._run_refund(False)
        button_message, button_state = await self._run_refund(True)
        self.assertEqual(button_message.removeprefix("✅ "), slash_message)
        self.assertEqual(button_state, slash_state)

    async def _run_add_answer(self, use_button: bool):
        db, data_manager, player_manager, game = self._make_stack()
        game.handle_guess(202, "Target", "Accepted spelling")

        morning_task = MagicMock()
        evening_task = MagicMock()
        morning_task.is_running.return_value = False
        evening_task.is_running.return_value = False
        bot = SimpleNamespace(
            game=game,
            data_manager=data_manager,
            player_manager=player_manager,
            morning_message_task=morning_task,
            evening_message_task=evening_task,
        )
        try:
            if use_button:
                modal = AddAnswerModal(bot)
                modal.answer_input._value = "Accepted spelling"
                preview_interaction = self._interaction(100)
                await modal.on_submit(preview_interaction)
                view = preview_interaction.followup.send.call_args.kwargs["view"]
                button = next(
                    child
                    for child in view.children
                    if getattr(child, "custom_id", None) == "admin:add_answer_apply"
                )
                apply_interaction = self._interaction(100)
                await button.callback(apply_interaction)
                public = apply_interaction.channel.send.call_args.args[0]
            else:
                cog = Admin(bot)
                ctx = MagicMock()
                ctx.author.id = 100
                ctx.interaction.response.defer = AsyncMock()
                ctx.interaction.followup.send = AsyncMock()
                ctx.channel.send = AsyncMock()
                await cog.add_answer.callback(
                    cog, ctx, answer_text="Accepted spelling", apply=True
                )
                public = ctx.channel.send.call_args.args[0]

            return public, self._game_snapshot(data_manager, player_manager, game)
        finally:
            db.close()

    async def test_answer_correction_slash_and_modal_have_matching_outcomes(self):
        slash_message, slash_state = await self._run_add_answer(False)
        button_message, button_state = await self._run_add_answer(True)
        self.assertEqual(button_message, slash_message)
        self.assertEqual(button_state, slash_state)

    async def _run_skip(self, use_button: bool):
        stack = build_game_stack(self, players=(("100", "Alice"),))
        stack.question_selector.get_random_question.return_value = Question(
            "New question?", "NewAnswer", "Trivia", 200
        )
        bot = SimpleNamespace(
            game=stack.game,
            config=stack.config,
            get_player_role_mention=lambda guild: "<@&999>\n",
        )
        if use_button:
            view = SkipConfirmationView(bot)
            button = next(
                child
                for child in view.children
                if getattr(child, "custom_id", None) == "admin:skip_confirm"
            )
            interaction = self._interaction(100)
            await button.callback(interaction)
            public = [call.args[0] for call in interaction.channel.send.await_args_list]
        else:
            cog = Admin(bot)
            ctx = MagicMock()
            ctx.defer = AsyncMock()
            ctx.send = AsyncMock()
            await cog.skip.callback(cog, ctx)
            public = [call.args[0] for call in ctx.send.await_args_list]
        return public, stack.game.daily_q.question

    async def test_skip_slash_and_confirmation_have_matching_outcomes(self):
        slash = await self._run_skip(False)
        button = await self._run_skip(True)
        self.assertEqual(button, slash)
        self.assertEqual(len(slash[0]), 2)
        self.assertIn("The daily question has been skipped.", slash[0][0])
        self.assertTrue(slash[0][1].startswith("<@&999>\nThe new question is:\n"))
