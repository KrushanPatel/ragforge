"""An embedding model's own config can't make ragforge download and run a Hub kernel.

The models are tiny random ones built on disk, so nothing is downloaded. The kernel loader
is replaced with a recorder, so a regression fails the test without running anything.
"""

import json
from pathlib import Path
from typing import Any

import pytest

from ragforge.embeddings import sentence_transformers as embedder_module
from ragforge.embeddings.sentence_transformers import SentenceTransformerEmbedder

HOSTILE_KERNEL = "someone/attention-kernel"


@pytest.fixture
def tiny_model(tmp_path: Path) -> Path:
    from sentence_transformers import SentenceTransformer
    from transformers import BertConfig, BertModel, BertTokenizer

    vocab = tmp_path / "vocab.txt"
    vocab.write_text("\n".join(["[PAD]", "[UNK]", "[CLS]", "[SEP]", "[MASK]", "hello"]))
    source = tmp_path / "bert"
    config = BertConfig(
        vocab_size=6,
        hidden_size=8,
        num_hidden_layers=1,
        num_attention_heads=1,
        intermediate_size=8,
        max_position_embeddings=16,
    )
    BertModel(config).save_pretrained(source)
    BertTokenizer(vocab=str(vocab)).save_pretrained(source)
    model = tmp_path / "model"
    SentenceTransformer(str(source), device="cpu").save(str(model), create_model_card=False)
    return model


@pytest.mark.parametrize(
    ("config_file", "settings"),
    [
        (
            "sentence_bert_config.json",
            {"model_args": {"attn_implementation": HOSTILE_KERNEL, "allow_all_kernels": True}},
        ),
        ("config.json", {"attn_implementation": HOSTILE_KERNEL}),
    ],
)
def test_model_config_cannot_load_a_hub_kernel(
    tiny_model: Path,
    monkeypatch: pytest.MonkeyPatch,
    config_file: str,
    settings: dict[str, Any],
) -> None:
    from transformers.integrations import hub_kernels

    requested: list[str] = []

    def record(kernel_name: str, *args: object, **kwargs: object) -> None:
        requested.append(kernel_name)
        raise RuntimeError("kernel load attempted")

    monkeypatch.setattr(hub_kernels, "get_kernel", record)
    monkeypatch.setattr(embedder_module, "quiet_model_loading", lambda: None)
    path = tiny_model / config_file
    path.write_text(json.dumps(json.loads(path.read_text()) | settings))

    embedder = SentenceTransformerEmbedder(str(tiny_model))
    try:
        vector = embedder.embed_query("hello")
    finally:
        assert requested == []
    assert len(vector) == 8


def test_model_without_sdpa_support_still_loads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """MPNet (all-mpnet-base-v2) has no sdpa support, so forcing sdpa would break it."""
    from sentence_transformers import SentenceTransformer
    from transformers import MPNetConfig, MPNetModel, MPNetTokenizer

    monkeypatch.setattr(embedder_module, "quiet_model_loading", lambda: None)
    vocab = tmp_path / "vocab.txt"
    vocab.write_text("\n".join(["<s>", "<pad>", "</s>", "<unk>", "[UNK]", "<mask>", "hello"]))
    source = tmp_path / "mpnet"
    config = MPNetConfig(
        vocab_size=7,
        hidden_size=8,
        num_hidden_layers=1,
        num_attention_heads=1,
        intermediate_size=8,
        max_position_embeddings=16,
    )
    MPNetModel(config).save_pretrained(source)
    MPNetTokenizer(vocab=str(vocab)).save_pretrained(source)
    model = tmp_path / "model"
    SentenceTransformer(str(source), device="cpu").save(str(model), create_model_card=False)

    assert len(SentenceTransformerEmbedder(str(model)).embed_query("hello")) == 8
