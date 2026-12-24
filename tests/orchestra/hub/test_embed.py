"""FastEmbedEmbedder: the local CPU embedder (optional `fastembed` extra)."""

from __future__ import annotations

import sys

import pytest

from src.orchestra.hub.config import ConfigError

MODEL = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"


def test_missing_fastembed_raises_config_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from src.orchestra.adapters.embed import FastEmbedEmbedder

    monkeypatch.setitem(sys.modules, "fastembed", None)  # import -> ImportError
    with pytest.raises(ConfigError, match=r"pip install -e \.\[embed\]"):
        FastEmbedEmbedder(MODEL, 384)


def test_embeds_turkish_text_with_dim_384() -> None:
    pytest.importorskip("fastembed")
    from src.orchestra.adapters.embed import FastEmbedEmbedder

    emb = FastEmbedEmbedder(MODEL, 384)
    vectors = emb.embed(["Hasta kaydı güncellendi: ğüşıöçĞÜŞİÖÇ", "randevu"])
    assert emb.dim == 384
    assert len(vectors) == 2
    assert all(len(v) == 384 for v in vectors)
    assert all(isinstance(x, float) for x in vectors[0])
