from discord.ext import commands
from src.cogs.quick_actions import build_post_guess_powerup_view
from src.core.guess_display import process_guess


class Trivia(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    @commands.hybrid_command()
    async def answer(self, ctx: commands.Context, *, guess: str):
        """Answer the current daily question."""
        # Defer the response to prevent timeouts, making it ephemeral so only the user sees it.
        await ctx.interaction.response.defer(ephemeral=True)

        outcome = process_guess(
            self.bot.game,
            ctx.author.id,
            ctx.author.display_name,
            guess,
            ctx.author.mention,
        )
        followup_kwargs: dict = {}
        if outcome.has_powerups:
            view = build_post_guess_powerup_view(self.bot, ctx.author.id)
            if view is not None:
                followup_kwargs["view"] = view
        await ctx.interaction.followup.send(outcome.private_message, **followup_kwargs)
        if outcome.public_message:
            await ctx.channel.send(outcome.public_message)


async def setup(bot):
    await bot.add_cog(Trivia(bot))
