# tests/src/core/test_discord.py
import unittest
from unittest.mock import MagicMock, AsyncMock, patch, call

import sys
import os

# Add the project root to the Python path
project_root = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "..", "..", "..")
)
sys.path.insert(0, project_root)

from data.readers.question import Question
from src.cogs.quick_actions import (
    EveningActionView,
    GameActionView,
    SourceCitationButton,
)
from src.core.discord import (
    DiscordBot,
    AUTO_SKIP_TIME,
    MORNING_TIME,
    REMINDER_TIME,
    EVENING_TIME,
    PREP_TIME,
    TIMEZONE,
    discord_bot_async,
)
from src.core.game_runner import GameRunner
from src.core.roles import RolesGameMode
from src.core.subscriber import Subscriber
from tests.src.cogs._game_stack import build_game_stack


class DiscordBotTestCase(unittest.IsolatedAsyncioTestCase):
    """Base class wiring a bot double to a real in-memory game stack."""

    def _make_bot(self, stack):
        self.stack = stack
        self.game = stack.game
        self.data_manager = stack.data_manager
        # The Discord client is the external boundary; game and data are real.
        bot = MagicMock(spec=DiscordBot)
        bot.game = stack.game
        bot.data_manager = stack.data_manager
        bot.config = stack.config
        bot.guilds = [MagicMock()]
        bot.get_cog = MagicMock()
        bot._log_task_error = DiscordBot._log_task_error.__get__(bot, DiscordBot)
        bot.get_player_role_mention = DiscordBot.get_player_role_mention.__get__(
            bot, DiscordBot
        )
        bot._broadcast_announcement = AsyncMock()
        bot._send_daily_message_to_all_subscribers = AsyncMock()
        bot.apply_discord_roles = AsyncMock()
        self.bot = bot
        return bot

    def _messages(self):
        return [
            (row["recipient_sender"], row["content"], row["status"])
            for row in self.stack.db.execute_query(
                "SELECT recipient_sender, content, status FROM messages ORDER BY id"
            )
        ]

    def _task_errors(self):
        return [
            content for _, content, status in self._messages() if status == "failed"
        ]


class TestDiscordBotTasks(DiscordBotTestCase):
    def test_time_configuration(self):
        """Verify that PREP_TIME is 10 minutes before MORNING_TIME."""
        import datetime

        # We need to act carefully with times because they might be date-aware or naive depending on setup
        # But here they should both come from the same config logic

        # Combine with a dummy date to do arithmetic
        dummy_date = datetime.date(2023, 1, 1)
        morning_dt = datetime.datetime.combine(dummy_date, MORNING_TIME)
        prep_dt = datetime.datetime.combine(dummy_date, PREP_TIME)

        # Adjust for crossing midnight backwards if necessary (e.g. morning 00:05, prep 23:55)
        if prep_dt > morning_dt:
            prep_dt -= datetime.timedelta(days=1)

        diff = morning_dt - prep_dt
        self.assertEqual(
            diff.total_seconds(),
            600,
            "PREP_TIME should be 10 minutes before MORNING_TIME",
        )

    def setUp(self):
        self._make_bot(
            build_game_stack(
                self,
                players=(("101", "Alice"), ("102", "Bob")),
                start_day=False,
            )
        )
        self.stack.config.get_bool.return_value = False

        # Get coroutines from the tasks
        self.prep_task_coro = DiscordBot.prepare_daily_question_task.coro
        self.morning_task_coro = DiscordBot.morning_message_task.coro
        self.auto_skip_task_coro = DiscordBot.auto_skip_task.coro
        self.reminder_task_coro = DiscordBot.reminder_message_task.coro
        self.evening_task_coro = DiscordBot.evening_message_task.coro

    def _start_day(self):
        self.game.set_daily_question()

    @patch("src.core.discord.os.listdir")
    async def test_setup_hook_loads_cogs_and_continues_after_load_error(
        self, mock_listdir
    ):
        mock_listdir.return_value = [
            "trivia.py",
            "broken.py",
            "__init__.py",
            "notes.txt",
        ]
        self.bot.load_extension = AsyncMock(side_effect=[None, RuntimeError("bad cog")])
        self.bot.tree.sync = AsyncMock()

        await DiscordBot.setup_hook(self.bot)

        self.assertEqual(self.bot.load_extension.await_count, 2)
        self.assertEqual(
            [call.args[0] for call in self.bot.load_extension.await_args_list],
            ["cogs.trivia", "cogs.broken"],
        )
        self.bot.tree.sync.assert_awaited_once()

    # --- Morning Task Tests ---

    async def test_prepare_daily_question_task_success(self):
        """Verify the prep task runs successfully."""
        await self.prep_task_coro(self.bot)

        self.assertEqual(self.game.daily_q.question, "What is 2 + 2?")
        self.assertIsNotNone(self.data_manager.get_todays_daily_question())
        self.assertEqual(self._task_errors(), [])

    async def test_prepare_daily_question_task_failure(self):
        """Verify the prep task handles exceptions."""
        with patch.object(
            self.game, "set_daily_question", side_effect=Exception("Prep error")
        ):
            await self.prep_task_coro(self.bot)

        self.assertEqual(
            self._task_errors(),
            ["Error in prepare_daily_question_task: Prep error"],
        )
        self.assertIsNone(self.game.daily_q)

    async def test_morning_message_task_success(self):
        """Verify the morning task runs successfully."""
        await self.morning_task_coro(self.bot, silent=False)

        self.assertEqual(self.game.daily_q.question, "What is 2 + 2?")
        self.bot._send_daily_message_to_all_subscribers.assert_awaited_once()
        args, kwargs = self.bot._send_daily_message_to_all_subscribers.call_args
        self.assertIn("What is 2 + 2?", args[0]())
        self.assertEqual(args[1], "morning_message")
        self.assertEqual(self._task_errors(), [])

    async def test_morning_message_task_silent(self):
        """Verify the morning task does not send messages when silent."""
        await self.morning_task_coro(self.bot, silent=True)

        self.assertIsNotNone(self.game.daily_q)
        self.bot._send_daily_message_to_all_subscribers.assert_not_awaited()

    async def test_morning_message_task_set_question_fails(self):
        """Verify task handles failure in setting the daily question."""
        with patch.object(
            self.game, "set_daily_question", side_effect=Exception("DB error")
        ):
            await self.morning_task_coro(self.bot, silent=False)

        self.assertEqual(len(self._task_errors()), 1)
        self.assertIn("DB error", self._task_errors()[0])
        self.bot._send_daily_message_to_all_subscribers.assert_not_awaited()

    async def test_morning_message_task_send_message_fails(self):
        """Verify task handles failure in sending the message."""
        self.bot._send_daily_message_to_all_subscribers.side_effect = Exception(
            "Discord API error"
        )
        await self.morning_task_coro(self.bot, silent=False)

        self.assertIsNotNone(self.game.daily_q)
        self.bot._send_daily_message_to_all_subscribers.assert_awaited_once()
        self.assertEqual(len(self._task_errors()), 1)
        self.assertIn("Discord API error", self._task_errors()[0])

    async def test_morning_message_task_drains_season_announcements(self):
        """Pending season announcements are broadcast before the morning message."""
        self.bot._broadcast_announcement = AsyncMock()
        self.game.pending_season_announcements = ["Season ended!", "New season!"]

        await self.morning_task_coro(self.bot, silent=False)

        self.assertEqual(self.bot._broadcast_announcement.await_count, 2)
        calls = self.bot._broadcast_announcement.call_args_list
        self.assertEqual(calls[0], call("Season ended!"))
        self.assertEqual(calls[1], call("New season!"))
        # List should be cleared after draining
        self.assertEqual(self.game.pending_season_announcements, [])

    async def test_morning_message_task_no_announcements_when_silent(self):
        """Season announcements are NOT sent in silent mode."""
        self.bot._broadcast_announcement = AsyncMock()
        self.game.pending_season_announcements = ["Season ended!"]

        await self.morning_task_coro(self.bot, silent=True)

        self.bot._broadcast_announcement.assert_not_awaited()

    async def test_morning_message_task_announcement_error_is_logged(self):
        """A failed broadcast logs the error but does not abort remaining announcements."""
        self.bot._broadcast_announcement = AsyncMock(
            side_effect=Exception("Discord error")
        )
        self.game.pending_season_announcements = ["Msg1", "Msg2"]

        await self.morning_task_coro(self.bot, silent=False)

        # Both attempted, both failed, both logged; morning message still sent
        self.assertEqual(self.bot._broadcast_announcement.await_count, 2)
        self.assertEqual(len(self._task_errors()), 2)
        self.bot._send_daily_message_to_all_subscribers.assert_awaited_once()

    async def test_morning_message_task_prepends_pending_morning_note(self):
        self.game.pending_morning_note = "Season ends soon!"

        await self.morning_task_coro(self.bot, silent=False)

        getter = self.bot._send_daily_message_to_all_subscribers.call_args.args[0]
        self.assertTrue(getter().startswith("Season ends soon!\n\n"))
        self.assertIn("What is 2 + 2?", getter())
        self.assertIsNone(self.game.pending_morning_note)

    async def test_on_ready_registers_views_starts_tasks_and_sets_late_question(self):
        import datetime

        self.bot.ready_event_fired = False
        self.bot.user = MagicMock(id=123)
        task_names = (
            "prepare_daily_question_task",
            "morning_message_task",
            "auto_skip_task",
            "reminder_message_task",
            "evening_message_task",
        )
        for task_name in task_names:
            getattr(self.bot, task_name).is_running.return_value = False

        with (
            patch("src.core.discord.os.path.exists", return_value=False),
            patch("src.core.discord.GameActionView") as game_view_class,
            patch("src.core.discord.EveningActionView") as evening_view_class,
            patch(
                "src.core.discord.MORNING_TIME",
                datetime.time.min.replace(tzinfo=TIMEZONE),
            ),
            patch(
                "src.core.discord.EVENING_TIME",
                datetime.time.max.replace(tzinfo=TIMEZONE),
            ),
        ):
            await DiscordBot.on_ready(self.bot)

        game_view_class.assert_called_once_with(self.bot)
        evening_view_class.assert_called_once_with(self.bot)
        self.bot.add_view.assert_has_calls(
            [
                call(game_view_class.return_value),
                call(evening_view_class.return_value),
            ]
        )
        self.bot.add_dynamic_items.assert_called_once_with(SourceCitationButton)
        for task_name in task_names:
            getattr(self.bot, task_name).start.assert_called_once()
        self.assertEqual(self.game.daily_q.question, "What is 2 + 2?")
        self.assertIsNotNone(self.data_manager.get_todays_daily_question())

    async def test_on_ready_restores_restart_announcement_and_removes_file(self):
        self._start_day()
        self.bot.ready_event_fired = True
        self.bot.user = MagicMock(id=123)
        channel = AsyncMock()
        channel.send = AsyncMock()
        user = MagicMock(mention="<@456>")
        self.bot.get_channel.return_value = channel
        self.bot.fetch_user.return_value = user
        for task_name in (
            "prepare_daily_question_task",
            "morning_message_task",
            "auto_skip_task",
            "reminder_message_task",
            "evening_message_task",
        ):
            getattr(self.bot, task_name).is_running.return_value = True

        with (
            patch("src.core.discord.os.path.exists", return_value=True),
            patch("src.core.discord.os.remove") as remove,
            patch("builtins.open", unittest.mock.mock_open(read_data="123,456")),
            patch("src.core.discord.GameActionView"),
            patch("src.core.discord.EveningActionView"),
        ):
            await DiscordBot.on_ready(self.bot)

        self.bot.get_channel.assert_called_once_with(123)
        self.bot.fetch_user.assert_awaited_once_with(456)
        channel.send.assert_awaited_once_with("Bot is back online, <@456>.")
        remove.assert_called_once()

    # --- Auto-Skip Task Tests ---

    async def test_auto_skip_task_skips_reveals_and_posts_new_question(self):
        """When nobody has solved by noon, auto-skip reveals the old answer and posts a new question."""
        self._start_day()
        old_id = self.game.daily_question_id
        self.stack.question_selector.get_random_question.return_value = Question(
            "Noon replacement?", "NewAns", "Science", 200
        )

        call_order = []

        async def record_broadcast(msg, **kwargs):
            call_order.append(("reveal", msg, kwargs))

        async def record_send_daily(getter, status, **kwargs):
            call_order.append(("new_q", getter(), status, kwargs))

        self.bot._broadcast_announcement.side_effect = record_broadcast
        self.bot._send_daily_message_to_all_subscribers.side_effect = record_send_daily

        await self.auto_skip_task_coro(self.bot, silent=False)

        self.assertNotEqual(self.game.daily_question_id, old_id)
        self.assertEqual(self.game.daily_q.question, "Noon replacement?")
        self.assertEqual([entry[0] for entry in call_order], ["reveal", "new_q"])
        self.assertIn("automatically skipped", call_order[0][1])
        self.assertIn("4", call_order[0][1])
        self.assertEqual(call_order[0][2]["success_status"], "auto_skip_reveal")
        self.assertIn("Noon replacement?", call_order[1][1])
        self.assertEqual(call_order[1][2], "auto_skip_question")
        self.assertTrue(call_order[1][3]["include_answer_button"])
        self.assertEqual(self._task_errors(), [])

    async def test_auto_skip_task_does_nothing_when_solved(self):
        """When someone has already solved, auto-skip does not replace or post anything."""
        self._start_day()
        old_id = self.game.daily_question_id
        self.game.handle_guess(101, "Alice", "4")

        await self.auto_skip_task_coro(self.bot, silent=False)

        self.assertEqual(self.game.daily_question_id, old_id)
        self.bot._broadcast_announcement.assert_not_awaited()
        self.bot._send_daily_message_to_all_subscribers.assert_not_awaited()

    async def test_auto_skip_task_does_nothing_without_question(self):
        """When no daily question is active, auto-skip exits quietly."""
        await self.auto_skip_task_coro(self.bot, silent=False)
        self.bot._broadcast_announcement.assert_not_awaited()
        self.bot._send_daily_message_to_all_subscribers.assert_not_awaited()
        self.assertEqual(self._task_errors(), [])

    async def test_auto_skip_task_silent_replaces_without_sending(self):
        """Silent mode replaces the question without broadcasting Discord messages."""
        self._start_day()
        self.stack.question_selector.get_random_question.return_value = Question(
            "Silent replacement?", "Ans", "Cat", 100
        )

        await self.auto_skip_task_coro(self.bot, silent=True)

        self.assertEqual(self.game.daily_q.question, "Silent replacement?")
        self.bot._broadcast_announcement.assert_not_awaited()
        self.bot._send_daily_message_to_all_subscribers.assert_not_awaited()

    async def test_auto_skip_task_logs_error_on_exception(self):
        """Exceptions during auto-skip are logged via _log_task_error."""
        self._start_day()
        with patch.object(
            self.game, "auto_skip_if_unsolved", side_effect=RuntimeError("DB down")
        ):
            await self.auto_skip_task_coro(self.bot, silent=False)

        self.assertEqual(len(self._task_errors()), 1)
        self.assertIn("DB down", self._task_errors()[0])
        self.bot._broadcast_announcement.assert_not_awaited()

    # --- Reminder Task Tests ---

    async def test_reminder_message_task_success(self):
        """Verify the reminder task runs successfully."""
        self._start_day()
        await self.reminder_task_coro(self.bot, silent=False)

        self.bot._send_daily_message_to_all_subscribers.assert_awaited_once()
        args, kwargs = self.bot._send_daily_message_to_all_subscribers.call_args
        self.assertEqual(args[1], "reminder_message")
        self.assertIn("What is 2 + 2?", args[0]())
        self.assertEqual(self._task_errors(), [])

    async def test_reminder_message_task_silent(self):
        """Verify the reminder task does not send messages when silent."""
        self._start_day()
        await self.reminder_task_coro(self.bot, silent=True)
        self.bot._send_daily_message_to_all_subscribers.assert_not_awaited()

    async def test_reminder_message_task_no_question(self):
        """Verify the reminder task skips if no question is set."""
        await self.reminder_task_coro(self.bot, silent=False)
        self.bot._send_daily_message_to_all_subscribers.assert_not_awaited()
        self.assertEqual(self._task_errors(), [])

    async def test_reminder_message_task_send_fails(self):
        """Verify the reminder task logs an error if sending fails."""
        self._start_day()
        self.bot._send_daily_message_to_all_subscribers.side_effect = Exception(
            "Network error"
        )
        await self.reminder_task_coro(self.bot, silent=False)
        self.bot._send_daily_message_to_all_subscribers.assert_awaited_once()
        self.assertEqual(len(self._task_errors()), 1)
        self.assertIn("Network error", self._task_errors()[0])

    async def test_reminder_message_task_regenerates_hint_when_missing(self):
        """Verify the reminder task attempts hint regeneration when hint is None."""
        self._start_day()
        self.assertIsNone(self.game.daily_q.hint)
        self.stack.question_selector.get_hint_from_gemini.return_value = "Fresh hint"

        await self.reminder_task_coro(self.bot, silent=False)

        self.assertEqual(self.game.daily_q.hint, "Fresh hint")
        self.assertEqual(
            self.data_manager.get_todays_daily_question()[0].hint, "Fresh hint"
        )
        self.bot._send_daily_message_to_all_subscribers.assert_awaited_once()

    async def test_reminder_message_task_skips_regen_when_hint_present(self):
        """Verify the reminder task skips hint regeneration when hint is already set."""
        self.stack.question_selector.get_random_question.return_value = Question(
            "Hinted question?", "Answer", "Test", 100, "Existing hint"
        )
        self._start_day()
        self.stack.question_selector.get_hint_from_gemini.reset_mock()

        await self.reminder_task_coro(self.bot, silent=False)

        self.stack.question_selector.get_hint_from_gemini.assert_not_called()
        self.assertEqual(self.game.daily_q.hint, "Existing hint")
        self.bot._send_daily_message_to_all_subscribers.assert_awaited_once()

    async def test_reminder_message_task_regen_exception_logged(self):
        """Verify that a failure in hint regeneration is logged and task continues."""
        self._start_day()

        with patch.object(
            self.game,
            "regenerate_hint_if_missing",
            side_effect=Exception("Regen error"),
        ):
            await self.reminder_task_coro(self.bot, silent=False)

        self.assertEqual(len(self._task_errors()), 1)
        self.assertIn("Regen error", self._task_errors()[0])
        # The reminder message should still be sent despite the regen failure
        self.bot._send_daily_message_to_all_subscribers.assert_awaited_once()

    # --- Evening Task Tests ---

    def _capture_evening_content(self):
        captured = []

        async def capture(content_getter, status, **kwargs):
            captured.append((status, kwargs, content_getter(guild=None)))

        self.bot._send_daily_message_to_all_subscribers.side_effect = capture
        return captured

    async def test_evening_message_task_success(self):
        """Verify the evening task runs all steps successfully."""
        self._start_day()
        self.game.handle_guess(101, "Alice", "4")
        self.game.handle_guess(102, "Bob", "wrong")
        captured = self._capture_evening_content()

        await self.evening_task_coro(self.bot, silent=False)

        # Roles are assigned in the database to the leader.
        self.assertEqual(
            {str(pid) for pid in self.data_manager.get_player_ids_with_role("Winner")},
            {"101"},
        )
        self.bot.apply_discord_roles.assert_awaited()

        # The evening message is built from the live game before it is ended.
        self.assertEqual(len(captured), 1)
        status, kwargs, content = captured[0]
        self.assertEqual(status, "evening_message")
        self.assertTrue(kwargs["send_leaderboard"])
        self.assertIs(kwargs["view_class"], EveningActionView)
        self.assertIn("Answer:", content)

        self.assertIsNone(self.game.daily_q)
        self.bot._notify_admins.assert_not_awaited()
        self.assertEqual(self._task_errors(), [])

    @patch("src.core.discord.logging.info")
    async def test_evening_task_does_not_report_skipped_verification_as_success(
        self, mock_info
    ):
        self._start_day()

        with (
            patch.object(self.game, "verify_daily_play", return_value=None),
            patch.object(self.game, "format_verify_report") as format_report,
        ):
            await self.evening_task_coro(self.bot, silent=True)

        info_messages = [str(call.args[0]) for call in mock_info.call_args_list]
        self.assertFalse(
            any("all scores verified OK" in message for message in info_messages)
        )
        format_report.assert_not_called()
        self.bot._notify_admins.assert_not_awaited()

    async def test_evening_message_task_update_roles_fails(self):
        """Verify task continues if updating roles fails."""
        self._start_day()

        with patch.object(RolesGameMode, "run", side_effect=Exception("Role DB error")):
            await self.evening_task_coro(self.bot, silent=False)

        self.assertEqual(len(self._task_errors()), 1)
        self.assertIn("Role DB error", self._task_errors()[0])
        # Message sending should still happen
        self.bot._send_daily_message_to_all_subscribers.assert_awaited_once()
        self.assertIsNone(self.game.daily_q)

    async def test_evening_message_task_send_message_fails(self):
        """Verify task logs error if sending the evening message fails."""
        self._start_day()
        self.bot._send_daily_message_to_all_subscribers.side_effect = Exception(
            "Final message error"
        )
        await self.evening_task_coro(self.bot, silent=False)

        self.bot._send_daily_message_to_all_subscribers.assert_awaited_once()
        self.assertEqual(len(self._task_errors()), 1)
        self.assertIn("Final message error", self._task_errors()[0])
        # The day is still ended after a send failure
        self.assertIsNone(self.game.daily_q)


class TestDiscordBotMethods(DiscordBotTestCase):
    def setUp(self):
        self._make_bot(
            build_game_stack(self, players=(("101", "Alice"), ("102", "Bob")))
        )
        self.bot.config = MagicMock()
        self.bot.fetch_user = AsyncMock()
        self.bot.get_channel = MagicMock()

        # Bind the methods we want to test to the mock object
        self.bot.send_message = DiscordBot.send_message.__get__(self.bot, DiscordBot)
        self.bot._send_daily_message_to_all_subscribers = (
            DiscordBot._send_daily_message_to_all_subscribers.__get__(
                self.bot, DiscordBot
            )
        )

    def _subscribe(self, *subscribers):
        for subscriber in subscribers:
            self.game.add_subscriber(subscriber)

    @staticmethod
    def _sent_by_target(send_message):
        return sorted(send_message.await_args_list, key=lambda c: c.kwargs["target_id"])

    async def test_send_message_to_user(self):
        """Test sending a message to a user by ID."""
        mock_user = AsyncMock()
        self.bot.fetch_user.return_value = mock_user

        await self.bot.send_message("Hello", target_id=123)

        self.bot.fetch_user.assert_awaited_once_with(123)
        mock_user.send.assert_awaited_once_with("Hello")
        self.assertEqual(self._messages(), [("123", "Hello", "sent")])

    async def test_send_message_failure_is_logged(self):
        self.bot.fetch_user.side_effect = RuntimeError("Discord unavailable")

        await self.bot.send_message("Hello", target_id=123)

        self.assertEqual(
            self._messages(), [("123", "Hello", "failed - Discord unavailable")]
        )

    async def test_notify_admins_skips_bad_ids_and_sends_valid_ids(self):
        self.bot.config.get.return_value = "123, bad-id, 456"
        self.bot.send_message = AsyncMock()

        await DiscordBot._notify_admins(self.bot, "Important update")

        self.assertEqual(self.bot.send_message.await_count, 2)
        self.bot.send_message.assert_any_await(
            "Important update",
            is_channel=False,
            target_id=123,
            success_status="admin_alert",
        )
        self.bot.send_message.assert_any_await(
            "Important update",
            is_channel=False,
            target_id=456,
            success_status="admin_alert",
        )

    async def test_send_message_to_channel(self):
        """Test sending a message to a channel by ID."""
        mock_channel = AsyncMock()
        self.bot.get_channel.return_value = mock_channel

        await self.bot.send_message("Hello Channel", is_channel=True, target_id=456)

        self.bot.get_channel.assert_called_once_with(456)
        mock_channel.send.assert_awaited_once_with("Hello Channel", view=None)
        self.assertEqual(self._messages(), [("456", "Hello Channel", "sent")])

    async def test_send_message_via_ctx(self):
        """Test sending a message via context."""
        mock_ctx = AsyncMock()
        mock_ctx.guild = True
        mock_ctx.channel.id = 789

        await self.bot.send_message("Hello Ctx", ctx=mock_ctx)

        mock_ctx.send.assert_awaited_once_with("Hello Ctx", view=None)
        self.assertEqual(self._messages(), [("789", "Hello Ctx", "sent")])

    async def test_send_message_via_interaction_response(self):
        """Test sending a message via interaction response."""
        mock_interaction = AsyncMock()
        mock_interaction.response.is_done = MagicMock(return_value=False)
        mock_interaction.user.id = 101

        await self.bot.send_message("Hello Interaction", interaction=mock_interaction)

        mock_interaction.response.send_message.assert_awaited_once_with(
            "Hello Interaction", ephemeral=False
        )
        self.assertEqual(self._messages(), [("101", "Hello Interaction", "sent")])

    async def test_send_message_via_interaction_followup(self):
        """Test sending a message via interaction followup."""
        mock_interaction = AsyncMock()
        mock_interaction.response.is_done = MagicMock(return_value=True)
        mock_interaction.user.id = 101

        await self.bot.send_message("Hello Followup", interaction=mock_interaction)

        mock_interaction.followup.send.assert_awaited_once_with(
            "Hello Followup", ephemeral=False
        )
        self.assertEqual(self._messages(), [("101", "Hello Followup", "sent")])

    async def test_send_message_via_interaction_passes_view_only_when_given(self):
        """Ephemeral menus (e.g. Power-ups) attach a view to interaction replies."""
        view = MagicMock()
        for is_done in (False, True):
            with self.subTest(is_done=is_done):
                mock_interaction = AsyncMock()
                mock_interaction.response.is_done = MagicMock(return_value=is_done)
                mock_interaction.user.id = 101

                await self.bot.send_message(
                    "Menu", interaction=mock_interaction, ephemeral=True, view=view
                )

                sender = (
                    mock_interaction.followup.send
                    if is_done
                    else mock_interaction.response.send_message
                )
                sender.assert_awaited_once_with("Menu", ephemeral=True, view=view)

    async def test_send_daily_message_to_all_subscribers(self):
        """Test sending daily message to all subscribers."""
        self._subscribe(
            Subscriber(sub_id=1, is_channel=False, display_name="User1"),
            Subscriber(sub_id=2, is_channel=True, display_name="Channel1"),
        )
        self.bot.config.get.return_value = None  # No player role name

        # Mock send_message to avoid actual calls (we are testing the loop logic)
        self.bot.send_message = AsyncMock()

        content_getter = MagicMock(return_value="Daily Content")

        await self.bot._send_daily_message_to_all_subscribers(
            content_getter, "test_status"
        )

        self.assertEqual(self.bot.send_message.await_count, 2)
        self.assertEqual(
            self._sent_by_target(self.bot.send_message),
            [
                call(
                    "Daily Content",
                    is_channel=False,
                    target_id=1,
                    success_status="test_status",
                    view=None,
                ),
                call(
                    "Daily Content",
                    is_channel=True,
                    target_id=2,
                    success_status="test_status",
                    view=None,
                ),
            ],
        )

    async def test_send_daily_message_with_player_tag(self):
        """Test sending daily message with player role tag."""
        self._subscribe(
            Subscriber(sub_id=1, is_channel=False, display_name="User1"),
            Subscriber(sub_id=2, is_channel=True, display_name="Channel1"),
        )

        # Mock config to return a role name
        self.bot.config.get.return_value = "players"

        # Mock channel and role
        mock_channel = MagicMock()
        mock_role = MagicMock()
        mock_role.mention = "<@&12345>"
        mock_channel.guild.roles = [mock_role]
        # discord.utils.get is used, so we need to mock it or ensure the list works
        # Since we are using discord.utils.get(guild.roles, name=player_role_name)
        mock_role.name = "players"

        self.bot.get_channel.return_value = mock_channel
        self.bot.send_message = AsyncMock()

        content_getter = MagicMock(return_value="Daily Content")

        await self.bot._send_daily_message_to_all_subscribers(
            content_getter, "test_status"
        )

        self.assertEqual(self.bot.send_message.await_count, 2)
        self.assertEqual(
            self._sent_by_target(self.bot.send_message),
            [
                call(
                    "Daily Content",
                    is_channel=False,
                    target_id=1,
                    success_status="test_status",
                    view=None,
                ),
                call(
                    "<@&12345>\nDaily Content",
                    is_channel=True,
                    target_id=2,
                    success_status="test_status",
                    view=None,
                ),
            ],
        )

    async def test_send_daily_message_skipped_without_active_question(self):
        self.game.end_daily_game()
        self._subscribe(Subscriber(sub_id=1, is_channel=False, display_name="User1"))
        self.bot.send_message = AsyncMock()

        await self.bot._send_daily_message_to_all_subscribers(
            MagicMock(return_value="Daily Content"), "test_status"
        )

        self.bot.send_message.assert_not_awaited()

    async def test_send_daily_message_with_leaderboard(self):
        """Test sending daily message with leaderboard; uses the active leaderboard."""
        self._subscribe(Subscriber(sub_id=1, is_channel=False, display_name="User1"))
        self.game.handle_guess(101, "Alice", "4")
        expected_leaderboard = self.game.get_active_leaderboard(
            None, show_daily_bonuses=False
        )
        self.assertIn("Alice", expected_leaderboard)
        self.bot.config.get.return_value = None

        self.bot.send_message = AsyncMock()
        content_getter = MagicMock(return_value="Daily Content")

        await self.bot._send_daily_message_to_all_subscribers(
            content_getter, "test_status", send_leaderboard=True
        )

        self.assertEqual(self.bot.send_message.await_count, 2)
        self.bot.send_message.assert_has_awaits(
            [
                call(
                    "Daily Content",
                    is_channel=False,
                    target_id=1,
                    success_status="test_status",
                    view=None,
                ),
                call(
                    expected_leaderboard,
                    is_channel=False,
                    target_id=1,
                    success_status="test_status",
                    view=None,
                ),
            ]
        )

    async def test_send_daily_message_leaderboard_is_season_aware_when_seasons_enabled(
        self,
    ):
        """When seasons are enabled the broadcast uses the season leaderboard."""
        self._make_bot(
            build_game_stack(
                self, players=(("101", "Alice"), ("102", "Bob")), seasons=True
            )
        )
        self.bot.config = MagicMock()
        self.bot.config.get.return_value = None
        self.bot._send_daily_message_to_all_subscribers = (
            DiscordBot._send_daily_message_to_all_subscribers.__get__(
                self.bot, DiscordBot
            )
        )
        self._subscribe(Subscriber(sub_id=1, is_channel=False, display_name="User1"))
        season = self.data_manager.get_current_season()
        self.assertIsNotNone(season)

        self.bot.send_message = AsyncMock()
        content_getter = MagicMock(return_value="Content")

        await self.bot._send_daily_message_to_all_subscribers(
            content_getter, "morning_message", send_leaderboard=True
        )

        leaderboard_text = self.bot.send_message.await_args_list[1].args[0]
        self.assertIn(season.season_name, leaderboard_text)
        self.assertNotIn("All-Time", leaderboard_text)

    async def test_send_daily_message_with_evening_view_class(self):
        """Channel subscribers receive EveningActionView on evening messages; DMs and leaderboards do not."""
        self._subscribe(
            Subscriber(sub_id=1, is_channel=False, display_name="User1"),
            Subscriber(sub_id=2, is_channel=True, display_name="Channel1"),
        )
        self.bot.config.get.return_value = None
        self.bot.send_message = AsyncMock()
        content_getter = MagicMock(return_value="Evening Content")

        await self.bot._send_daily_message_to_all_subscribers(
            content_getter,
            "evening_message",
            send_leaderboard=True,
            view_class=EveningActionView,
        )

        # Each subscriber gets 2 messages (evening content + leaderboard)
        self.assertEqual(self.bot.send_message.await_count, 4)
        by_target = {1: [], 2: []}
        for c in self.bot.send_message.await_args_list:
            by_target[c.kwargs["target_id"]].append(c)

        # DM subscriber gets no view on either message
        self.assertIsNone(by_target[1][0].kwargs["view"])
        self.assertIsNone(by_target[1][1].kwargs["view"])
        # Channel subscriber gets EveningActionView on evening content, None on leaderboard
        evening_view = by_target[2][0].kwargs["view"]
        self.assertIsInstance(evening_view, EveningActionView)
        # Non-cited questions keep only the Admin button (no clutter)
        self.assertEqual(
            [c.custom_id for c in evening_view.children if hasattr(c, "custom_id")],
            ["trivia:evening:admin"],
        )
        self.assertIsNone(by_target[2][1].kwargs["view"])

    async def test_send_daily_message_with_evening_view_adds_source_button_for_cited_question(
        self,
    ):
        cited_q = Question(
            "Cited Q?",
            "Cited A",
            "SCIENCE",
            200,
            data_source="succotash:succotash_easy",
            metadata={
                "article_title": "Mars",
                "section_url": "https://en.wikipedia.org/wiki/Mars",
            },
            external_id="uuid-mars",
        )
        self.stack.question_selector.get_random_question.return_value = cited_q
        self.game.reset_daily_question()
        self._subscribe(Subscriber(sub_id=2, is_channel=True, display_name="Channel1"))
        self.bot.config.get.return_value = None
        self.bot.send_message = AsyncMock()

        await self.bot._send_daily_message_to_all_subscribers(
            MagicMock(return_value="Evening Content"),
            "evening_message",
            view_class=EveningActionView,
        )

        evening_view = self.bot.send_message.await_args.kwargs["view"]
        self.assertIsInstance(evening_view, EveningActionView)
        self.assertEqual(
            [c.custom_id for c in evening_view.children if hasattr(c, "custom_id")],
            [
                f"trivia:evening:source:{self.game.question_db_id}",
                "trivia:evening:admin",
            ],
        )

    async def test_on_message_ignore_bot(self):
        """Test that on_message ignores messages from the bot itself."""
        self.bot.user = MagicMock()
        message = MagicMock()
        message.author = self.bot.user

        # Bind on_message
        self.bot.on_message = DiscordBot.on_message.__get__(self.bot, DiscordBot)
        self.bot.process_commands = AsyncMock()

        await self.bot.on_message(message)

        self.bot.process_commands.assert_not_called()

    async def test_on_message_process_commands(self):
        """Test that on_message processes commands for other users."""
        self.bot.user = MagicMock()
        message = MagicMock()
        message.author = MagicMock()  # Not the bot
        self.bot.process_commands = AsyncMock()

        # Bind on_message
        self.bot.on_message = DiscordBot.on_message.__get__(self.bot, DiscordBot)

        await self.bot.on_message(message)

        self.bot.process_commands.assert_awaited_once_with(message)

    async def test_on_command_error_missing_arg(self):
        """Test handling of MissingRequiredArgument error."""
        from discord.ext import commands

        ctx = MagicMock()
        ctx.command.name = "test_cmd"
        # Create a mock param with a name attribute
        mock_param = MagicMock()
        mock_param.name = "arg1"
        error = commands.MissingRequiredArgument(mock_param)

        self.bot.send_message = AsyncMock()
        self.bot.on_command_error = DiscordBot.on_command_error.__get__(
            self.bot, DiscordBot
        )

        await self.bot.on_command_error(ctx, error)

        self.bot.send_message.assert_awaited_once()
        args, kwargs = self.bot.send_message.call_args
        self.assertIn("missing the `arg1` argument", args[0])

    async def test_on_command_error_command_not_found(self):
        """Test handling of CommandNotFound error."""
        from discord.ext import commands

        ctx = MagicMock()
        error = commands.CommandNotFound()

        self.bot.send_message = AsyncMock()
        self.bot.on_command_error = DiscordBot.on_command_error.__get__(
            self.bot, DiscordBot
        )

        await self.bot.on_command_error(ctx, error)

        self.bot.send_message.assert_not_awaited()

    async def test_on_command_error_bad_argument_and_permission_branches(self):
        from discord.ext import commands

        ctx = MagicMock()
        ctx.command.name = "test_cmd"
        self.bot.send_message = AsyncMock()
        self.bot.on_command_error = DiscordBot.on_command_error.__get__(
            self.bot, DiscordBot
        )

        await self.bot.on_command_error(ctx, commands.BadArgument("bad value"))
        self.assertIn("couldn't understand", self.bot.send_message.await_args.args[0])

        self.bot.send_message.reset_mock()
        await self.bot.on_command_error(ctx, commands.CheckFailure())
        self.assertIn(
            "don't meet the requirements", self.bot.send_message.await_args.args[0]
        )

    async def test_on_command_error_unexpected_failure_is_logged(self):
        from discord.ext import commands

        ctx = MagicMock()
        ctx.command.name = "test_cmd"
        ctx.author.id = 42
        self.bot.send_message = AsyncMock()
        self.bot.on_command_error = DiscordBot.on_command_error.__get__(
            self.bot, DiscordBot
        )

        await self.bot.on_command_error(
            ctx, commands.CommandInvokeError(RuntimeError("storage failure"))
        )

        self.assertIn("unexpected error", self.bot.send_message.await_args.args[0])
        self.assertEqual(len(self._messages()), 1)
        recipient, content, status = self._messages()[0]
        self.assertEqual((recipient, status), ("42", "failed"))
        self.assertIn("storage failure", content)

    def _discord_bot_async_patches(self):
        stack = build_game_stack(self, start_day=False)
        for target in (
            "src.core.game_runner.ConfigReader",
            "src.core.powerup.ConfigReader",
        ):
            patcher = patch(target, return_value=stack.config)
            patcher.start()
            self.addCleanup(patcher.stop)
        return stack

    @patch("src.core.discord.DiscordBot")
    @patch("src.core.discord.QuestionSelector")
    @patch("src.core.gemini_manager.GeminiManager")
    async def test_discord_bot_async_builds_gemini_backed_runtime(
        self, mock_gemini, mock_selector, mock_bot
    ):
        stack = self._discord_bot_async_patches()
        config = MagicMock()
        config.get_gemini_api_key.return_value = "test-key"
        config.get.side_effect = lambda key, default=None: {
            "GEMINI_MODEL": "test-model",
            "GEMINI_FALLBACK_MODEL": "fallback-model",
            "JBOT_DISCORD_BOT_TOKEN": "test-token",
        }.get(key, default)
        config.parse_question_sources.return_value = ["source"]
        mock_bot.return_value.run = AsyncMock()

        await discord_bot_async(config, stack.data_manager, stack.player_manager)

        mock_gemini.assert_called_once_with(
            api_key="test-key", model="test-model", fallback_model="fallback-model"
        )
        mock_selector.assert_called_once_with(
            sources=["source"],
            gemini_manager=mock_gemini.return_value,
            succotash_client=None,
            date_schedule=None,
            special_dates_enabled=False,
        )
        token, game, bot_config, player_manager = mock_bot.call_args.args
        self.assertEqual(token, "test-token")
        self.assertIsInstance(game, GameRunner)
        self.assertIs(game.question_selector, mock_selector.return_value)
        self.assertIs(game.data_manager, stack.data_manager)
        self.assertIs(game.player_manager, stack.player_manager)
        self.assertEqual(game.reminder_time, REMINDER_TIME)
        self.assertIs(bot_config, config)
        self.assertIs(player_manager, stack.player_manager)
        mock_bot.return_value.run.assert_awaited_once()

    @patch("src.core.discord.DiscordBot")
    @patch("src.core.discord.QuestionSelector")
    @patch("src.core.gemini_manager.GeminiManager")
    async def test_discord_bot_async_continues_without_gemini_key(
        self, mock_gemini, mock_selector, mock_bot
    ):
        stack = self._discord_bot_async_patches()
        config = MagicMock()
        config.get_gemini_api_key.side_effect = ValueError("missing key")
        config.get.return_value = "test-token"
        config.parse_question_sources.return_value = []
        mock_bot.return_value.run = AsyncMock()

        await discord_bot_async(config, stack.data_manager, stack.player_manager)

        mock_gemini.assert_not_called()
        mock_selector.assert_called_once_with(
            sources=[],
            gemini_manager=None,
            succotash_client=None,
            date_schedule=None,
            special_dates_enabled=False,
        )
        mock_bot.return_value.run.assert_awaited_once()

    @patch("src.core.discord.DiscordBot")
    @patch("src.core.discord.QuestionSelector")
    @patch("src.core.succotash_client.SuccotashClient")
    @patch("src.core.gemini_manager.GeminiManager")
    async def test_discord_bot_async_wires_succotash_client_when_configured(
        self, mock_gemini, mock_succotash, mock_selector, mock_bot
    ):
        stack = self._discord_bot_async_patches()
        config = MagicMock()
        config.get_gemini_api_key.side_effect = ValueError("missing gemini")
        config.get_succotash_api_key.return_value = "succ-key"
        config.get_succotash_api_url.return_value = "https://succ.example.test"
        config.get.return_value = "test-token"
        config.parse_question_sources.return_value = []
        mock_bot.return_value.run = AsyncMock()

        await discord_bot_async(config, stack.data_manager, stack.player_manager)

        mock_succotash.assert_called_once_with(
            api_key="succ-key", base_url="https://succ.example.test"
        )
        config.parse_question_sources.assert_called_once_with(
            None, succotash_client=mock_succotash.return_value
        )

    @patch("src.core.discord.DiscordBot")
    @patch("src.core.discord.QuestionSelector")
    @patch("src.core.succotash_client.SuccotashClient")
    @patch("src.core.gemini_manager.GeminiManager")
    async def test_discord_bot_async_continues_without_succotash_key(
        self, mock_gemini, mock_succotash, mock_selector, mock_bot
    ):
        stack = self._discord_bot_async_patches()
        config = MagicMock()
        config.get_gemini_api_key.side_effect = ValueError("missing gemini")
        config.get_succotash_api_key.side_effect = ValueError("missing succotash")
        config.get.return_value = "test-token"
        config.parse_question_sources.return_value = []
        mock_bot.return_value.run = AsyncMock()

        await discord_bot_async(config, stack.data_manager, stack.player_manager)

        mock_succotash.assert_not_called()
        config.parse_question_sources.assert_called_once_with(
            None, succotash_client=None
        )

    @patch("src.core.discord.DiscordBot")
    @patch("src.core.discord.QuestionSelector")
    @patch("src.core.succotash_client.SuccotashClient")
    @patch("src.core.gemini_manager.GeminiManager")
    async def test_discord_bot_async_loads_date_schedule_when_special_dates_enabled(
        self, mock_gemini, mock_succotash, mock_selector, mock_bot
    ):
        stack = self._discord_bot_async_patches()
        config = MagicMock()
        config.get_gemini_api_key.side_effect = ValueError("missing gemini")
        config.get_succotash_api_key.return_value = "succ-key"
        config.get_succotash_api_url.return_value = "https://succ.example.test"
        config.is_special_dates_enabled.return_value = True
        fake_schedule = MagicMock()
        config.load_date_schedule.return_value = fake_schedule
        config.get.return_value = "test-token"
        config.parse_question_sources.return_value = []
        mock_bot.return_value.run = AsyncMock()

        await discord_bot_async(config, stack.data_manager, stack.player_manager)

        config.load_date_schedule.assert_called_once_with()
        mock_selector.assert_called_once_with(
            sources=[],
            gemini_manager=None,
            succotash_client=mock_succotash.return_value,
            date_schedule=fake_schedule,
            special_dates_enabled=True,
        )


if __name__ == "__main__":
    unittest.main()
