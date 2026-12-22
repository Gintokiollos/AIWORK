"""Pluggable embedding adapter with cosine similarity and graceful fallback to FTS5."""

from __future__ import annotations

import math
from typing import List, Optional

from core.config import AppConfig


def cosine_similarity(a: List[float], b: List[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na == 0.0 or nb == 0.0:
        return 0.0
    return dot / (na * nb)


class EmbeddingAdapter:
    """OpenAI-compatible embedding adapter; returns None when not configured."""

    def __init__(self, config: AppConfig) -> None:
        self.config = config
        self._client = None

    @property
    def is_available(self) -> bool:
        return self.config.is_live_embedding

    def _get_client(self):
        if self._client is None:
            from openai import OpenAI

            base_url = self.config.embedding_base_url or self.config.llm_base_url
            api_key = self.config.embedding_api_key or self.config.llm_api_key
            self._client = OpenAI(
                base_url=self.config.normalized_base_url(base_url),
                api_key=api_key,
                timeout=self.config.llm_timeout_seconds,
            )
        return self._client

    def embed_texts(self, texts: List[str]) -> Optional[List[List[float]]]:
        if not self.is_available or not texts:
            return None
        try:
            client = self._get_client()
            resp = client.embeddings.create(
                model=self.config.embedding_model_name,
                input=texts,
            )
            return [item.embedding for item in resp.data]
        except Exception:
            # Gracefully degrade to FTS5 keyword retrieval
            return None
