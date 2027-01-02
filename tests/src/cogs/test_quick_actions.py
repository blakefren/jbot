import unittest
from datetime import date, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock, patch

from data.readers.question import Question
from src.cogs.quick_actions import (
    AddAnswerModal,
    AddAnswerConfirmationView,
    AdminMenuView,
    AnswerModal,
    EveningActionView,
    GameActionView,
    ItemConfirmView,
    PostGuessPowerUpView,
    PowerUpHubView,
    RefundModal,
    RefundSelectView,
    RestConfirmationView,
    RollPowerUpsView,
    SkipConfirmationView,
    SourceCitationButton,
    StealTargetSelectView,
)
from src.core.guess_display import ALREADY_SOLVED_MESSAGE
from src.core.powerup import STALE_SLOT_MESSAGE
from tests.src.cogs._game_stack import build_game_stack


def make_interaction(user_id, name=None):
    interaction = AsyncMock()
    interaction.user.id = user_id
    interaction.user.display_name = name or str(user_id)
    interaction.user.mention = f"<@{user_id}>"
    return interaction


def find_child(view, custom_id):
    return next(
        child
        for child in view.children
        if getattr(child, "custom_id", None) == custom_id
    )


class QuickActionTestCase(unittest.IsolatedAsyncioTestCase):
    """Builds a real game stack and a bot double wrapping it."""

    players = (("123", "Player"), ("456", "Target"))
    question = None

    def setUp(self):
        self.stack = build_game_stack(
            self, players=self.players, question=self.question
        )
        self._use_stack(self.stack)
        # ConfigReader is an external boundary (reads .env).
        for target in (
            "src.cogs.quick_actions.ConfigReader",
            "src.cfg.main.ConfigReader",
        ):
            patcher = patch(target, return_value=self.stack.config)
            patcher.start()
            self.addCleanup(patcher.stop)

    def _use_stack(self, stack):
        self.stack = stack
        self.game = stack.game
        self.data_manager = stack.data_manager
        self.player_manager = stack.player_manager
        self.powerups = stack.game.managers["powerup"]
        # The Discord bot and its scheduler tasks are the external boundary.
        self.bot = MagicMock()
        self.bot.game = self.game
        self.bot.config = stack.config
        self.bot.player_manager = self.player_manager
        self.bot.data_manager = self.data_manager
        self.bot.get_player_role_mention.return_value = "<@&999>\n"
        self.bot.morning_message_task.is_running.return_value = False
        self.bot.evening_message_task.is_running.return_value = False

    def _set_revealed(self):
        now = datetime.now()
        self.bot.morning_message_task.is_running.return_value = True
        self.bot.evening_message_task.is_running.return_value = True
        self.bot.morning_message_task.next_iteration = now + timedelta(hours=1)
        self.bot.evening_message_task.next_iteration = now + timedelta(hours=12)

    def _log_wrong_guesses(self, player_id, texts, name="Player"):
        for text in texts:
            self.data_manager.log_player_guess(
                str(player_id), name, self.game.daily_question_id, text, False
            )

    def _usages(self):
        return [
            (row["user_id"], row["powerup_type"], row["target_user_id"])
            for row in self.data_manager.get_powerup_usages_for_question(
                self.game.daily_question_id
            )
        ]

    def _alternative_answers(self):
        return self.data_manager.get_alternative_answers(self.game.question_db_id)


class TestGameActionView(QuickActionTestCase):
    """Tests for the GameActionView main button view and answer modal."""

    def _button(self, custom_id, view=None):
        return find_child(view or GameActionView(self.bot), custom_id)

    async def test_answer_button_no_question(self):
        """Test answer button when no question is active."""
        self._use_stack(build_game_stack(self, start_day=False))
        interaction = make_interaction(123)

        await self._button("trivia:answer").callback(interaction)

        interaction.response.send_message.assert_called_once_with(
            "There is no active question.", ephemeral=True
        )
        interaction.response.send_modal.assert_not_called()

    async def test_answer_button_with_question(self):
        """Test answer button opens modal with question displayed."""
        interaction = make_interaction(123)

        await self._button("trivia:answer").callback(interaction)

        modal = interaction.response.send_modal.call_args.args[0]
        self.assertIsInstance(modal, AnswerModal)
        self.assertEqual(modal.question_text, "What is 2 + 2?")
        interaction.response.send_message.assert_not_called()

    async def test_answer_button_blocks_player_who_already_solved(self):
        self.game.handle_guess(123, "Player", "4")
        interaction = make_interaction(123)

        await self._button("trivia:answer").callback(interaction)

        interaction.response.send_message.assert_awaited_once_with(
            ALREADY_SOLVED_MESSAGE, ephemeral=True
        )
        interaction.response.send_modal.assert_not_awaited()

    async def test_answer_button_blocks_player_when_manager_denies_answer(self):
        self.powerups.rest("123", self.game.daily_question_id, "Ans")
        interaction = make_interaction(123)

        await self._button("trivia:answer").callback(interaction)

        interaction.response.send_message.assert_awaited_once()
        self.assertIn(
            "You are resting today",
            interaction.response.send_message.call_args.args[0],
        )
        interaction.response.send_modal.assert_not_awaited()

    async def test_answer_modal_uses_default_placeholder_with_or_without_history(self):
        modal = AnswerModal(self.bot, "Question", 123)
        self.assertEqual(modal.answer_input.placeholder, "Type your answer here...")

        self._log_wrong_guesses(123, [f"wrong guess {i}" for i in range(10)])
        interaction = make_interaction(123)

        await self._button("trivia:answer").callback(interaction)

        modal = interaction.response.send_modal.call_args.args[0]
        self.assertIsInstance(modal, AnswerModal)
        self.assertEqual(modal.answer_input.placeholder, "Type your answer here...")

    async def test_answer_modal_long_history_still_sends_feedback_and_announcement(
        self,
    ):
        for user_id, guess, is_correct in ((201, "nope", False), (202, "4", True)):
            with self.subTest(is_correct=is_correct):
                self._log_wrong_guesses(
                    user_id, [f"guess {i:03d} " + "x" * 100 for i in range(30)]
                )
                interaction = make_interaction(user_id, "Player")
                modal = AnswerModal(self.bot, "Question", user_id)
                modal.answer_input._value = guess

                await modal.on_submit(interaction)

                message = interaction.followup.send.call_args.args[0]
                self.assertLessEqual(len(message), 2000)
                self.assertIn("(truncated)", message)
                self.assertIn("Correct!" if is_correct else "incorrect", message)
                if is_correct:
                    interaction.channel.send.assert_awaited_once()
                else:
                    interaction.channel.send.assert_not_awaited()

    async def test_answer_modal_handles_missing_question_and_already_solved(self):
        empty = build_game_stack(self, start_day=False)
        interaction = make_interaction(123)
        modal = AnswerModal(MagicMock(game=empty.game), "Question", 123)
        modal.answer_input._value = "answer"

        await modal.on_submit(interaction)

        self.assertIn("no active question", interaction.followup.send.call_args.args[0])

        for _ in range(2):
            interaction = make_interaction(123)
            modal = AnswerModal(self.bot, "Question", 123)
            modal.answer_input._value = "4"
            await modal.on_submit(interaction)

        interaction.followup.send.assert_awaited_once_with(
            "You already solved today.", ephemeral=True
        )
        interaction.channel.send.assert_not_awaited()

    async def test_answer_modal_handles_resting_and_unexpected_failures(self):
        self.powerups.rest("123", self.game.daily_question_id, "Ans")
        interaction = make_interaction(123)
        modal = AnswerModal(self.bot, "Question", 123)
        modal.answer_input._value = "4"

        await modal.on_submit(interaction)

        self.assertIn(
            "You are resting today", interaction.followup.send.call_args.args[0]
        )
        self.assertFalse(self.player_manager.get_player("123").score)

        interaction = make_interaction(456)
        modal = AnswerModal(self.bot, "Question", 456)
        modal.answer_input._value = "4"

        with patch.object(
            self.game, "handle_guess", side_effect=RuntimeError("write failed")
        ):
            await modal.on_submit(interaction)

        self.assertIn("error occurred", interaction.followup.send.call_args.args[0])

    async def test_answer_modal_attaches_bank_notice_and_shortcut_button(self):
        self.player_manager.set_item_bank("123", ["steal", "superboost"])
        interaction = make_interaction(123, "Player")
        modal = AnswerModal(self.bot, "Question", 123)
        modal.answer_input._value = "nope"

        await modal.on_submit(interaction)

        msg = interaction.followup.send.call_args.args[0]
        view = interaction.followup.send.call_args.kwargs["view"]
        self.assertIn("Power-ups (2/2):", msg)
        self.assertIn("🥷 **Steal**", msg)
        self.assertIn("🌟 **Superboost**", msg)
        self.assertIn("rotates out tonight", msg)
        self.assertIsInstance(view, PostGuessPowerUpView)
        btn = find_child(view, "guess:powerups")
        self.assertEqual(btn.label, "❓ Power-ups (2/2)")

        # Clicking the shortcut button opens the full ephemeral PowerUpHubView.
        open_interaction = make_interaction(123, "Player")
        await btn.callback(open_interaction)
        hub_msg = open_interaction.response.send_message.call_args.args[0]
        hub_view = open_interaction.response.send_message.call_args.kwargs["view"]
        self.assertIn("▶ **Active:** 🥷 Steal", hub_msg)
        self.assertIsInstance(hub_view, PowerUpHubView)

    async def test_rest_button_shows_confirmation(self):
        """Test rest button shows confirmation view."""
        interaction = make_interaction(123)

        await self._button("trivia:rest").callback(interaction)

        interaction.response.send_message.assert_called_once()
        self.assertIsInstance(
            interaction.response.send_message.call_args.kwargs["view"],
            RestConfirmationView,
        )

    async def test_rest_button_blocks_already_resting_and_unregistered(self):
        interaction = make_interaction(999)
        await self._button("trivia:rest").callback(interaction)
        interaction.response.send_message.assert_called_once()
        self.assertIn(
            "Invalid player.", interaction.response.send_message.call_args.args[0]
        )

        self.powerups.rest("123", self.game.daily_question_id, "Ans")
        interaction = make_interaction(123)
        await self._button("trivia:rest").callback(interaction)
        interaction.response.send_message.assert_called_once()
        self.assertIn(
            "already resting", interaction.response.send_message.call_args.args[0]
        )

    async def test_rest_button_blocks_player_who_already_answered(self):
        self.game.handle_guess(123, "Player", "4")
        interaction = make_interaction(123)

        await self._button("trivia:rest").callback(interaction)

        interaction.response.send_message.assert_called_once()
        self.assertIn(
            "cannot rest", interaction.response.send_message.call_args.args[0]
        )

    async def test_admin_button_permission_denied(self):
        """Test admin button denies access to non-admins."""
        interaction = AsyncMock()
        interaction.user.guild_permissions.administrator = False

        await self._button("trivia:admin").callback(interaction)

        interaction.response.send_message.assert_called_once_with(
            "You don't have permission to access admin functions.", ephemeral=True
        )

    async def test_admin_button_shows_menu(self):
        """Test admin button shows admin menu for admins."""
        interaction = AsyncMock()
        interaction.user.guild_permissions.administrator = True

        await self._button("trivia:admin").callback(interaction)

        interaction.response.send_message.assert_called_once()
        self.assertIsInstance(
            interaction.response.send_message.call_args.kwargs["view"], AdminMenuView
        )

    async def test_view_persistent(self):
        """Test that GameActionView has no timeout for persistence."""
        view = GameActionView(self.bot)
        self.assertIsNone(view.timeout)

    async def test_view_has_all_buttons(self):
        """Test that GameActionView has all expected buttons."""
        view = GameActionView(self.bot)
        custom_ids = {
            item.custom_id for item in view.children if hasattr(item, "custom_id")
        }
        expected_ids = {
            "trivia:answer",
            "trivia:powerups",
            "trivia:rest",
            "trivia:admin",
        }
        self.assertEqual(custom_ids, expected_ids)
        self.assertEqual(find_child(view, "trivia:powerups").label, "❓ Power-ups")
        self.assertEqual(find_child(view, "trivia:rest").label, "😴 Rest")


class TestPowerUpHub(QuickActionTestCase):
    """Private ❓ Power-ups HUD, confirmation, and Steal target flows."""

    players = (("1", "Alice"), ("2", "Bob"), ("3", "Carol"))

    def _bank(self, player_id):
        return self.player_manager.get_item_bank(player_id)

    async def _open_hub(self, player_id="1"):
        interaction = make_interaction(int(player_id))
        await find_child(GameActionView(self.bot), "trivia:powerups").callback(
            interaction
        )
        kwargs = interaction.response.send_message.call_args.kwargs
        self.assertTrue(kwargs["ephemeral"])
        return interaction.response.send_message.call_args.args[0], kwargs["view"]

    @staticmethod
    def _edited(interaction):
        kwargs = interaction.response.edit_message.call_args.kwargs
        return kwargs["content"], kwargs["view"]

    async def _click(self, view, custom_id, player_id="1"):
        interaction = make_interaction(int(player_id))
        await find_child(view, custom_id).callback(interaction)
        return interaction

    async def test_hub_shows_fifo_slots_and_actions(self):
        self.player_manager.set_item_bank("1", ["freebie", "heist"])

        content, view = await self._open_hub()

        self.assertIsInstance(view, PowerUpHubView)
        self.assertIn("(2/2", content)
        self.assertIn("rotates out", content)
        self.assertIn("▶ **Active:** 🪙 Freebie", content)
        self.assertIn("⏳ **On Deck:** 👑 Heist", content)
        self.assertIn("+10 pts", content)
        self.assertIn("steals 30%", content)
        use = find_child(view, "powerups:use")
        self.assertEqual(use.label, "⚡ Use 🪙 Freebie")
        self.assertFalse(use.disabled)
        self.assertFalse(find_child(view, "powerups:discard").disabled)

    async def test_hub_empty_bank_disables_actions(self):
        content, view = await self._open_hub()

        self.assertIn("(0/2)", content)
        self.assertIn("bank is empty", content)
        self.assertTrue(find_child(view, "powerups:use").disabled)
        self.assertTrue(find_child(view, "powerups:discard").disabled)

    async def test_hub_overnight_shows_bank_with_actions_disabled(self):
        self._use_stack(build_game_stack(self, players=self.players, start_day=False))
        self.player_manager.set_item_bank("1", ["boost"])

        content, view = await self._open_hub()

        self.assertIn("🚀 Boost", content)
        self.assertIn("unlock when the next question posts", content)
        self.assertTrue(find_child(view, "powerups:use").disabled)
        self.assertTrue(find_child(view, "powerups:discard").disabled)

    async def test_hub_reports_missing_manager(self):
        interaction = make_interaction(1)
        with patch.dict(self.game.managers, {}, clear=True):
            await find_child(GameActionView(self.bot), "trivia:powerups").callback(
                interaction
            )
        interaction.response.send_message.assert_awaited_once_with(
            "Power-ups are not available.", ephemeral=True
        )

    async def test_private_self_buff_confirms_then_refreshes_with_slot_two(self):
        self.player_manager.set_item_bank("1", ["boost", "shield"])
        _, hub = await self._open_hub()

        use = await self._click(hub, "powerups:use")
        prompt, confirm = self._edited(use)
        self.assertIsInstance(confirm, ItemConfirmView)
        self.assertIn("Use 🚀 **Boost**?", prompt)

        done = await self._click(confirm, "powerups:confirm")
        content, refreshed = self._edited(done)

        self.assertEqual(self._bank("1"), ["shield"])
        self.assertEqual(self._usages(), [("1", "boost", None)])
        self.assertIn("**Boost** activated!", content)
        self.assertIn("▶ **Active:** 🛡️ Shield", content)
        self.assertEqual(
            find_child(refreshed, "powerups:use").label, "⚡ Use 🛡️ Shield"
        )
        done.channel.send.assert_not_awaited()

    async def test_freebie_posts_to_channel_and_awards_score_immediately(self):
        self.player_manager.set_item_bank("1", ["freebie", "shield"])
        score_before = self.player_manager.get_player("1").score

        confirm = ItemConfirmView(self.bot, "1", "freebie")
        done = await self._click(confirm, "powerups:confirm")

        content, _ = self._edited(done)
        self.assertIn("Posted to the channel", content)
        self.assertIn("▶ **Active:** 🛡️ Shield", content)
        public = done.channel.send.call_args.args[0]
        self.assertIn("<@1> popped **Freebie**! (+10 pts)", public)
        self.assertEqual(self.player_manager.get_player("1").score, score_before + 10)

    async def test_public_outcome_posts_to_channel(self):
        self.game.handle_guess(1, "Alice", "4")
        self.player_manager.set_item_bank("1", ["boost"])
        score_before = self.player_manager.get_player("1").score

        confirm = ItemConfirmView(self.bot, "1", "boost")
        done = await self._click(confirm, "powerups:confirm")

        content, _ = self._edited(done)
        self.assertIn("Posted to the channel", content)
        self.assertIn("bank is empty", content)
        public = done.channel.send.call_args.args[0]
        self.assertIn("<@1> popped **Boost**!", public)
        self.assertGreater(self.player_manager.get_player("1").score, score_before)

    async def test_heist_confirmation_names_resolved_leader(self):
        self.player_manager.update_score("2", 500)
        self.player_manager.update_score("3", 100)
        self.player_manager.set_item_bank("1", ["heist"])
        _, hub = await self._open_hub()

        prompt, confirm = self._edited(await self._click(hub, "powerups:use"))
        self.assertIn("Fire 👑 **Heist** on **Bob**?", prompt)

        done = await self._click(confirm, "powerups:confirm")
        content, _ = self._edited(done)
        self.assertIn("**Heist** set on Bob!", content)
        self.assertEqual(self._usages(), [("1", "heist", "2")])

    async def test_steal_opens_sorted_target_picker_and_fires_on_select(self):
        self.player_manager.update_score("3", 300)
        self.player_manager.update_score("2", 100)
        self.player_manager.set_item_bank("1", ["steal"])
        _, hub = await self._open_hub()

        prompt, picker = self._edited(await self._click(hub, "powerups:use"))
        self.assertIsInstance(picker, StealTargetSelectView)
        self.assertIn("25%", prompt)
        select = find_child(picker, "powerups:steal_select")
        self.assertEqual(
            [(o.label, o.value) for o in select.options],
            [("Carol", "3"), ("Bob", "2")],
        )

        interaction = make_interaction(1)
        select._values = ["2"]
        await select.callback(interaction)

        content, _ = self._edited(interaction)
        self.assertIn("**Steal** set on Bob!", content)
        self.assertIn("**Pending Today:**", content)
        self.assertIn("🥷 **Steal** on **Bob**", content)
        self.assertEqual(self._usages(), [("1", "steal", "2")])

        # Re-opening the menu still shows the pending delayed attack and target.
        reopened_content, _ = await self._open_hub()
        self.assertIn("**Pending Today:**", reopened_content)
        self.assertIn("🥷 **Steal** on **Bob**", reopened_content)

        empty = StealTargetSelectView(self.bot, "1", [])
        self.assertTrue(find_child(empty, "powerups:steal_select").disabled)
        interaction = make_interaction(1)
        find_child(empty, "powerups:steal_select")._values = []
        await find_child(empty, "powerups:steal_select").callback(interaction)
        self.assertIn("No target selected", self._edited(interaction)[0])

    async def test_blocked_item_and_back_buttons_return_to_hub(self):
        self.powerups.rest("1", self.game.daily_question_id, "4")
        self.player_manager.set_item_bank("1", ["boost", "freebie"])
        _, hub = await self._open_hub()

        content, refreshed = self._edited(await self._click(hub, "powerups:use"))
        self.assertIn("⚠️ You are resting today", content)
        self.assertIsInstance(refreshed, PowerUpHubView)
        self.assertEqual(self._bank("1"), ["boost", "freebie"])

        for view, back_id in (
            (ItemConfirmView(self.bot, "1", "boost"), "powerups:back"),
            (
                StealTargetSelectView(self.bot, "1", [("2", "Bob")]),
                "powerups:steal_back",
            ),
        ):
            content, back_view = self._edited(await self._click(view, back_id))
            self.assertIsInstance(back_view, PowerUpHubView)
            self.assertIn("▶ **Active:** 🚀 Boost", content)

    async def test_discard_requires_confirmation_and_skips_to_slot_two(self):
        self.player_manager.set_item_bank("1", ["shield", "steal"])
        _, hub = await self._open_hub()

        prompt, confirm = self._edited(await self._click(hub, "powerups:discard"))
        self.assertIn("Discard 🛡️ **Shield** from Slot 1?", prompt)
        self.assertEqual(self._bank("1"), ["shield", "steal"])
        self.assertEqual(
            find_child(confirm, "powerups:confirm").label, "🗑️ Confirm Discard"
        )

        content, _ = self._edited(await self._click(confirm, "powerups:confirm"))
        self.assertIn("Discarded 🛡️ **Shield**", content)
        self.assertIn("▶ **Active:** 🥷 Steal", content)
        self.assertEqual(self._bank("1"), ["steal"])
        self.assertEqual(self._usages(), [("1", "discard:shield", None)])

    async def test_stale_confirmations_never_fire_a_different_item(self):
        self.player_manager.set_item_bank("1", ["freebie", "heist"])
        use_confirm = ItemConfirmView(self.bot, "1", "freebie")
        discard_confirm = ItemConfirmView(self.bot, "1", "freebie", action="discard")
        self.powerups.discard_active_item("1", self.game.daily_question_id)

        for confirm in (use_confirm, discard_confirm):
            content, _ = self._edited(await self._click(confirm, "powerups:confirm"))
            self.assertIn(STALE_SLOT_MESSAGE, content)
        self.assertEqual(self._bank("1"), ["heist"])
        self.assertEqual(self._usages(), [("1", "discard:freebie", None)])

        # A hub opened before the bank changed refuses to open a prompt.
        hub = PowerUpHubView(self.bot, "1")
        self.player_manager.set_item_bank("1", ["boost"])
        content, _ = self._edited(await self._click(hub, "powerups:use"))
        self.assertIn("Your bank changed", content)

    async def test_unexpected_failure_keeps_bank_and_reports_error(self):
        self.player_manager.set_item_bank("1", ["freebie"])
        for action in ("use", "discard"):
            with self.subTest(action=action):
                confirm = ItemConfirmView(self.bot, "1", "freebie", action=action)
                with patch.object(
                    self.data_manager,
                    "log_powerup_usage",
                    side_effect=RuntimeError("write failed"),
                ):
                    interaction = await self._click(confirm, "powerups:confirm")

                self.assertIn("Something went wrong", self._edited(interaction)[0])
                self.assertEqual(self._bank("1"), ["freebie"])
                self.assertEqual(
                    getattr(self.powerups.daily_state.get("1"), "freebie_count", 0), 0
                )

    async def test_menus_handle_missing_manager(self):
        self.player_manager.set_item_bank("1", ["freebie"])
        hub = PowerUpHubView(self.bot, "1")
        views = (
            (hub, "powerups:use"),
            (hub, "powerups:discard"),
            (ItemConfirmView(self.bot, "1", "freebie"), "powerups:confirm"),
            (
                ItemConfirmView(self.bot, "1", "freebie", action="discard"),
                "powerups:confirm",
            ),
        )
        with patch.dict(self.game.managers, {}, clear=True):
            for view, custom_id in views:
                interaction = await self._click(view, custom_id)
                self.assertEqual(
                    self._edited(interaction),
                    ("Power-ups are not available.", None),
                )
        self.assertEqual(self._bank("1"), ["freebie"])


class TestQuickActionPowerupCallbacks(QuickActionTestCase):
    players = (("attacker", "Attacker", 8), ("target", "Target"))
    question = Question("Question", "Answer", "Test", 100)

    async def test_rest_confirmation_handles_no_question(self):
        self._use_stack(build_game_stack(self, start_day=False))
        button = find_child(RestConfirmationView(self.bot), "rest_confirm")
        interaction = make_interaction("attacker")

        await button.callback(interaction)

        interaction.followup.send.assert_awaited_once_with(
            "There is no active question right now.", ephemeral=True
        )

    async def test_rest_confirmation_handles_missing_manager(self):
        button = find_child(RestConfirmationView(self.bot), "rest_confirm")
        interaction = make_interaction("attacker")

        # GameRunner always registers a powerup manager; emptying the registry
        # exercises the defensive branch.
        with patch.dict(self.game.managers, {}, clear=True):
            await button.callback(interaction)

        interaction.followup.send.assert_awaited_once_with(
            "Power-ups are not available.", ephemeral=True
        )
        self.assertEqual(self._usages(), [])

    async def test_rest_confirmation_persists_and_sends_both_messages(self):
        button = find_child(RestConfirmationView(self.bot), "rest_confirm")
        interaction = make_interaction("attacker")

        await button.callback(interaction)

        self.assertTrue(self.powerups.daily_state["attacker"].is_resting)
        self.assertEqual(self.data_manager.get_pending_multiplier("attacker"), 0.2)
        self.assertEqual(self._usages(), [("attacker", "rest", None)])
        interaction.channel.send.assert_awaited_once()
        interaction.followup.send.assert_awaited_once()

    async def test_rest_initializes_season_score(self):
        season_id = self.data_manager.create_season(
            "Test Season", date.today().isoformat(), date.today().isoformat()
        )
        button = find_child(RestConfirmationView(self.bot), "rest_confirm")
        interaction = make_interaction("attacker")

        await button.callback(interaction)

        season_score = self.data_manager.get_player_season_score("attacker", season_id)
        self.assertIsNotNone(season_score)
        self.assertEqual(season_score.points, 0)


class TestQuickActionAdminModals(QuickActionTestCase):
    players = (("111", "Player1"), ("222", "Player2"), ("admin", "Admin"))

    async def test_add_answer_modal_previews_before_apply(self):
        self.game.handle_guess(111, "Player1", "Accepted spelling")
        modal = AddAnswerModal(self.bot)
        modal.answer_input._value = "  Accepted spelling  "
        interaction = make_interaction(42)

        await modal.on_submit(interaction)

        preview = interaction.followup.send.call_args.args[0]
        self.assertIn("[DRY RUN]", preview)
        self.assertIn("apply=True", preview)
        self.assertIn("Would update 1 players.", preview)
        self.assertNotIn("Accepted spelling", preview)
        self.assertIsInstance(
            interaction.followup.send.call_args.kwargs["view"],
            AddAnswerConfirmationView,
        )
        self.assertEqual(self._alternative_answers(), [])
        self.assertEqual(self.player_manager.get_player("111").score, 0)

    async def test_refund_modal_persists_score_streak_and_adjustment(self):
        self.player_manager.update_score("111", 100)
        self.player_manager.set_streak("111", 2)
        member = MagicMock(id="111", display_name="Player1", mention="<@111>")
        modal = RefundModal(self.bot, member)
        modal.amount_input._value = "25"
        modal.streak_input._value = "4"
        modal.reason_input._value = "Correction"
        interaction = make_interaction("admin")

        await modal.on_submit(interaction)

        player = self.player_manager.get_player("111")
        self.assertEqual((player.score, player.answer_streak), (125, 4))
        adjustment = self.stack.db.execute_query(
            "SELECT amount, reason FROM score_adjustments WHERE player_id = ?",
            ("111",),
        )[0]
        self.assertEqual(
            (adjustment["amount"], adjustment["reason"]), (25, "Correction")
        )
        interaction.channel.send.assert_awaited_once()
        interaction.followup.send.assert_awaited_once_with(
            "Refund processed.", ephemeral=True
        )

    async def test_refund_modal_rejects_invalid_amount_and_streak(self):
        member = MagicMock(id="333", display_name="Newcomer")
        modal = RefundModal(self.bot, member)
        modal.amount_input._value = "not a number"
        modal.streak_input._value = ""
        modal.reason_input._value = "Correction"
        interaction = AsyncMock()

        await modal.on_submit(interaction)

        self.assertIn("Amount must be", interaction.followup.send.call_args.args[0])

        modal.amount_input._value = "25"
        modal.streak_input._value = "not a streak"
        interaction = AsyncMock()

        await modal.on_submit(interaction)

        self.assertIn("Streak must be", interaction.followup.send.call_args.args[0])
        self.assertIsNone(self.player_manager.get_player("333"))
        self.assertEqual(
            self.stack.db.execute_query("SELECT * FROM score_adjustments"), []
        )


class TestQuickActionConfirmationCallbacks(QuickActionTestCase):
    players = (("111", "Player1"), ("222", "Player2"), ("999", "Sleepy"))

    async def test_skip_confirmation_reports_success_and_failure(self):
        original_id = self.game.daily_question_id
        view = SkipConfirmationView(self.bot)
        button = find_child(view, "admin:skip_confirm")

        self.stack.question_selector.get_random_question.return_value = Question(
            "Replacement question?", "Replacement", "Misc", 100
        )
        success_interaction = AsyncMock()
        await button.callback(success_interaction)

        # Immediately removes the confirmation view so it cannot be clicked again.
        success_interaction.response.edit_message.assert_awaited_once_with(
            content="⏳ Skipping question...", view=None
        )
        self.assertTrue(view.is_finished())

        # Reveals old answer first, then posts new question tagged with @players.
        self.assertEqual(success_interaction.channel.send.await_count, 2)
        reveal_call, new_q_call = success_interaction.channel.send.await_args_list
        self.assertIn("The daily question has been skipped.", reveal_call.args[0])
        self.assertIn("4", reveal_call.args[0])
        self.assertTrue(
            new_q_call.args[0].startswith("<@&999>\nThe new question is:\n")
        )
        self.assertIn("Replacement question?", new_q_call.args[0])
        self.assertIsInstance(new_q_call.kwargs["view"], GameActionView)
        success_interaction.edit_original_response.assert_awaited_once_with(
            content="✅ Question skipped."
        )
        self.assertEqual(self.game.daily_q.question, "Replacement question?")
        self.assertNotEqual(self.game.daily_question_id, original_id)

        # A second click on the same view instance is ignored.
        duplicate_interaction = AsyncMock()
        await button.callback(duplicate_interaction)
        duplicate_interaction.response.edit_message.assert_not_awaited()
        duplicate_interaction.channel.send.assert_not_awaited()

        # Failure on a fresh confirmation view does not reveal the active answer.
        replacement_id = self.game.daily_question_id
        self.stack.question_selector.get_random_question.return_value = None
        failure_view = SkipConfirmationView(self.bot)
        failure_button = find_child(failure_view, "admin:skip_confirm")
        failure_interaction = AsyncMock()
        await failure_button.callback(failure_interaction)

        failure_interaction.response.edit_message.assert_awaited_once_with(
            content="⏳ Skipping question...", view=None
        )
        failure_interaction.channel.send.assert_not_awaited()
        self.assertIn(
            "Failed to skip",
            failure_interaction.edit_original_response.call_args.kwargs["content"],
        )
        self.assertEqual(self.game.daily_question_id, replacement_id)
        self.assertEqual(self.game.daily_q.question, "Replacement question?")

    async def test_add_answer_confirmation_applies_and_syncs_state(self):
        self._set_revealed()
        self.game.handle_guess(111, "Player1", "Accepted")
        self.data_manager.log_powerup_usage(
            "999", "rest", None, self.game.daily_question_id
        )
        self.data_manager.log_player_guess(
            "999", "Sleepy", self.game.daily_question_id, "Accepted", False
        )
        view = AddAnswerConfirmationView(self.bot, "Accepted", "admin")
        button = find_child(view, "admin:add_answer_apply")
        interaction = AsyncMock()

        await button.callback(interaction)

        self.assertEqual(self._alternative_answers(), ["Accepted"])
        score = self.player_manager.get_player("111").score
        self.assertGreater(score, 0)
        self.assertTrue(self.powerups.daily_state["111"].is_correct)
        public_message = interaction.channel.send.call_args.args[0]
        self.assertIn("||Accepted||", public_message)
        self.assertIn(f"<@111>: 0 -> {score} (+{score})", public_message)
        self.assertIn("Rest revoked", public_message)
        self.assertIn("<@999>", public_message)
        interaction.channel.send.assert_awaited_once()
        interaction.followup.send.assert_awaited_once_with(
            "✅ Answer applied and scores updated.", ephemeral=True
        )

    async def test_add_answer_cancel_does_not_apply(self):
        self.game.handle_guess(111, "Player1", "Accepted")
        view = AddAnswerConfirmationView(self.bot, "Accepted", "admin")
        button = find_child(view, "admin:add_answer_cancel")
        interaction = AsyncMock()

        await button.callback(interaction)

        interaction.followup.send.assert_awaited_once_with("Cancelled.", ephemeral=True)
        self.assertEqual(self._alternative_answers(), [])
        self.assertEqual(self.player_manager.get_player("111").score, 0)

    async def test_add_answer_modal_reports_recalculation_error(self):
        self._use_stack(build_game_stack(self, start_day=False))
        modal = AddAnswerModal(self.bot)
        modal.answer_input._value = "Accepted"
        interaction = make_interaction(42)

        await modal.on_submit(interaction)

        interaction.followup.send.assert_awaited_once_with(
            "❌ Error: No daily question found.", ephemeral=True
        )

    async def test_refund_select_requires_target_then_opens_modal(self):
        view = RefundSelectView(self.bot)
        select = view.children[0]
        interaction = AsyncMock()
        select._values = []

        await select.callback(interaction)

        interaction.followup.send.assert_awaited_once_with(
            "No player selected.", ephemeral=True
        )

        interaction = AsyncMock()
        member = MagicMock(id=42, display_name="Player")
        select._values = [member]

        await select.callback(interaction)

        self.assertIsInstance(
            interaction.followup.send_modal.call_args.args[0], RefundModal
        )

    async def test_admin_menu_roll_powerups_opens_view_or_reports_unavailable(self):
        today = self.data_manager.get_today()
        season_id = self.data_manager.create_season(
            "Test Season",
            (today - timedelta(days=1)).isoformat(),
            (today + timedelta(days=10)).isoformat(),
        )
        self.data_manager.initialize_player_season_score("111", season_id)
        self.data_manager.log_powerup_usage("111", "rest", None, None)

        menu = AdminMenuView(self.bot)
        button = find_child(menu, "admin:roll_powerups")

        interaction = AsyncMock()
        await button.callback(interaction)
        interaction.response.send_message.assert_awaited_once()
        self.assertIn(
            "Roll & Save", interaction.response.send_message.call_args.args[0]
        )
        self.assertIsInstance(
            interaction.response.send_message.call_args.kwargs["view"],
            RollPowerUpsView,
        )
        self.assertTrue(interaction.response.send_message.call_args.kwargs["ephemeral"])

        # Unavailable powerup manager
        self.game.managers.pop("powerup")
        no_pm_interaction = AsyncMock()
        await button.callback(no_pm_interaction)
        no_pm_interaction.response.send_message.assert_awaited_once_with(
            "Power-ups are not available.", ephemeral=True
        )

    async def test_roll_powerups_view_scope_member_force_and_save(self):
        # Set up an active season with Player1 (111) and Player2 (222); Sleepy (999) not in season.
        today = self.data_manager.get_today()
        season_id = self.data_manager.create_season(
            "Test Season",
            (today - timedelta(days=1)).isoformat(),
            (today + timedelta(days=10)).isoformat(),
        )
        self.data_manager.initialize_player_season_score("111", season_id)
        self.data_manager.initialize_player_season_score("222", season_id)
        self.data_manager.log_powerup_usage("111", "rest", None, None)
        self.data_manager.log_powerup_usage("222", "rest", None, None)
        self.data_manager.set_item_bank("111", ["boost"])

        view = RollPowerUpsView(self.bot)

        # No dry-run preview button; confirm button is labeled Roll & Save.
        self.assertIsNone(
            next(
                (
                    c
                    for c in view.children
                    if getattr(c, "custom_id", None) == "admin:roll_powerups_preview"
                ),
                None,
            )
        )
        apply_btn = find_child(view, "admin:roll_powerups_apply")
        self.assertEqual(apply_btn.label, "Roll & Save")

        # Default confirmation: active_season (111 skipped, 222 will grant), nothing persisted.
        initial = view.confirmation_text()
        self.assertIn("Scope: `active_season`", initial)
        self.assertIn("Eligible: 2 | Will grant: 1 | Skipped (non-empty): 1", initial)
        self.assertNotIn("Distribution", initial)
        self.assertEqual(self.data_manager.get_item_bank("222"), [])

        # Toggle Force On -> both 111 and 222 eligible & will grant.
        force_btn = find_child(view, "admin:roll_powerups_force")
        force_interaction = AsyncMock()
        await force_btn.callback(force_interaction)
        self.assertTrue(view.force)
        self.assertEqual(force_btn.label, "Force: On")
        self.assertIn(
            "(force: True)",
            force_interaction.response.edit_message.call_args.kwargs["content"],
        )
        self.assertIn(
            "Eligible: 2 | Will grant: 2 | Skipped (non-empty): 0",
            force_interaction.response.edit_message.call_args.kwargs["content"],
        )

        # Select specific member (999, Sleepy) -> targets Sleepy only.
        member_select = find_child(view, "admin:roll_powerups_member")
        member_select._values = [MagicMock(id="999", display_name="Sleepy")]
        member_interaction = AsyncMock()
        await member_select.callback(member_interaction)
        self.assertIn(
            "Target: Sleepy (`999`)",
            member_interaction.response.edit_message.call_args.kwargs["content"],
        )

        # Change scope to all_players -> clears member and shows all 3 players.
        scope_select = find_child(view, "admin:roll_powerups_scope")
        scope_select._values = ["all_players"]
        scope_interaction = AsyncMock()
        await scope_select.callback(scope_interaction)
        self.assertIsNone(view.member)
        self.assertEqual(view.scope, "all_players")
        self.assertIn(
            "Scope: `all_players`",
            scope_interaction.response.edit_message.call_args.kwargs["content"],
        )
        self.assertIn(
            "Eligible: 3 | Will grant: 3 | Skipped (non-empty): 0",
            scope_interaction.response.edit_message.call_args.kwargs["content"],
        )

        # Roll & Save persists and removes the view; counts only, no item reveal.
        apply_interaction = AsyncMock()
        await apply_btn.callback(apply_interaction)
        self.assertTrue(view.is_finished())
        apply_kwargs = apply_interaction.response.edit_message.call_args.kwargs
        self.assertIn("Mystery Boxes rolled & saved", apply_kwargs["content"])
        self.assertNotIn("Distribution", apply_kwargs["content"])
        self.assertIsNone(apply_kwargs["view"])
        self.assertEqual(len(self.data_manager.get_item_bank("111")), 2)
        self.assertEqual(len(self.data_manager.get_item_bank("222")), 1)
        self.assertEqual(len(self.data_manager.get_item_bank("999")), 1)

        dup_interaction = AsyncMock()
        await apply_btn.callback(dup_interaction)
        dup_interaction.response.edit_message.assert_not_awaited()

    async def test_roll_powerups_view_apply_error_and_cancel(self):
        view = RollPowerUpsView(self.bot)
        # Missing member on apply keeps view open and allows retry/cancel.
        member_select = find_child(view, "admin:roll_powerups_member")
        member_select._values = [MagicMock(id="missing", display_name="Ghost")]
        await member_select.callback(AsyncMock())
        apply_btn = find_child(view, "admin:roll_powerups_apply")
        err_interaction = AsyncMock()
        await apply_btn.callback(err_interaction)
        err_kwargs = err_interaction.response.edit_message.call_args.kwargs
        self.assertIn("Player missing not found", err_kwargs["content"])
        self.assertIs(err_kwargs["view"], view)
        self.assertFalse(view.is_finished())

        cancel_btn = find_child(view, "admin:roll_powerups_cancel")
        cancel_interaction = AsyncMock()
        await cancel_btn.callback(cancel_interaction)
        cancel_interaction.response.edit_message.assert_awaited_once_with(
            content="Cancelled.", view=None
        )
        self.assertTrue(view.is_finished())


class TestEveningActionView(QuickActionTestCase):
    """Tests for EveningActionView (evening admin button)."""

    def _button(self, custom_id, view=None):
        return find_child(view or EveningActionView(self.bot), custom_id)

    async def test_view_persistent(self):
        view = EveningActionView(self.bot)
        self.assertIsNone(view.timeout)

    async def test_view_has_only_admin_button(self):
        view = EveningActionView(self.bot)
        custom_ids = {
            item.custom_id for item in view.children if hasattr(item, "custom_id")
        }
        self.assertEqual(custom_ids, {"trivia:evening:admin"})
        self.assertEqual(find_child(view, "trivia:evening:admin").label, "⚙️ Admin")

    async def test_admin_button_permission_denied_and_allowed(self):
        non_admin = AsyncMock()
        non_admin.user.guild_permissions.administrator = False
        await self._button("trivia:evening:admin").callback(non_admin)
        non_admin.response.send_message.assert_called_once_with(
            "You don't have permission to access admin functions.", ephemeral=True
        )

        admin = AsyncMock()
        admin.user.guild_permissions.administrator = True
        await self._button("trivia:evening:admin").callback(admin)
        admin.response.send_message.assert_called_once()
        self.assertIsInstance(
            admin.response.send_message.call_args.kwargs["view"], AdminMenuView
        )

    async def test_view_with_question_db_id_places_source_before_admin(self):
        view = EveningActionView(self.bot, question_db_id=42)
        custom_ids = [
            item.custom_id for item in view.children if hasattr(item, "custom_id")
        ]
        self.assertEqual(
            custom_ids, ["trivia:evening:source:42", "trivia:evening:admin"]
        )
        self.assertEqual(
            find_child(view, "trivia:evening:source:42").item.label, "📖 Source"
        )

    async def test_source_citation_button_shows_ephemeral_source_after_reveal_and_next_day(
        self,
    ):
        cited_q = Question(
            "Which studio distributed Star Wars?",
            "20th Century Fox",
            "FILM HISTORY",
            200,
            data_source="succotash:succotash_easy",
            metadata={
                "article_title": "Star Wars (film)",
                "section_title": "Production > Development",
                "verbatim_quote": "20th Century Fox agreed to finance the film.",
                "section_url": "https://en.wikipedia.org/wiki/Star_Wars_(film)#Development",
            },
            external_id="uuid-sw-1",
        )
        self.stack.question_selector.get_random_question.return_value = cited_q
        self.game.reset_daily_question()
        cited_db_id = self.game.question_db_id

        # While still active and unrevealed, clicking Source refuses to leak spoilers.
        unrevealed = AsyncMock()
        unrevealed.client = self.bot
        btn = SourceCitationButton(cited_db_id, bot=self.bot)
        await btn.callback(unrevealed)
        unrevealed.response.send_message.assert_awaited_once_with(
            "Source details unlock once the answer is revealed.", ephemeral=True
        )

        # After evening reveal ends the day, Source button serves the exact citation.
        self.game.end_daily_game()
        match = btn.template.match(f"trivia:evening:source:{cited_db_id}")
        self.assertIsNotNone(match)
        click = AsyncMock()
        click.client = self.bot
        rehydrated = await SourceCitationButton.from_custom_id(
            click, MagicMock(), match
        )
        await rehydrated.callback(click)
        click.response.send_message.assert_awaited_once()
        content = click.response.send_message.call_args.args[0]
        self.assertTrue(click.response.send_message.call_args.kwargs["ephemeral"])
        self.assertIn("**Star Wars (film)** — Production > Development", content)
        self.assertIn("20th Century Fox agreed to finance the film.", content)
        self.assertIn(
            "<https://en.wikipedia.org/wiki/Star_Wars_(film)#Development>", content
        )

        # Even after a new question starts the next day, the old button still shows
        # the old question's citation and never leaks the active question.
        next_q = Question(
            "Next day secret?",
            "Secret",
            "SECRET",
            100,
            metadata={"article_title": "Top Secret Article"},
        )
        self.stack.question_selector.get_random_question.return_value = next_q
        self.game.reset_daily_question()
        next_day_click = AsyncMock()
        next_day_click.client = self.bot
        await rehydrated.callback(next_day_click)
        next_day_text = next_day_click.response.send_message.call_args.args[0]
        self.assertIn("Star Wars (film)", next_day_text)
        self.assertNotIn("Top Secret Article", next_day_text)

    async def test_source_citation_button_handles_missing_question(self):
        click = AsyncMock()
        click.client = self.bot
        btn = SourceCitationButton(999999, bot=self.bot)
        await btn.callback(click)
        click.response.send_message.assert_awaited_once_with(
            "No source citation is available for this question.", ephemeral=True
        )


if __name__ == "__main__":
    unittest.main()
