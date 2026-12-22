"""Local CPU embedder via the optional ``fastembed`` extra (no text leaves
the host)."""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING

from src.orchestra.hub.config import ConfigError


class FastEmbedEmbedder:
    def __init__(self, model: str, dim: int) -> None:
        try:
            from fastembed import TextEmbedding
        except ImportError as exc:
            raise ConfigError(
                "fastembed not installed: pip install -e .[embed]"
            ) from exc
        self._model = TextEmbedding(model_name=model)
        self._dim = dim

    @property
    def dim(self) -> int:
        return self._dim

    def embed(self, texts: Sequence[str]) -> list[tuple[float, ...]]:
        out: list[tuple[float, ...]] = []
        for raw in self._model.embed(list(texts)):
            vector = tuple(float(x) for x in raw)
            if len(vector) != self._dim:
                raise ValueError(f"embedding length {len(vector)} != dim {self._dim}")
            out.append(vector)
        return out


if TYPE_CHECKING:
    from src.orchestra.core.memory import Embedder

    def _conforms() -> Embedder:
        return FastEmbedEmbedder("", 0)
