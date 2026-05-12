"""Privacy tier classification — protect chronicle data by sensitivity level.

Tiers: 0=public, 1=personal, 2=sensitive, 3=sovereign.
"""

import json
import re

from core.db import get_connection, load_env

# --- Heuristic patterns (fast, deterministic, no API cost) ---

# Sovereign (3): credentials, infrastructure, weaponisable
_SOVEREIGN_PATTERNS = [
    r"(?i)\b(?:api[_\s-]?key|secret[_\s-]?key|access[_\s-]?token)\b",
    r"(?i)\bsk-(?:ant-|proj-|or-)\w+",
    r"(?i)\b(?:password|passwd|passphrase)\b.*(?:is|=|:)",
    r"(?i)\bssh[_\s-]?(?:key|access|login)\b",
    r"(?i)(?:~\/\.ssh\/|id_(?:rsa|ed25519|ecdsa))",
    r"\b\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3}\b",
    r"(?i)(?:\/home\/\w+\/|\/etc\/|\/var\/)\S+\.(?:env|key|pem|conf)",
    r"(?i)\b(?:root|sudo)\s+(?:password|access|login)\b",
]

# Sensitive (2): medical, financial, emotional vulnerability
_SENSITIVE_PATTERNS = [
    r"(?i)\b(?:diagnos(?:ed|is)|medication|prescription|symptom|chronic|therapy|therapist)\b",
    r"(?i)\b(?:anxiety|depress(?:ed|ion)|trauma|grief|suicidal|self-harm)\b",
    r"(?i)\b(?:salary|income|debt|mortgage|bank\s*account|credit\s*card)\b",
    r"(?i)\b(?:pension|savings|financial|net\s*worth)\b.*\b(?:\d+|euros?|dollars?|\$|€)\b",
    r"(?i)\b(?:divorce|custody|affair|estranged|abuse|domestic)\b",
    r"(?i)\b(?:struggles?\s+with|feels?\s+isolated|emotionally?\s+vulnerab)\b",
]


def _heuristic_classify(text: str) -> int | None:
    """Classify text by privacy tier using pattern matching.

    Returns tier (0-3) if a pattern matches, or None if uncertain
    (caller should use Haiku for classification).
    """
    for pattern in _SOVEREIGN_PATTERNS:
        if re.search(pattern, text):
            return 3

    for pattern in _SENSITIVE_PATTERNS:
        if re.search(pattern, text):
            return 2

    return None


import os

from core.contradictions import _get_anthropic_api_key, _parse_llm_json

# --- Entity type to (table, text_column) mapping ---

_ENTITY_MAP = {
    "segment": ("memory.segments", "segment_text"),
    "observation": ("identity.observations", "body"),
    "relationship": ("identity.relationships", "body"),
    "journal": ("memory.journal", "body"),
}

# --- Haiku classification prompt ---

CLASSIFICATION_PROMPT = (
    "You are a privacy classifier for a personal memory system.\n"
    "Classify the following text into exactly one privacy tier:\n\n"
    "0 = public: safe to share openly (preferences, general facts, technical opinions)\n"
    "1 = personal: not secret but not for strangers (daily habits, routines, mild opinions)\n"
    "2 = sensitive: medical, financial, emotional vulnerability, relationship details\n"
    "3 = sovereign: credentials, infrastructure secrets, passwords, API keys, server paths\n\n"
    'Text: "{body}"\n\n'
    "Respond with ONLY this JSON (no markdown, no explanation outside the JSON):\n"
    '{{"privacy_tier": N, "reasoning": "one sentence explanation"}}'
)


def _haiku_classify(config: dict, text: str) -> dict:
    """Classify text privacy tier using Haiku via pgai.

    Returns {"privacy_tier": int, "reasoning": str}.
    """
    model = config["privacy"]["classification_model"]
    truncated = text[:2000]
    prompt = CLASSIFICATION_PROMPT.format(body=truncated)

    conn = get_connection(config)
    cur = conn.cursor()

    try:
        api_key = _get_anthropic_api_key(config)
        cur.execute("SET LOCAL ai.anthropic_api_key = %s", (api_key,))
        cur.execute("""
            SELECT ai.anthropic_generate(
                %s,
                jsonb_build_array(
                    jsonb_build_object('role', 'user', 'content', %s)
                ),
                max_tokens => 200,
                temperature => 0.0
            ) -> 'content' -> 0 ->> 'text' AS response
        """, (model, prompt))

        row = cur.fetchone()
        if not row or not row[0]:
            default_tier = config["privacy"].get("default_tier", 1)
            return {
                "privacy_tier": default_tier,
                "reasoning": "empty LLM response, using default tier",
            }

        parsed = _parse_llm_json(row[0])
        return {
            "privacy_tier": int(parsed["privacy_tier"]),
            "reasoning": str(parsed["reasoning"]),
        }
    finally:
        cur.close()
        conn.close()


def _store_tier(config: dict, entity_type: str, entity_id: int, tier: int) -> None:
    """Store a privacy tier value on the given entity."""
    table, _ = _ENTITY_MAP[entity_type]
    conn = get_connection(config)
    cur = conn.cursor()

    try:
        cur.execute(
            f"UPDATE {table} SET privacy_tier = %s WHERE id = %s",
            (tier, entity_id),
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()
        conn.close()


def classify_entity(config: dict, entity_type: str, entity_id: int) -> dict | None:
    """Classify a single entity by privacy tier.

    Tries heuristic first, falls back to Haiku via pgai.
    Returns {"privacy_tier": int, "reasoning": str, "method": str} or None
    if the entity doesn't exist.
    """
    if entity_type not in _ENTITY_MAP:
        raise ValueError(
            f"Unknown entity type: {entity_type}. "
            f"Must be one of {list(_ENTITY_MAP.keys())}"
        )

    table, text_col = _ENTITY_MAP[entity_type]
    conn = get_connection(config)
    cur = conn.cursor()

    try:
        cur.execute(f"SELECT {text_col} FROM {table} WHERE id = %s", (entity_id,))
        row = cur.fetchone()
    finally:
        cur.close()
        conn.close()

    if not row:
        return None

    text = row[0] or ""

    # Try fast heuristic first
    heuristic_tier = _heuristic_classify(text)
    if heuristic_tier is not None:
        _store_tier(config, entity_type, entity_id, heuristic_tier)
        return {
            "privacy_tier": heuristic_tier,
            "reasoning": "heuristic match",
            "method": "heuristic",
        }

    # Fall back to Haiku
    result = _haiku_classify(config, text)
    _store_tier(config, entity_type, entity_id, result["privacy_tier"])
    return {
        "privacy_tier": result["privacy_tier"],
        "reasoning": result["reasoning"],
        "method": "haiku",
    }


def batch_classify(config: dict, entity_type: str, limit: int = 100) -> dict:
    """Classify unclassified entities (those still at default tier 1).

    Processes up to `limit` entities. Returns counts.
    """
    if entity_type not in _ENTITY_MAP:
        raise ValueError(f"Unknown entity type: {entity_type}")

    table, text_col = _ENTITY_MAP[entity_type]
    default_tier = config.get("privacy", {}).get("default_tier", 1)

    conn = get_connection(config)
    cur = conn.cursor()
    try:
        cur.execute(
            f"SELECT id FROM {table} WHERE privacy_tier = %s ORDER BY id LIMIT %s",
            (default_tier, limit),
        )
        ids = [r[0] for r in cur.fetchall()]
    finally:
        cur.close()
        conn.close()

    classified = 0
    skipped = 0
    for entity_id in ids:
        try:
            result = classify_entity(config, entity_type, entity_id)
            if result:
                classified += 1
            else:
                skipped += 1
        except Exception:
            skipped += 1

    return {"classified": classified, "skipped": skipped, "total": len(ids)}


def reclassify_entity(
    config: dict, entity_type: str, entity_id: int, tier: int, reason: str
) -> dict:
    """Manually override an entity's privacy tier (EI decision)."""
    if tier not in (0, 1, 2, 3):
        raise ValueError(f"Invalid tier: {tier}")
    if entity_type not in _ENTITY_MAP:
        raise ValueError(f"Unknown entity type: {entity_type}")

    _store_tier(config, entity_type, entity_id, tier)
    return {"privacy_tier": tier, "reasoning": reason, "method": "manual"}


def privacy_overview(config: dict) -> dict:
    """Return privacy tier distribution across all entity types."""
    conn = get_connection(config)
    cur = conn.cursor()
    result = {}

    try:
        for entity_type, (table, _) in _ENTITY_MAP.items():
            cur.execute(f"""
                SELECT privacy_tier, COUNT(*)
                FROM {table}
                GROUP BY privacy_tier
                ORDER BY privacy_tier
            """)
            tiers = {r[0]: r[1] for r in cur.fetchall()}
            total = sum(tiers.values())
            result[f"{entity_type}s"] = {
                "total": total,
                "public": tiers.get(0, 0),
                "personal": tiers.get(1, 0),
                "sensitive": tiers.get(2, 0),
                "sovereign": tiers.get(3, 0),
            }
        return result
    finally:
        cur.close()
        conn.close()
