import asyncio
import logging

import discord
from discord.ext import commands

from src.cogs.quick_actions import GameActionView
from src.core.subscriber import Subscriber
from src.core.guess_display import (
    format_answer_correction_applied,
    format_answer_correction_preview,
    is_answer_revealed,
)


class Admin(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    @commands.hybrid_group(name="admin", description="Administrative commands.")
    @commands.has_permissions(administrator=True)
    async def admin(self, ctx: commands.Context):
        """Administrative commands."""
        if ctx.invoked_subcommand is None:
            await ctx.send_help(ctx.command)

    @admin.command(name="refund", description="Refunds score/streak to a player.")
    async def refund(
        self,
        ctx: commands.Context,
        member: discord.Member,
        amount: int,
        streak: int = None,
        *,
        reason: str,
    ):
        """(admin) Refunds score/streak to a player."""
        player_manager = self.bot.player_manager
        player = player_manager.refund_player(
            str(member.id),
            member.display_name,
            amount,
            streak,
            str(ctx.author.id),
            reason,
        )
        if not player:
            await ctx.send(f"Could not find player {member.display_name} after refund.")
            return

        msg = f"Refunded {member.mention}: {amount:+} (Score: {player.score}"
        if streak is not None:
            msg += f", Streak: {streak}"
        msg += f"). Reason: {reason}"

        await ctx.send(msg)

    @admin.command(name="subscribe", description="Sub/unsub from daily questions.")
    async def subscribe(
        self,
        ctx: commands.Context,
        subscribe: bool,
        member: discord.Member = None,
        channel: discord.TextChannel = None,
    ):
        await ctx.defer()
        """(admin) Sub/unsub from daily questions."""
        if not member and not channel:
            await ctx.send("Please provide a member or a channel to subscribe.")
            return

        if member and channel:
            await ctx.send("Please provide either a member or a channel, not both.")
            return

        if member:
            subscriber = Subscriber(
                member.id,
                member.display_name,
                is_channel=False,
            )
            target_name = member.display_name
        else:  # channel
            subscriber = Subscriber(
                channel.id,
                channel.name,
                is_channel=True,
            )
            target_name = channel.name

        if subscribe:
            self.bot.game.add_subscriber(subscriber)
            await ctx.send(f"Subscribed {target_name} to daily questions.")
        else:
            self.bot.game.remove_subscriber(subscriber)
            await ctx.send(f"Unsubscribed {target_name} from daily questions.")
        return

    @admin.command(
        name="add_answer",
        description="(admin) Adds an alternative answer and refunds points.",
    )
    async def add_answer(
        self, ctx: commands.Context, answer_text: str, apply: bool = False
    ):
        # Defer as ephemeral to prevent players from seeing the new answer
        await ctx.interaction.response.defer(ephemeral=True)

        result = self.bot.game.recalculate_scores_for_new_answer(
            answer_text, str(ctx.author.id), dry_run=not apply
        )

        if result["status"] == "error":
            await ctx.interaction.followup.send(f"Error: {result['message']}")
            return

        # Determine if answer has been revealed
        is_revealed = is_answer_revealed(self.bot)

        # Build the message body (shared between dry-run and applied)
        if is_revealed:
            header = f"Added ||{answer_text}|| as a correct answer.\n"
        else:
            header = "Added alternative answer.\n"

        summary = (
            f"Updated scores for {result['updated_players']} players.\n"
            f"Total points refunded: {result['total_refunded']}."
        )
        if result.get("age_warning"):
            summary = result["age_warning"] + "\n" + summary

        use_season = self.bot.game.season_manager.enabled

        if apply:
            public_msg = format_answer_correction_applied(
                result, answer_text, is_revealed, use_season
            )
            await ctx.interaction.followup.send("Done.", ephemeral=True)
            await ctx.channel.send(public_msg)
        else:
            dry_msg = format_answer_correction_preview(result, answer_text, is_revealed)
            await ctx.interaction.followup.send(dry_msg)

    @admin.command(name="resend", description="Resend a scheduled message.")
    @discord.app_commands.choices(
        message_type=[
            discord.app_commands.Choice(name="morning", value="morning"),
            discord.app_commands.Choice(name="reminder", value="reminder"),
            discord.app_commands.Choice(name="evening", value="evening"),
        ]
    )
    async def resend(
        self,
        ctx: commands.Context,
        message_type: str,
        silent: bool = True,
        regenerate_hint: bool = False,
    ):
        """(admin) Resend a scheduled message. Optionally regenerate the hint before resending."""
        await ctx.defer()

        # Regenerate hint if requested
        if regenerate_hint:
            if not self.bot.game.daily_q:
                await ctx.send(
                    "Cannot regenerate hint: no active question.", ephemeral=True
                )
                return

            original_hint = self.bot.game.daily_q.hint
            try:
                # Note: This is a blocking call that may take 10+ seconds
                new_hint = self.bot.game.question_selector.get_hint_from_gemini(
                    self.bot.game.daily_q
                )
                if new_hint:
                    self.bot.game.daily_q.hint = new_hint
                    self.bot.data_manager.update_daily_question_hint(
                        self.bot.game.daily_question_id, new_hint
                    )
                    await ctx.send(
                        f"✅ Hint regenerated.\n**Old:** ||{original_hint}||\n**New:** ||{new_hint}||",
                        ephemeral=True,
                    )
                else:
                    await ctx.send(
                        "❌ Hint generation returned empty result.", ephemeral=True
                    )
                    return
            except Exception as e:
                await ctx.send(f"❌ Error generating hint: {e}", ephemeral=True)
                return

        if message_type.lower() == "morning":
            await self.bot.morning_message_task(silent=silent)
            if not silent:
                await ctx.send("Morning message resent.")
        elif message_type.lower() == "reminder":
            await self.bot.reminder_message_task(silent=silent)
            if not silent:
                await ctx.send("Reminder message resent.")
        elif message_type.lower() == "evening":
            await self.bot.evening_message_task(silent=silent)
            if not silent:
                await ctx.send("Evening message resent.")
        else:
            await ctx.send(
                "Invalid message type. Use 'morning', 'reminder', or 'evening'."
            )

        if silent and not regenerate_hint:
            await ctx.send(f"Silently resent {message_type} message.", ephemeral=True)

    @admin.command(name="skip", description="Skips the current daily question.")
    async def skip(self, ctx: commands.Context):
        """(admin) Skips the current daily question."""
        await ctx.defer()

        if not self.bot.game.daily_q:
            await ctx.send("There is no active question to skip.")
            return

        reveal_msg = self.bot.game.get_skip_reveal_message(auto=False)
        if await asyncio.to_thread(self.bot.game.reset_daily_question):
            new_question = self.bot.game.daily_q
            question_content = self.bot.game.format_question(new_question)
            player_tag = self.bot.get_player_role_mention(ctx.guild)
            await ctx.send(reveal_msg)
            await ctx.send(
                f"{player_tag}The new question is:\n{question_content}",
                view=GameActionView(self.bot),
            )
        else:
            await ctx.send("Failed to skip the daily question. Check the logs.")

    @admin.command(name="ping", description="Check bot response time.")
    async def ping(self, ctx: commands.Context):
        """(admin) Check the bot's response time."""
        response_content = "Pong!"
        await self.bot.send_message(response_content, interaction=ctx.interaction)

    @admin.command(name="season", description="View or end the current season.")
    async def season(
        self,
        ctx: commands.Context,
        end: bool = False,
        force: bool = False,
    ):
        """(admin) Show season info, or end the current season with end:True."""
        await ctx.defer(ephemeral=True)

        game = self.bot.game
        season_manager = game.season_manager

        if not season_manager.enabled:
            await ctx.send("Seasons are not enabled.", ephemeral=True)
            return

        current_season = game.data_manager.get_current_season()
        if not current_season:
            await ctx.send("No active season found.", ephemeral=True)
            return

        if not end:
            # Info view
            current_day, total_days = season_manager.get_season_progress(current_season)
            player_count = len(
                game.data_manager.get_season_scores(
                    current_season.season_id, limit=1000
                )
            )
            lines = [
                f"**Season: {current_season.season_name}**",
                f"ID:        {current_season.season_id}",
                f"Dates:     {current_season.start_date} → {current_season.end_date}",
                f"Progress:  Day {current_day}/{total_days}",
                f"Players:   {player_count}",
            ]
            await ctx.send("\n".join(lines), ephemeral=True)
            return

        # end:True — mid-day guard
        if game.daily_question_id is not None and not force:
            await ctx.send(
                "A question is active — ending the season now would freeze out players "
                "who haven't answered yet. Wait until after the answer is revealed, "
                "or use `force:True` to override.",
                ephemeral=True,
            )
            return

        if force and game.daily_question_id is not None:
            logging.warning(
                f"Admin {ctx.author} force-ending season {current_season.season_id} "
                "while a daily question is active."
            )

        season_manager.finalize_season(current_season.season_id)
        next_season = season_manager.get_or_create_current_season()
        next_name = next_season.season_name if next_season else "unknown"
        await ctx.send(
            f"✅ Season **{current_season.season_name}** finalized. "
            f"Next season: **{next_name}**.",
            ephemeral=True,
        )

    @admin.command(
        name="roll_powerups",
        description="Roll a Mystery Box for eligible players (or a specific member).",
    )
    @discord.app_commands.choices(
        scope=[
            discord.app_commands.Choice(name="active_season", value="active_season"),
            discord.app_commands.Choice(
                name="today_participants", value="today_participants"
            ),
            discord.app_commands.Choice(name="all_players", value="all_players"),
        ]
    )
    async def roll_powerups(
        self,
        ctx: commands.Context,
        scope: str = "active_season",
        member: discord.Member = None,
        force: bool = False,
        apply: bool = False,
    ):
        """(admin) Roll Mystery Boxes for eligible players or a single member."""
        await ctx.defer(ephemeral=True)

        game = self.bot.game
        powerup_manager = game.managers.get("powerup")
        if not powerup_manager:
            await ctx.send("Power-ups are not available.", ephemeral=True)
            return

        active_dq_id = game.daily_question_id if game.daily_q else None
        result = powerup_manager.roll_powerups(
            scope=scope,
            daily_question_id=active_dq_id,
            player_id=str(member.id) if member is not None else None,
            force=force,
            apply=apply,
        )
        if result["status"] == "error":
            await ctx.send(f"Error: {result['message']}", ephemeral=True)
            return

        granted = result["granted"]
        counts: dict[str, int] = {}
        for item in granted.values():
            counts[item] = counts.get(item, 0) + 1
        dist = ", ".join(f"{k}: {v}" for k, v in sorted(counts.items())) or "none"

        header = (
            "✅ **Mystery Boxes rolled & saved**"
            if apply
            else "🔍 **Dry run (pass `apply:True` to commit)**"
        )
        target_line = (
            f"Target: {member.display_name} (`{member.id}`)"
            if member is not None
            else f"Scope: `{result['scope']}`"
        )
        if force:
            target_line += " (force: True)"
        lines = [
            header,
            target_line,
            f"Eligible: {result['eligible']} | Granted: {len(granted)} | Skipped (non-empty): {result['skipped']}",
            f"Distribution: {dist}",
        ]
        if result["rotated_out"]:
            lines.append(f"Rotated out (full bank): {len(result['rotated_out'])}")
        await ctx.send("\n".join(lines), ephemeral=True)


async def setup(bot):
    await bot.add_cog(Admin(bot))
