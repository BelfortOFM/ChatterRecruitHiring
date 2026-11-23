from sqlalchemy import select
from telegram import Update
from telegram.ext import Application, ContextTypes, MessageHandler, filters

from . import codes, db, discord_setup, models
from .logging_setup import get_logger
from .state import CandidateState

logger = get_logger("telegram")


def build_telegram_application(cfg) -> Application:
    token = cfg.env("TELEGRAM_BOT_TOKEN")
    app = Application.builder().token(token).build()
    app.bot_data["config"] = cfg
    app.add_handler(MessageHandler(filters.ChatType.PRIVATE & filters.TEXT, _handle_dm))
    return app


async def _handle_dm(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    cfg = context.bot_data["config"]
    message = update.effective_message
    user = update.effective_user
    if message is None or user is None:
        return

    tg_id = str(user.id)
    username = user.username or user.first_name or tg_id

    with db.session_scope() as session:
        candidate = session.scalar(
            select(models.Candidate).where(models.Candidate.tg_id == tg_id)
        )

        if candidate is None:
            candidate = models.Candidate(
                tg_id=tg_id,
                tg_username=user.username,
                code=codes.generate_code(),
                state=CandidateState.CREATED.value,
            )
            session.add(candidate)
            session.flush()
            logger.info("candidate_created", extra={"extra_fields": {"candidate_id": candidate.id, "tg_id": tg_id}})

        code = candidate.code
        invite_link = discord_setup.invite_link()

        if candidate.discord_id is None:
            template = cfg.get(
                "telegram", "welcome_message",
                default="Code : {code}\nLien : {invite_link}",
            )
            text = template.format(username=username, code=code, invite_link=invite_link)
        else:
            template = cfg.get(
                "telegram", "already_in_progress", default="Déjà en cours. Code : {code}"
            )
            text = template.format(code=code)

    await message.reply_text(text)
