import json

from sqlalchemy import select

from . import discord_setup
from .logging_setup import get_logger
from .state import Decision

logger = get_logger("decision")


def compute_decision(global_score: int, suspicion: str, cfg) -> str:
    suspicion_block = cfg.get("decision", "suspicion_block", default="eleve")
    if suspicion == suspicion_block:
        return Decision.MANUAL_REVIEW.value
    accept = cfg.get("decision", "accept_threshold", default=65)
    refuse_below = cfg.get("decision", "refuse_below", default=40)
    if global_score >= accept:
        return Decision.PRE_ACCEPTED.value
    if global_score < refuse_below:
        return Decision.REFUSED.value
    return Decision.MANUAL_REVIEW.value


def _notify_admin(client, cfg, text: str) -> None:
    if client is None:
        return
    channel_id = discord_setup.admin_channel_id()
    if not channel_id:
        return
    channel = client.get_channel(int(channel_id))
    if channel is None:
        logger.warning("admin_channel_missing", extra={"extra_fields": {"channel_id": channel_id}})
        return
    try:
        client.loop.create_task(channel.send(text))
    except Exception as exc:  # noqa: BLE001
        logger.error("notify_failed", extra={"extra_fields": {"err": str(exc)}})


async def _assign_role(client, cfg, discord_id: str) -> None:
    if client is None:
        return
    role_id = discord_setup.pre_accepted_role_id()
    guild_id_env = cfg.get("discord", "guild_id_env", default="DISCORD_GUILD_ID")
    guild_id = cfg.env(guild_id_env)
    if not role_id or not guild_id:
        return
    guild = client.get_guild(int(guild_id))
    if guild is None:
        logger.warning("guild_missing", extra={"extra_fields": {"guild_id": guild_id}})
        return
    member = guild.get_member(int(discord_id)) or await guild.fetch_member(int(discord_id))
    if member is None:
        return
    role = guild.get_role(int(role_id))
    if role is None:
        return
    await member.add_roles(role)


async def apply_decision(candidate_id: int, cfg, client=None) -> None:
    from . import db, models

    with db.session_scope() as session:
        candidate = session.get(models.Candidate, candidate_id)
        if candidate is None:
            return
        score = session.scalar(
            select(models.Score)
            .where(models.Score.candidate_id == candidate_id)
            .order_by(models.Score.id.desc())
        )
        status = candidate.status
        discord_id = candidate.discord_id

    score_text = ""
    if score is not None:
        score_text = f"score={score.global_score} suspicion={score.suspicion}"

    if status == Decision.PRE_ACCEPTED.value:
        if discord_id:
            await _assign_role(client, cfg, discord_id)
        _notify_admin(
            client,
            cfg,
            f"✅ Pré-acceptation — candidat #{candidate_id} ({score_text})",
        )
    elif status == Decision.MANUAL_REVIEW.value:
        _notify_admin(
            client,
            cfg,
            f"⚠️ Revue manuelle requise — candidat #{candidate_id} ({score_text})",
        )
    else:
        _notify_admin(client, cfg, f"❌ Refus — candidat #{candidate_id} ({score_text})")
