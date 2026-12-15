import json
from collections.abc import Callable
from pathlib import Path

import httpx
import pytest
from typer.testing import CliRunner

import ragforge
from ragforge.config import Settings
from ragforge.generation import ChatClient, LLMError, answer, check_citations
from ragforge.retrieval import Hit

runner = CliRunner()
QUESTION = "which environment variables prefix"
Handler = Callable[[httpx.Request], httpx.Response]
UseLLM = Callable[[Handler], list[httpx.Request]]


def _reply(content: object) -> Handler:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})

    return handler


def _client(handler: Handler, api_key: str | None = None) -> ChatClient:
    return ChatClient(
        "http://llm.test/v1/", "test-model", api_key, transport=httpx.MockTransport(handler)
    )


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


# --- the client ---


def test_request_carries_model_numbered_sources_and_key() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return _reply("It's RAGFORGE_ [1].")(request)

    hit = Hit("/home/me/docs/config.md", 3, 9, 0.9, "Settings use RAGFORGE_.")
    result = answer(_client(handler, api_key="sk-test"), "prefix?", [hit])

    assert result.text == "It's RAGFORGE_ [1]." and result.cited and not result.dropped
    request = seen[0]
    assert str(request.url) == "http://llm.test/v1/chat/completions"
    assert request.headers["authorization"] == "Bearer sk-test"
    body = json.loads(request.content)
    assert body["model"] == "test-model" and body["temperature"] == 0
    user = body["messages"][-1]["content"]
    assert "[1] config.md:3-9\nSettings use RAGFORGE_." in user
    assert "/home/me" not in user  # only file names leave the machine
    assert user.endswith("Question: prefix?")


def test_no_key_sends_no_authorization_header() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return _reply("ok [1]")(request)

    _client(handler).complete([{"role": "user", "content": "hi"}])
    assert "authorization" not in seen[0].headers


@pytest.mark.parametrize(
    ("handler", "message"),
    [
        (lambda r: httpx.Response(500, text="boom"), "returned HTTP 500"),
        (lambda r: httpx.Response(200, text="not json"), "unexpected response"),
        (lambda r: httpx.Response(200, json={"choices": []}), "unexpected response"),
        (_reply(None), "empty answer"),
        (_reply("  "), "empty answer"),
    ],
)
def test_bad_replies_raise_one_line_errors(handler: Handler, message: str) -> None:
    with pytest.raises(LLMError, match=message) as e:
        _client(handler).complete([{"role": "user", "content": "hi"}])
    assert "\n" not in str(e.value)


@pytest.mark.parametrize(
    ("error", "message"),
    [
        (httpx.ConnectError("Connection refused"), "can't reach .*Connection refused"),
        (httpx.ReadTimeout("slow"), "timed out after 60s"),
    ],
)
def test_network_failures_raise_one_line_errors(error: Exception, message: str) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise error

    with pytest.raises(LLMError, match=message):
        _client(handler).complete([{"role": "user", "content": "hi"}])


@pytest.mark.parametrize(
    "base_url",
    [
        "http://host:abc/v1",
        "http://[::1",
        "http://user:hunter2@exa\x00mple/v1",
        "http://u:hunter2@hunter2@h:abc/v1",
        "http://us er:hunter2@h\nx/v1",
    ],
)
def test_malformed_base_url_raises_a_one_line_error(base_url: str) -> None:
    with pytest.raises(LLMError, match="invalid RAGFORGE_LLM_BASE_URL") as e:
        ChatClient(base_url, "m").complete([{"role": "user", "content": "hi"}])
    assert "\n" not in str(e.value) and "hunter2" not in str(e.value)


def test_errors_never_show_credentials_in_the_url() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401)

    client = ChatClient(
        "http://user:hunter2@llm.test/v1", "m", transport=httpx.MockTransport(handler)
    )
    with pytest.raises(LLMError) as e:
        client.complete([{"role": "user", "content": "hi"}])
    assert "hunter2" not in str(e.value) and "http://llm.test/v1" in str(e.value)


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
