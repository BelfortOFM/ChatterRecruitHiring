from __future__ import annotations

import datetime
import random
import re
from functools import partial

import nextcord
from sqlalchemy import delete, select

from . import ai, codes, db, decision, discord_setup, flow, models
from .logging_setup import get_logger
from .state import CandidateState, Decision

logger = get_logger("discord")

# Captcha maison (remplace Captcha.bot, retiré du serveur le 15/10) : une
# simple addition à deux chiffres. Suffisant pour filtrer les bots de masse
# qui ne cliquent jamais sur les boutons/modals, sans friction pour un humain.
# État en mémoire (pas besoin de persistance : un redémarrage fait juste
# retomber sur "reclique" pour les quelques candidats en cours de vérif).
_CAPTCHA_TTL = datetime.timedelta(minutes=5)
_captcha_pending: dict[int, tuple[int, datetime.datetime]] = {}


class CodeModal(nextcord.ui.Modal):
    def __init__(self, cfg) -> None:
        super().__init__(title="Ton code Telegram")
        self.cfg = cfg
        self.code = nextcord.ui.TextInput(
            label="Code Telegram",
            placeholder="Ex : A1B2C3D4",
            min_length=4,
            max_length=16,
            required=True,
        )
        self.add_item(self.code)

    async def callback(self, interaction: nextcord.Interaction) -> None:
        await interaction.client._on_code_modal(interaction, self.code.value.strip().upper())


class CaptchaModal(nextcord.ui.Modal):
    def __init__(self, question: str) -> None:
        super().__init__(title="Vérification anti-bot")
        self.answer = nextcord.ui.TextInput(
            label=question,
            placeholder="Juste le nombre",
            min_length=1,
            max_length=3,
            required=True,
        )
        self.add_item(self.answer)

    async def callback(self, interaction: nextcord.Interaction) -> None:
        await interaction.client._on_captcha_modal(interaction, self.answer.value.strip())


class CaptchaView(nextcord.ui.View):
    def __init__(self, cfg) -> None:
        super().__init__(timeout=None)
        self.cfg = cfg
        button = nextcord.ui.Button(
            label="✅ Je ne suis pas un robot",
            style=nextcord.ButtonStyle.primary,
            custom_id="recruit:captcha",
        )
        button.callback = self._verify
        self.add_item(button)

    async def _verify(self, interaction: nextcord.Interaction) -> None:
        a, b = random.randint(1, 9), random.randint(1, 9)
        _captcha_pending[interaction.user.id] = (
            a + b,
            datetime.datetime.utcnow() + _CAPTCHA_TTL,
        )
        await interaction.response.send_modal(CaptchaModal(f"Combien font {a} + {b} ?"))


class StartView(nextcord.ui.View):
    def __init__(self, cfg) -> None:
        super().__init__(timeout=None)
        self.cfg = cfg
        button = nextcord.ui.Button(
            label="Accepter & commencer",
            style=nextcord.ButtonStyle.success,
            custom_id="recruit:start",
        )
        button.callback = self._start
        self.add_item(button)

    async def _start(self, interaction: nextcord.Interaction) -> None:
        await interaction.response.send_modal(CodeModal(self.cfg))


class RulesView(nextcord.ui.View):
    def __init__(self, cfg, candidate_id: int) -> None:
        super().__init__(timeout=180)
        self.cfg = cfg
        self.candidate_id = candidate_id

        accept = nextcord.ui.Button(
            label=cfg.get("flow", "accept_button_label", default="J'accepte"),
            style=nextcord.ButtonStyle.success,
        )
        accept.callback = self._accept
        self.add_item(accept)

        refuse = nextcord.ui.Button(
            label=cfg.get("flow", "refuse_button_label", default="Je refuse"),
            style=nextcord.ButtonStyle.danger,
        )
        refuse.callback = self._refuse
        self.add_item(refuse)

    async def _accept(self, interaction: nextcord.Interaction) -> None:
        with db.session_scope() as session:
            candidate = session.get(models.Candidate, self.candidate_id)
            if candidate is None:
                return
            candidate.state = CandidateState.RULES_ACCEPTED.value
            candidate.accepted_at = datetime.datetime.utcnow()
            session.add(models.Log(candidate_id=candidate.id, event="rules_accepted"))
        logger.info("rules_accepted", extra={"extra_fields": {"candidate_id": self.candidate_id}})
        await interaction.response.defer()
        await interaction.client._continue(interaction.channel, self.candidate_id)

    async def _refuse(self, interaction: nextcord.Interaction) -> None:
        with db.session_scope() as session:
            candidate = session.get(models.Candidate, self.candidate_id)
            if candidate is not None:
                candidate.status = Decision.REFUSED.value
                candidate.state = CandidateState.DECIDED.value
                session.add(models.Log(candidate_id=candidate.id, event="rules_refused"))
        await interaction.response.send_message(
            "Très bien, le parcours s'arrête ici. Merci de ton temps.",
            ephemeral=True,
        )


class OptionView(nextcord.ui.View):
    def __init__(self, cfg, candidate_id: int, options: list[tuple[str, str]]) -> None:
        super().__init__(timeout=300)
        self.cfg = cfg
        self.candidate_id = candidate_id
        self.used = False
        for label, value in options:
            button = nextcord.ui.Button(label=label, style=nextcord.ButtonStyle.primary)
            button.callback = partial(self._cb, value=value)
            self.add_item(button)

    async def _cb(self, interaction: nextcord.Interaction, value: str) -> None:
        if self.used:
            return
        self.used = True
        await interaction.response.defer()
        await interaction.client._continue(
            interaction.channel, self.candidate_id, choice=value
        )


class RecruitBot(nextcord.Client):
    def __init__(self, cfg) -> None:
        intents = nextcord.Intents.default()
        intents.members = True
        intents.message_content = True
        super().__init__(intents=intents)
        self.cfg = cfg

    async def on_ready(self) -> None:
        logger.info("discord_ready", extra={"extra_fields": {"user": str(self.user)}})
        self.add_view(StartView(self.cfg))
        self.add_view(CaptchaView(self.cfg))

    def _welcome_embed(self, member: nextcord.Member | None = None) -> nextcord.Embed:
        rules = self.cfg.get("flow", "rules_text", default="")
        intro = (
            f"{member.mention}, merci de ton intérêt pour le poste de **chatter**.\n"
            "Le parcours dure environ **15 minutes**."
            if member is not None
            else (
                "Merci de ton intérêt pour le poste de **chatter**.\n"
                "Le parcours dure environ **15 minutes**."
            )
        )
        embed = nextcord.Embed(
            title="👋 Bienvenue sur le recrutement !",
            description=intro,
            color=0x5865F2,
        )
        embed.add_field(name="📜 Règlement", value=rules, inline=False)
        embed.add_field(
            name="🚀 Pour commencer",
            value="Clique sur **Accepter & commencer** ci-dessous, puis saisis ton code Telegram.",
            inline=False,
        )
        try:
            avatar = self.user.display_avatar.url
            embed.set_thumbnail(url=avatar)
            embed.set_footer(text="Recrutement Chatter", icon_url=avatar)
        except Exception:  # noqa: BLE001
            embed.set_footer(text="Recrutement Chatter")
        return embed

    async def on_member_join(self, member: nextcord.Member) -> None:
        if member.bot:
            return
        # Captcha maison (15/10, remplace Captcha.bot retiré du serveur) :
        # le candidat reste "À vérifier" jusqu'à ce qu'il clique sur le
        # bouton posté dans #bienvenue et résolve la question (voir
        # CaptchaView/_on_captcha_modal), qui lui donne "Vérifié" et révèle
        # #commencer.
        try:
            role_id = discord_setup.candidate_role_id()
            if role_id:
                role = member.guild.get_role(int(role_id))
                if role is not None:
                    await member.add_roles(role)
        except Exception as exc:  # noqa: BLE001
            logger.warning("candidate_role_failed", extra={"extra_fields": {"err": str(exc)}})
        try:
            unverified_id = discord_setup.unverified_role_id()
            if unverified_id:
                role = member.guild.get_role(int(unverified_id))
                if role is not None:
                    await member.add_roles(role)
        except Exception as exc:  # noqa: BLE001
            logger.warning("unverified_role_failed", extra={"extra_fields": {"err": str(exc)}})

    async def _on_captcha_modal(self, interaction: nextcord.Interaction, raw_answer: str) -> None:
        pending = _captcha_pending.get(interaction.user.id)
        if pending is None or datetime.datetime.utcnow() > pending[1]:
            _captcha_pending.pop(interaction.user.id, None)
            await interaction.response.send_message(
                "⏱️ Vérification expirée, reclique sur le bouton pour réessayer.",
                ephemeral=True,
            )
            return
        expected, _ = pending
        try:
            correct = int(raw_answer) == expected
        except ValueError:
            correct = False
        if not correct:
            await interaction.response.send_message(
                "❌ Mauvaise réponse, reclique sur le bouton pour réessayer.",
                ephemeral=True,
            )
            return
        _captcha_pending.pop(interaction.user.id, None)

        member = interaction.guild.get_member(interaction.user.id) if interaction.guild else None
        if member is None:
            await interaction.response.send_message(
                "⚠️ Erreur de vérification, préviens un recruteur.", ephemeral=True
            )
            return
        try:
            verified_id = discord_setup.verified_role_id()
            if verified_id:
                role = member.guild.get_role(int(verified_id))
                if role is not None:
                    await member.add_roles(role)
            unverified_id = discord_setup.unverified_role_id()
            if unverified_id:
                role = member.guild.get_role(int(unverified_id))
                if role is not None and role in member.roles:
                    await member.remove_roles(role)
        except Exception as exc:  # noqa: BLE001
            logger.warning("captcha_verify_role_failed", extra={"extra_fields": {"err": str(exc)}})
            await interaction.response.send_message(
                "⚠️ Vérifié, mais une erreur a empêché de débloquer la suite. Préviens un recruteur.",
                ephemeral=True,
            )
            return
        logger.info("captcha_verified", extra={"extra_fields": {"member_id": member.id}})
        await interaction.response.send_message(
            "✅ Vérifié ! Rends-toi dans #commencer pour démarrer ta candidature.",
            ephemeral=True,
        )

    async def on_member_update(self, before: nextcord.Member, after: nextcord.Member) -> None:
        # Filet de sécurité si "Vérifié" est attribué par un autre chemin
        # (ex: ajout manuel par un recruteur) : on retire "À vérifier".
        if before.roles == after.roles:
            return
        verified_id = discord_setup.verified_role_id()
        unverified_id = discord_setup.unverified_role_id()
        if not verified_id or not unverified_id:
            return
        before_ids = {r.id for r in before.roles}
        after_ids = {r.id for r in after.roles}
        just_verified = int(verified_id) in after_ids and int(verified_id) not in before_ids
        if just_verified and int(unverified_id) in after_ids:
            try:
                role = after.guild.get_role(int(unverified_id))
                if role is not None:
                    await after.remove_roles(role)
                    logger.info(
                        "unverified_role_removed",
                        extra={"extra_fields": {"member_id": after.id}},
                    )
            except Exception as exc:  # noqa: BLE001
                logger.warning("unverified_role_cleanup_failed", extra={"extra_fields": {"err": str(exc)}})

    def _advance(self, candidate_id: int, *, text=None, choice=None, attachments=None) -> flow.Action:
        with db.session_scope() as session:
            candidate = session.get(models.Candidate, candidate_id)
            mock = bool(candidate.is_simulation) if candidate is not None else False
        return flow.advance(
            candidate_id, text=text, choice=choice, attachments=attachments, mock_score=mock
        )

    async def _continue(self, channel, candidate_id: int, *, text=None, choice=None, attachments=None) -> None:
        action = self._advance(candidate_id, text=text, choice=choice, attachments=attachments)
        await self._send_action(channel, candidate_id, action)

    async def _send_action(self, channel, candidate_id: int, action: flow.Action) -> None:
        view = None
        if action.options:
            view = OptionView(self.cfg, candidate_id, action.options)
        await channel.send(action.text, view=view)
        if action.terminal and action.decision:
            await decision.apply_decision(candidate_id, self.cfg, self)
        if action.ban:
            await self._ban_and_delete_channel(candidate_id, channel)
        elif action.terminal:
            await self._archive_candidate_channel(candidate_id, channel)

    async def _archive_candidate_channel(self, candidate_id: int, channel) -> None:
        """Une fois le parcours terminé (quelle que soit la décision) :
        1) ajoute la disponibilité déclarée (condensée par l'IA) à la fin du
           nom du salon, pour un tri visuel rapide par horaire ;
        2) déplace (jamais supprime) le salon vers une catégorie d'archive,
           pour garder 🔒 RECRUTEMENT sous la limite Discord de 50 salons.
        Purement cosmétique/organisationnel : toute erreur est juste loggée,
        jamais bloquante pour le candidat."""
        if channel is None:
            return
        with db.session_scope() as session:
            availability = session.scalar(
                select(models.Answer.answer).where(
                    models.Answer.candidate_id == candidate_id,
                    models.Answer.step == "quick",
                    models.Answer.question_id == "availability",
                )
            )
        try:
            slug = ai.summarize_availability(self.cfg, availability or "")
            slug = re.sub(r"[^a-z0-9-]", "-", slug.lower()).strip("-") or "na"
            new_name = f"{channel.name}-{slug}"[:100].strip("-")
            if new_name != channel.name:
                await channel.edit(name=new_name)
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "channel_rename_failed",
                extra={"extra_fields": {"candidate_id": candidate_id, "err": str(exc)}},
            )
        try:
            archive_category = await discord_setup.get_or_create_archive_category(channel.guild)
            if channel.category_id != archive_category.id:
                await channel.edit(category=archive_category, sync_permissions=False)
                logger.info(
                    "channel_archived",
                    extra={"extra_fields": {"candidate_id": candidate_id, "category": archive_category.name}},
                )
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "channel_archive_failed",
                extra={"extra_fields": {"candidate_id": candidate_id, "err": str(exc)}},
            )

    async def _ban_and_delete_channel(self, candidate_id: int, channel) -> None:
        """Exclusion automatique (ex: réponse "France" à la question pays) :
        ban Discord du candidat + suppression de son salon privé."""
        with db.session_scope() as session:
            candidate = session.get(models.Candidate, candidate_id)
            discord_id = candidate.discord_id if candidate is not None else None
        guild = getattr(channel, "guild", None)
        if guild is not None and discord_id:
            try:
                member = guild.get_member(int(discord_id)) or await guild.fetch_member(int(discord_id))
                if member is not None:
                    await member.ban(
                        reason="Exclusion automatique : pays déclaré France",
                        delete_message_seconds=0,
                    )
                    logger.info("country_banned", extra={"extra_fields": {"candidate_id": candidate_id}})
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "country_ban_failed",
                    extra={"extra_fields": {"candidate_id": candidate_id, "err": str(exc)}},
                )
        if channel is not None:
            try:
                await channel.delete(reason="Candidat exclu (pays déclaré France)")
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "country_channel_delete_failed",
                    extra={"extra_fields": {"candidate_id": candidate_id, "err": str(exc)}},
                )

    async def _create_channel(self, guild: nextcord.Guild, member: nextcord.Member, candidate_id: int) -> nextcord.TextChannel:
        category = nextcord.utils.get(guild.categories, name=discord_setup.CATEGORY_NAME)
        overwrites = {
            guild.default_role: nextcord.PermissionOverwrite(
                read_messages=False, view_channel=False
            ),
            guild.me: nextcord.PermissionOverwrite(
                read_messages=True, view_channel=True, send_messages=True
            ),
            member: nextcord.PermissionOverwrite(
                read_messages=True, view_channel=True, send_messages=True
            ),
        }
        recruteur_id = discord_setup.recruteur_role_id()
        if recruteur_id:
            role = guild.get_role(int(recruteur_id))
            if role is not None:
                overwrites[role] = nextcord.PermissionOverwrite(
                    read_messages=True, view_channel=True, send_messages=True
                )
        # Chiffres retirés du pseudo (souvent présents dans les pseudos Discord,
        # ex: "marcia0603") : sinon le nom du salon devient trop long une fois
        # la disponibilité ajoutée en fin de parcours, et elle n'est plus
        # visible dans la liste des salons sans l'ouvrir.
        pseudo = re.sub(r"[0-9]", "", member.name.lower())
        pseudo = re.sub(r"[^a-z-]", "-", pseudo)
        pseudo = re.sub(r"-{2,}", "-", pseudo).strip("-")
        name = f"{pseudo}-{candidate_id}" if pseudo else f"{candidate_id}"
        name = f"💬-{name}"[:100]
        return await guild.create_text_channel(name, category=category, overwrites=overwrites)

    def _purge_simulations(self, discord_id: str, except_code: str | None = None) -> None:
        with db.session_scope() as session:
            query = select(models.Candidate).where(
                models.Candidate.discord_id == discord_id,
                models.Candidate.is_simulation == 1,
            )
            if except_code:
                query = query.where(models.Candidate.code != except_code)
            sims = session.scalars(query).all()
            ids = [s.id for s in sims]
            if ids:
                session.execute(delete(models.Answer).where(models.Answer.candidate_id.in_(ids)))
                session.execute(delete(models.Upload).where(models.Upload.candidate_id.in_(ids)))
                session.execute(delete(models.Score).where(models.Score.candidate_id.in_(ids)))
                session.execute(delete(models.Log).where(models.Log.candidate_id.in_(ids)))
                session.execute(delete(models.Candidate).where(models.Candidate.id.in_(ids)))

    async def _on_code_modal(self, interaction: nextcord.Interaction, code: str) -> None:
        member = interaction.user
        guild = interaction.guild
        MAX_ATTEMPTS = 3

        self._purge_simulations(str(member.id), except_code=code)

        status = None
        candidate_id = None
        code_value = None
        remaining = 0

        with db.session_scope() as session:
            attempt = session.scalar(
                select(models.CodeAttempt).where(
                    models.CodeAttempt.discord_id == str(member.id)
                )
            )
            used = attempt.attempts if attempt is not None else 0

            if used >= MAX_ATTEMPTS:
                status = "blocked"
            else:
                candidate = session.scalar(
                    select(models.Candidate).where(models.Candidate.code == code)
                )
                if candidate is None or (
                    candidate.discord_id is not None
                    and candidate.discord_id != str(member.id)
                ):
                    if attempt is None:
                        attempt = models.CodeAttempt(discord_id=str(member.id), attempts=1)
                        session.add(attempt)
                    else:
                        attempt.attempts += 1
                    remaining = MAX_ATTEMPTS - attempt.attempts
                    status = "fail"
                else:
                    if candidate.discord_id is None:
                        existing = session.scalar(
                            select(models.Candidate).where(
                                models.Candidate.discord_id == str(member.id)
                            )
                        )
                        if existing is not None and existing.id != candidate.id:
                            status = "exists"
                        else:
                            candidate.discord_id = str(member.id)
                            candidate.state = CandidateState.RULES_ACCEPTED.value
                            candidate.accepted_at = datetime.datetime.utcnow()
                            session.add(
                                models.Log(candidate_id=candidate.id, event="rules_accepted")
                            )
                            logger.info(
                                "rules_accepted",
                                extra={"extra_fields": {"candidate_id": candidate.id}},
                            )
                            if attempt is not None:
                                attempt.attempts = 0
                            candidate_id = candidate.id
                            code_value = candidate.code
                            status = "ok"
                    else:
                        if attempt is not None:
                            attempt.attempts = 0
                        candidate_id = candidate.id
                        code_value = candidate.code
                        status = "ok"

        if status == "blocked":
            await interaction.response.send_message(
                "⛔ Tu as dépassé les 3 essais de code. Contacte un recruteur.",
                ephemeral=True,
            )
            return

        if status == "exists":
            await interaction.response.send_message(
                "Tu as déjà un candidat en cours avec ce compte Discord.",
                ephemeral=True,
            )
            return

        if status == "fail":
            if remaining > 0:
                await interaction.response.send_message(
                    f"❌ Code invalide ou déjà utilisé. Il te reste {remaining} essai(s).",
                    ephemeral=True,
                )
            else:
                await interaction.response.send_message(
                    "⛔ Tu as dépassé les 3 essais de code. Contacte un recruteur.",
                    ephemeral=True,
                )
            return

        await interaction.response.defer(ephemeral=True)

        channel = None
        with db.session_scope() as session:
            c = session.get(models.Candidate, candidate_id)
            if c.channel_id:
                channel = guild.get_channel(int(c.channel_id))
            if channel is None:
                channel = await self._create_channel(guild, member, candidate_id)
                c.channel_id = str(channel.id)

        await channel.send(f"{member.mention} bienvenue dans ton canal de recrutement ! 👇")
        action = self._advance(candidate_id)
        await self._send_action(channel, candidate_id, action)

        await interaction.followup.send(
            f"✅ Règlement accepté ! Ton canal privé : {channel.mention}",
            ephemeral=True,
        )

    async def _is_admin(self, user) -> bool:
        admin_id = self.cfg.env("ADMIN_DISCORD_ID")
        if admin_id and str(user.id) == str(admin_id):
            return True
        guild = self.get_guild(int(self.cfg.env("DISCORD_GUILD_ID") or 0))
        if guild is None:
            return False
        member = guild.get_member(user.id)
        if member is None:
            return False
        if member.guild.owner_id == member.id:
            return True
        role_id = discord_setup.recruteur_role_id()
        if role_id:
            role = guild.get_role(int(role_id))
            if role is not None and role in member.roles:
                return True
        return False

    async def _start_simulation(self, message: nextcord.Message) -> None:
        if not await self._is_admin(message.author):
            await message.channel.send("Tu n'as pas les droits pour lancer une simulation.")
            return

        guild = self.get_guild(int(self.cfg.env("DISCORD_GUILD_ID") or 0))
        if guild is None:
            await message.channel.send("Serveur introuvable.")
            return
        member = guild.get_member(message.author.id)
        if member is None:
            await message.channel.send("Je ne te trouve pas sur le serveur Discord.")
            return

        self._purge_simulations(str(message.author.id))

        with db.session_scope() as session:
            candidate = models.Candidate(
                tg_id=f"sim_{message.author.id}",
                tg_username="simulation",
                code=codes.generate_code(),
                state=CandidateState.RULES_PENDING.value,
                discord_id=str(message.author.id),
                is_simulation=1,
            )
            session.add(candidate)
            session.flush()
            candidate_id = candidate.id
            code_value = candidate.code
            session.add(models.Log(candidate_id=candidate_id, event="simulation_started"))

        channel = await self._create_channel(guild, member, candidate_id)
        with db.session_scope() as session:
            c = session.get(models.Candidate, candidate_id)
            c.channel_id = str(channel.id)

        rules_text = self.cfg.get("flow", "rules_text", default="Règlement.")
        view = RulesView(self.cfg, candidate_id)
        await channel.send("🎭 **Simulation** — voici le règlement :")
        await channel.send(rules_text, view=view)
        await message.channel.send(f"✅ Simulation lancée dans {channel.mention}")

    async def on_message(self, message: nextcord.Message) -> None:
        if message.author.bot:
            return

        if message.content.strip().lower() in ("!simulate", "!sim"):
            await self._start_simulation(message)
            return

        if message.guild is not None:
            with db.session_scope() as session:
                candidate = session.scalar(
                    select(models.Candidate).where(
                        models.Candidate.channel_id == str(message.channel.id)
                    )
                )
            if candidate is not None:
                await self._on_candidate_channel(message, candidate)

    async def _on_candidate_channel(self, message: nextcord.Message, candidate: models.Candidate) -> None:
        if candidate.state == CandidateState.RULES_PENDING.value:
            rules_text = self.cfg.get("flow", "rules_text", default="Règlement.")
            view = RulesView(self.cfg, candidate.id)
            await message.channel.send(rules_text, view=view)
            return

        attachments = []
        for att in message.attachments:
            data = await att.read()
            attachments.append((att.filename, data))

        text = message.content.strip() or None
        action = self._advance(candidate.id, text=text, attachments=attachments or None)
        await self._send_action(message.channel, candidate.id, action)


def build_discord_client(cfg) -> RecruitBot:
    return RecruitBot(cfg)
