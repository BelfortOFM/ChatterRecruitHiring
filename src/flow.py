from __future__ import annotations

import datetime
import json
import re
import unicodedata
from dataclasses import dataclass, field

from sqlalchemy import select

from . import ai, db, files, models, rule_scoring, tests
from .decision import compute_decision
from .logging_setup import get_logger
from .state import CandidateState, Decision

logger = get_logger("flow")


@dataclass
class Action:
    text: str
    options: list[tuple[str, str]] = field(default_factory=list)
    expect_attachment: bool = False
    terminal: bool = False
    decision: str | None = None
    ban: bool = False


def _utcnow() -> datetime.datetime:
    return datetime.datetime.utcnow()


def _elapsed_ms(candidate: models.Candidate) -> int | None:
    if candidate.phase_started_at is None:
        return None
    delta = _utcnow() - candidate.phase_started_at
    return int(delta.total_seconds() * 1000)


def _log(session, candidate_id: int | None, event: str) -> None:
    session.add(models.Log(candidate_id=candidate_id, event=event))


def _quick_question(cfg, index: int):
    questions = cfg.get("flow", "quick_questions", default=[])
    if 0 <= index < len(questions):
        return questions[index]
    return None


def _normalize_fr(text: str) -> str:
    text = unicodedata.normalize("NFKD", text or "")
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    return text.strip().lower()


_COUNTRY_FILLER_RE = re.compile(
    r"^(je\s+viens\s+de\s+|je\s+suis\s+(?:de\s+)?|j'habite\s+(?:en|a)\s+|d'|de\s+|du\s+|la\s+|le\s+)+"
)


def _matches_banned_country(value: str, cfg) -> bool:
    """Compare la réponse normalisée (minuscules, sans accents, sans tournure
    introductive) à la liste de variantes interdites définie dans
    config.yaml. Comparaison stricte (égalité, pas sous-chaîne) pour éviter
    tout faux positif sur une réponse qui mentionne juste la France en
    passant."""
    normalized = _COUNTRY_FILLER_RE.sub("", _normalize_fr(value)).strip()
    banned = {_normalize_fr(v) for v in cfg.get("flow", "banned_country_answers", default=[])}
    return normalized in banned


def _answered_chatting(session, candidate_id: int) -> bool:
    """True si ce candidat a déjà répondu au test de chatting (ex-ordre où il
    passait avant frappe/connexion/uploads) — évite de le lui refaire passer."""
    return (
        session.scalar(
            select(models.Answer.id)
            .where(models.Answer.candidate_id == candidate_id, models.Answer.step == "chatting")
            .limit(1)
        )
        is not None
    )


def _did_typing_block(session, candidate_id: int) -> bool:
    """True si ce candidat a déjà fait frappe/connexion (ex-ordre où il passait
    après le chatting) — évite de le lui refaire passer."""
    return (
        session.scalar(
            select(models.Upload.id)
            .where(
                models.Upload.candidate_id == candidate_id,
                models.Upload.kind.in_(("typing", "connection")),
            )
            .limit(1)
        )
        is not None
    )


def _quick_action(candidate: models.Candidate, cfg) -> Action:
    index = int(candidate.substate or "0")
    q = _quick_question(cfg, index)
    if q is None:
        return _start_typing(candidate, cfg)
    qtype = q.get("type", "yes_no")
    if qtype == "text":
        return Action(text=q.get("text", ""))
    return Action(text=q.get("text", ""), options=[("Oui", "oui"), ("Non", "non")])


def _start(candidate: models.Candidate, cfg) -> Action:
    candidate.state = CandidateState.QUICK_QUESTIONS.value
    candidate.substate = "0"
    if not cfg.get("flow", "quick_questions", default=[]):
        return _start_typing(candidate, cfg)
    return _quick_action(candidate, cfg)


def _answer_quick(candidate: models.Candidate, value: str, session, cfg) -> Action:
    index = int(candidate.substate or "0")
    q = _quick_question(cfg, index)
    if q is None:
        return _start_typing(candidate, cfg)

    session.add(
        models.Answer(
            candidate_id=candidate.id,
            step="quick",
            question_id=q.get("id", str(index)),
            answer=value or "",
        )
    )

    qtype = q.get("type", "yes_no")

    country_question_id = cfg.get("flow", "country_question_id", default="country")
    if q.get("id") == country_question_id and qtype == "text" and _matches_banned_country(value, cfg):
        candidate.status = Decision.REFUSED.value
        candidate.state = CandidateState.DECIDED.value
        _log(session, candidate.id, "banned_country")
        return Action(
            text=cfg.get("flow", "banned_country_message", default="Le parcours s'arrête ici."),
            terminal=True,
            decision=Decision.REFUSED.value,
            ban=True,
        )

    if qtype == "yes_no" and q.get("eliminator") and (value or "").lower() != "oui":
        candidate.status = Decision.REFUSED.value
        candidate.state = CandidateState.DECIDED.value
        _log(session, candidate.id, "eliminated")
        return Action(
            text=cfg.get("flow", "elimination_message", default="Parcours arrêté."),
            terminal=True,
            decision=Decision.REFUSED.value,
        )

    candidate.substate = str(index + 1)
    return _quick_action(candidate, cfg)


def _start_typing(candidate: models.Candidate, cfg) -> Action:
    candidate.state = CandidateState.TYPING.value
    candidate.phase_started_at = _utcnow()
    intro = cfg.get("flow", "step2_intro", default="")
    typing_prompt = cfg.get("tests", "typing", "prompt", default="")
    text = f"{intro}\n\n{typing_prompt}" if intro else typing_prompt
    return Action(text=text)


def _chatting_question(cfg, index: int):
    questions = cfg.get("tests", "chatting", "questions", default=[])
    if 0 <= index < len(questions):
        return questions[index]
    return None


def _chatting_action(candidate: models.Candidate, cfg, session) -> Action:
    index = int(candidate.substate or "0")
    q = _chatting_question(cfg, index)
    if q is None:
        if _did_typing_block(session, candidate.id):
            return _start_advanced(candidate, cfg)
        return _start_typing(candidate, cfg)
    return Action(text=q.get("text", ""))


def _start_chatting(candidate: models.Candidate, cfg, session) -> Action:
    candidate.state = CandidateState.CHATTING.value
    candidate.substate = "0"
    candidate.phase_started_at = _utcnow()
    questions = cfg.get("tests", "chatting", "questions", default=[])
    if not questions:
        return _start_advanced(candidate, cfg)
    intro = cfg.get("flow", "step3_intro", default="")
    first_text = questions[0].get("text", "")
    text = f"{intro}\n\n{first_text}" if intro else first_text
    return Action(text=text)


def _answer_chatting(candidate: models.Candidate, text: str, session, cfg) -> Action:
    index = int(candidate.substate or "0")
    q = _chatting_question(cfg, index)
    if q is None:
        if _did_typing_block(session, candidate.id):
            return _start_advanced(candidate, cfg)
        return _start_typing(candidate, cfg)

    text = (text or "").strip()
    max_chars = q.get("max_chars") or cfg.get("tests", "chatting", "max_chars", default=800)
    if len(text) > max_chars:
        return Action(
            text=f"Ta réponse est trop longue ({len(text)} caractères). "
            f"Maximum {max_chars} caractères. Reformule plus court."
        )

    duration = _elapsed_ms(candidate)
    pasted = 0
    if text and duration is not None and len(text) > 100 and duration < 2000:
        pasted = 1
    session.add(
        models.Answer(
            candidate_id=candidate.id,
            step="chatting",
            question_id=q.get("id", str(index)),
            answer=text,
            duration_ms=duration,
            pasted=pasted,
        )
    )
    candidate.substate = str(index + 1)
    candidate.phase_started_at = _utcnow()
    return _chatting_action(candidate, cfg, session)


def _answer_typing(candidate: models.Candidate, text: str, attachments, session, cfg) -> Action:
    if text:
        session.add(
            models.Answer(
                candidate_id=candidate.id,
                step="typing",
                question_id="typing",
                answer=text,
            )
        )
    for filename, data in attachments or []:
        _save_upload(session, candidate, "typing", filename, data)
    candidate.state = CandidateState.CONNECTION.value
    candidate.phase_started_at = _utcnow()
    return Action(text=cfg.get("flow", "connection_prompt", default="Indique ton débit / résultat de speedtest."))


def _answer_connection(candidate: models.Candidate, text: str, attachments, session, cfg) -> Action:
    if text:
        session.add(
            models.Answer(
                candidate_id=candidate.id,
                step="connection",
                question_id="speedtest",
                answer=text,
            )
        )
    for filename, data in attachments or []:
        _save_upload(session, candidate, "connection", filename, data)
    candidate.state = CandidateState.UPLOADS.value
    candidate.substate = "uploads"
    return _uploads_action(candidate, cfg, session)


def _save_upload(session, candidate: models.Candidate, kind: str, filename: str, data: bytes) -> None:
    path = files.save_upload(candidate.id, kind, filename, data)
    extracted = files.extract_text(path)
    session.add(
        models.Upload(
            candidate_id=candidate.id,
            kind=kind,
            path=str(path),
            extracted_text=extracted,
        )
    )


def _uploads_action(candidate: models.Candidate, cfg, session) -> Action:
    captures = session.scalars(
        select(models.Upload).where(
            models.Upload.candidate_id == candidate.id,
            models.Upload.kind == "capture",
        )
    ).all()
    min_captures = cfg.get("files", "captures_min", default=3)
    if len(captures) < min_captures:
        return Action(
            text=cfg.get(
                "flow", "captures_prompt",
                default=f"Envoie {min_captures - len(captures)} capture(s) d'écran de tes résultats passés.",
            ),
            expect_attachment=True,
        )
    if _answered_chatting(session, candidate.id):
        return _start_advanced(candidate, cfg)
    return _start_chatting(candidate, cfg, session)


def _answer_uploads(candidate: models.Candidate, attachments, session, cfg) -> Action:
    for filename, data in attachments or []:
        _save_upload(session, candidate, "capture", filename, data)
    return _uploads_action(candidate, cfg, session)


def _start_advanced(candidate: models.Candidate, cfg) -> Action:
    candidate.state = CandidateState.ADVANCED.value
    candidate.substate = "scenario"
    candidate.phase_started_at = _utcnow()
    intro = cfg.get("flow", "step4_intro", default="")
    scenario = cfg.get("tests", "advanced_scenario", default="")
    text = f"{intro}\n\n{scenario}" if intro else scenario
    return Action(text=text)


def _answer_advanced(candidate: models.Candidate, text: str, choice: str, session, cfg, mock_score=None, force=False) -> Action:
    substate = candidate.substate or "scenario"
    if substate == "scenario":
        if text:
            session.add(
                models.Answer(
                    candidate_id=candidate.id,
                    step="advanced",
                    question_id="scenario",
                    answer=text,
                    duration_ms=_elapsed_ms(candidate),
                )
            )
        candidate.substate = "quiz:0"
        return _quiz_action(candidate, cfg, 0)

    if substate.startswith("quiz:"):
        index = int(substate.split(":", 1)[1])
        questions = cfg.get("tests", "quiz", "questions", default=[])
        if index < len(questions):
            q = questions[index]
            session.add(
                models.Answer(
                    candidate_id=candidate.id,
                    step="quiz",
                    question_id=q.get("id", str(index)),
                    answer=choice or "",
                )
            )
        next_index = index + 1
        if next_index >= len(questions):
            return _run_scoring(candidate, session, cfg, mock_score=mock_score, force=force)
        return _quiz_action(candidate, cfg, next_index)

    return _run_scoring(candidate, session, cfg, mock_score=mock_score, force=force)


def _quiz_action(candidate: models.Candidate, cfg, index: int) -> Action:
    questions = cfg.get("tests", "quiz", "questions", default=[])
    q = questions[index]
    options = [(str(choice), str(i)) for i, choice in enumerate(q.get("choices", []))]
    candidate.substate = f"quiz:{index}"
    return Action(text=q.get("text", ""), options=options)


def _build_static_context(cfg) -> str:
    """Bloc identique pour tous les candidats (critères de chatting) : mis en
    cache côté Anthropic pour ne pas être refacturé à chaque scoring."""
    questions = cfg.get("tests", "chatting", "questions", default=[])
    if not questions:
        return ""
    lines = ["=== CRITÈRES D'ÉVALUATION DU CHATTING ==="]
    for q in questions:
        lines.append(f"Q{q.get('id')}: {q.get('text')}")
        lines.append(f"  Réponse attendue: {q.get('criteria', '')}")
    return "\n".join(lines)


def _build_payload(candidate: models.Candidate, session, cfg) -> str:
    # Seules les réponses à jugement subjectif (chatting/scénario avancé) et
    # les captures de résultats passés partent vers l'IA. Frappe, connexion et
    # quiz sont des données objectives, notées en code via rule_scoring (0 token).
    answers = session.scalars(
        select(models.Answer)
        .where(
            models.Answer.candidate_id == candidate.id,
            models.Answer.step.in_(("chatting", "advanced")),
        )
        .order_by(models.Answer.id)
    ).all()
    uploads = session.scalars(
        select(models.Upload).where(
            models.Upload.candidate_id == candidate.id,
            models.Upload.kind == "capture",
        )
    ).all()

    lines = [f"Candidat ID: {candidate.id}", ""]

    lines.append("=== RÉPONSES DU CANDIDAT ===")
    for a in answers:
        lines.append(f"[{a.step}/{a.question_id}] {a.answer}")
        if a.metrics:
            lines.append(f"  metrics: {a.metrics}")
        if a.duration_ms is not None:
            lines.append(f"  durée_ms: {a.duration_ms}")
        if a.pasted:
            lines.append("  COLLAGE SUSPECT")
    lines.append("")
    for u in uploads:
        lines.append(f"[upload/{u.kind}] texte extrait: {u.extracted_text or ''}")
    return "\n".join(lines)


def _run_scoring(candidate: models.Candidate, session, cfg, mock_score=None, force=False) -> Action:
    candidate.state = CandidateState.SCORING.value
    candidate.substate = None

    use_mock = mock_score if mock_score is not None else cfg.get("ai", "mock", default=False)
    ai_failed = False
    reused = False

    cached = None
    if not use_mock and not force and cfg.get("ai", "cache", default=False):
        cached = session.scalar(
            select(models.Score)
            .where(models.Score.candidate_id == candidate.id)
            .order_by(models.Score.id.desc())
        )

    if cached is not None and cached.raw_json:
        try:
            result = ai.normalize_score(ai.parse_score(cached.raw_json))
            reused = True
            tokens = cached.tokens or 0
            cost = cached.cost or 0.0
            raw = cached.raw_json
        except Exception:  # noqa: BLE001
            cached = None

    if cached is None:
        if use_mock:
            result = {
                "global_score": 85,
                "subscores": {"chatting": 85, "typing": 80, "reliability": 90, "experience": 85, "communication": 85},
                "suspicion": "faible",
                "suspicion_reason": "mock",
                "recommendation": "pre_accept",
            }
            tokens = 0
            cost = 0.0
            raw = json.dumps(result)
        elif not cfg.get("ai", "enabled", default=True):
            # IA "stockée" pour le moment : scoring chatting/scénario/expérience
            # calculé en dur (voir rule_scoring.build_hardcoded_result), 0 token.
            result = rule_scoring.build_hardcoded_result(session, candidate.id, cfg)
            tokens = 0
            cost = 0.0
            raw = json.dumps(result, ensure_ascii=False)
        else:
            payload = _build_payload(candidate, session, cfg)
            static_context = _build_static_context(cfg)
            try:
                response = ai.call_ai(cfg, payload, static_context=static_context)
                parsed = ai.normalize_score(ai.parse_score(response["content"]))
                result = parsed
                tokens = response["prompt_tokens"] + response["completion_tokens"]
                cost = response["cost"]
                raw = response["content"]
            except Exception as exc:  # noqa: BLE001
                logger.error("ai_failed", extra={"extra_fields": {"candidate_id": candidate.id, "err": str(exc)}})
                ai_failed = True
                result = {
                    "global_score": 0,
                    "subscores": {},
                    "suspicion": "moyen",
                    "suspicion_reason": f"erreur IA: {exc}",
                    "recommendation": "manual_review",
                }
                tokens = 0
                cost = 0.0
                raw = ""

    if not ai_failed:
        # Fusion avec les scores objectifs (frappe/connexion/quiz), calculés en
        # code à partir de la DB — jamais envoyés à l'IA, donc toujours recalculés
        # même si le score IA/mock ci-dessus vient du cache. raw_json garde lui le
        # jugement IA brut, non fusionné, pour rester réutilisable tel quel.
        typing_score = rule_scoring.score_typing(session, candidate.id, cfg)
        reliability_score = rule_scoring.score_connection(session, candidate.id, cfg)
        quiz_score = rule_scoring.score_quiz(session, candidate.id, cfg)
        result["subscores"]["typing"] = typing_score
        result["subscores"]["reliability"] = reliability_score
        result["subscores"]["quiz"] = quiz_score

        weights = cfg.get("scoring", "weights", default={})
        blended = (
            weights.get("ai", 0.70) * result["global_score"]
            + weights.get("typing", 0.15) * typing_score
            + weights.get("reliability", 0.15) * reliability_score
        )
        result["global_score"] = max(0, min(100, round(blended)))

        quiz_gate = cfg.get("scoring", "quiz", "gate_min", default=50)
        accept_threshold = cfg.get("decision", "accept_threshold", default=70)
        if quiz_score < quiz_gate and result["global_score"] >= accept_threshold:
            result["global_score"] = accept_threshold - 1
            result["suspicion_reason"] = (
                f"{result.get('suspicion_reason', '')} | quiz de compréhension insuffisant"
            ).strip(" |")

    if reused:
        _log(session, candidate.id, "score_reused")
    else:
        session.add(
            models.Score(
                candidate_id=candidate.id,
                global_score=result["global_score"],
                subscores=json.dumps(result["subscores"], ensure_ascii=False),
                suspicion=result["suspicion"],
                recommendation=result["recommendation"],
                raw_json=raw,
                tokens=tokens,
                cost=cost,
            )
        )

    if ai_failed:
        decision = Decision.MANUAL_REVIEW.value
    else:
        decision = compute_decision(result["global_score"], result["suspicion"], cfg)
    candidate.status = decision
    candidate.state = CandidateState.DECIDED.value
    _log(session, candidate.id, "decision")

    messages = cfg.get("flow", "messages", default={})
    text = messages.get(decision, "")
    return Action(text=text, terminal=True, decision=decision)


def _pending_action(candidate: models.Candidate, cfg, session) -> Action:
    """Reconstruit l'action (texte + boutons réels) correspondant à l'étape
    actuelle du candidat, sans rien faire avancer. Utilisé pour reprendre
    proprement un candidat (ex: son salon a été recréé, ou il a écrit un
    message qui ne correspond pas à ce qui est attendu) au lieu de lui
    renvoyer un message générique sans les boutons."""
    state = candidate.state
    if state == CandidateState.QUICK_QUESTIONS.value:
        return _quick_action(candidate, cfg)
    if state == CandidateState.TYPING.value:
        intro = cfg.get("flow", "step2_intro", default="")
        typing_prompt = cfg.get("tests", "typing", "prompt", default="")
        text = f"{intro}\n\n{typing_prompt}" if intro else typing_prompt
        return Action(text=text)
    if state == CandidateState.CONNECTION.value:
        return Action(text=cfg.get("flow", "connection_prompt", default=""))
    if state == CandidateState.UPLOADS.value:
        return _uploads_action(candidate, cfg, session)
    if state == CandidateState.CHATTING.value:
        return _chatting_action(candidate, cfg, session)
    if state == CandidateState.ADVANCED.value:
        substate = candidate.substate or "scenario"
        if substate.startswith("quiz:"):
            index = int(substate.split(":", 1)[1])
            return _quiz_action(candidate, cfg, index)
        return Action(text=cfg.get("tests", "advanced_scenario", default=""))
    return Action(text="Ton parcours est déjà terminé.")


def _mismatched_input(candidate: models.Candidate, text: str | None, session, cfg) -> Action:
    """Un bouton/une pièce jointe était attendu(e) mais le candidat a écrit
    autre chose (ou son salon vient d'être recréé, sans aucune réponse). On
    lui renvoie systématiquement la VRAIE question/les VRAIS boutons
    (_pending_action), et si en plus il a écrit un texte, DeepSeek génère une
    phrase courte expliquant quoi faire — appel séparé du scoring, quasi
    gratuit une fois le cache chaud (voir ai.explain_mismatch)."""
    pending = _pending_action(candidate, cfg, session)
    if text:
        expected = pending.text
        if pending.options:
            labels = " / ".join(label for label, _ in pending.options)
            expected = f"{pending.text}\n(Il doit cliquer sur un de ces boutons, pas écrire de texte : {labels})"
        try:
            note = ai.explain_mismatch(cfg, expected, text)
        except Exception as exc:  # noqa: BLE001
            logger.warning("mismatch_note_failed", extra={"extra_fields": {"err": str(exc)}})
            note = ""
        if note:
            pending.text = f"{note}\n\n{pending.text}"
    return pending


def advance(
    candidate_id: int,
    *,
    text: str | None = None,
    choice: str | None = None,
    attachments: list[tuple[str, bytes]] | None = None,
    mock_score: bool | None = None,
    force: bool = False,
) -> Action:
    from .config import config

    cfg = config
    with db.session_scope() as session:
        candidate = session.get(models.Candidate, candidate_id)
        if candidate is None:
            return Action(text="Candidat introuvable.")

        state = candidate.state

        if state == CandidateState.RULES_ACCEPTED.value:
            return _start(candidate, cfg)

        if state == CandidateState.QUICK_QUESTIONS.value:
            q = _quick_question(cfg, int(candidate.substate or "0"))
            qtype = (q or {}).get("type", "yes_no")
            if qtype == "text":
                if text is None:
                    return _mismatched_input(candidate, None, session, cfg)
                return _answer_quick(candidate, text, session, cfg)
            if choice is None:
                return _mismatched_input(candidate, text, session, cfg)
            return _answer_quick(candidate, choice, session, cfg)

        if state == CandidateState.CHATTING.value:
            if text is None:
                return _mismatched_input(candidate, None, session, cfg)
            return _answer_chatting(candidate, text, session, cfg)

        if state == CandidateState.TYPING.value:
            if text is None and not attachments:
                return _mismatched_input(candidate, None, session, cfg)
            return _answer_typing(candidate, text, attachments, session, cfg)

        if state == CandidateState.CONNECTION.value:
            return _answer_connection(candidate, text, attachments, session, cfg)

        if state == CandidateState.UPLOADS.value:
            if not attachments:
                return _uploads_action(candidate, cfg, session)
            return _answer_uploads(candidate, attachments, session, cfg)

        if state == CandidateState.ADVANCED.value:
            if candidate.substate == "scenario" and text is None:
                return _mismatched_input(candidate, None, session, cfg)
            if (candidate.substate or "").startswith("quiz:") and choice is None:
                return _mismatched_input(candidate, text, session, cfg)
            return _answer_advanced(candidate, text, choice, session, cfg, mock_score=mock_score, force=force)

        if state == CandidateState.SCORING.value:
            return _run_scoring(candidate, session, cfg, mock_score=mock_score, force=force)

        return Action(text="Ton parcours est déjà terminé.")
