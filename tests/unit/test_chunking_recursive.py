"""Recursive token chunking (Task 3a). Tokens here are whitespace words or characters."""

import pytest

from ragforge.chunking import split_tokens


def words(text: str) -> int:
    return len(text.split())


def paragraph(label: str, n: int) -> str:
    return " ".join(f"{label}{i}" for i in range(n)) + "."


def test_blank_text_gives_no_chunks() -> None:
    assert split_tokens("", words, 10, 2) == []
    assert split_tokens(" \n\n \n", words, 10, 2) == []


def test_short_text_is_one_chunk() -> None:
    assert split_tokens("  A short note.\n", words, 10, 2) == ["A short note."]


@pytest.mark.parametrize(("max_tokens", "overlap"), [(5, 0), (12, 3), (40, 6), (100, 15)])
def test_no_chunk_goes_over_the_token_limit(max_tokens: int, overlap: int) -> None:
    text = "\n\n".join(paragraph(f"p{n}w", 3 + 7 * n) for n in range(8))
    text += "\n" + "\n".join(f"line {i} has a few words" for i in range(20))
    chunks = split_tokens(text, words, max_tokens, overlap)
    assert chunks
    assert max(words(c) for c in chunks) <= max_tokens


def test_every_word_lands_in_some_chunk_in_order() -> None:
    text = "\n\n".join(paragraph(f"p{n}w", 25) for n in range(6))
    chunks = split_tokens(text, words, 30, 5)
    seen: list[str] = []
    for c in chunks:
        seen.extend(w for w in c.split() if w not in seen)
    assert seen == text.split()


def test_paragraph_boundaries_are_preferred() -> None:
    first, second = paragraph("a", 30), paragraph("b", 30)
    assert split_tokens(f"{first}\n\n{second}", words, 40, 0) == [first, second]


def test_sentences_are_kept_whole_when_a_paragraph_is_too_long() -> None:
    sentences = [paragraph(f"s{n}w", 8) for n in range(5)]  # 8 words each
    chunks = split_tokens(" ".join(sentences), words, 17, 0)
    assert chunks == [
        f"{sentences[0]} {sentences[1]}",
        f"{sentences[2]} {sentences[3]}",
        sentences[4],
    ]


def shared_run(prev: str, nxt: str) -> int:
    """How many words end ``prev`` and also start ``nxt``."""
    a, b = prev.split(), nxt.split()
    return max((k for k in range(1, min(len(a), len(b)) + 1) if a[-k:] == b[:k]), default=0)


def test_consecutive_chunks_overlap_by_at_most_the_overlap() -> None:
    text = "\n".join(f"line{i} a b" for i in range(30))  # 3 words a line
    chunks = split_tokens(text, words, 12, 4)
    assert len(chunks) > 2
    for prev, nxt in zip(chunks, chunks[1:], strict=False):
        assert 1 <= shared_run(prev, nxt) <= 4


def test_no_overlap_when_overlap_is_zero() -> None:
    text = "\n".join(f"line{i} a b" for i in range(30))
    chunks = split_tokens(text, words, 12, 0)
    labels = [w for c in chunks for w in c.split() if w.startswith("line")]
    assert len(labels) == len(set(labels)) == 30


def test_a_word_longer_than_the_limit_is_cut() -> None:
    word = "x" * 35
    chunks = split_tokens(f"short {word} end", len, 10, 0)
    assert max(len(c) for c in chunks) <= 10
    assert "".join(chunks).replace(" ", "") == f"short{word}end"


@pytest.mark.parametrize(("max_tokens", "overlap"), [(0, 0), (10, 10), (10, -1)])
def test_bad_limits_are_rejected(max_tokens: int, overlap: int) -> None:
    with pytest.raises(ValueError):
        split_tokens("text", words, max_tokens, overlap)
