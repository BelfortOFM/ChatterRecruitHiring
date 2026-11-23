from __future__ import annotations

import asyncio
import json

import nextcord

from .config import BASE_DIR, config
from .logging_setup import get_logger, setup_logging

logger = get_logger("discord_setup")

SETUP_PATH = BASE_DIR / "data" / "guild_setup.json"

ROLE_CANDIDATE = "Candidat"
ROLE_PRE_ACCEPTED = "Pré-accepté"
ROLE_RECRUITER = "Recruteur"
ROLE_VERIFIED = "Vérifié"
ROLE_UNVERIFIED = "À vérifier"
CATEGORY_NAME = "🔒 RECRUTEMENT"
ARCHIVE_CATEGORY_PREFIX = "📁 ARCHIVES"
CHANNEL_WELCOME = "👋-bienvenue"
CHANNEL_ADMIN = "🔔-admin-notifications"
CHANNEL_START = "🚀-commencer"

TOPIC_WELCOME = "🤖 Clique sur le bouton pour te vérifier et débloquer la suite du recrutement."
TOPIC_START = "🚀 Clique sur « Accepter & commencer » pour démarrer ton parcours de candidature."
TOPIC_ADMIN = "🔔 Décisions du bot : pré-acceptations, revues manuelles et refus."


def load_setup() -> dict:
    if SETUP_PATH.exists():
        try:
            return json.loads(SETUP_PATH.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            return {}
    return {}


def save_setup(data: dict) -> None:
    SETUP_PATH.parent.mkdir(parents=True, exist_ok=True)
    SETUP_PATH.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def _find_role(guild: nextcord.Guild, name: str):
    return nextcord.utils.get(guild.roles, name=name)


def _find_category(guild: nextcord.Guild, name: str):
    return nextcord.utils.get(guild.categories, name=name)


def _archive_category_number(name: str, prefix: str) -> int:
    suffix = name[len(prefix):].strip()
    return int(suffix) if suffix.isdigit() else 0


async def get_or_create_archive_category(guild: nextcord.Guild) -> nextcord.CategoryChannel:
    """Catégorie où sont déplacés (jamais supprimés) les salons des candidats
    une fois leur parcours terminé, pour garder 🔒 RECRUTEMENT sous la limite
    Discord de 50 salons/catégorie. Crée automatiquement une nouvelle
    catégorie numérotée (ARCHIVES 2, 3...) dès que la courante est pleine —
    la seule vraie limite restante est le plafond Discord de 500 salons par
    serveur, qu'aucun réglage ne permet de dépasser."""
    prefix = config.get("discord", "archive_category_prefix", default=ARCHIVE_CATEGORY_PREFIX)
    archive_cats = sorted(
        (c for c in guild.categories if c.name.startswith(prefix)),
        key=lambda c: _archive_category_number(c.name, prefix),
    )
    for cat in archive_cats:
        count = sum(1 for ch in guild.channels if getattr(ch, "category_id", None) == cat.id)
        if count < 50:
            return cat
    next_num = len(archive_cats) + 1
    return await guild.create_category(f"{prefix} {next_num}")


def _find_text_channel(guild: nextcord.Guild, name: str):
    return nextcord.utils.get(guild.text_channels, name=name)


async def ensure_setup(client: nextcord.Client) -> dict:
    guild_id = int(config.env("DISCORD_GUILD_ID"))
    guild = client.get_guild(guild_id)
    if guild is None:
        try:
            guild = await client.fetch_guild(guild_id)
        except nextcord.NotFound:
            guild = None
    if guild is None:
        raise RuntimeError(
            f"Le bot n'est pas membre du serveur {guild_id}. "
            "Invite-le avec l'URL OAuth2 (scope bot + permissions)."
        )

    role_candidate = _find_role(guild, ROLE_CANDIDATE)
    if role_candidate is None:
        role_candidate = await guild.create_role(name=ROLE_CANDIDATE, mentionable=False)
        logger.info("role_created", extra={"extra_fields": {"role": ROLE_CANDIDATE}})

    role_pre_accepted = _find_role(guild, ROLE_PRE_ACCEPTED)
    if role_pre_accepted is None:
        role_pre_accepted = await guild.create_role(name=ROLE_PRE_ACCEPTED, mentionable=False)
        logger.info("role_created", extra={"extra_fields": {"role": ROLE_PRE_ACCEPTED}})

    role_recruteur = _find_role(guild, ROLE_RECRUITER)
    if role_recruteur is None:
        role_recruteur = await guild.create_role(
            name=ROLE_RECRUITER, mentionable=False, colour=nextcord.Colour.gold()
        )
        logger.info("role_created", extra={"extra_fields": {"role": ROLE_RECRUITER}})

    role_verified = _find_role(guild, ROLE_VERIFIED)
    if role_verified is None:
        role_verified = await guild.create_role(
            name=ROLE_VERIFIED, mentionable=False, colour=nextcord.Colour.teal()
        )
        logger.info("role_created", extra={"extra_fields": {"role": ROLE_VERIFIED}})

    # Rôle attribué à l'arrivée, avant le captcha maison (voir
    # discord_bot.on_member_join / CaptchaView). Retiré une fois le captcha
    # résolu dans #bienvenue.
    role_unverified = _find_role(guild, ROLE_UNVERIFIED)
    if role_unverified is None:
        role_unverified = await guild.create_role(
            name=ROLE_UNVERIFIED, mentionable=False, colour=nextcord.Colour.light_grey()
        )
        logger.info("role_created", extra={"extra_fields": {"role": ROLE_UNVERIFIED}})

    category = _find_category(guild, CATEGORY_NAME)
    if category is None:
        category = await guild.create_category(CATEGORY_NAME)

    welcome = _find_text_channel(guild, CHANNEL_WELCOME)
    if welcome is None:
        welcome = await guild.create_text_channel(
            CHANNEL_WELCOME, category=category, topic=TOPIC_WELCOME
        )
    elif welcome.topic != TOPIC_WELCOME:
        await welcome.edit(topic=TOPIC_WELCOME)

    # #bienvenue : lecture seule pour tout le monde (captcha maison depuis le
    # retrait de Captcha.bot le 15/10 : un clic de bouton + une modal, pas un
    # envoi de message, donc ça reste utilisable même avec send_messages=False).
    # Les fils sont bloqués aussi (create_public/private_threads) : sans ça,
    # send_messages=False n'empêche pas de créer un fil, qui lui autorise à
    # nouveau l'écriture.
    await welcome.set_permissions(
        guild.default_role,
        view_channel=True,
        read_messages=True,
        send_messages=False,
        create_public_threads=False,
        create_private_threads=False,
        send_messages_in_threads=False,
    )
    await welcome.set_permissions(
        guild.me, view_channel=True, read_messages=True, send_messages=True
    )
    await welcome.set_permissions(
        role_recruteur, view_channel=True, read_messages=True, send_messages=True
    )

    # Message persistant du captcha (custom_id fixe) : posté une seule fois,
    # reste cliquable indéfiniment même après redémarrage du bot.
    welcome_message_id = load_setup().get("welcome_message_id")
    welcome_message_ok = False
    if welcome_message_id:
        try:
            await welcome.fetch_message(int(welcome_message_id))
            welcome_message_ok = True
        except nextcord.NotFound:
            welcome_message_ok = False
        except nextcord.HTTPException:
            welcome_message_ok = True  # erreur réseau transitoire : on évite de reposter
    if not welcome_message_ok:
        from .discord_bot import CaptchaView  # import tardif : évite l'import circulaire

        captcha_embed = nextcord.Embed(
            title="🤖 Vérification anti-bot",
            description=(
                "Clique sur le bouton ci-dessous, puis réponds à la petite question "
                "qui s'affiche pour prouver que tu n'es pas un robot.\n\n"
                "Une fois vérifié, le salon **#commencer** s'affichera automatiquement."
            ),
            color=0x5865F2,
        )
        msg = await welcome.send(embed=captcha_embed, view=CaptchaView(config))
        welcome_message_id = msg.id

    admin_overwrites = {
        guild.default_role: nextcord.PermissionOverwrite(
            read_messages=False, view_channel=False
        ),
        guild.me: nextcord.PermissionOverwrite(
            read_messages=True, view_channel=True, send_messages=True
        ),
        role_recruteur: nextcord.PermissionOverwrite(
            read_messages=True, view_channel=True, send_messages=True
        ),
    }
    admin_channel = _find_text_channel(guild, CHANNEL_ADMIN)
    if admin_channel is None:
        admin_channel = await guild.create_text_channel(
            CHANNEL_ADMIN, category=category, overwrites=admin_overwrites, topic=TOPIC_ADMIN
        )
    else:
        await admin_channel.set_permissions(
            role_recruteur, read_messages=True, view_channel=True, send_messages=True
        )
        if admin_channel.topic != TOPIC_ADMIN:
            await admin_channel.edit(topic=TOPIC_ADMIN)

    # #commencer : révélé uniquement aux membres vérifiés (rôle attribué par
    # le captcha maison dans #bienvenue, voir CaptchaView). C'est là qu'ils
    # cliquent sur "Accepter & commencer" pour ouvrir leur salon privé.
    start_overwrites = {
        guild.default_role: nextcord.PermissionOverwrite(
            read_messages=False, view_channel=False
        ),
        guild.me: nextcord.PermissionOverwrite(
            read_messages=True, view_channel=True, send_messages=True
        ),
        role_verified: nextcord.PermissionOverwrite(
            read_messages=True, view_channel=True, send_messages=False
        ),
        role_recruteur: nextcord.PermissionOverwrite(
            read_messages=True, view_channel=True, send_messages=True
        ),
    }
    start_channel = _find_text_channel(guild, CHANNEL_START)
    if start_channel is None:
        start_channel = await guild.create_text_channel(
            CHANNEL_START, category=category, overwrites=start_overwrites, topic=TOPIC_START
        )
    else:
        await start_channel.set_permissions(
            guild.default_role, view_channel=False, read_messages=False
        )
        await start_channel.set_permissions(
            role_verified, view_channel=True, read_messages=True, send_messages=False
        )
        await start_channel.set_permissions(
            role_recruteur, view_channel=True, read_messages=True, send_messages=True
        )
        if start_channel.topic != TOPIC_START:
            await start_channel.edit(topic=TOPIC_START)

    # Message persistant (vue à custom_id fixe) : posté une seule fois, reste
    # cliquable indéfiniment même après redémarrage du bot.
    start_message_id = load_setup().get("start_message_id")
    message_ok = False
    if start_message_id:
        try:
            await start_channel.fetch_message(int(start_message_id))
            message_ok = True
        except nextcord.NotFound:
            message_ok = False
        except nextcord.HTTPException:
            message_ok = True  # erreur réseau transitoire : on évite de reposter
    if not message_ok:
        from .discord_bot import StartView  # import tardif : évite l'import circulaire

        msg = await start_channel.send(
            embed=client._welcome_embed(), view=StartView(config)
        )
        start_message_id = msg.id

    invite = None
    try:
        for inv in await welcome.invites():
            if inv.inviter == guild.me and inv.max_uses == 0:
                invite = inv
                break
    except nextcord.Forbidden:
        pass

    if invite is None:
        invite = await welcome.create_invite(max_age=0, max_uses=0, reason="recrutement")
    invite_url = invite.url

    try:
        for inv in await guild.invites():
            if inv.channel is None or inv.channel.id != welcome.id:
                await inv.delete()
    except (nextcord.Forbidden, nextcord.HTTPException) as exc:
        logger.warning("invite_cleanup_failed", extra={"extra_fields": {"err": str(exc)}})

    data = {
        "guild_id": guild_id,
        "candidate_role_id": role_candidate.id,
        "pre_accepted_role_id": role_pre_accepted.id,
        "recruteur_role_id": role_recruteur.id,
        "verified_role_id": role_verified.id,
        "unverified_role_id": role_unverified.id,
        "admin_channel_id": admin_channel.id,
        "welcome_channel_id": welcome.id,
        "welcome_message_id": welcome_message_id,
        "start_channel_id": start_channel.id,
        "start_message_id": start_message_id,
        "invite_link": invite_url,
    }
    save_setup(data)
    logger.info("setup_done", extra={"extra_fields": data})
    try:
        await organize_guild(guild)
    except Exception as exc:  # noqa: BLE001
        logger.warning("organize_failed", extra={"extra_fields": {"err": str(exc)}})
    return data


async def organize_guild(guild: nextcord.Guild) -> None:
    data = load_setup()
    if not data:
        return

    bot_role = guild.me.top_role
    candidate_role = guild.get_role(int(data.get("candidate_role_id", 0)))
    pre_role = guild.get_role(int(data.get("pre_accepted_role_id", 0)))
    recruteur_role = guild.get_role(int(data.get("recruteur_role_id", 0)))
    verified_role = guild.get_role(int(data.get("verified_role_id", 0)))
    unverified_role = guild.get_role(int(data.get("unverified_role_id", 0)))
    category = _find_category(guild, CATEGORY_NAME)
    welcome = _find_text_channel(guild, CHANNEL_WELCOME)
    start = _find_text_channel(guild, CHANNEL_START)
    admin = _find_text_channel(guild, CHANNEL_ADMIN)

    if candidate_role is not None:
        await candidate_role.edit(colour=nextcord.Colour.blurple())
    if pre_role is not None:
        await pre_role.edit(colour=nextcord.Colour.green())
    if recruteur_role is not None:
        await recruteur_role.edit(colour=nextcord.Colour.gold())
    if verified_role is not None:
        await verified_role.edit(colour=nextcord.Colour.teal())
    if unverified_role is not None:
        await unverified_role.edit(colour=nextcord.Colour.light_grey())

    role_order_top = [
        bot_role, recruteur_role, verified_role, pre_role, candidate_role, unverified_role,
    ]
    for i, role in enumerate(reversed([r for r in role_order_top if r is not None])):
        pos = i + 1
        if role.position != pos:
            await role.edit(position=pos)

    if category is not None:
        top = min(c.position for c in guild.categories)
        if category.position != top:
            await category.move(beginning=True)

    if welcome is not None and start is not None:
        if start.position <= welcome.position:
            await start.move(after=welcome, category=category)

    if start is not None and admin is not None:
        if admin.position <= start.position:
            await admin.move(after=start, category=category)
    elif welcome is not None and admin is not None:
        if welcome.position > admin.position:
            await admin.move(after=welcome, category=category)

    logger.info("guild_organized")


def candidate_role_id() -> int:
    return load_setup().get("candidate_role_id") or config.get(
        "discord", "roles", "candidate", default=0
    )


def pre_accepted_role_id() -> int:
    return load_setup().get("pre_accepted_role_id") or config.get(
        "discord", "roles", "pre_accepted", default=0
    )


def recruteur_role_id() -> int:
    return load_setup().get("recruteur_role_id") or config.get(
        "discord", "roles", "recruteur", default=0
    )


def admin_channel_id() -> int:
    return load_setup().get("admin_channel_id") or config.get(
        "discord", "channels", "admin_notify", default=0
    )


def welcome_channel_id() -> int:
    return load_setup().get("welcome_channel_id") or config.get(
        "discord", "channels", "welcome", default=0
    )


def verified_role_id() -> int:
    return load_setup().get("verified_role_id") or config.get(
        "discord", "roles", "verified", default=0
    )


def unverified_role_id() -> int:
    return load_setup().get("unverified_role_id") or config.get(
        "discord", "roles", "unverified", default=0
    )


def start_channel_id() -> int:
    return load_setup().get("start_channel_id") or config.get(
        "discord", "channels", "start", default=0
    )


def invite_link() -> str:
    return load_setup().get("invite_link") or config.get(
        "telegram", "discord_invite_link", default=""
    )


async def _run_once() -> None:
    from .discord_bot import build_discord_client

    client = build_discord_client(config)
    token = config.env("DISCORD_BOT_TOKEN")

    start_task = asyncio.create_task(client.start(token))
    try:
        await asyncio.wait_for(client.wait_until_ready(), timeout=20)
    except asyncio.TimeoutError:
        print("TIMEOUT : le bot n'est pas devenu prêt (token/réseau ?)")
        await client.close()
        return

    print("Bot connecté en tant que", client.user)

    try:
        data = await ensure_setup(client)
        print("SETUP TERMINÉ :")
        print(json.dumps(data, indent=2, ensure_ascii=False))
    except Exception as exc:  # noqa: BLE001
        import traceback

        traceback.print_exc()
        print("SETUP ÉCHOUÉ :", exc)

    await client.close()


def main() -> None:
    setup_logging()
    asyncio.run(_run_once())


if __name__ == "__main__":
    main()
