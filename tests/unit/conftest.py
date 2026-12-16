"""Shared fixtures: a fake embedder and a temp copy of the fixture corpus."""

import hashlib
import math
import os
import re
import shutil
from pathlib import Path

import pytest

import ragforge

CORPUS = Path(__file__).parent.parent / "fixtures" / "corpus"


class FakeEmbedder:
    """Hashed bag of words: no torch, no download, and predictable nearest neighbours."""

    model_name = "fake/bag-of-words"
    model_version = "fake-v1"
    dim = 1024
    max_tokens = 512

    def count_tokens(self, text: str) -> int:
        return len(text.split())  # a token is a whitespace-separated word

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
def clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Only defaults and what a test sets: no RAG_ENV or RAGFORGE_* from the developer's
    shell (so LLM answers stay off unless a test turns them on)."""
    for name in list(os.environ):
        if name == "RAG_ENV" or name.startswith("RAGFORGE_"):
            monkeypatch.delenv(name)


@pytest.fixture
def docs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, clean_env: None) -> Path:
    """A writable copy of the corpus, with the index in tmp_path and the fake embedder."""
    docs = tmp_path / "docs"
    shutil.copytree(CORPUS, docs)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("RAGFORGE_INDEX_DIR", str(tmp_path / ".ragforge"))
    monkeypatch.setattr(ragforge, "make_embedder", lambda settings: FakeEmbedder())
    return docs
