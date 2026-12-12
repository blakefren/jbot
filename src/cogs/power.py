from typing import Optional

import discord
from discord.ext import commands

from src.cogs.quick_actions import PowerUpHubView
from src.core.powerup import PowerUpError


class Power(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    @commands.hybrid_group(name="power", description="Use game powers.")
    async def power(self, ctx: commands.Context):
        """Use game powers."""
        if ctx.invoked_subcommand is None:
            await ctx.send_help(ctx.command)

    def _get_manager(self):
        return self.bot.game.managers.get("powerup")

    def _active_question_id(self) -> int | None:
        return self.bot.game.daily_question_id if self.bot.game.daily_q else None

    async def _send_private(self, ctx: commands.Context, message: str):
        """Reply privately: ephemeral for slash commands, DM for text commands."""
        if ctx.interaction:
            await self.bot.send_message(
                message, interaction=ctx.interaction, ephemeral=True
            )
        else:
            await ctx.author.send(message)

    async def _send_public(self, ctx: commands.Context, message: str):
        """Announce a public power-up outcome in the channel."""
        if ctx.interaction:
            await self.bot.send_message(message, interaction=ctx.interaction)
        else:
            await ctx.channel.send(message)

    @power.command(
        name="items",
        description="View your Mystery Box power-ups (Active + On Deck).",
    )
    async def items(self, ctx: commands.Context):
        manager = self._get_manager()
        if not manager:
            await self._send_private(ctx, "Power-ups are not available.")
            return

        player_id = str(ctx.author.id)
        content = manager.format_item_hub(
            player_id, self._active_question_id() is not None
        )
        if ctx.interaction:
            await self.bot.send_message(
                content,
                interaction=ctx.interaction,
                ephemeral=True,
                view=PowerUpHubView(self.bot, player_id),
            )
        else:
            # Text commands can't show private buttons; DM the bank instead.
            await ctx.author.send(content)

    @power.command(
        name="use",
        description="Use your Active (Slot 1) power-up. Target is only for Steal.",
    )
    async def use(self, ctx: commands.Context, target: Optional[discord.Member] = None):
        manager = self._get_manager()
        if not manager:
            await self._send_private(ctx, "Power-ups are not available.")
            return

        try:
            outcome = manager.use_active_item(
                str(ctx.author.id),
                self._active_question_id(),
                target_id=str(target.id) if target else None,
            )
        except PowerUpError as e:
            await self._send_private(ctx, str(e))
            return

        if getattr(outcome, "public", False):
            await self._send_public(ctx, outcome)
        else:
            await self._send_private(ctx, outcome)

    @power.command(
        name="discard",
        description="Discard your Active (Slot 1) power-up to reach the next one.",
    )
    async def discard(self, ctx: commands.Context):
        manager = self._get_manager()
        if not manager:
            await self._send_private(ctx, "Power-ups are not available.")
            return

        try:
            outcome = manager.discard_active_item(
                str(ctx.author.id), self._active_question_id()
            )
        except PowerUpError as e:
            await self._send_private(ctx, str(e))
            return
        await self._send_private(ctx, outcome)

    @power.command(
        name="rest",
        description="Skip today, keep your streak, earn a point bonus tomorrow.",
    )
    async def rest(self, ctx: commands.Context):
        if not self.bot.game.daily_q:
            await self.bot.send_message(
                "There is no active question right now.",
                interaction=ctx.interaction,
                ephemeral=True,
            )
            return

        manager = self._get_manager()
        if manager:
            try:
                public_msg, private_msg = manager.rest(
                    str(ctx.author.id),
                    self.bot.game.daily_question_id,
                    self.bot.game.daily_q.answer,
                )

                # Send public announcement to the channel
                if ctx.interaction:
                    await self.bot.send_message(public_msg, interaction=ctx.interaction)
                    await self.bot.send_message(
                        private_msg, interaction=ctx.interaction, ephemeral=True
                    )
                else:
                    await ctx.channel.send(public_msg)
                    await ctx.author.send(private_msg)
            except Exception as e:
                await self.bot.send_message(
                    str(e), interaction=ctx.interaction, ephemeral=True
                )


async def setup(bot):
    await bot.add_cog(Power(bot))
