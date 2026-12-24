"""Text embeddings computed on this machine. Only the worker loads the model."""

from __future__ import annotations

import asyncio
from functools import cached_property
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from fastembed import TextEmbedding

MODEL = "BAAI/bge-small-en-v1.5"
DIMENSIONS = 384
BATCH = 32


class LocalEmbedder:
    def __init__(self, cache_dir: str | None = None):
        self._cache_dir = cache_dir
        # The model already uses every core. The lock is fair and held for one batch at a time, so a
        # customer with thousands of texts does not make the others wait.
        self._lock = asyncio.Lock()

    @cached_property
    def _model(self) -> TextEmbedding:
        from fastembed import TextEmbedding  # Large, so the API processes never load it.

        return TextEmbedding(MODEL, cache_dir=self._cache_dir)

    async def embed(self, texts: list[str]) -> list[list[float]]:
        vectors: list[list[float]] = []
        for start in range(0, len(texts), BATCH):
            async with self._lock:
                vectors += await asyncio.to_thread(self._embed_batch, texts[start : start + BATCH])
        return vectors

    def _embed_batch(self, texts: list[str]) -> list[list[float]]:
        return [vector.tolist() for vector in self._model.embed(texts, batch_size=16)]
