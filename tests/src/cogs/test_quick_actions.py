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
    InsureConfirmationView,
    JinxSelectView,
    RefundModal,
    RefundSelectView,
    RestConfirmationView,
    SkipConfirmationView,
)
from src.core.guess_display import ALREADY_SOLVED_MESSAGE
from src.core.powerup import (
    COMBAT_USED_MESSAGE,
    INSURANCE_FRAUD_MESSAGE,
    OVERLOAD_QUEUED_MESSAGE,
    RESTING_INSURE_MESSAGE,
)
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

    async def test_answer_button_limits_previous_guesses_placeholder(self):
        self._log_wrong_guesses(123, [f"wrong guess {i}" for i in range(20)])
        interaction = make_interaction(123)

        await self._button("trivia:answer").callback(interaction)

        modal = interaction.response.send_modal.call_args.args[0]
        self.assertIsInstance(modal, AnswerModal)
        self.assertLessEqual(len(modal.answer_input.placeholder), 100)
        self.assertIn("(truncated)", modal.answer_input.placeholder)
        self.assertIn("wrong guess 0", modal.answer_input.placeholder)

    async def test_answer_modal_placeholder_boundary_and_long_single_guess(self):
        prefix = "Your previous guesses:\n1. "
        for player_id, guess_length in ((301, 100 - len(prefix)), (302, 500)):
            with self.subTest(guess_length=guess_length):
                self._log_wrong_guesses(player_id, ["x" * guess_length])
                modal = AnswerModal(self.bot, "Question", player_id)
                placeholder = modal.answer_input.placeholder
                self.assertLessEqual(len(placeholder), 100)
                self.assertEqual("(truncated)" in placeholder, guess_length == 500)

    async def test_answer_modal_without_history_shows_default_placeholder(self):
        modal = AnswerModal(self.bot, "Question", 123)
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

    async def test_jinx_button_shows_selection(self):
        """Test jinx button shows player selection view."""
        self.player_manager.set_streak("123", 3)
        interaction = make_interaction(123)

        await self._button("trivia:jinx").callback(interaction)

        interaction.response.send_message.assert_called_once()
        view = interaction.response.send_message.call_args.kwargs["view"]
        self.assertIsInstance(view, JinxSelectView)
        self.assertEqual([option.value for option in view.select.options], ["456"])

    async def test_jinx_button_blocks_unregistered_and_low_streak(self):
        interaction = make_interaction(999)
        await self._button("trivia:jinx").callback(interaction)
        interaction.response.send_message.assert_called_once_with(
            "Invalid player.", ephemeral=True
        )

        self.player_manager.set_streak("123", 1)
        interaction = make_interaction(123)
        await self._button("trivia:jinx").callback(interaction)
        interaction.response.send_message.assert_called_once_with(
            "Jinx costs 2 streak days, but your streak is 1.", ephemeral=True
        )

    async def test_jinx_button_without_targets_reports_none_available(self):
        self._use_stack(
            build_game_stack(self, players=(("123", "Player", 3),)),
        )
        interaction = make_interaction(123)

        await self._button("trivia:jinx").callback(interaction)

        self.assertIn(
            "No eligible targets",
            interaction.response.send_message.call_args.args[0],
        )

    async def test_attack_buttons_block_after_attack_used(self):
        self.data_manager.update_lifetime_stats("123", answer_streak=3)
        self.powerups.jinx("123", "456", self.game.daily_question_id)
        for custom_id in ("trivia:jinx", "trivia:insure"):
            with self.subTest(custom_id=custom_id):
                interaction = make_interaction(123)

                await self._button(custom_id).callback(interaction)

                interaction.response.send_message.assert_called_once_with(
                    COMBAT_USED_MESSAGE, ephemeral=True
                )

    async def test_attack_buttons_block_after_insure_used(self):
        self.player_manager.set_streak("123", 3)
        self.powerups.insure("123", self.game.daily_question_id)
        for custom_id in ("trivia:jinx", "trivia:insure"):
            with self.subTest(custom_id=custom_id):
                interaction = make_interaction(123)

                await self._button(custom_id).callback(interaction)

                interaction.response.send_message.assert_called_once_with(
                    COMBAT_USED_MESSAGE, ephemeral=True
                )

    async def test_insure_button_shows_confirmation(self):
        self.player_manager.set_streak("123", 1)
        interaction = make_interaction(123)

        await self._button("trivia:insure").callback(interaction)

        interaction.response.send_message.assert_called_once()
        self.assertIsInstance(
            interaction.response.send_message.call_args.kwargs["view"],
            InsureConfirmationView,
        )

    async def test_insure_button_blocks_unregistered_low_streak_and_fraud(self):
        interaction = make_interaction(999)
        await self._button("trivia:insure").callback(interaction)
        interaction.response.send_message.assert_called_once_with(
            "Invalid player.", ephemeral=True
        )

        interaction = make_interaction(123)
        await self._button("trivia:insure").callback(interaction)
        interaction.response.send_message.assert_called_once_with(
            "Insure costs 1 streak day(s), but your streak is 0.", ephemeral=True
        )

        self.player_manager.set_streak("456", 3)
        self.player_manager.set_streak("123", 3)
        self.powerups.jinx("456", "123", self.game.daily_question_id)
        self.game.handle_guess(123, "Player", "4")
        interaction = make_interaction(123)
        await self._button("trivia:insure").callback(interaction)
        interaction.response.send_message.assert_called_once_with(
            INSURANCE_FRAUD_MESSAGE, ephemeral=True
        )

    async def test_insure_button_blocks_resting_player(self):
        self.powerups.rest("123", self.game.daily_question_id, "Ans")
        interaction = make_interaction(123)

        await self._button("trivia:insure").callback(interaction)

        interaction.response.send_message.assert_called_once_with(
            RESTING_INSURE_MESSAGE, ephemeral=True
        )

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

    async def test_resting_player_can_still_open_jinx_picker(self):
        self.player_manager.set_streak("123", 3)
        self.powerups.rest("123", self.game.daily_question_id, "Ans")
        interaction = make_interaction(123)

        await self._button("trivia:jinx").callback(interaction)

        interaction.response.send_message.assert_called_once()
        self.assertIsInstance(
            interaction.response.send_message.call_args.kwargs["view"],
            JinxSelectView,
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
            "trivia:jinx",
            "trivia:insure",
            "trivia:rest",
            "trivia:admin",
        }
        self.assertEqual(custom_ids, expected_ids)


class TestQuickActionPowerupCallbacks(QuickActionTestCase):
    players = (("attacker", "Attacker", 8), ("target", "Target"))
    question = Question("Question", "Answer", "Test", 100)

    def _select(self, view_class, custom_id, *values):
        select = find_child(view_class(self.bot, "attacker"), custom_id)
        select._values = list(values)
        return select

    def _jinx_select(self, *values):
        return self._select(JinxSelectView, "jinx_string_select", *values)

    async def test_jinx_select_runs_real_forward_jinx(self):
        view = JinxSelectView(self.bot, "attacker")
        select = find_child(view, "jinx_string_select")
        self.assertIn("target", [option.value for option in select.options])
        select._values = ["target"]
        interaction = make_interaction("attacker")

        await select.callback(interaction)

        self.assertEqual(self.powerups.daily_state["target"].jinxed_by, "attacker")
        interaction.edit_original_response.assert_awaited_once()
        self.assertEqual(self._usages(), [("attacker", "jinx", "target")])

    async def test_jinx_select_publishes_retroactive_result(self):
        self.game.handle_guess("target", "Target", "Answer")
        target_score = self.player_manager.get_player("target").score
        interaction = make_interaction("attacker")

        await self._jinx_select("target").callback(interaction)

        interaction.channel.send.assert_awaited_once()
        interaction.edit_original_response.assert_awaited_once_with(
            content="✅ Done.", view=None
        )
        self.assertGreater(self.player_manager.get_player("attacker").score, 0)
        self.assertLess(self.player_manager.get_player("target").score, target_score)

    async def test_jinx_select_rejects_empty_selection(self):
        interaction = make_interaction("attacker")

        await self._jinx_select().callback(interaction)

        interaction.followup.send.assert_awaited_once_with(
            "No player selected.", ephemeral=True
        )
        self.assertEqual(self._usages(), [])

    async def test_jinx_select_handles_missing_manager_and_powerup_error(self):
        select = self._jinx_select("target")
        # GameRunner always registers a powerup manager; emptying the registry
        # exercises the defensive branch.
        with patch.dict(self.game.managers, {}, clear=True):
            interaction = make_interaction("attacker")
            await select.callback(interaction)

        self.assertIn("not available", interaction.followup.send.call_args.args[0])
        self.assertEqual(self._usages(), [])

        await self._jinx_select("target").callback(make_interaction("attacker"))
        interaction = make_interaction("attacker")

        await self._jinx_select("target").callback(interaction)

        interaction.followup.send.assert_awaited_once_with(
            COMBAT_USED_MESSAGE, ephemeral=True
        )
        self.assertEqual(self._usages(), [("attacker", "jinx", "target")])

    async def test_insure_confirmation_persists_private_result(self):
        self.data_manager.update_lifetime_stats("attacker", answer_streak=3)
        button = find_child(InsureConfirmationView(self.bot), "insure_confirm")
        interaction = make_interaction("attacker")

        await button.callback(interaction)

        self.assertTrue(self.powerups.daily_state["attacker"].is_insured)
        self.assertEqual(self.player_manager.get_player("attacker").answer_streak, 2)
        self.assertEqual(self._usages(), [("attacker", "insure", None)])
        interaction.channel.send.assert_not_awaited()

    async def test_insure_confirmation_reports_fraud_and_missing_manager(self):
        self.powerups._get_daily_state("target").is_correct = True
        self.powerups.jinx("attacker", "target", self.game.daily_question_id)
        button = find_child(InsureConfirmationView(self.bot), "insure_confirm")
        interaction = make_interaction("target")

        await button.callback(interaction)

        interaction.followup.send.assert_awaited_once_with(
            INSURANCE_FRAUD_MESSAGE, ephemeral=True
        )
        self.assertFalse(self.powerups.daily_state["target"].is_insured)

        interaction = make_interaction("target")
        with patch.dict(self.game.managers, {}, clear=True):
            await button.callback(interaction)
        interaction.followup.send.assert_awaited_once_with(
            "Power-ups are not available.", ephemeral=True
        )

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


class TestEveningActionView(QuickActionTestCase):
    """Tests for EveningActionView (overnight preload buttons + admin button)."""

    def _button(self, custom_id, view=None):
        return find_child(view or EveningActionView(self.bot), custom_id)

    async def test_view_persistent(self):
        view = EveningActionView(self.bot)
        self.assertIsNone(view.timeout)

    async def test_view_has_only_preload_and_admin_buttons(self):
        view = EveningActionView(self.bot)
        custom_ids = {
            item.custom_id for item in view.children if hasattr(item, "custom_id")
        }
        self.assertEqual(
            custom_ids,
            {
                "trivia:evening:jinx",
                "trivia:evening:insure",
                "trivia:evening:admin",
            },
        )
        self.assertIn("Jinx", find_child(view, "trivia:evening:jinx").label)
        self.assertIn("Insure", find_child(view, "trivia:evening:insure").label)
        self.assertEqual(find_child(view, "trivia:evening:admin").label, "⚙️ Admin")

    async def test_jinx_button_overnight_preload_flow(self):
        self.game.end_daily_game()
        self.player_manager.set_streak("123", 3)

        interaction = make_interaction(123)
        await self._button("trivia:evening:jinx").callback(interaction)

        view = interaction.response.send_message.call_args.kwargs["view"]
        self.assertIsInstance(view, JinxSelectView)
        self.assertEqual([option.value for option in view.select.options], ["456"])

        select = find_child(view, "jinx_string_select")
        select._values = ["456"]
        select_interaction = make_interaction(123)
        await select.callback(select_interaction)

        pending = self.data_manager.get_pending_powerups()
        self.assertEqual(
            [(r["user_id"], r["powerup_type"], r["target_user_id"]) for r in pending],
            [("123", "jinx_preload", "456")],
        )
        select_interaction.channel.send.assert_not_awaited()

        # Second click blocks because a preload is already queued.
        second_interaction = make_interaction(123)
        await self._button("trivia:evening:jinx").callback(second_interaction)
        second_interaction.response.send_message.assert_called_once_with(
            OVERLOAD_QUEUED_MESSAGE, ephemeral=True
        )

    async def test_insure_button_overnight_preload_flow(self):
        self.game.end_daily_game()
        self.player_manager.set_streak("123", 2)

        interaction = make_interaction(123)
        await self._button("trivia:evening:insure").callback(interaction)

        view = interaction.response.send_message.call_args.kwargs["view"]
        self.assertIsInstance(view, InsureConfirmationView)

        confirm = find_child(view, "insure_confirm")
        confirm_interaction = make_interaction(123)
        await confirm.callback(confirm_interaction)

        pending = self.data_manager.get_pending_powerups()
        self.assertEqual(
            [(r["user_id"], r["powerup_type"], r["target_user_id"]) for r in pending],
            [("123", "insure_preload", None)],
        )
        confirm_interaction.channel.send.assert_not_awaited()

        # Second click blocks because a preload is already queued.
        second_interaction = make_interaction(123)
        await self._button("trivia:evening:insure").callback(second_interaction)
        second_interaction.response.send_message.assert_called_once_with(
            OVERLOAD_QUEUED_MESSAGE, ephemeral=True
        )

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


if __name__ == "__main__":
    unittest.main()
