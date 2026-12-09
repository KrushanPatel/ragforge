"""Shared fixtures: a fake embedder and a temp copy of the fixture corpus."""

import hashlib
import math
import re
import shutil
from pathlib import Path

import pytest

import ragforge

CORPUS = Path(__file__).parent.parent / "fixtures" / "corpus"


class FakeEmbedder:
    """Hashed bag of words: no torch, no download, and predictable nearest neighbours."""

    model_name = "fake/bag-of-words"
    dim = 1024

    def _vec(self, text: str) -> list[float]:
        v = [0.0] * self.dim
        for word in re.findall(r"[a-z]+", text.lower()):
            v[int(hashlib.md5(word.encode()).hexdigest(), 16) % self.dim] += 1.0
        norm = math.sqrt(sum(x * x for x in v)) or 1.0
        return [x / norm for x in v]

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [self._vec(t) for t in texts]

    def embed_query(self, text: str) -> list[float]:
        return self._vec(text)


@pytest.fixture
def docs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A writable copy of the corpus, with the index in tmp_path and the fake embedder."""
    docs = tmp_path / "docs"
    shutil.copytree(CORPUS, docs)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("RAGFORGE_INDEX_DIR", str(tmp_path / ".ragforge"))
    for name in ("BASE_URL", "MODEL", "API_KEY"):  # answers stay off unless a test sets them
        monkeypatch.delenv(f"RAGFORGE_LLM_{name}", raising=False)
    monkeypatch.setattr(ragforge, "make_embedder", lambda settings: FakeEmbedder())
    return docs
