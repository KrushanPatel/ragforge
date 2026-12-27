import logging
from functools import cached_property
from typing import TYPE_CHECKING, cast

if TYPE_CHECKING:
    from sentence_transformers import SentenceTransformer


# The Hub sends the HF_TOKEN nag as an X-HF-Warning header, logged by this (private)
# module's logger. If huggingface_hub renames it, the filter just stops applying.
HUB_HTTP_LOGGER = "huggingface_hub.utils._http"


def _drop_token_nag(record: logging.LogRecord) -> bool:
    """Drop only the "unauthenticated requests ... set a HF_TOKEN" notice; keep retries."""
    message = record.getMessage()
    return not ("unauthenticated requests" in message and "HF_TOKEN" in message)


def quiet_model_loading() -> None:
    """Hide the "Loading weights" bar and the Hub's HF_TOKEN nag, shown on every run.

    The download bar and retry warnings stay, so a slow first run doesn't look frozen.
    """
    import transformers.utils.logging

    # Imported from the defining module: huggingface_hub.utils re-exports these lazily,
    # which type checkers can't see.
    from huggingface_hub.utils.tqdm import are_progress_bars_disabled, enable_progress_bars

    # Turning off the transformers bar turns off the Hub's bars too, so turn the
    # download bar back on, unless the user had already turned it off.
    hub_bars_were_on = not are_progress_bars_disabled()
    transformers.utils.logging.disable_progress_bar()
    if hub_bars_were_on:
        enable_progress_bars()
    hub_http = logging.getLogger(HUB_HTTP_LOGGER)
    if _drop_token_nag not in hub_http.filters:
        hub_http.addFilter(_drop_token_nag)


class SentenceTransformerEmbedder:
    """Local CPU embeddings. torch is imported on first use, so the CLI starts fast."""

    def __init__(self, model_name: str, query_prefix: str = "") -> None:
        self._model_name = model_name
        self._query_prefix = query_prefix

    @cached_property
    def _model(self) -> "SentenceTransformer":
        from sentence_transformers import SentenceTransformer

        quiet_model_loading()
        # A model's own config can name an attention kernel for transformers to download from
        # the Hub and run. These arguments override it; None keeps transformers' own choice
        # (sdpa, or eager for models without sdpa support).
        return SentenceTransformer(
            self._model_name,
            device="cpu",
            model_kwargs={"attn_implementation": None, "allow_all_kernels": False},
        )

    @property
    def model_name(self) -> str:
        return self._model_name

    @property
    def model_version(self) -> str:
        # Set by sentence-transformers when it loads from the Hub (or its cache); a local
        # folder has no commit, so it is recorded as "local".
        return self._model.model_card_data.base_model_revision or "local"

    @property
    def max_tokens(self) -> int:
        limit = self._model.max_seq_length
        if limit is None:
            raise ValueError(f"{self._model_name} does not report a maximum input length")
        return limit - int(self._model.tokenizer.num_special_tokens_to_add(pair=False))

    def count_tokens(self, text: str) -> int:
        return len(self._model.tokenizer.encode(text, add_special_tokens=False))

    @property
    def dim(self) -> int:
        dim = self._model.get_embedding_dimension()
        if dim is None:
            raise ValueError(f"{self._model_name} does not report an embedding dimension")
        return dim

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        vectors = self._model.encode(texts, normalize_embeddings=True, batch_size=32)
        return cast(list[list[float]], vectors.tolist())

    def embed_query(self, text: str) -> list[float]:
        vector = self._model.encode(self._query_prefix + text, normalize_embeddings=True)
        return cast(list[float], vector.tolist())
