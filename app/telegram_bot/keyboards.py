"""InlineKeyboard builders for the Telegram approval flow."""

from telegram import InlineKeyboardButton, InlineKeyboardMarkup


def draft_approval_keyboard(draft_id: int) -> InlineKeyboardMarkup:
    """Main approval keyboard: choose variant, edit, regenerate, photo, reject."""
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("✅ Use A", callback_data=f"select|{draft_id}|A"),
            InlineKeyboardButton("✅ Use B", callback_data=f"select|{draft_id}|B"),
            InlineKeyboardButton("✅ Use C", callback_data=f"select|{draft_id}|C"),
        ],
        [
            InlineKeyboardButton("✏️ Edit", callback_data=f"edit|{draft_id}"),
            InlineKeyboardButton("🔄 Regenerate", callback_data=f"regenerate|{draft_id}"),
        ],
        [
            InlineKeyboardButton("📸 Attach Photo", callback_data=f"photo|{draft_id}"),
            InlineKeyboardButton("❌ Reject", callback_data=f"reject|{draft_id}"),
        ],
    ])


def publish_timing_keyboard(draft_id: int, variant: str) -> InlineKeyboardMarkup:
    """After variant selection: choose when to publish."""
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("🚀 Post Now", callback_data=f"post_now|{draft_id}|{variant}"),
        ],
        [
            InlineKeyboardButton("⏰ +30 min", callback_data=f"sched_30m|{draft_id}|{variant}"),
            InlineKeyboardButton("⏰ +2 hrs", callback_data=f"sched_2h|{draft_id}|{variant}"),
        ],
        [
            InlineKeyboardButton("📅 Custom Time", callback_data=f"sched_custom|{draft_id}|{variant}"),
            InlineKeyboardButton("🚫 Cancel", callback_data=f"back_to_draft|{draft_id}"),
        ],
    ])


def edit_confirm_keyboard(draft_id: int) -> InlineKeyboardMarkup:
    """Confirm or cancel an edited post."""
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("✅ Confirm", callback_data=f"confirm_edit|{draft_id}"),
            InlineKeyboardButton("🚫 Cancel", callback_data=f"cancel_edit|{draft_id}"),
        ],
    ])


def reply_approval_keyboard(reply_id: int) -> InlineKeyboardMarkup:
    """Keyboard for approving/editing/skipping a comment reply draft."""
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("✅ Approve", callback_data=f"reply_approve|{reply_id}"),
            InlineKeyboardButton("✏️ Edit", callback_data=f"reply_edit|{reply_id}"),
            InlineKeyboardButton("⏭️ Skip", callback_data=f"reply_skip|{reply_id}"),
        ],
    ])
