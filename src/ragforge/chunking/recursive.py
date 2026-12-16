"""Recursive token chunking: split on the largest boundary that fits, then merge.

The production ingest path uses this (Task 3a). Token counts come from the embedding
model's own tokenizer, passed in as ``count_tokens``, so a chunk never overflows what
the model reads.
"""

from collections.abc import Callable

# Largest boundary first: paragraphs, lines, sentences, words. Below words, a piece is
# cut by characters.
SEPARATORS = ("\n\n", "\n", ". ", " ")

TokenCounter = Callable[[str], int]


def split_tokens(
    text: str, count_tokens: TokenCounter, max_tokens: int, overlap_tokens: int
) -> list[str]:
    """Split ``text`` into chunks of at most ``max_tokens`` tokens.

    Each chunk is built from whole pieces (paragraphs, else lines, else sentences, else
    words), and the next chunk repeats up to ``overlap_tokens`` tokens of whole trailing
    pieces from the one before. Chunks are stripped; blank ones are dropped.
    """
    if max_tokens < 1 or not 0 <= overlap_tokens < max_tokens:
        raise ValueError("need max_tokens >= 1 and 0 <= overlap_tokens < max_tokens")
    pieces = _pieces(text, count_tokens, max_tokens, SEPARATORS)
    sizes = [count_tokens(p) for p in pieces]
    chunks: list[str] = []
    start = 0
    while start < len(pieces):
        end, size = start, 0
        while end < len(pieces) and (end == start or size + sizes[end] <= max_tokens):
            size += sizes[end]
            end += 1
        if body := "".join(pieces[start:end]).strip():
            chunks.append(body)
        if end >= len(pieces):
            break
        # Step back over whole trailing pieces that fit in the overlap, but always move
        # forward, and leave room for the next piece.
        back, carried = end, 0
        while (
            back - 1 > start
            and carried + sizes[back - 1] <= overlap_tokens
            and carried + sizes[back - 1] + sizes[end] <= max_tokens
        ):
            back -= 1
            carried += sizes[back]
        start = back
    return chunks


def _pieces(
    text: str, count_tokens: TokenCounter, max_tokens: int, separators: tuple[str, ...]
) -> list[str]:
    """Cut ``text`` into pieces of at most ``max_tokens``, at the largest boundaries
    possible. Each piece keeps its trailing separator, so the pieces join back to
    ``text`` exactly."""
    if count_tokens(text) <= max_tokens:
        return [text] if text else []
    for i, sep in enumerate(separators):
        if sep in text:
            parts = text.split(sep)
            parts = [p + sep for p in parts[:-1]] + [parts[-1]]
            return [
                piece
                for part in parts
                for piece in _pieces(part, count_tokens, max_tokens, separators[i + 1 :])
            ]
    if len(text) == 1:
        return [text]  # one character over the limit: nothing smaller to cut
    mid = len(text) // 2
    return _pieces(text[:mid], count_tokens, max_tokens, ()) + _pieces(
        text[mid:], count_tokens, max_tokens, ()
    )
