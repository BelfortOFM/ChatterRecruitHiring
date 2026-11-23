import json
from datetime import datetime, timezone

import requests

from .logging_setup import get_logger

logger = get_logger("ai")

ANTHROPIC_API_URL = "https://api.anthropic.com/v1/messages"
ANTHROPIC_VERSION = "2023-06-01"
DEEPSEEK_API_URL = "https://api.deepseek.com/chat/completions"


def call_ai(cfg, payload_text: str, static_context: str = "") -> dict:
    """Dispatche vers le provider configuré (ai.provider dans config.yaml).
    Permet de rebasculer Claude <-> DeepSeek par simple changement de config."""
    provider = cfg.get("ai", "provider", default="deepseek")
    if provider == "claude":
        return call_claude(cfg, payload_text, static_context=static_context)
    return call_deepseek(cfg, payload_text, static_context=static_context)


def _is_peak_hour(cfg) -> bool:
    windows = cfg.get("ai", "pricing", "deepseek", "peak_hours_utc", default=[])
    hour = datetime.now(timezone.utc).hour
    weekday = datetime.now(timezone.utc).weekday()  # 0=lundi .. 6=dimanche
    if weekday >= 5:  # week-end : toujours heures creuses chez DeepSeek
        return False
    return any(start <= hour < end for start, end in windows)


def _estimate_cost_deepseek(cfg, cache_hit_tokens: int, cache_miss_tokens: int, completion_tokens: int) -> float:
    pricing = cfg.get("ai", "pricing", "deepseek", default={})
    peak = _is_peak_hour(cfg)
    hit_price = pricing.get("cache_hit_per_1m_peak" if peak else "cache_hit_per_1m_offpeak", 0.006 if peak else 0.003)
    miss_price = pricing.get("cache_miss_per_1m_peak" if peak else "cache_miss_per_1m_offpeak", 0.3 if peak else 0.15)
    output_price = pricing.get("output_per_1m_peak" if peak else "output_per_1m_offpeak", 1.2 if peak else 0.6)
    return (
        (cache_hit_tokens / 1_000_000) * hit_price
        + (cache_miss_tokens / 1_000_000) * miss_price
        + (completion_tokens / 1_000_000) * output_price
    )


def _estimate_cost_claude(
    cfg,
    input_tokens: int,
    completion_tokens: int,
    cached_tokens: int = 0,
    cache_write_tokens: int = 0,
) -> float:
    pricing = cfg.get("ai", "pricing", "claude", default={})
    input_price = pricing.get("input_per_1m", 0.10)
    output_price = pricing.get("output_per_1m", 0.50)
    cache_read_price = pricing.get("cache_read_per_1m", 0.01)
    cache_write_price = pricing.get("cache_write_per_1m", 0.20)
    return (
        (input_tokens / 1_000_000) * input_price
        + (cached_tokens / 1_000_000) * cache_read_price
        + (cache_write_tokens / 1_000_000) * cache_write_price
        + (completion_tokens / 1_000_000) * output_price
    )


def call_deepseek(cfg, payload_text: str, static_context: str = "") -> dict:
    """Appelle DeepSeek pour scorer un candidat.

    DeepSeek met en cache automatiquement (context caching côté serveur,
    sans configuration) tout préfixe de prompt identique entre deux appels.
    Le system prompt (référentiel + barème, IDENTIQUE pour tous les
    candidats) sert de préfixe fixe : à partir du 2e appel il est facturé au
    tarif "cache hit" (~50x moins cher que le tarif plein). Seul le message
    user (réponses propres au candidat) change à chaque appel.
    """
    api_key = cfg.env("DEEPSEEK_API_KEY")
    if not api_key:
        raise RuntimeError("DEEPSEEK_API_KEY manquante dans .env")

    system_text = cfg.get("ai", "system_prompt", default="")
    if static_context:
        system_text = f"{system_text}\n\n{static_context}"

    body = {
        "model": cfg.get("ai", "model", default="deepseek-chat"),
        "messages": [
            {"role": "system", "content": system_text},
            {"role": "user", "content": payload_text},
        ],
        "temperature": cfg.get("ai", "temperature", default=0.2),
        "max_tokens": cfg.get("ai", "max_tokens", default=800),
    }
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    response = requests.post(DEEPSEEK_API_URL, json=body, headers=headers, timeout=120)
    response.raise_for_status()
    data = response.json()

    content = data["choices"][0]["message"]["content"]
    usage = data.get("usage", {})
    completion_tokens = usage.get("completion_tokens", 0)
    details = usage.get("prompt_tokens_details", {}) or {}
    cache_hit_tokens = details.get("cached_tokens", usage.get("prompt_cache_hit_tokens", 0))
    cache_miss_tokens = usage.get("prompt_cache_miss_tokens", usage.get("prompt_tokens", 0) - cache_hit_tokens)

    return {
        "content": content,
        "prompt_tokens": cache_hit_tokens + cache_miss_tokens,
        "completion_tokens": completion_tokens,
        "cached_tokens": cache_hit_tokens,
        "cost": _estimate_cost_deepseek(cfg, cache_hit_tokens, cache_miss_tokens, completion_tokens),
    }


def call_claude(cfg, payload_text: str, static_context: str = "") -> dict:
    """Appelle Claude (Anthropic) pour scorer un candidat.

    Le system prompt (référentiel + barème, identique pour tous les
    candidats) est marqué cache_control : Anthropic le facture en plein
    tarif une seule fois puis au tarif "cache read" (~10x moins cher) pour
    tous les candidats suivants tant que le cache est chaud. Seul
    payload_text (les réponses propres au candidat) est facturé plein pot.
    """
    api_key = cfg.env("ANTHROPIC_API_KEY")
    if not api_key:
        raise RuntimeError("ANTHROPIC_API_KEY manquante dans .env")

    system_text = cfg.get("ai", "system_prompt", default="")
    if static_context:
        system_text = f"{system_text}\n\n{static_context}"

    cache_ttl = cfg.get("ai", "cache_control_ttl", default="1h")
    system = [
        {
            "type": "text",
            "text": system_text,
            "cache_control": {"type": "ephemeral", "ttl": cache_ttl},
        }
    ]

    body = {
        "model": cfg.get("ai", "model", default="claude-haiku-5-5"),
        "system": system,
        "messages": [{"role": "user", "content": payload_text}],
        "temperature": cfg.get("ai", "temperature", default=0.2),
        "max_tokens": cfg.get("ai", "max_tokens", default=800),
    }
    headers = {
        "x-api-key": api_key,
        "anthropic-version": ANTHROPIC_VERSION,
        "content-type": "application/json",
    }
    response = requests.post(ANTHROPIC_API_URL, json=body, headers=headers, timeout=120)
    response.raise_for_status()
    data = response.json()

    content = "".join(
        block.get("text", "") for block in data.get("content", []) if block.get("type") == "text"
    )
    usage = data.get("usage", {})
    input_tokens = usage.get("input_tokens", 0)
    completion_tokens = usage.get("output_tokens", 0)
    cached_tokens = usage.get("cache_read_input_tokens", 0)
    cache_write_tokens = usage.get("cache_creation_input_tokens", 0)

    return {
        "content": content,
        "prompt_tokens": input_tokens + cached_tokens + cache_write_tokens,
        "completion_tokens": completion_tokens,
        "cached_tokens": cached_tokens,
        "cost": _estimate_cost_claude(cfg, input_tokens, completion_tokens, cached_tokens, cache_write_tokens),
    }


def explain_mismatch(cfg, expected_text: str, candidate_text: str) -> str:
    """Appel DeepSeek ultra minimal (1 phrase, max_tokens=60) utilisé quand un
    candidat écrit un message qui ne correspond pas à ce qui est attendu
    (bouton/pièce jointe attendu, ou message hors-sujet). Système séparé du
    scoring : prompt statique, mis en cache côté DeepSeek dès le 2e appel ->
    coût quasi nul (~0.00001 $ par appel une fois le cache chaud). N'importe
    quelle erreur réseau/API renvoie "" (silencieux) : le candidat reçoit
    quand même la question/les boutons réels via _pending_action, l'IA n'est
    qu'un bonus explicatif, jamais un point de blocage."""
    if cfg.get("ai", "provider", default="deepseek") != "deepseek":
        return ""
    api_key = cfg.env("DEEPSEEK_API_KEY")
    if not api_key:
        return ""

    system_text = cfg.get("ai", "mismatch_system_prompt", default="")
    body = {
        "model": cfg.get("ai", "model", default="deepseek-chat"),
        "messages": [
            {"role": "system", "content": system_text},
            {"role": "user", "content": f"Attendu de lui: {expected_text}\n\nIl a écrit: {candidate_text}"},
        ],
        "temperature": 0.3,
        "max_tokens": 60,
    }
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    try:
        response = requests.post(DEEPSEEK_API_URL, json=body, headers=headers, timeout=15)
        response.raise_for_status()
        data = response.json()
        content = data["choices"][0]["message"]["content"].strip()
        usage = data.get("usage", {})
        logger.info(
            "mismatch_explain",
            extra={"extra_fields": {
                "prompt_tokens": usage.get("prompt_tokens", 0),
                "completion_tokens": usage.get("completion_tokens", 0),
            }},
        )
        return content
    except Exception as exc:  # noqa: BLE001
        logger.warning("mismatch_explain_failed", extra={"extra_fields": {"err": str(exc)}})
        return ""


def summarize_availability(cfg, availability_text: str) -> str:
    """Appel DeepSeek ultra minimal (max_tokens=20) qui condense la
    disponibilité déclarée par le candidat (réponse libre à la question
    "availability") en un court slug utilisable dans le nom du salon Discord
    (voir discord_bot._rename_candidate_channel). Prompt statique -> mis en
    cache côté DeepSeek, coût quasi nul. N'importe quelle erreur ou réponse
    vide renvoie "na" (silencieux) : le renommage est cosmétique, jamais un
    point de blocage pour le candidat."""
    if not availability_text or not availability_text.strip():
        return "na"
    if cfg.get("ai", "provider", default="deepseek") != "deepseek":
        return "na"
    api_key = cfg.env("DEEPSEEK_API_KEY")
    if not api_key:
        return "na"

    system_text = cfg.get("ai", "availability_system_prompt", default="")
    body = {
        "model": cfg.get("ai", "model", default="deepseek-chat"),
        "messages": [
            {"role": "system", "content": system_text},
            {"role": "user", "content": availability_text.strip()[:300]},
        ],
        "temperature": 0.1,
        "max_tokens": 20,
    }
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    try:
        response = requests.post(DEEPSEEK_API_URL, json=body, headers=headers, timeout=15)
        response.raise_for_status()
        data = response.json()
        content = data["choices"][0]["message"]["content"].strip()
        usage = data.get("usage", {})
        logger.info(
            "availability_summarized",
            extra={"extra_fields": {
                "prompt_tokens": usage.get("prompt_tokens", 0),
                "completion_tokens": usage.get("completion_tokens", 0),
            }},
        )
        return content or "na"
    except Exception as exc:  # noqa: BLE001
        logger.warning("availability_summarize_failed", extra={"extra_fields": {"err": str(exc)}})
        return "na"


def parse_score(content: str) -> dict:
    text = content.strip()
    if text.startswith("```"):
        text = text.strip("`")
        if text.startswith("json"):
            text = text[4:]
    start = text.find("{")
    end = text.rfind("}")
    if start == -1 or end == -1 or end < start:
        raise ValueError("Aucun objet JSON trouvé dans la réponse")
    return json.loads(text[start : end + 1])


def normalize_score(parsed: dict) -> dict:
    global_score = int(parsed.get("global_score", 0))
    global_score = max(0, min(100, global_score))
    subscores = parsed.get("subscores", {})
    if not isinstance(subscores, dict):
        subscores = {}
    suspicion = str(parsed.get("suspicion", "moyen")).lower()
    if suspicion not in {"faible", "moyen", "eleve"}:
        suspicion = "moyen"
    recommendation = parsed.get("recommendation", "manual_review")
    return {
        "global_score": global_score,
        "subscores": subscores,
        "suspicion": suspicion,
        "suspicion_reason": parsed.get("suspicion_reason", ""),
        "recommendation": recommendation,
    }
