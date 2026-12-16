from typing import Protocol


class Embedder(Protocol):
    """Turns text into vectors. Shared by embedded mode and the production pipeline."""

    @property
    def model_name(self) -> str: ...

    @property
    def model_version(self) -> str:
        """The exact weights in use (for a Hub model, its commit hash)."""
        ...

    @property
    def dim(self) -> int: ...

    @property
    def max_tokens(self) -> int:
        """The most text tokens one input can hold before the model truncates it."""
        ...

    def count_tokens(self, text: str) -> int:
        """Tokens ``text`` takes in this model, without the model's special tokens."""
        ...

    def embed_documents(self, texts: list[str]) -> list[list[float]]: ...

    def embed_query(self, text: str) -> list[float]: ...
