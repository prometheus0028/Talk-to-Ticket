"""Optional semantic/vector embeddings provider for Jira issue matching.

Supports:
- none (default): disabled, zero external calls; BM25 + exact-key matching runs alone.
- azure_openai / openai / openai_compatible: HTTPS embeddings API with pure-Python cosine similarity.
- mock_local: deterministic local hashed character n-gram vectors (offline testing/dev).

Safety invariants:
- Secrets are redacted before leaving the process.
- Provider errors return None gracefully so matching degrades cleanly to BM25 + exact-key.
- Semantic similarity NEVER overrides a contradictory exact Jira key in evidence.
"""

from __future__ import annotations

import hashlib
import math
import re

from openai import AzureOpenAI, OpenAI

from app.core.config import Settings
from app.core.logging import get_logger
from app.integrations.jira.base import JiraIssueDTO
from app.services.llm_extractor import redact_secrets_for_llm

logger = get_logger(__name__)

_LOCAL_DIM = 128
_TOKEN_RE = re.compile(r"[a-z0-9]{2,}")


def cosine_similarity(vec_a: list[float], vec_b: list[float]) -> float:
    """Compute bounded cosine similarity in [0.0, 1.0] without extra numerical dependencies."""
    if not vec_a or not vec_b or len(vec_a) != len(vec_b):
        return 0.0
    dot = sum(a * b for a, b in zip(vec_a, vec_b, strict=False))
    norm_a = math.sqrt(sum(a * a for a in vec_a))
    norm_b = math.sqrt(sum(b * b for b in vec_b))
    if norm_a == 0.0 or norm_b == 0.0:
        return 0.0
    return max(0.0, min(1.0, dot / (norm_a * norm_b)))


def _embed_mock_local(texts: list[str]) -> list[list[float]]:
    """Deterministic lightweight hashed word + 3-gram vectorization for offline tests."""
    vectors: list[list[float]] = []
    for raw in texts:
        vec = [0.0] * _LOCAL_DIM
        tokens = _TOKEN_RE.findall(raw.lower())
        features: list[str] = list(tokens)
        for tok in tokens:
            if len(tok) >= 4:
                for i in range(len(tok) - 2):
                    features.append(f"#{tok[i : i + 3]}")
        for feat in features:
            digest = hashlib.sha256(feat.encode("utf-8")).digest()
            bucket = int.from_bytes(digest[:2], "big") % _LOCAL_DIM
            sign = 1.0 if (digest[2] & 1) == 0 else -1.0
            vec[bucket] += sign
        vectors.append(vec)
    return vectors


def embed_texts(settings: Settings, texts: list[str]) -> list[list[float]] | None:
    """Embed a batch of texts using the configured provider, or return None if unavailable."""
    provider = settings.embeddings_provider
    if provider == "none" or not texts:
        return None

    sanitized = [redact_secrets_for_llm(t)[:2000] for t in texts]
    if provider == "mock_local":
        return _embed_mock_local(sanitized)

    try:
        if provider == "azure_openai":
            deployment = settings.azure_openai_embeddings_deployment.strip()
            if not (settings.azure_openai_endpoint.strip() and settings.azure_openai_api_key.strip() and deployment):
                return None
            azure_client = AzureOpenAI(
                azure_endpoint=settings.azure_openai_endpoint.strip(),
                api_key=settings.azure_openai_api_key.strip(),
                api_version=settings.azure_openai_api_version,
                timeout=15.0,
            )
            resp = azure_client.embeddings.create(model=deployment, input=sanitized)
            return [list(item.embedding) for item in resp.data]

        if provider == "openai":
            api_key = (settings.embeddings_api_key or settings.openai_api_key).strip()
            if not api_key:
                return None
            oa_client = OpenAI(api_key=api_key, timeout=15.0)
            resp = oa_client.embeddings.create(model=settings.embeddings_model.strip(), input=sanitized)
            return [list(item.embedding) for item in resp.data]

        if provider == "openai_compatible":
            base_url = (settings.embeddings_base_url or settings.llm_base_url).strip()
            api_key = (settings.embeddings_api_key or settings.llm_api_key).strip()
            if not (base_url and api_key and settings.embeddings_model.strip()):
                return None
            compat_client = OpenAI(base_url=base_url, api_key=api_key, timeout=15.0)
            resp = compat_client.embeddings.create(model=settings.embeddings_model.strip(), input=sanitized)
            return [list(item.embedding) for item in resp.data]
    except Exception as exc:
        logger.warning("embeddings_provider_error", provider=provider, error_type=type(exc).__name__)
        return None
    return None


def compute_semantic_scores(
    settings: Settings,
    *,
    query_text: str,
    issues: list[JiraIssueDTO],
    issue_vectors: list[list[float]] | None = None,
) -> dict[str, float] | None:
    """Return {ISSUE_KEY: similarity_0_to_1} or None when embeddings are disabled/unavailable."""
    if settings.embeddings_provider == "none" or not query_text.strip() or not issues:
        return None

    if issue_vectors is None:
        docs = [
            f"{i.summary} {i.description[:500]} {' '.join(i.labels)} {' '.join(i.components)}"
            for i in issues
        ]
        batch = embed_texts(settings, [query_text, *docs])
        if batch is None or len(batch) != len(issues) + 1:
            return None
        query_vec, doc_vecs = batch[0], batch[1:]
    else:
        q_batch = embed_texts(settings, [query_text])
        if q_batch is None or len(q_batch) != 1 or len(issue_vectors) != len(issues):
            return None
        query_vec, doc_vecs = q_batch[0], issue_vectors

    return {
        issue.issue_key.upper(): round(cosine_similarity(query_vec, d_vec), 4)
        for issue, d_vec in zip(issues, doc_vecs, strict=False)
    }
