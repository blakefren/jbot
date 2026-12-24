import asyncio
import datetime
import discord
import os

from discord.ext import commands, tasks
from zoneinfo import ZoneInfo


from src.cfg.main import ConfigReader
from src.cogs.quick_actions import (
    EveningActionView,
    GameActionView,
    SourceCitationButton,
)
from src.core.guess_display import has_question_citation
import sys

# Add the project root to the Python path
project_root = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
sys.path.insert(0, project_root)

import logging
from src.core.data_manager import DataManager
from src.core.game_runner import GameRunner
from src.core.player_manager import PlayerManager
from src.core.roles import RolesGameMode
from data.readers.question_selector import QuestionSelector


# Timezone Configuration
def parse_time(time_str: str, default_time: datetime.time) -> datetime.time:
    """Parse a time string in HH:MM format."""
    try:
        h, m = map(int, time_str.split(":"))
        return datetime.time(hour=h, minute=m)
    except (ValueError, TypeError):
        return default_time


try:
    config_reader = ConfigReader()
    TIMEZONE_STR = config_reader.get("JBOT_TIMEZONE")
    TIMEZONE = ZoneInfo(TIMEZONE_STR)

    MORNING_TIME_STR = config_reader.get("JBOT_MORNING_TIME")
    AUTO_SKIP_TIME_STR = config_reader.get("JBOT_AUTO_SKIP_TIME", "12:00")
    REMINDER_TIME_STR = config_reader.get("JBOT_REMINDER_TIME")
    EVENING_TIME_STR = config_reader.get("JBOT_EVENING_TIME")

    MORNING_TIME = parse_time(
        MORNING_TIME_STR, datetime.time(hour=8, minute=0)
    ).replace(tzinfo=TIMEZONE)
    AUTO_SKIP_TIME = (
        parse_time(AUTO_SKIP_TIME_STR, datetime.time(hour=12, minute=0)).replace(
            tzinfo=TIMEZONE
        )
        if AUTO_SKIP_TIME_STR and AUTO_SKIP_TIME_STR.strip()
        else None
    )
    REMINDER_TIME = parse_time(
        REMINDER_TIME_STR, datetime.time(hour=19, minute=0)
    ).replace(tzinfo=TIMEZONE)
    EVENING_TIME = parse_time(
        EVENING_TIME_STR, datetime.time(hour=20, minute=0)
    ).replace(tzinfo=TIMEZONE)

    # Calculate preparation time (10 minutes before morning message)
    # ensuring we handle day boundaries correctly
    _today_morning = datetime.datetime.combine(datetime.date.today(), MORNING_TIME)
    _prep_dt = _today_morning - datetime.timedelta(minutes=10)
    PREP_TIME = _prep_dt.time().replace(tzinfo=TIMEZONE)

except Exception as e:
    logging.error(
        f"Error reading time configuration, defaulting to hardcoded times. Error: {e}"
    )
    TIMEZONE = ZoneInfo("US/Pacific")
    MORNING_TIME = datetime.time(hour=8, minute=0, tzinfo=TIMEZONE)
    AUTO_SKIP_TIME = datetime.time(hour=12, minute=0, tzinfo=TIMEZONE)
    REMINDER_TIME = datetime.time(hour=19, minute=30, tzinfo=TIMEZONE)
    EVENING_TIME = datetime.time(hour=20, minute=0, tzinfo=TIMEZONE)
    PREP_TIME = datetime.time(hour=7, minute=50, tzinfo=TIMEZONE)


class DiscordBot(commands.Bot):
    """
    A concrete Discord bot implementation.
    Handles Discord-specific functionality like commands and tasks.
    """

    def __init__(
        self,
        bot_token: str,
        game: GameRunner,
        config: ConfigReader,
        player_manager: PlayerManager,
        command_prefix: str = "!",
    ):
        # discord.py specific setup
        intents = discord.Intents.default()
        intents.message_content = True
        intents.guild_messages = True
        intents.dm_messages = True
        intents.members = True
        super().__init__(command_prefix=command_prefix, intents=intents)

        self.game = game
        self.config = config
        self.player_manager = player_manager
        self.data_manager = self.game.data_manager
        self.bot_token = bot_token
        self.ready_event_fired = False

    async def setup_hook(self):
        """This is called when the bot is setting up."""
        logging.info("setup_hook: loading cogs")
        for filename in os.listdir(os.path.join(project_root, "src", "cogs")):
            if filename.endswith(".py") and not filename.startswith("__"):
                try:
                    await self.load_extension(f"cogs.{filename[:-3]}")
                    logging.info(f"Loaded cog: {filename}")
                except Exception as e:
                    logging.error(f"Failed to load cog {filename}: {e}")

        # Sync commands after loading cogs
        try:
            logging.info("setup_hook: syncing commands start")
            await self.tree.sync()
            logging.info("setup_hook: syncing commands finish")
        except Exception as e:
            logging.error(e)

    async def run(self):
        """Starts the Discord bot."""
        await self.start(self.bot_token)

    async def on_ready(self):
        """
        Event handler that runs when the bot successfully connects to Discord.
        This is where scheduled tasks are started.
        """
        restart_file = os.path.join(project_root, "restart.inf")
        if os.path.exists(restart_file):
            try:
                with open(restart_file, "r") as f:
                    data = f.read()
                if data:
                    channel_id, author_id = data.split(",")
                    channel = self.get_channel(int(channel_id))
                    if channel:
                        author = await self.fetch_user(int(author_id))
                        if author:
                            await channel.send(f"Bot is back online, {author.mention}.")
            except Exception as e:
                logging.error(f"Error processing restart info: {e}")
            finally:
                os.remove(restart_file)

        if not self.ready_event_fired:
            logging.info(f"Logged in as {self.user} (ID: {self.user.id})")
            logging.info("------")
            self.ready_event_fired = True
        else:
            logging.info("Bot reconnected.")

        # Register persistent views and dynamic items for buttons
        self.add_view(GameActionView(self))
        self.add_view(EveningActionView(self))
        self.add_dynamic_items(SourceCitationButton)

        # Start the tasks
        if not self.prepare_daily_question_task.is_running():
            self.prepare_daily_question_task.start()
            logging.info(
                f"Preparation task started. Next iteration: {self.prepare_daily_question_task.next_iteration}"
            )
        if not self.morning_message_task.is_running():
            self.morning_message_task.start()
            logging.info(
                f"Morning message task started. Next iteration: {self.morning_message_task.next_iteration}"
            )
        if AUTO_SKIP_TIME is not None and not self.auto_skip_task.is_running():
            self.auto_skip_task.start()
            logging.info(
                f"Auto-skip task started. Next iteration: {self.auto_skip_task.next_iteration}"
            )
        if not self.reminder_message_task.is_running():
            self.reminder_message_task.start()
            logging.info(
                f"Reminder message task started. Next iteration: {self.reminder_message_task.next_iteration}"
            )
        if not self.evening_message_task.is_running():
            self.evening_message_task.start()
            logging.info(
                f"Evening message task started. Next iteration: {self.evening_message_task.next_iteration}"
            )
        # Set daily question, if bot started after the morning message.
        now = datetime.datetime.now(TIMEZONE)
        if MORNING_TIME < now.time() < EVENING_TIME and self.game.daily_q is None:
            logging.info(f"Bot started after morning message time.")
            await asyncio.to_thread(self.game.set_daily_question)
            if not self.game.daily_q:
                logging.warning("No question found for today.")
            else:
                logging.info(
                    f"Set daily question with hash {self.game.daily_q.id} on startup."
                )

    async def on_command_error(
        self, ctx: commands.Context, error: commands.CommandError
    ):
        """Global error handler for all commands."""
        # Check if the error is a CommandInvokeError, and get the original exception
        if isinstance(error, commands.CommandInvokeError):
            error = error.original

        if isinstance(error, commands.CommandNotFound):
            # Silently ignore commands that are not found to avoid spam.
            return
        elif isinstance(error, commands.MissingRequiredArgument):
            message = f"You're missing the `{error.param.name}` argument. Try `!help {ctx.command.name}` for more info."
        elif isinstance(error, commands.BadArgument):
            message = f"I couldn't understand one of your arguments. Try `!help {ctx.command.name}` for more info."
        elif isinstance(error, (commands.NotOwner, commands.MissingPermissions)):
            message = "You don't have permission to use this command."
        elif isinstance(error, commands.CheckFailure):
            # A generic message for other checks that might fail.
            message = "You don't meet the requirements to run this command."
        else:
            # For any other errors, log them and send a generic failure message.
            logging.error(
                f"An unexpected error occurred in command '{ctx.command}': {error}"
            )
            self.data_manager.log_messaging_event(
                direction="outgoing",
                method="Discord",
                recipient_or_sender=str(ctx.author.id),
                content=f"Error in command {ctx.command}: {error}",
                status="failed",
            )
            message = "An unexpected error occurred while running the command."

        # Send the error message. We use send_message to handle both interactions and regular commands.
        await self.send_message(
            message, ctx=ctx, interaction=ctx.interaction, ephemeral=True
        )

    async def on_message(self, message):
        """
        Processes incoming messages and dispatches commands.
        """
        if message.author == self.user:
            return

        await self.process_commands(message)

    @tasks.loop(time=PREP_TIME)
    async def prepare_daily_question_task(self):
        """
        Prepares the daily question in advance to ensure the morning message happens on time.
        This handles the potentially slow operations (LLM generation, validation) before the deadline.
        """
        logging.info(
            f"Preparation task running at {datetime.datetime.now(TIMEZONE)}..."
        )
        try:
            # Run in a thread pool to avoid blocking the event loop during Gemini API calls
            await asyncio.to_thread(self.game.set_daily_question)
            logging.info("Daily question prepared successfully.")
        except Exception as e:
            self._log_task_error(e, "prepare_daily_question_task")

    @tasks.loop(time=MORNING_TIME)
    async def morning_message_task(self, silent: bool = False):
        """Sends the morning message and question to all subscribers."""
        logging.info(
            f"Morning message task running at {datetime.datetime.now(TIMEZONE)}..."
        )
        try:
            await asyncio.to_thread(self.game.set_daily_question)
        except Exception as e:
            self._log_task_error(e, "morning_message_task - set_daily_question")
            # If we can't set a question, there's no point in sending a message.
            return

        if not silent:
            # Send any pending season announcements (transition or reminder)
            announcements = list(self.game.pending_season_announcements)
            self.game.pending_season_announcements.clear()
            for msg in announcements:
                try:
                    await self._broadcast_announcement(msg)
                except Exception as e:
                    self._log_task_error(
                        e, "morning_message_task - season_announcement"
                    )

            try:
                morning_note = self.game.pending_morning_note
                self.game.pending_morning_note = None
                if morning_note:
                    original_getter = self.game.get_morning_message_content
                    morning_content_getter = (
                        lambda note=morning_note: f"{note}\n\n{original_getter()}"
                    )
                else:
                    morning_content_getter = self.game.get_morning_message_content
                await self._send_daily_message_to_all_subscribers(
                    morning_content_getter,
                    "morning_message",
                    send_leaderboard=True,
                    include_answer_button=True,
                )
            except Exception as e:
                self._log_task_error(e, "morning_message_task - send_message")

    @tasks.loop(
        time=AUTO_SKIP_TIME or datetime.time(hour=12, minute=0, tzinfo=TIMEZONE)
    )
    async def auto_skip_task(self, silent: bool = False):
        """Automatically skips the daily question if no one has answered correctly yet."""
        logging.info(f"Auto-skip task running at {datetime.datetime.now(TIMEZONE)}...")
        if not self.game.daily_q or self.game.daily_question_id is None:
            logging.warning("Auto-skip task: No daily question set, skipping.")
            return

        reveal_msg = self.game.get_skip_reveal_message(auto=True)
        try:
            skipped = await asyncio.to_thread(self.game.auto_skip_if_unsolved)
        except Exception as e:
            self._log_task_error(e, "auto_skip_task - auto_skip_if_unsolved")
            return

        if not skipped:
            return

        if not silent:
            try:
                await self._broadcast_announcement(
                    reveal_msg, success_status="auto_skip_reveal"
                )
                await self._send_daily_message_to_all_subscribers(
                    lambda: f"The new question is:\n{self.game.get_morning_message_content()}",
                    "auto_skip_question",
                    include_answer_button=True,
                )
            except Exception as e:
                self._log_task_error(e, "auto_skip_task - send_message")
        else:
            logging.info("Auto-skip task running in silent mode, skipping send.")

    @tasks.loop(time=REMINDER_TIME)
    async def reminder_message_task(self, silent: bool = False):
        """Sends a reminder to all subscribers, tagging those who haven't guessed."""
        logging.info(
            f"Reminder message task running at {datetime.datetime.now(TIMEZONE)}..."
        )
        if not self.game.daily_q:
            logging.warning("Reminder task: No daily question set, skipping reminder.")
            return

        # Attempt hint regeneration if it failed at morning preparation time
        if not self.game.daily_q.hint:
            try:
                await asyncio.to_thread(self.game.regenerate_hint_if_missing)
            except Exception as e:
                self._log_task_error(e, "reminder_message_task - regenerate_hint")

        if not silent:
            try:
                content_getter = lambda: self.game.get_reminder_message_content(
                    self.config.get_bool("JBOT_TAG_UNANSWERED_PLAYERS")
                )
                logging.debug(
                    f"Reminder message content ({len(content_getter())} chars): {content_getter()[:200]}..."
                )

                await self._send_daily_message_to_all_subscribers(
                    content_getter, "reminder_message", include_answer_button=True
                )
                logging.info("Reminder message sent successfully")
            except Exception as e:
                self._log_task_error(e, "reminder_message_task")
        else:
            logging.info("Reminder message task running in silent mode, skipping send.")

    @tasks.loop(time=EVENING_TIME)
    async def evening_message_task(self, silent: bool = False):
        """Sends the evening answer to all subscribers."""
        logging.info(
            f"Evening message task running at {datetime.datetime.now(TIMEZONE)}..."
        )

        # 1. Apply end-of-day crowd wisdom bonus before leaderboard/roles.
        try:
            self.game.apply_crowd_wisdom_bonus()
        except Exception as e:
            self._log_task_error(e, "evening_message_task - apply_crowd_wisdom_bonus")

        # 2. Update roles
        try:
            logging.info("Updating roles...")
            roles_manager = RolesGameMode(self.data_manager, self.config)
            roles_manager.run()  # Update roles in DB
            for guild in self.guilds:
                await self.apply_discord_roles(guild)
            logging.info("Roles updated.")
        except Exception as e:
            self._log_task_error(e, "evening_message_task - update_roles")

        # 3. (Shield check removed — rest mechanic has no end-of-day penalty)

        # 4. Send evening message
        if not silent:
            try:

                def content_getter(**kwargs):
                    return self.game.get_evening_message_content(**kwargs)

                await self._send_daily_message_to_all_subscribers(
                    content_getter,
                    "evening_message",
                    send_leaderboard=True,
                    requires_guild=True,
                    show_daily_bonuses=True,
                    view_class=EveningActionView,
                )
            except Exception as e:
                self._log_task_error(e, "evening_message_task - send_message")

        # 5. End the daily game (clear question, reset powerup states)
        # Save question ID before clearing, needed for post-game verification.
        daily_question_id = self.game.daily_question_id
        self.game.end_daily_game()

        # 5b. Send any season announcements queued during end_daily_game
        # (e.g. end-of-season message on the last day of the season)
        announcements = list(self.game.pending_evening_announcements)
        self.game.pending_evening_announcements.clear()
        for msg in announcements:
            try:
                await self._broadcast_announcement(msg)
            except Exception as e:
                self._log_task_error(e, "evening_message_task - season_announcement")

        # 6. Verify daily play — compare simulator-expected state against DB
        try:
            if daily_question_id:
                diffs = self.game.verify_daily_play(daily_question_id)
                if diffs is None:
                    logging.warning(
                        "verify_daily_play: verification skipped; prerequisite data unavailable."
                    )
                elif diffs:
                    report = self.game.format_verify_report(daily_question_id, diffs)
                    logging.warning(
                        "verify_daily_play: discrepancies found:\n%s", report
                    )
                    await self._notify_admins(report)
                else:
                    logging.info("verify_daily_play: all scores verified OK.")
        except Exception as e:
            self._log_task_error(e, "evening_message_task - verify_daily_play")

    async def apply_discord_roles(self, guild: discord.Guild):
        """
        Efficiently applies the 'first place' role to the current winner(s).
        - Fetches the role name from config.
        - Determines who should have the role from the database.
        - Compares against who currently has the role in Discord.
        - Only adds or removes roles if there is a change.
        """
        first_place_role_name = self.config.get("JBOT_FIRST_PLACE_ROLE_NAME")
        if not first_place_role_name:
            return  # Or log a warning

        # Get the discord.Role object, creating it if it doesn't exist.
        role = discord.utils.get(guild.roles, name=first_place_role_name)
        if not role:
            try:
                role = await guild.create_role(
                    name=first_place_role_name,
                    reason="JBot: Create First Place Role",
                )
            except discord.Forbidden:
                # Log that we don't have permissions to create roles
                return

        # Get the set of player IDs that should have the role from the database
        # Convert to int because database stores as TEXT but Discord uses int IDs
        db_winners = {
            int(pid)
            for pid in self.data_manager.get_player_ids_with_role(first_place_role_name)
        }

        # Get the set of members who currently have the role in Discord
        discord_winners = {member.id for member in role.members}

        # Determine who to add and who to remove
        to_add = db_winners - discord_winners
        to_remove = discord_winners - db_winners

        # Add the role to new winners
        for member_id in to_add:
            member = guild.get_member(member_id)
            if not member:
                try:
                    member = await guild.fetch_member(member_id)
                except discord.NotFound:
                    logging.warning(f"Member {member_id} not found in guild.")
                    continue
                except discord.HTTPException as e:
                    logging.warning(f"Failed to fetch member {member_id}: {e}")
                    continue

            if member:
                await member.add_roles(role, reason="JBot: Player achieved first place")

        # Remove the role from previous winners
        for member_id in to_remove:
            member = guild.get_member(member_id)
            if not member:
                try:
                    member = await guild.fetch_member(member_id)
                except discord.NotFound:
                    logging.warning(f"Member {member_id} not found in guild.")
                    continue
                except discord.HTTPException as e:
                    logging.warning(f"Failed to fetch member {member_id}: {e}")
                    continue
            if member:
                await member.remove_roles(
                    role, reason="JBot: Player no longer in first place"
                )

    def get_player_role_mention(self, guild: discord.Guild | None) -> str:
        """Return '<@&role_id>\\n' for JBOT_PLAYER_ROLE_NAME in guild, or '' if unavailable."""
        if not guild:
            return ""
        player_role_name = self.config.get("JBOT_PLAYER_ROLE_NAME")
        if not player_role_name:
            return ""
        role = discord.utils.get(guild.roles, name=player_role_name)
        return f"{role.mention}\n" if role else ""

    async def _send_daily_message_to_all_subscribers(
        self,
        content_getter,
        success_status: str,
        send_leaderboard: bool = False,
        requires_guild: bool = False,
        show_daily_bonuses: bool = False,
        include_answer_button: bool = False,
        view_class=None,
    ):
        """Helper function to send a daily message to all subscribers."""
        logging.debug(f"DiscordBot._send_daily_message_to_all_subscribers")
        if not self.game.daily_q:
            logging.warning("No question available for today.")
            return

        for sub in self.game.get_subscribed_users():
            guild = None
            player_tag = ""
            if sub.is_channel:
                channel = self.get_channel(sub.sub_id)
                if channel:
                    guild = channel.guild
                    player_tag = self.get_player_role_mention(guild)

            # Generate content
            if requires_guild:
                content = content_getter(guild=guild)
            else:
                content = content_getter()

            if sub.is_channel and player_tag:
                content = f"{player_tag}{content}"

            # Generate leaderboard if needed
            leaderboard = None
            if send_leaderboard:
                leaderboard = self.game.get_active_leaderboard(
                    guild, show_daily_bonuses=show_daily_bonuses
                )

            # Prepare view for buttons if this is a channel message
            view = None
            if sub.is_channel:
                if view_class is not None:
                    if (
                        view_class is EveningActionView
                        and has_question_citation(self.game.daily_q)
                        and self.game.question_db_id is not None
                    ):
                        view = view_class(self, question_db_id=self.game.question_db_id)
                    else:
                        view = view_class(self)
                elif include_answer_button:
                    view = GameActionView(self)

            await self.send_message(
                content,
                is_channel=sub.is_channel,
                target_id=sub.sub_id,
                success_status=success_status,
                view=view,
            )
            if leaderboard:
                await self.send_message(
                    leaderboard,
                    is_channel=sub.is_channel,
                    target_id=sub.sub_id,
                    success_status=success_status,
                    view=None,
                )

    def _log_task_error(self, e: Exception, task_name: str):
        """Logs an error for a background task."""
        logging.error(f"An error occurred during the {task_name}: {e}")
        self.data_manager.log_messaging_event(
            direction="outgoing",
            method="Discord",
            recipient_or_sender="N/A",
            content=f"Error in {task_name}: {e}",
            status="failed",
        )

    async def _broadcast_announcement(
        self, message: str, success_status: str = "season_announcement"
    ):
        """Send a plain message to all subscribers (no daily_q required)."""
        for sub in self.game.get_subscribed_users():
            await self.send_message(
                message,
                is_channel=sub.is_channel,
                target_id=sub.sub_id,
                success_status=success_status,
            )

    async def _notify_admins(self, message: str):
        """
        Sends a DM to each admin user listed in JBOT_ADMIN_USER_IDS.
        Silently skips if the config key is empty or not set.
        """
        raw = self.config.get("JBOT_ADMIN_USER_IDS", "")
        if not raw or not raw.strip():
            logging.debug(
                "_notify_admins: JBOT_ADMIN_USER_IDS not configured, skipping admin notification."
            )
            return
        for part in raw.split(","):
            user_id_str = part.strip()
            if not user_id_str:
                continue
            try:
                user_id = int(user_id_str)
            except ValueError:
                logging.warning(
                    "_notify_admins: invalid user ID %r in JBOT_ADMIN_USER_IDS, skipping.",
                    user_id_str,
                )
                continue
            await self.send_message(
                message,
                is_channel=False,
                target_id=user_id,
                success_status="admin_alert",
            )

    async def send_message(
        self,
        content: str,
        is_channel: bool = False,
        target_id: int = -1,
        ctx=None,
        interaction=None,
        ephemeral=False,
        success_status="sent",
        view: discord.ui.View = None,
    ):
        """Sends a message to a Discord user, channel, or context. Supports ephemeral for interaction responses and views for buttons."""
        if target_id < 0 and ctx is None and interaction is None:
            raise ValueError("Either target_id, ctx, or interaction must be provided.")
        try:
            if interaction is not None:
                # If responding to an interaction, support ephemeral (and an
                # optional view, e.g. the private Power-ups menu).
                kwargs = {"ephemeral": ephemeral}
                if view is not None:
                    kwargs["view"] = view
                if not interaction.response.is_done():
                    await interaction.response.send_message(content, **kwargs)
                else:
                    await interaction.followup.send(content, **kwargs)
                target_id = (
                    interaction.user.id if hasattr(interaction, "user") else target_id
                )
            elif ctx is not None:
                await ctx.send(content, view=view)
                target_id = ctx.channel.id if ctx.guild else ctx.author.id
            elif is_channel:
                channel = self.get_channel(target_id)
                if channel:
                    await channel.send(content, view=view)
            else:
                user = await self.fetch_user(target_id)
                if user:
                    await user.send(content)
            self.data_manager.log_messaging_event(
                direction="outgoing",
                method="Discord",
                recipient_or_sender=str(target_id),
                content=content,
                status=success_status,
            )
        except Exception as e:
            logging.error(f"Error sending message to {target_id}: {e}")
            self.data_manager.log_messaging_event(
                direction="outgoing",
                method="Discord",
                recipient_or_sender=str(target_id),
                content=content,
                status=f"failed - {e}",
            )


async def discord_bot_async(
    config: ConfigReader,
    data_manager: "DataManager",
    player_manager: "PlayerManager",
):
    """Main function to initialize and run the bot."""
    from src.cfg.main import MissingConfigurationError
    from src.core.gemini_manager import DEFAULT_GEMINI_MODEL, GeminiManager
    from src.core.succotash_client import SuccotashClient

    gemini_manager = None
    try:
        gemini_api_key = config.get_gemini_api_key()
        if gemini_api_key:
            gemini_manager = GeminiManager(
                api_key=gemini_api_key,
                model=config.get("GEMINI_MODEL", DEFAULT_GEMINI_MODEL),
                fallback_model=config.get("GEMINI_FALLBACK_MODEL") or None,
            )
    except ValueError as e:
        logging.warning(f"Could not initialize GeminiManager: {e}")

    succotash_client = None
    try:
        succotash_api_key = config.get_succotash_api_key()
        if isinstance(succotash_api_key, str) and succotash_api_key:
            succotash_client = SuccotashClient(
                api_key=succotash_api_key,
                base_url=config.get_succotash_api_url(),
            )
    except (ValueError, MissingConfigurationError) as e:
        logging.warning(f"Could not initialize SuccotashClient: {e}")

    # Load all sources from TOML configuration
    sources = config.parse_question_sources(
        gemini_manager, succotash_client=succotash_client
    )

    special_dates_enabled = config.is_special_dates_enabled() is True
    date_schedule = config.load_date_schedule() if special_dates_enabled else None

    question_selector = QuestionSelector(
        sources=sources,
        gemini_manager=gemini_manager,
        succotash_client=succotash_client,
        date_schedule=date_schedule,
        special_dates_enabled=special_dates_enabled,
    )
    game = GameRunner(question_selector, data_manager, player_manager)
    game.reminder_time = REMINDER_TIME

    bot = DiscordBot(config.get("JBOT_DISCORD_BOT_TOKEN"), game, config, player_manager)
    await bot.run()


def run_discord_bot(
    config: ConfigReader,
    data_manager: "DataManager",
    player_manager: "PlayerManager",
):
    try:
        asyncio.run(discord_bot_async(config, data_manager, player_manager))
    except KeyboardInterrupt:
        logging.info("Bot shutdown requested by user.")
