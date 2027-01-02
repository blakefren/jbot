import asyncio
import discord
import logging
import re
from src.cfg.main import ConfigReader
from src.core.guess_display import (
    ALREADY_SOLVED_MESSAGE,
    format_answer_correction_applied,
    format_answer_correction_preview,
    format_question_source,
    is_answer_revealed,
    process_guess,
)
from src.core.powerup import DISCARD_EMOJI, PowerUpError, format_roll_powerups_result

# Private Power-ups menus are ephemeral and short-lived (not persistent views).
POWERUP_MENU_TIMEOUT = 600
MAX_SELECT_OPTIONS = 25  # Discord limit for a single select menu


class AnswerModal(discord.ui.Modal):
    """Modal for players to submit their answer to the daily trivia question.

    The question text is shown in the channel message; players click the Answer button
    and type their answer here when ready.
    """

    def __init__(self, bot, question_text: str, player_id: int):
        super().__init__(title="Submit Your Answer", timeout=300)
        self.bot = bot
        self.question_text = question_text
        self.player_id = player_id

        # Add a text input field for the answer
        self.answer_input = discord.ui.TextInput(
            label="Your Answer",
            placeholder="Type your answer here...",
            required=True,
            max_length=500,
            style=discord.TextStyle.paragraph,
        )
        self.add_item(self.answer_input)

    async def on_submit(self, interaction: discord.Interaction):
        """Called when the user submits the modal."""
        await interaction.response.defer(ephemeral=True)

        guess = str(self.answer_input.value).strip()

        outcome = process_guess(
            self.bot.game,
            interaction.user.id,
            interaction.user.display_name,
            guess,
            interaction.user.mention,
        )
        followup_kwargs: dict = {"ephemeral": True}
        if outcome.has_powerups:
            view = build_post_guess_powerup_view(self.bot, interaction.user.id)
            if view is not None:
                followup_kwargs["view"] = view
        await interaction.followup.send(outcome.private_message, **followup_kwargs)
        if outcome.public_message and interaction.channel:
            await interaction.channel.send(outcome.public_message)


class RestConfirmationView(discord.ui.View):
    """Sub-view with confirmation button for rest command."""

    def __init__(self, bot):
        super().__init__(timeout=None)
        self.bot = bot

    @discord.ui.button(
        label="Confirm",
        style=discord.ButtonStyle.danger,
        custom_id="rest_confirm",
    )
    async def confirm_rest(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ):
        """Confirm and execute rest command."""
        await interaction.response.defer(ephemeral=True)

        if not self.bot.game.daily_q:
            await interaction.followup.send(
                "There is no active question right now.", ephemeral=True
            )
            return

        try:
            manager = self.bot.game.managers.get("powerup")
            if not manager:
                await interaction.followup.send(
                    "Power-ups are not available.", ephemeral=True
                )
                return

            public_msg, private_msg = manager.rest(
                str(interaction.user.id),
                self.bot.game.daily_question_id,
                self.bot.game.daily_q.answer,
            )

            # Send public announcement
            channel = interaction.channel
            if channel:
                await channel.send(public_msg)
            # Send private confirmation
            await interaction.followup.send(private_msg, ephemeral=True)
        except Exception as e:
            logging.error(f"Error processing rest: {e}")
            await interaction.followup.send(str(e), ephemeral=True)


class SkipConfirmationView(discord.ui.View):
    """Sub-view with confirmation button for skip command."""

    def __init__(self, bot):
        super().__init__(timeout=None)
        self.bot = bot
        self._processing = False

    @discord.ui.button(
        label="Confirm Skip",
        style=discord.ButtonStyle.danger,
        custom_id="admin:skip_confirm",
    )
    async def confirm_skip(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ):
        """Confirm and execute skip command."""
        if self._processing:
            return
        self._processing = True
        self.stop()

        if not self.bot.game.daily_q:
            await interaction.response.edit_message(
                content="There is no active question to skip.", view=None
            )
            return

        await interaction.response.edit_message(
            content="⏳ Skipping question...", view=None
        )

        try:
            reveal_msg = self.bot.game.get_skip_reveal_message(auto=False)
            if await asyncio.to_thread(self.bot.game.reset_daily_question):
                new_question = self.bot.game.daily_q
                question_content = self.bot.game.format_question(new_question)
                player_tag = self.bot.get_player_role_mention(interaction.guild)
                await interaction.channel.send(reveal_msg)
                await interaction.channel.send(
                    f"{player_tag}The new question is:\n{question_content}",
                    view=GameActionView(self.bot),
                )
                await interaction.edit_original_response(content="✅ Question skipped.")
            else:
                await interaction.edit_original_response(
                    content="❌ Failed to skip the daily question. Check the logs."
                )
        except Exception as e:
            logging.error(f"Error skipping question: {e}")
            await interaction.edit_original_response(content=f"❌ Error: {e}")


class AddAnswerConfirmationView(discord.ui.View):
    """View with Apply/Cancel buttons after dry-run preview."""

    def __init__(self, bot, answer_text: str, admin_id: str):
        super().__init__(timeout=None)
        self.bot = bot
        self.answer_text = answer_text
        self.admin_id = admin_id

    @discord.ui.button(
        label="Apply",
        style=discord.ButtonStyle.success,
        custom_id="admin:add_answer_apply",
    )
    async def apply_answer(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ):
        """Apply the answer change."""
        await interaction.response.defer(ephemeral=True)

        try:
            result = self.bot.game.recalculate_scores_for_new_answer(
                self.answer_text, self.admin_id, dry_run=False
            )

            if result["status"] == "error":
                await interaction.followup.send(
                    f"❌ Error: {result['message']}", ephemeral=True
                )
                return

            is_revealed = is_answer_revealed(self.bot)

            # Build the message body
            if is_revealed:
                header = f"Added ||{self.answer_text}|| as a correct answer.\n"
            else:
                header = "Added alternative answer.\n"

            summary = (
                f"Updated scores for {result['updated_players']} players.\n"
                f"Total points refunded: {result['total_refunded']}."
            )
            if result.get("age_warning"):
                summary = result["age_warning"] + "\n" + summary

            use_season = self.bot.game.season_manager.enabled

            public_msg = format_answer_correction_applied(
                result,
                self.answer_text,
                is_revealed,
                use_season,
            )

            await interaction.channel.send(public_msg)
            await interaction.followup.send(
                "✅ Answer applied and scores updated.", ephemeral=True
            )

        except Exception as e:
            logging.error(f"Error applying answer: {e}")
            await interaction.followup.send(f"❌ Error: {e}", ephemeral=True)

    @discord.ui.button(
        label="Cancel",
        style=discord.ButtonStyle.secondary,
        custom_id="admin:add_answer_cancel",
    )
    async def cancel_answer(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ):
        """Cancel the answer change."""
        await interaction.response.defer(ephemeral=True)
        await interaction.followup.send("Cancelled.", ephemeral=True)


class AddAnswerModal(discord.ui.Modal):
    """Modal for admins to add an alternative answer."""

    def __init__(self, bot):
        super().__init__(title="Add Alternative Answer", timeout=300)
        self.bot = bot

        self.answer_input = discord.ui.TextInput(
            label="Answer Text",
            placeholder="Enter the alternative answer...",
            required=True,
            max_length=500,
        )
        self.add_item(self.answer_input)

    async def on_submit(self, interaction: discord.Interaction):
        """Called when the admin submits the modal."""
        await interaction.response.defer(ephemeral=True)

        answer_text = str(self.answer_input.value).strip()

        try:
            # Do a dry-run first
            result = self.bot.game.recalculate_scores_for_new_answer(
                answer_text, str(interaction.user.id), dry_run=True
            )

            if result["status"] == "error":
                await interaction.followup.send(
                    f"❌ Error: {result['message']}", ephemeral=True
                )
                return

            preview_msg = format_answer_correction_preview(
                result,
                answer_text,
                is_revealed=is_answer_revealed(self.bot),
            )

            # Show preview with Apply/Cancel buttons
            view = AddAnswerConfirmationView(
                self.bot, answer_text, str(interaction.user.id)
            )
            await interaction.followup.send(preview_msg, view=view, ephemeral=True)

        except Exception as e:
            logging.error(f"Error preparing answer preview: {e}")
            await interaction.followup.send(f"❌ Error: {e}", ephemeral=True)


class RefundSelectView(discord.ui.View):
    """Sub-view with UserSelect to choose a player to refund."""

    def __init__(self, bot):
        super().__init__(timeout=None)
        self.bot = bot

    @discord.ui.select(
        cls=discord.ui.UserSelect,
        placeholder="Choose a player to refund...",
        min_values=1,
        max_values=1,
        custom_id="admin:refund_user_select",
    )
    async def select_refund_target(
        self, interaction: discord.Interaction, select: discord.ui.UserSelect
    ):
        """Handle player selection for refund."""
        await interaction.response.defer(ephemeral=True)

        if not select.values:
            await interaction.followup.send("No player selected.", ephemeral=True)
            return

        member = select.values[0]
        modal = RefundModal(self.bot, member)
        await interaction.followup.send_modal(modal)


class RefundModal(discord.ui.Modal):
    """Modal for admins to enter refund details."""

    def __init__(self, bot, member: discord.Member):
        super().__init__(title="Refund Player", timeout=300)
        self.bot = bot
        self.member = member

        self.amount_input = discord.ui.TextInput(
            label="Amount (points)",
            placeholder="e.g., 50",
            required=True,
            max_length=10,
        )
        self.add_item(self.amount_input)

        self.streak_input = discord.ui.TextInput(
            label="Streak (optional, leave blank to skip)",
            placeholder="e.g., 5",
            required=False,
            max_length=10,
        )
        self.add_item(self.streak_input)

        self.reason_input = discord.ui.TextInput(
            label="Reason",
            placeholder="Brief reason for the refund...",
            required=True,
            max_length=500,
        )
        self.add_item(self.reason_input)

    async def on_submit(self, interaction: discord.Interaction):
        """Called when the admin submits the refund modal."""
        await interaction.response.defer(ephemeral=True)

        try:
            amount = int(str(self.amount_input.value).strip())
        except ValueError:
            await interaction.followup.send(
                "❌ Amount must be a valid integer.", ephemeral=True
            )
            return

        streak = None
        if self.streak_input.value and str(self.streak_input.value).strip():
            try:
                streak = int(str(self.streak_input.value).strip())
            except ValueError:
                await interaction.followup.send(
                    "❌ Streak must be a valid integer.", ephemeral=True
                )
                return

        reason = str(self.reason_input.value).strip()

        try:
            player_manager = self.bot.player_manager
            player = player_manager.refund_player(
                str(self.member.id),
                self.member.display_name,
                amount,
                streak,
                str(interaction.user.id),
                reason,
            )
            if not player:
                await interaction.followup.send(
                    f"❌ Could not find player {self.member.display_name} after refund.",
                    ephemeral=True,
                )
                return

            msg = (
                f"✅ Refunded {self.member.mention}: {amount:+} (Score: {player.score}"
            )
            if streak is not None:
                msg += f", Streak: {streak}"
            msg += f"). Reason: {reason}"

            await interaction.channel.send(msg)
            await interaction.followup.send("Refund processed.", ephemeral=True)

        except Exception as e:
            logging.error(f"Error processing refund: {e}")
            await interaction.followup.send(f"❌ Error: {e}", ephemeral=True)


class RollPowerUpsView(discord.ui.View):
    """Sub-view for configuring, previewing, and applying Mystery Box rolls."""

    def __init__(self, bot):
        super().__init__(timeout=POWERUP_MENU_TIMEOUT)
        self.bot = bot
        self.scope: str = "active_season"
        self.force: bool = False
        self.member = None
        self._processing: bool = False
        self._sync_controls()

    def _sync_controls(self) -> None:
        for opt in self.scope_select.options:
            opt.default = opt.value == self.scope
        self.force_button.label = f"Force: {'On' if self.force else 'Off'}"
        self.force_button.style = (
            discord.ButtonStyle.primary if self.force else discord.ButtonStyle.secondary
        )

    def _target_label(self) -> str | None:
        return (
            f"{self.member.display_name} (`{self.member.id}`)"
            if self.member is not None
            else None
        )

    def confirmation_text(self) -> str:
        """Return confirmation copy with scope and eligible counts (no items rolled)."""
        manager = _powerup_manager(self.bot)
        if manager is None:
            return "Error: Power-ups are not available."
        summary = manager.preview_roll_powerups(
            scope=self.scope,
            daily_question_id=_active_question_id(self.bot),
            player_id=str(self.member.id) if self.member is not None else None,
            force=self.force,
        )
        if summary.get("status") == "error":
            return f"Error: {summary['message']}"
        target_label = self._target_label()
        target_line = (
            f"Target: {target_label}"
            if target_label is not None
            else f"Scope: `{summary['scope']}`"
        )
        if summary.get("force"):
            target_line += " (force: True)"
        return "\n".join(
            [
                "🎲 **Roll Mystery Boxes**",
                target_line,
                f"Eligible: {summary['eligible']} | Will grant: {summary['will_grant']} | Skipped (non-empty): {summary['skipped']}",
                "Click **Roll & Save** to commit.",
            ]
        )

    @discord.ui.select(
        cls=discord.ui.Select,
        placeholder="Scope...",
        options=[
            discord.SelectOption(
                label="Active Season", value="active_season", default=True
            ),
            discord.SelectOption(
                label="Today's Participants", value="today_participants"
            ),
            discord.SelectOption(label="All Players", value="all_players"),
        ],
        row=0,
        custom_id="admin:roll_powerups_scope",
    )
    async def scope_select(
        self, interaction: discord.Interaction, select: discord.ui.Select
    ):
        """Update roll scope and refresh confirmation counts."""
        if select.values:
            self.scope = select.values[0]
            self.member = None
        self._sync_controls()
        await interaction.response.edit_message(
            content=self.confirmation_text(), view=self
        )

    @discord.ui.select(
        cls=discord.ui.UserSelect,
        placeholder="Optional: target a single player...",
        min_values=0,
        max_values=1,
        row=1,
        custom_id="admin:roll_powerups_member",
    )
    async def member_select(
        self, interaction: discord.Interaction, select: discord.ui.UserSelect
    ):
        """Target a specific player (or clear to use scope) and refresh confirmation."""
        self.member = select.values[0] if select.values else None
        await interaction.response.edit_message(
            content=self.confirmation_text(), view=self
        )

    @discord.ui.button(
        label="Force: Off",
        style=discord.ButtonStyle.secondary,
        row=2,
        custom_id="admin:roll_powerups_force",
    )
    async def force_button(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ):
        """Toggle force rolling for players who already hold items."""
        self.force = not self.force
        self._sync_controls()
        await interaction.response.edit_message(
            content=self.confirmation_text(), view=self
        )

    @discord.ui.button(
        label="Roll & Save",
        style=discord.ButtonStyle.success,
        row=2,
        custom_id="admin:roll_powerups_apply",
    )
    async def apply_button(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ):
        """Roll and persist Mystery Boxes in one step."""
        if self._processing:
            return
        self._processing = True

        manager = _powerup_manager(self.bot)
        if manager is None:
            result = {"status": "error", "message": "Power-ups are not available."}
        else:
            result = manager.roll_powerups(
                scope=self.scope,
                daily_question_id=_active_question_id(self.bot),
                player_id=str(self.member.id) if self.member is not None else None,
                force=self.force,
            )
        if result.get("status") == "error":
            self._processing = False
            await interaction.response.edit_message(
                content=f"❌ Error: {result['message']}", view=self
            )
            return

        self.stop()
        msg = format_roll_powerups_result(result, target_label=self._target_label())
        await interaction.response.edit_message(content=msg, view=None)

    @discord.ui.button(
        label="Cancel",
        style=discord.ButtonStyle.secondary,
        row=2,
        custom_id="admin:roll_powerups_cancel",
    )
    async def cancel_button(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ):
        """Close the roll power-ups menu."""
        self.stop()
        await interaction.response.edit_message(content="Cancelled.", view=None)


class AdminMenuView(discord.ui.View):
    """Sub-view for admin quick actions."""

    def __init__(self, bot):
        super().__init__(timeout=None)
        self.bot = bot

    @discord.ui.button(
        label="Refund",
        style=discord.ButtonStyle.blurple,
        custom_id="admin:refund",
    )
    async def admin_refund(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ):
        """Open refund player selection."""
        view = RefundSelectView(self.bot)
        await interaction.response.send_message(
            "Select a player to refund:", view=view, ephemeral=True
        )

    @discord.ui.button(
        label="Add Answer",
        style=discord.ButtonStyle.blurple,
        custom_id="admin:add_answer",
    )
    async def admin_add_answer(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ):
        """Open add_answer modal."""
        modal = AddAnswerModal(self.bot)
        await interaction.response.send_modal(modal)

    @discord.ui.button(
        label="Skip Question",
        style=discord.ButtonStyle.blurple,
        custom_id="admin:skip",
    )
    async def admin_skip(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ):
        """Open skip confirmation."""
        if not self.bot.game.daily_q:
            await interaction.response.send_message(
                "There is no active question to skip.", ephemeral=True
            )
            return

        skip_description = (
            "⚠️ This will skip the current question and load a new one. "
            "Players will see the new question immediately.\n\n"
            "Confirm to skip?"
        )
        view = SkipConfirmationView(self.bot)
        await interaction.response.send_message(
            skip_description, view=view, ephemeral=True
        )

    @discord.ui.button(
        label="Roll Power-ups",
        style=discord.ButtonStyle.blurple,
        custom_id="admin:roll_powerups",
    )
    async def admin_roll_powerups(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ):
        """Open Mystery Box roll configuration and preview."""
        if _powerup_manager(self.bot) is None:
            await interaction.response.send_message(
                "Power-ups are not available.", ephemeral=True
            )
            return

        view = RollPowerUpsView(self.bot)
        await interaction.response.send_message(
            view.confirmation_text(), view=view, ephemeral=True
        )


def _apply_powerup_emojis(view: discord.ui.View, bot) -> None:
    """Update Rest and Power-ups button labels with configured emojis."""
    config = getattr(bot, "config", None) or ConfigReader()
    labels = {
        "trivia:rest": f"{config.get('JBOT_EMOJI_REST', '😴')} Rest",
        "trivia:powerups": f"{config.get('JBOT_EMOJI_ITEM_BOX', '❓')} Power-ups",
    }

    for item in view.children:
        if isinstance(item, discord.ui.Button) and item.custom_id in labels:
            item.label = labels[item.custom_id]


def _powerup_manager(bot):
    return bot.game.managers.get("powerup")


def _active_question_id(bot) -> int | None:
    """Return today's question id while a question is live, else None."""
    return bot.game.daily_question_id if bot.game.daily_q else None


def build_powerup_hub(
    bot, player_id, notice: str = ""
) -> tuple[str, discord.ui.View | None]:
    """Return the private Power-ups HUD content and its view for a player."""
    manager = _powerup_manager(bot)
    if manager is None:
        return "Power-ups are not available.", None
    content = manager.format_item_hub(
        str(player_id), _active_question_id(bot) is not None
    )
    if notice:
        content = f"{notice}\n\n{content}"
    return content, PowerUpHubView(bot, str(player_id))


async def _send_powerup_hub(bot, interaction: discord.Interaction) -> None:
    """Open the private Power-ups HUD as a new ephemeral message."""
    content, view = build_powerup_hub(bot, interaction.user.id)
    if view is None:
        await interaction.response.send_message(content, ephemeral=True)
        return
    await interaction.response.send_message(content, view=view, ephemeral=True)


class PostGuessPowerUpView(discord.ui.View):
    """Ephemeral shortcut button attached to guess replies when holding items."""

    def __init__(self, bot, player_id: str):
        super().__init__(timeout=POWERUP_MENU_TIMEOUT)
        self.bot = bot
        self.player_id = str(player_id)
        manager = _powerup_manager(bot)
        bank = manager.get_player_bank(self.player_id) if manager else []
        capacity = manager.reducer.item_bank_capacity if manager else 2
        emoji = manager.emoji_item_box if manager else "❓"
        self.open_button.label = f"{emoji} Power-ups ({len(bank)}/{capacity})"

    @discord.ui.button(
        label="❓ Power-ups",
        style=discord.ButtonStyle.secondary,
        custom_id="guess:powerups",
    )
    async def open_button(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ):
        """Open the private Power-ups HUD."""
        await _send_powerup_hub(self.bot, interaction)


def build_post_guess_powerup_view(bot, player_id) -> PostGuessPowerUpView | None:
    """Return a shortcut view when the player holds >= 1 power-up, else None."""
    manager = _powerup_manager(bot)
    if manager is None or not manager.get_player_bank(str(player_id)):
        return None
    return PostGuessPowerUpView(bot, str(player_id))


async def _show_powerup_hub(
    bot, interaction: discord.Interaction, player_id: str, notice: str = ""
) -> None:
    """Refresh the ephemeral Power-ups message in place with the current bank."""
    content, view = build_powerup_hub(bot, player_id, notice)
    await interaction.response.edit_message(content=content, view=view)


async def _fire_active_item(
    bot,
    interaction: discord.Interaction,
    player_id: str,
    item: str,
    target_id: str | None = None,
) -> None:
    """Use Slot 1, refresh the private HUD, and post public outcomes."""
    manager = _powerup_manager(bot)
    if manager is None:
        await interaction.response.edit_message(
            content="Power-ups are not available.", view=None
        )
        return
    try:
        outcome = manager.use_active_item(
            player_id,
            _active_question_id(bot),
            target_id=target_id,
            expected_item=item,
        )
    except PowerUpError as e:
        await _show_powerup_hub(bot, interaction, player_id, f"⚠️ {e}")
        return
    except Exception as e:
        logging.error(f"Error using power-up: {e}")
        await _show_powerup_hub(
            bot, interaction, player_id, "❌ Something went wrong. Please try again."
        )
        return

    if getattr(outcome, "public", False) and interaction.channel:
        await _show_powerup_hub(
            bot, interaction, player_id, "✅ Posted to the channel."
        )
        await interaction.channel.send(outcome)
        return
    await _show_powerup_hub(bot, interaction, player_id, str(outcome))


async def _discard_active_item(
    bot, interaction: discord.Interaction, player_id: str, item: str
) -> None:
    """Discard Slot 1 and refresh the private HUD."""
    manager = _powerup_manager(bot)
    if manager is None:
        await interaction.response.edit_message(
            content="Power-ups are not available.", view=None
        )
        return
    try:
        outcome = manager.discard_active_item(
            player_id, _active_question_id(bot), expected_item=item
        )
    except PowerUpError as e:
        await _show_powerup_hub(bot, interaction, player_id, f"⚠️ {e}")
        return
    except Exception as e:
        logging.error(f"Error discarding power-up: {e}")
        await _show_powerup_hub(
            bot, interaction, player_id, "❌ Something went wrong. Please try again."
        )
        return
    await _show_powerup_hub(bot, interaction, player_id, str(outcome))


class PowerUpHubView(discord.ui.View):
    """Private FIFO bank HUD with Use / Discard actions for Slot 1."""

    def __init__(self, bot, player_id: str):
        super().__init__(timeout=POWERUP_MENU_TIMEOUT)
        self.bot = bot
        self.player_id = str(player_id)
        manager = _powerup_manager(bot)
        bank = manager.get_player_bank(self.player_id) if manager else []
        self.active_item = bank[0] if bank else None
        can_act = self.active_item is not None and _active_question_id(bot) is not None

        if self.active_item and manager:
            self.use_button.label = f"⚡ Use {manager.item_name(self.active_item)}"
        self.use_button.disabled = not can_act
        self.discard_button.disabled = not can_act

    @discord.ui.button(
        label="⚡ Use",
        style=discord.ButtonStyle.primary,
        custom_id="powerups:use",
    )
    async def use_button(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ):
        """Open the Slot 1 confirmation (or Steal target picker)."""
        manager = _powerup_manager(self.bot)
        if manager is None or self.active_item is None:
            await _show_powerup_hub(self.bot, interaction, self.player_id)
            return

        can_use, reason = manager.can_use_active_item(
            self.player_id, _active_question_id(self.bot)
        )
        if not can_use:
            await _show_powerup_hub(
                self.bot, interaction, self.player_id, f"⚠️ {reason}"
            )
            return
        bank = manager.get_player_bank(self.player_id)
        if not bank or bank[0] != self.active_item:
            await _show_powerup_hub(
                self.bot, interaction, self.player_id, "⚠️ Your bank changed."
            )
            return

        item = self.active_item
        prompt = manager.format_item_confirmation(self.player_id, item)
        if item == "steal":
            view = StealTargetSelectView(
                self.bot,
                self.player_id,
                manager.get_valid_steal_targets(self.player_id),
            )
        else:
            view = ItemConfirmView(self.bot, self.player_id, item, action="use")
        await interaction.response.edit_message(content=prompt, view=view)

    @discord.ui.button(
        label=f"{DISCARD_EMOJI} Discard",
        style=discord.ButtonStyle.secondary,
        custom_id="powerups:discard",
    )
    async def discard_button(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ):
        """Ask for confirmation before permanently discarding Slot 1."""
        manager = _powerup_manager(self.bot)
        if manager is None or self.active_item is None:
            await _show_powerup_hub(self.bot, interaction, self.player_id)
            return
        await interaction.response.edit_message(
            content=manager.format_discard_confirmation(self.active_item),
            view=ItemConfirmView(
                self.bot, self.player_id, self.active_item, action="discard"
            ),
        )


class ItemConfirmView(discord.ui.View):
    """One-line Confirm / Back prompt for using or discarding Slot 1."""

    def __init__(self, bot, player_id: str, item: str, action: str = "use"):
        super().__init__(timeout=POWERUP_MENU_TIMEOUT)
        self.bot = bot
        self.player_id = str(player_id)
        self.item = item
        self.action = action
        if action == "discard":
            self.confirm_button.label = f"{DISCARD_EMOJI} Confirm Discard"
            self.confirm_button.style = discord.ButtonStyle.danger

    @discord.ui.button(
        label="Confirm",
        style=discord.ButtonStyle.success,
        custom_id="powerups:confirm",
    )
    async def confirm_button(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ):
        """Fire or discard Slot 1."""
        if self.action == "discard":
            await _discard_active_item(self.bot, interaction, self.player_id, self.item)
        else:
            await _fire_active_item(self.bot, interaction, self.player_id, self.item)

    @discord.ui.button(
        label="← Back",
        style=discord.ButtonStyle.secondary,
        custom_id="powerups:back",
    )
    async def back_button(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ):
        """Return to the Power-ups HUD."""
        await _show_powerup_hub(self.bot, interaction, self.player_id)


class StealTargetSelectView(discord.ui.View):
    """Dropdown of eligible Steal targets (sorted by standings) plus Back."""

    def __init__(self, bot, player_id: str, targets: list[tuple[str, str]]):
        super().__init__(timeout=POWERUP_MENU_TIMEOUT)
        self.bot = bot
        self.player_id = str(player_id)
        options = [
            discord.SelectOption(label=name[:100] or target_id, value=target_id)
            for target_id, name in targets[:MAX_SELECT_OPTIONS]
        ]
        if options:
            self.select.options = options
        else:
            self.select.options = [
                discord.SelectOption(label="No eligible targets", value="none")
            ]
            self.select.disabled = True

    @discord.ui.select(
        cls=discord.ui.Select,
        placeholder="Choose a player to steal from...",
        min_values=1,
        max_values=1,
        custom_id="powerups:steal_select",
    )
    async def select(self, interaction: discord.Interaction, select: discord.ui.Select):
        """Fire Steal at the chosen player."""
        if not select.values:
            await _show_powerup_hub(
                self.bot, interaction, self.player_id, "⚠️ No target selected."
            )
            return
        await _fire_active_item(
            self.bot, interaction, self.player_id, "steal", target_id=select.values[0]
        )

    @discord.ui.button(
        label="← Back",
        style=discord.ButtonStyle.secondary,
        custom_id="powerups:steal_back",
    )
    async def back_button(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ):
        """Return to the Power-ups HUD."""
        await _show_powerup_hub(self.bot, interaction, self.player_id)


async def _handle_admin_button(bot, interaction: discord.Interaction) -> None:
    """Shared callback that shows the admin menu (admin-only)."""
    # Check if user has administrator permission (same as admin cog)
    if not interaction.user.guild_permissions.administrator:
        await interaction.response.send_message(
            "You don't have permission to access admin functions.", ephemeral=True
        )
        return

    admin_description = "**Admin Panel** — Select a task:"
    view = AdminMenuView(bot)
    await interaction.response.send_message(
        admin_description, view=view, ephemeral=True
    )


class GameActionView(discord.ui.View):
    """Main view with buttons for Answer, Power-ups, Rest, and Admin.

    Registered with the bot alongside EveningActionView; sub-views are shown
    via the button callbacks.
    """

    def __init__(self, bot):
        super().__init__(timeout=None)  # No timeout for persistence
        self.bot = bot
        _apply_powerup_emojis(self, bot)

    @discord.ui.button(
        label="Answer",
        style=discord.ButtonStyle.primary,
        custom_id="trivia:answer",
    )
    async def answer_button(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ):
        """Button callback that opens the answer modal with the question."""
        if not self.bot.game.daily_q:
            await interaction.response.send_message(
                "There is no active question.", ephemeral=True
            )
            return

        # Early check: has the player already solved today's question?
        guess_handler = getattr(self.bot.game, "guess_handler", None)
        if guess_handler and guess_handler.has_answered_correctly_today(
            interaction.user.id
        ):
            await interaction.response.send_message(
                ALREADY_SOLVED_MESSAGE, ephemeral=True
            )
            return

        # Early check: can the player answer (not resting)?
        manager = self.bot.game.managers.get("powerup")
        if manager:
            can_answer, reason = manager.can_answer(str(interaction.user.id))
            if not can_answer:
                config = getattr(self.bot, "config", None) or ConfigReader()
                emoji_rest = config.get("JBOT_EMOJI_REST", "😴")
                await interaction.response.send_message(
                    f"{emoji_rest} {reason}", ephemeral=True
                )
                return

        # Show the answer modal
        modal = AnswerModal(
            self.bot, self.bot.game.daily_q.question, interaction.user.id
        )
        await interaction.response.send_modal(modal)

    @discord.ui.button(
        label="Power-ups",
        style=discord.ButtonStyle.secondary,
        custom_id="trivia:powerups",
    )
    async def powerups_button(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ):
        """Button callback that opens the private Power-ups HUD."""
        await _send_powerup_hub(self.bot, interaction)

    @discord.ui.button(
        label="Rest",
        style=discord.ButtonStyle.danger,
        custom_id="trivia:rest",
    )
    async def rest_button(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ):
        """Button callback that shows the rest confirmation."""
        if not self.bot.game.daily_q:
            await interaction.response.send_message(
                "There is no active question right now.", ephemeral=True
            )
            return

        # Early check: can the player rest (not already resting, not already answered)?
        manager = self.bot.game.managers.get("powerup")
        if manager:
            can_rest, reason = manager.can_rest(str(interaction.user.id))
            if not can_rest:
                config = getattr(self.bot, "config", None) or ConfigReader()
                emoji_rest = config.get("JBOT_EMOJI_REST", "😴")
                await interaction.response.send_message(
                    f"{emoji_rest} {reason}", ephemeral=True
                )
                return

        rest_description = (
            "**REST** — Skip today's question, keep your streak, and stack a bonus for your next answer. "
            "Incoming attacks will whiff.\n\n"
            "⚠️ Confirm to rest today?"
        )
        view = RestConfirmationView(self.bot)
        await interaction.response.send_message(
            rest_description, view=view, ephemeral=True
        )

    @discord.ui.button(
        label="⚙️ Admin",
        style=discord.ButtonStyle.secondary,
        custom_id="trivia:admin",
    )
    async def admin_button(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ):
        """Button callback that shows the admin menu (admin-only)."""
        await _handle_admin_button(self.bot, interaction)


class SourceCitationButton(
    discord.ui.DynamicItem[discord.ui.Button],
    template=r"trivia:evening:source:(?P<question_id>\d+)",
):
    """Persistent button showing an ephemeral source citation for a revealed question."""

    def __init__(self, question_db_id: int, bot=None):
        super().__init__(
            discord.ui.Button(
                label="📖 Source",
                style=discord.ButtonStyle.secondary,
                custom_id=f"trivia:evening:source:{int(question_db_id)}",
            )
        )
        self.question_db_id = int(question_db_id)
        self._bot = bot

    @classmethod
    async def from_custom_id(
        cls,
        interaction: discord.Interaction,
        item: discord.ui.Button,
        match: re.Match[str],
    ) -> "SourceCitationButton":
        return cls(int(match["question_id"]), bot=interaction.client)

    async def callback(self, interaction: discord.Interaction) -> None:
        bot = self._bot or interaction.client
        # Never leak source metadata for a currently active, unrevealed question.
        if (
            bot.game.daily_q is not None
            and bot.game.question_db_id == self.question_db_id
            and not is_answer_revealed(bot)
        ):
            await interaction.response.send_message(
                "Source details unlock once the answer is revealed.",
                ephemeral=True,
            )
            return

        question = bot.data_manager.get_question_by_id(self.question_db_id)
        if not question:
            await interaction.response.send_message(
                "No source citation is available for this question.",
                ephemeral=True,
            )
            return

        await interaction.response.send_message(
            format_question_source(question),
            ephemeral=True,
        )


class EveningActionView(discord.ui.View):
    """Persistent view for the evening message with optional Source and Admin buttons."""

    def __init__(self, bot, question_db_id: int | None = None):
        super().__init__(timeout=None)  # No timeout for persistence
        self.bot = bot
        if question_db_id is not None:
            # Place Source to the left of Admin so Admin stays rightmost.
            admin_btn = self.admin_button
            self.remove_item(admin_btn)
            self.add_item(SourceCitationButton(question_db_id, bot=bot))
            self.add_item(admin_btn)

    @discord.ui.button(
        label="⚙️ Admin",
        style=discord.ButtonStyle.secondary,
        custom_id="trivia:evening:admin",
    )
    async def admin_button(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ):
        """Button callback that shows the admin menu (admin-only)."""
        await _handle_admin_button(self.bot, interaction)


async def setup(bot):
    """Setup function required by cog loader.

    Modal and View components are not cogs but rather Discord UI components
    that are instantiated and managed by the discord.py main bot file.
    This function exists to satisfy the cog loader's requirements.
    """
    pass
