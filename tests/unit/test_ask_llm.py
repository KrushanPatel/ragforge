from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest
from typer.testing import CliRunner

import ragforge
from ragforge.config import Settings
from ragforge.generation import LLMGateway, check_citations

runner = CliRunner()
QUESTION = "which environment variables prefix"
Handler = Callable[[httpx.Request], httpx.Response]
UseLLM = Callable[[Handler], list[httpx.Request]]


def _reply(content: object) -> Handler:
    def handler(request: httpx.Request) -> httpx.Response:
        usage = {"prompt_tokens": 10, "completion_tokens": 5}
        return httpx.Response(
            200, json={"choices": [{"message": {"content": content}}], "usage": usage}
        )

    return handler


def _client(handler: Handler) -> LLMGateway:
    return LLMGateway("http://llm.test/v1/", "test-model", transport=httpx.MockTransport(handler))


@pytest.fixture
def use_llm(monkeypatch: pytest.MonkeyPatch) -> UseLLM:
    """Route `ask` to a mock endpoint; returns the list of requests it received."""

    def install(handler: Handler) -> list[httpx.Request]:
        requests: list[httpx.Request] = []

        def recording(request: httpx.Request) -> httpx.Response:
            requests.append(request)
            return handler(request)

        monkeypatch.setattr(ragforge, "make_llm", lambda settings: _client(recording))
        return requests

    return install


def _ask(path: str = "docs") -> tuple[int, str, str]:
    result = runner.invoke(ragforge.app, ["ask", path, QUESTION])
    return result.exit_code, result.stdout, result.stderr


# --- the ask command's use of the gateway (its HTTP behaviour: test_gateway.py) ---


def test_repeated_bad_citation_is_reported_once(docs: Path, use_llm: UseLLM) -> None:
    use_llm(_reply("A [1] [7]. B [7]."))
    _, _, err = _ask()
    assert "weren't retrieved: 7\n" in err


# --- citation checking ---


@pytest.mark.parametrize(
    ("text", "expected", "cited", "dropped"),
    [
        ("A [1]. B [2].", "A [1]. B [2].", True, []),
        ("A [1, 7]. B [3].", "A [1]. B [3].", True, [7]),
        ("A [0]. B [9].", "A. B.", False, [0, 9]),
        ("No citations here.", "No citations here.", False, []),
        ("Index with `arr[5]` [1].", "Index with `arr[5]` [1].", True, []),
        ("Line one.\n[9] Line two.", "Line one.\n Line two.", False, [9]),
    ],
)
def test_citations_outside_the_sources_are_removed(
    text: str, expected: str, cited: bool, dropped: list[int]
) -> None:
    result = check_citations(text, k=3)
    assert (result.text, result.cited, result.dropped) == (expected, cited, dropped)


# --- settings ---


@pytest.mark.parametrize(
    ("env", "enabled"),
    [
        ({}, False),
        ({"RAGFORGE_LLM_BASE_URL": "", "RAGFORGE_LLM_MODEL": "m"}, False),
        ({"RAGFORGE_LLM_BASE_URL": "http://x/v1"}, False),
        ({"RAGFORGE_LLM_MODEL": "m"}, False),
        ({"RAGFORGE_LLM_BASE_URL": "http://x/v1", "RAGFORGE_LLM_MODEL": "m"}, True),
    ],
)
def test_answers_need_both_base_url_and_model(
    docs: Path, monkeypatch: pytest.MonkeyPatch, env: dict[str, str], enabled: bool
) -> None:
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    assert (ragforge.make_llm(Settings()) is not None) is enabled


def test_make_llm_passes_url_model_key_and_timeout(
    docs: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = {
        "RAGFORGE_LLM_BASE_URL": "http://llm.test/v1",
        "RAGFORGE_LLM_MODEL": "m",
        "RAGFORGE_LLM_API_KEY": "sk-x",
        "RAGFORGE_LLM_TIMEOUT": "2.5",
    }
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    made: list[tuple[object, ...]] = []
    real = LLMGateway

    def recording(*args: Any) -> LLMGateway:
        made.append(args)
        return real(*args)

    monkeypatch.setattr(ragforge, "LLMGateway", recording)

    assert isinstance(ragforge.make_llm(Settings()), LLMGateway)
    assert made == [("http://llm.test/v1", "m", "sk-x", 2.5)]


def test_api_key_is_hidden_in_settings_output(docs: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RAGFORGE_LLM_API_KEY", "sk-secret")
    assert "sk-secret" not in repr(Settings())


# --- the ask command ---


def test_answer_is_printed_above_the_passages(docs: Path, use_llm: UseLLM) -> None:
    requests = use_llm(_reply("Use the RAGFORGE_ prefix [1]."))
    code, out, err = _ask()

    assert code == 0, out + err
    lines = out.splitlines()
    assert lines[0] == "Answer (test-model)"
    assert lines[1] == "Use the RAGFORGE_ prefix [1]."
    assert lines[3].startswith("1. docs/config.md:1-")
    assert len(requests) == 1 and err == ""


def test_invalid_citations_are_removed_with_a_note(docs: Path, use_llm: UseLLM) -> None:
    use_llm(_reply("Use RAGFORGE_ [1] [42]."))
    code, out, err = _ask()

    assert code == 0
    assert out.splitlines()[1] == "Use RAGFORGE_ [1]."
    assert "weren't retrieved: 42" in err


def test_uncited_answer_gets_a_note(docs: Path, use_llm: UseLLM) -> None:
    use_llm(_reply("Probably RAGFORGE_."))
    _, _, err = _ask()
    assert "cites none of the passages" in err


def test_failed_llm_prints_one_line_and_still_shows_passages(docs: Path, use_llm: UseLLM) -> None:
    use_llm(lambda r: httpx.Response(503))
    code, out, err = _ask()

    assert code == 0
    assert err.strip().splitlines() == [
        "LLM answer failed: http://llm.test/v1/chat/completions returned HTTP 503"
    ]
    assert "Traceback" not in out + err
    assert out.startswith("1. docs/config.md:1-")  # no stray blank line on stdout


def _raises(error: Exception) -> Handler:
    def handler(request: httpx.Request) -> httpx.Response:
        raise error

    return handler


@pytest.mark.parametrize(
    ("handler", "message"),
    [
        (_raises(httpx.ReadTimeout("slow")), "timed out after 60s"),
        (_raises(httpx.ConnectError("refused")), "can't reach http://llm.test/v1/"),
        (lambda r: httpx.Response(401), "returned HTTP 401"),
        (lambda r: httpx.Response(200, text="not json"), "unexpected response from"),
        (_reply("  "), "empty answer from"),
        (
            lambda r: httpx.Response(200, json={"choices": [{"message": {"content": "x"}}]}),
            "no token usage",
        ),
    ],
)
def test_each_llm_failure_kind_is_one_line_on_stderr(
    docs: Path, use_llm: UseLLM, handler: Handler, message: str
) -> None:
    use_llm(handler)
    code, out, err = _ask()

    assert code == 0
    lines = err.strip().splitlines()
    assert len(lines) == 1 and lines[0].startswith("LLM answer failed: ")
    assert message in lines[0]
    assert "Traceback" not in out + err and out.startswith("1. docs/config.md:1-")


def test_without_llm_output_is_unchanged_and_hint_goes_to_stderr(docs: Path) -> None:
    code, out, err = _ask()

    assert code == 0
    assert out.startswith("1. docs/config.md:1-") and "Answer" not in out
    assert "RAGFORGE_LLM_BASE_URL and RAGFORGE_LLM_MODEL" in err
    assert "localhost:11434" in err


def test_hint_names_only_the_missing_setting(docs: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RAGFORGE_LLM_BASE_URL", "http://x/v1")
    _, _, err = _ask()
    assert "set RAGFORGE_LLM_MODEL to" in err and "BASE_URL" not in err


def test_llm_is_not_called_without_passages(docs: Path, tmp_path: Path, use_llm: UseLLM) -> None:
    requests = use_llm(_reply("unused"))
    (tmp_path / "blank").mkdir()
    (tmp_path / "blank" / "empty.md").write_text("\n")

    code, out, err = _ask("blank")
    assert code == 0, out + err
    assert requests == []
