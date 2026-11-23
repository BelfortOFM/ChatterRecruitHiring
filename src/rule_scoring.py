"""Scoring déterministe (sans IA). Couvre d'une part les épreuves objectives
(frappe, connexion, quiz — un chiffre ou une réponse juste/fausse, aucun
jugement nécessaire), et d'autre part un jugement "codé en dur" du chatting /
scénario avancé / expérience, utilisé en remplacement temporaire de l'IA
(mots-clés interdits + recouvrement avec les critères de correction définis
dans config.yaml). Moins fin qu'un jugement IA, mais à 0 token."""

from __future__ import annotations

import re

from sqlalchemy import select

from . import models

_NUMBER_RE = re.compile(r"(\d+[.,]?\d*)")
_WORD_RE = re.compile(r"[a-zàâçéèêëîïôûùüÿñæœ]{4,}")
_STOPWORDS = {
    "pour", "avec", "sans", "dans", "sous", "vers", "chez", "mais", "donc",
    "avant", "après", "pendant", "entre", "sont", "être", "avoir", "fait",
    "faire", "cette", "ceci", "cela", "tout", "tous", "toute", "toutes",
    "plus", "moins", "très", "bien", "jamais", "toujours", "comme", "quand",
    "dont", "leur", "leurs", "elle", "elles", "nous", "vous", "ils",
}


def _first_number(text: str | None) -> float | None:
    if not text:
        return None
    match = _NUMBER_RE.search(text)
    if not match:
        return None
    return float(match.group(1).replace(",", "."))


def _candidate_text(session, candidate_id: int, step: str, question_id: str, upload_kind: str) -> str | None:
    answer = session.scalar(
        select(models.Answer).where(
            models.Answer.candidate_id == candidate_id,
            models.Answer.step == step,
            models.Answer.question_id == question_id,
        )
    )
    if answer and answer.answer:
        return answer.answer
    upload = session.scalar(
        select(models.Upload)
        .where(models.Upload.candidate_id == candidate_id, models.Upload.kind == upload_kind)
        .order_by(models.Upload.id.desc())
    )
    if upload and upload.extracted_text:
        return upload.extracted_text
    return None


def score_typing(session, candidate_id: int, cfg) -> int:
    value = _first_number(_candidate_text(session, candidate_id, "typing", "typing", "typing"))
    if value is None:
        return 50  # aucune donnée exploitable -> neutre
    good = cfg.get("scoring", "typing", "good_wpm", default=40)
    ok = cfg.get("scoring", "typing", "ok_wpm", default=25)
    if value >= good:
        return 90
    if value >= ok:
        return 70
    return 45


def score_connection(session, candidate_id: int, cfg) -> int:
    value = _first_number(_candidate_text(session, candidate_id, "connection", "speedtest", "connection"))
    if value is None:
        return 50
    good = cfg.get("scoring", "connection", "good_mbps", default=20)
    ok = cfg.get("scoring", "connection", "ok_mbps", default=8)
    if value >= good:
        return 90
    if value >= ok:
        return 70
    return 45


def score_quiz(session, candidate_id: int, cfg) -> int:
    questions = cfg.get("tests", "quiz", "questions", default=[])
    if not questions:
        return 100
    correct = 0
    for q in questions:
        answer = session.scalar(
            select(models.Answer).where(
                models.Answer.candidate_id == candidate_id,
                models.Answer.step == "quiz",
                models.Answer.question_id == q.get("id", ""),
            )
        )
        if answer is not None and str(answer.answer) == str(q.get("correct")):
            correct += 1
    return round((correct / len(questions)) * 100)


_NEGATION_MARKERS = ("jamais", "sans ", "aucun", "aucune", "pas de", "pas te", "pas lui", "ne pas", "n'")


def _has_red_flag(text: str, red_flags: list[str]) -> str | None:
    """Cherche un mot-clé interdit, mais ignore les correspondances précédées
    d'une négation à proximité (ex: "sans jamais promettre de remboursement"
    est la réponse CORRECTE, pas une violation)."""
    text_low = text.lower()
    for flag in red_flags:
        start = 0
        while True:
            idx = text_low.find(flag, start)
            if idx == -1:
                break
            window = text_low[max(0, idx - 35) : idx]
            if not any(neg in window for neg in _NEGATION_MARKERS):
                return flag
            start = idx + len(flag)
    return None


def _criteria_overlap_score(answer_text: str, criteria_text: str, min_chars: int) -> int:
    text = (answer_text or "").strip()
    if len(text) < min_chars:
        return 20
    text_low = text.lower()
    criteria_words = {w for w in _WORD_RE.findall((criteria_text or "").lower())} - _STOPWORDS
    if not criteria_words:
        return 60
    hits = sum(1 for w in criteria_words if w in text_low)
    overlap_ratio = hits / len(criteria_words)
    return min(95, max(40, 50 + round(overlap_ratio * 45)))


def score_chatting_hardcoded(session, candidate_id: int, cfg) -> dict:
    """Jugement codé en dur des 10 réponses de chatting : score = recouvrement
    avec les mots-clés des critères de correction, pénalisé/flaggé si un
    mot-clé interdit (promesse de rencontre, remboursement...) est détecté."""
    questions = {q.get("id"): q for q in cfg.get("tests", "chatting", "questions", default=[])}
    min_chars = cfg.get("scoring", "chatting", "min_chars", default=15)
    red_flags = cfg.get("scoring", "red_flags", default=[])

    answers = session.scalars(
        select(models.Answer).where(
            models.Answer.candidate_id == candidate_id,
            models.Answer.step == "chatting",
        )
    ).all()

    if not answers:
        return {"score": 0, "flag": None, "pasted": False}

    scores = []
    flag_hit = None
    pasted_hit = False
    for a in answers:
        q = questions.get(a.question_id, {})
        flag = _has_red_flag(a.answer or "", red_flags)
        if flag:
            flag_hit = flag_hit or flag
            scores.append(15)
        else:
            scores.append(_criteria_overlap_score(a.answer or "", q.get("criteria", ""), min_chars))
        if a.pasted:
            pasted_hit = True

    return {
        "score": round(sum(scores) / len(scores)),
        "flag": flag_hit,
        "pasted": pasted_hit,
    }


def score_advanced_hardcoded(session, candidate_id: int, cfg) -> dict:
    """Idem pour le scénario avancé (une seule réponse libre)."""
    scenario_criteria = cfg.get("scoring", "advanced", "criteria_hint", default="objection ton professionnel cohérente")
    min_chars = cfg.get("scoring", "chatting", "min_chars", default=15)
    red_flags = cfg.get("scoring", "red_flags", default=[])

    answer = session.scalar(
        select(models.Answer).where(
            models.Answer.candidate_id == candidate_id,
            models.Answer.step == "advanced",
            models.Answer.question_id == "scenario",
        )
    )
    if answer is None or not answer.answer:
        return {"score": 0, "flag": None}

    flag = _has_red_flag(answer.answer, red_flags)
    if flag:
        return {"score": 15, "flag": flag}
    return {"score": _criteria_overlap_score(answer.answer, scenario_criteria, min_chars), "flag": None}


def score_experience_hardcoded(session, candidate_id: int, cfg) -> int:
    """Score de "preuve d'expérience" basé sur la présence de captures et de
    chiffres/montants dans le texte OCR — on ne peut pas juger la qualité du
    contenu sans IA, seulement vérifier qu'une preuve plausible a été fournie."""
    uploads = session.scalars(
        select(models.Upload).where(
            models.Upload.candidate_id == candidate_id,
            models.Upload.kind == "capture",
        )
    ).all()
    if not uploads:
        return 40
    combined = " ".join(u.extracted_text or "" for u in uploads).lower()
    score = 55
    if re.search(r"\d", combined):
        score += 15
    if re.search(r"[$€]|usd|eur\b", combined):
        score += 15
    return min(90, score)


def build_hardcoded_result(session, candidate_id: int, cfg) -> dict:
    """Résultat au même format que l'IA (global_score/subscores/suspicion/...),
    calculé entièrement en code. Utilisé quand ai.enabled=false dans
    config.yaml — remplacement temporaire du scoring IA, 0 token."""
    chatting = score_chatting_hardcoded(session, candidate_id, cfg)
    advanced = score_advanced_hardcoded(session, candidate_id, cfg)
    experience = score_experience_hardcoded(session, candidate_id, cfg)

    communication = round((chatting["score"] + advanced["score"]) / 2)

    suspicion = "faible"
    reasons = []
    if chatting["flag"] or advanced["flag"]:
        suspicion = "eleve"
        reasons.append(f"mot-clé interdit détecté : {chatting['flag'] or advanced['flag']}")
    elif chatting["pasted"]:
        suspicion = "moyen"
        reasons.append("réponse tapée anormalement vite (collage suspecté)")

    global_score = round(0.6 * chatting["score"] + 0.2 * advanced["score"] + 0.2 * experience)
    recommendation = "pre_accept" if global_score >= 70 else ("refuse" if global_score < 55 else "manual_review")

    return {
        "global_score": global_score,
        "subscores": {
            "chatting": chatting["score"],
            "experience": experience,
            "communication": communication,
        },
        "suspicion": suspicion,
        "suspicion_reason": " ; ".join(reasons) or "scoring codé en dur (IA désactivée)",
        "recommendation": recommendation,
    }
