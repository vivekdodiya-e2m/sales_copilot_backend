from __future__ import annotations

import hashlib
import logging
import math
import re
from collections.abc import Sequence

import httpx

from app.config import get_settings

logger = logging.getLogger(__name__)

# Lightweight B2B CRM semantic clusters so local 384-dim vectors capture conceptual queries
# (e.g. "rebrand" <-> "brand creative", "contract" <-> "msa redlines legal", "sso" <-> "security")
SEMANTIC_CLUSTERS: dict[str, tuple[str, ...]] = {
    "legal_contract": (
        "msa",
        "dpa",
        "redline",
        "redlines",
        "legal",
        "contract",
        "procurement",
        "order",
        "signature",
        "agreement",
        "compliance",
    ),
    "security_auth": (
        "sso",
        "security",
        "token",
        "bearer",
        "auth",
        "rotation",
        "mcp",
        "claude",
        "retention",
        "privacy",
    ),
    "pricing_budget": (
        "pricing",
        "budget",
        "seat",
        "seats",
        "annual",
        "quarterly",
        "invoice",
        "tier",
        "discount",
        "proposal",
        "quote",
        "retainer",
    ),
    "creative_brand": (
        "brand",
        "rebrand",
        "creative",
        "design",
        "ux",
        "ui",
        "studio",
        "packaging",
        "identity",
        "video",
        "motion",
    ),
    "growth_media": (
        "performance",
        "paid",
        "media",
        "seo",
        "content",
        "demand",
        "growth",
        "dtc",
        "ecommerce",
        "retention",
        "lifecycle",
        "pr",
    ),
    "onboarding_delivery": (
        "onboarding",
        "kickoff",
        "rollout",
        "migration",
        "csv",
        "walkthrough",
        "demo",
        "sandbox",
        "training",
        "implementation",
    ),
}

WORD_RE = re.compile(r"[a-z0-9]+")

STOPWORDS = frozenset(
    {
        "the",
        "and",
        "for",
        "with",
        "that",
        "this",
        "from",
        "they",
        "their",
        "them",
        "have",
        "has",
        "had",
        "are",
        "was",
        "were",
        "will",
        "would",
        "can",
        "could",
        "into",
        "about",
        "also",
        "more",
        "before",
        "after",
        "once",
        "when",
        "our",
        "your",
        "you",
        "all",
        "not",
        "but",
        "out",
        "over",
        "per",
        "who",
        "how",
        "asked",
        "call",
        "team",
    }
)


def _hash_feature(feature: str, dim: int) -> tuple[int, float]:
    digest = hashlib.blake2b(feature.encode("utf-8"), digest_size=8).digest()
    raw = int.from_bytes(digest, "little")
    idx = raw % dim
    sign = 1.0 if ((raw >> 17) & 1) == 0 else -1.0
    return idx, sign


def compute_local_embedding(text: str, dim: int = 384) -> list[float]:
    """Deterministic L2-normalized 384-dim semantic/lexical embedding for pgvector."""
    vec = [0.0] * dim
    cleaned = (text or "").lower().strip()
    if not cleaned:
        return vec

    raw_tokens = WORD_RE.findall(cleaned)
    tokens = [t for t in raw_tokens if len(t) >= 2 and t not in STOPWORDS] or raw_tokens
    if not tokens:
        return vec

    # Unigram word features
    for token in tokens:
        idx, sign = _hash_feature(f"w:{token}", dim)
        vec[idx] += sign * 1.6

        # Character 3-grams for fuzzy spelling / agency name similarity
        if len(token) >= 4:
            padded = f"^{token}$"
            for i in range(len(padded) - 2):
                g_idx, g_sign = _hash_feature(f"c:{padded[i : i + 3]}", dim)
                vec[g_idx] += g_sign * 0.18

    # Word bigrams
    for i in range(len(tokens) - 1):
        b_idx, b_sign = _hash_feature(f"b:{tokens[i]}_{tokens[i + 1]}", dim)
        vec[b_idx] += b_sign * 0.7

    # Domain semantic concepts (prefix-aware so "redlined" matches "redline")
    for cluster_name, keywords in SEMANTIC_CLUSTERS.items():
        hits = sum(
            1
            for tok in set(tokens)
            if tok in keywords or any(len(kw) >= 4 and tok.startswith(kw) for kw in keywords)
        )
        if hits:
            c_idx, c_sign = _hash_feature(f"concept:{cluster_name}", dim)
            vec[c_idx] += c_sign * (3.2 * math.log1p(hits))

    norm = math.sqrt(sum(v * v for v in vec))
    if norm <= 1e-12:
        return vec
    return [round(v / norm, 6) for v in vec]


def generate_embedding(text: str) -> list[float]:
    """
    Generate a 384-dim embedding for pgvector storage and cosine similarity search.
    Uses external OpenAI-compatible embeddings API if EMBEDDING_API_KEY is configured;
    falls back cleanly to deterministic local 384-dim vectorization on timeout or missing key.
    """
    settings = get_settings()
    dim = settings.embedding_dim
    cleaned = (text or "").strip()
    if not cleaned:
        return [0.0] * dim

    if settings.embedding_api_key:
        try:
            url = f"{settings.embedding_api_base_url.rstrip('/')}/embeddings"
            with httpx.Client(timeout=8.0) as client:
                resp = client.post(
                    url,
                    headers={"Authorization": f"Bearer {settings.embedding_api_key}"},
                    json={
                        "model": settings.embedding_model,
                        "input": cleaned[:4000],
                        "dimensions": dim,
                    },
                )
                resp.raise_for_status()
                data = resp.json()
                embedding = data["data"][0]["embedding"]
                if isinstance(embedding, list) and len(embedding) == dim:
                    return [float(x) for x in embedding]
        except Exception as exc:
            logger.warning("External embedding call failed, using local vectorizer: %s", exc)

    return compute_local_embedding(cleaned, dim=dim)


def cosine_similarity(a: Sequence[float] | None, b: Sequence[float] | None) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b, strict=False))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na <= 1e-12 or nb <= 1e-12:
        return 0.0
    return float(dot / (na * nb))


def build_deal_embedding_text(
    *,
    agency_name: str,
    vertical: str,
    location: str,
    summary: str,
    contact_names: Sequence[str] = (),
) -> str:
    parts = [agency_name, vertical, location, summary, " ".join(contact_names)]
    return " | ".join(p.strip() for p in parts if p and p.strip())
