import json
from collections.abc import Callable

import httpx
import pytest

from ragforge.generation import (
    LLMBadResponse,
    LLMBadStatus,
    LLMError,
    LLMGateway,
    LLMTimeout,
    LLMUnreachable,
    Usage,
    answer,
)
from ragforge.retrieval import Hit

Handler = Callable[[httpx.Request], httpx.Response]
HI = [{"role": "user", "content": "hi"}]
USAGE = {"prompt_tokens": 42, "completion_tokens": 7, "total_tokens": 49}


def _raw(body: object) -> Handler:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=body)

    return handler


def reply(content: object, usage: object = USAGE) -> Handler:
    """An OpenAI-style chat completion; usage=None leaves the usage block out."""
    body: dict[str, object] = {"choices": [{"message": {"content": content}}]}
    if usage is not None:
        body["usage"] = usage
    return _raw(body)


def gateway(handler: Handler, api_key: str | None = None) -> LLMGateway:
    return LLMGateway(
        "http://llm.test/v1/", "test-model", api_key, transport=httpx.MockTransport(handler)
    )


def test_request_carries_model_numbered_sources_and_key() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return reply("It's RAGFORGE_ [1].")(request)

    hit = Hit("/home/me/docs/config.md", 3, 9, 0.9, "Settings use RAGFORGE_.")
    result = answer(gateway(handler, api_key="sk-test"), "prefix?", [hit])

    assert result.text == "It's RAGFORGE_ [1]." and result.cited and not result.dropped
    request = seen[0]
    assert str(request.url) == "http://llm.test/v1/chat/completions"
    assert request.headers["authorization"] == "Bearer sk-test"
    body = json.loads(request.content)
    assert body["model"] == "test-model" and body["temperature"] == 0
    assert body["stream"] is False
    user = body["messages"][-1]["content"]
    assert "[1] config.md:3-9\nSettings use RAGFORGE_." in user
    assert "/home/me" not in user  # only file names leave the machine
    assert user.endswith("Question: prefix?")


def test_no_key_sends_no_authorization_header() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return reply("ok [1]")(request)

    gateway(handler).chat(HI)
    assert "authorization" not in seen[0].headers


# --- token usage ---


def test_completion_carries_text_model_and_token_counts() -> None:
    completion = gateway(reply("  hello  ")).chat(HI)
    assert completion.text == "hello"
    assert completion.usage == Usage("test-model", prompt_tokens=42, completion_tokens=7)


def test_answer_carries_the_token_counts() -> None:
    hit = Hit("/docs/a.md", 1, 2, 0.5, "text")
    result = answer(gateway(reply("Yes [1].")), "q?", [hit])
    assert result.usage == Usage("test-model", prompt_tokens=42, completion_tokens=7)


@pytest.mark.parametrize(
    "usage",
    [
        None,  # no usage block at all
        {},
        {"prompt_tokens": 3},
        {"prompt_tokens": "3", "completion_tokens": 1},
        {"prompt_tokens": -1, "completion_tokens": 1},
        {"prompt_tokens": True, "completion_tokens": 1},
        {"prompt_tokens": 3.0, "completion_tokens": 1},
        {"prompt_tokens": None, "completion_tokens": 1},
        [3, 1],
    ],
)
def test_missing_or_malformed_usage_is_a_bad_response(usage: object) -> None:
    with pytest.raises(LLMBadResponse, match="no token usage"):
        gateway(reply("ok", usage=usage)).chat(HI)


# --- typed errors ---


@pytest.mark.parametrize(
    ("handler", "kind", "message"),
    [
        (lambda r: httpx.Response(200, text="not json"), LLMBadResponse, "unexpected response"),
        (_raw({"choices": []}), LLMBadResponse, "unexpected response"),
        (_raw([1, 2]), LLMBadResponse, "unexpected response"),
        (reply(None), LLMBadResponse, "empty answer"),
        (reply("  "), LLMBadResponse, "empty answer"),
    ],
)
def test_bad_replies_raise_one_line_errors(
    handler: Handler, kind: type[LLMError], message: str
) -> None:
    with pytest.raises(kind, match=message) as e:
        gateway(handler).chat(HI)
    assert "\n" not in str(e.value)


@pytest.mark.parametrize("status", [301, 307, 401, 404, 429, 500, 503])
def test_bad_status_carries_the_status_code(status: int) -> None:
    with pytest.raises(LLMBadStatus, match=f"returned HTTP {status}") as e:
        gateway(lambda r: httpx.Response(status, text="boom")).chat(HI)
    assert e.value.status_code == status


@pytest.mark.parametrize(
    ("error", "kind", "message"),
    [
        (httpx.ConnectError("Connection refused"), LLMUnreachable, "can't reach .*refused"),
        (httpx.RemoteProtocolError("closed"), LLMUnreachable, "can't reach .*closed"),
        (httpx.ReadTimeout("slow"), LLMTimeout, "timed out after 60s"),
        (httpx.ConnectTimeout("slow"), LLMTimeout, "timed out after 60s"),
    ],
)
def test_network_failures_raise_typed_one_line_errors(
    error: Exception, kind: type[LLMError], message: str
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise error

    with pytest.raises(kind, match=message) as e:
        gateway(handler).chat(HI)
    assert "\n" not in str(e.value)


def test_every_error_kind_is_an_llm_error() -> None:
    for kind in (LLMTimeout, LLMUnreachable, LLMBadStatus, LLMBadResponse):
        assert issubclass(kind, LLMError)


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
    with pytest.raises(LLMUnreachable, match="invalid RAGFORGE_LLM_BASE_URL") as e:
        LLMGateway(base_url, "m").chat(HI)
    assert "\n" not in str(e.value) and "hunter2" not in str(e.value)


def test_errors_never_show_credentials_in_the_url() -> None:
    client = LLMGateway(
        "http://user:hunter2@llm.test/v1",
        "m",
        transport=httpx.MockTransport(lambda r: httpx.Response(401)),
    )
    with pytest.raises(LLMBadStatus) as e:
        client.chat(HI)
    assert "hunter2" not in str(e.value) and "http://llm.test/v1" in str(e.value)


@pytest.mark.parametrize(
    "base_url",
    [
        "user:hunter2@llm.test/v1",  # no scheme
        "//user:hunter2@llm.test/v1",  # scheme-relative
        "http://user:pa/ss@hunter2.test:9/v1",  # unencoded "/" in the password
        "http://user:12/hunter2@llm.test/v1",  # ...where its start parses as a port
        "http://tok/en+hunter2@llm.test/v1",  # a token with "/" as the username
        "ftp://user:hunter2@llm.test/v1",
    ],
)
def test_credentials_never_leak_from_an_unusable_base_url(base_url: str) -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    with pytest.raises(LLMUnreachable) as e:
        LLMGateway(base_url, "m", transport=httpx.MockTransport(refuse)).chat(HI)
    message = str(e.value)
    assert "hunter2" not in message and "pa/ss" not in message and "user" not in message
    assert "RAGFORGE_LLM_BASE_URL" in message


def test_deeply_nested_json_is_a_bad_response() -> None:
    def nested(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"[" * 200_000)

    with pytest.raises(LLMBadResponse, match="unexpected response"):
        gateway(nested).chat(HI)


def test_undecodable_body_is_a_bad_response_not_unreachable() -> None:
    def corrupt(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"not gzip", headers={"content-encoding": "gzip"})

    with pytest.raises(LLMBadResponse, match="unexpected response"):
        gateway(corrupt).chat(HI)


def test_zero_token_counts_are_valid() -> None:
    completion = gateway(reply("ok", usage={"prompt_tokens": 0, "completion_tokens": 0})).chat(HI)
    assert completion.usage == Usage("test-model", prompt_tokens=0, completion_tokens=0)


@pytest.mark.parametrize("content", [123, {"a": 1}, ["part"]])
def test_non_text_content_is_a_bad_response(content: object) -> None:
    with pytest.raises(LLMBadResponse):
        gateway(reply(content)).chat(HI)


def test_unreachable_error_text_is_redacted_and_one_line() -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused\nvia http://user:hunter2@proxy.test:3128")

    with pytest.raises(LLMUnreachable) as e:
        gateway(refuse).chat(HI)
    message = str(e.value)
    assert "\n" not in message and "hunter2" not in message
    assert "refused via http://proxy.test:3128" in message


def test_timeout_reaches_the_request_and_the_message() -> None:
    seen: list[httpx.Request] = []

    def slow(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        raise httpx.ReadTimeout("slow")

    gw = LLMGateway("http://llm.test/v1", "m", timeout=2.5, transport=httpx.MockTransport(slow))
    with pytest.raises(LLMTimeout, match="after 2.5s"):
        gw.chat(HI)
    assert seen[0].extensions["timeout"]["read"] == 2.5


@pytest.mark.parametrize(
    "base_url",
    [
        "http://user:12?hunter2@llm.test/v1",  # "?" ends the authority too
        "http://user:12#hunter2@llm.test/v1",  # and "#"
        "http://tok?en:hunter2@llm.test/v1",
        "http://my#user:hunter2@llm.test/v1",
    ],
)
def test_credentials_never_leak_when_userinfo_holds_a_query_or_fragment(base_url: str) -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    with pytest.raises(LLMUnreachable) as e:
        LLMGateway(base_url, "m", transport=httpx.MockTransport(refuse)).chat(HI)
    message = str(e.value)
    assert "hunter2" not in message and "user" not in message and "tok" not in message
    assert "RAGFORGE_LLM_BASE_URL" in message


@pytest.mark.parametrize("base_url", ["http://xn--a.com/v1", "http://XN--zz.com/v1"])
def test_a_malformed_punycode_host_is_a_one_line_error(base_url: str) -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    with pytest.raises(LLMError) as e:
        LLMGateway(base_url, "m", transport=httpx.MockTransport(refuse)).chat(HI)
    assert "\n" not in str(e.value)


def test_the_query_and_fragment_are_never_shown() -> None:
    client = LLMGateway(
        "http://llm.test/v1?key=hunter2#frag",
        "m",
        transport=httpx.MockTransport(lambda r: httpx.Response(500)),
    )
    with pytest.raises(LLMBadStatus) as e:
        client.chat(HI)
    assert "hunter2" not in str(e.value) and "http://llm.test/v1" in str(e.value)


def test_an_illegal_key_header_never_echoes_the_key() -> None:
    def reject(request: httpx.Request) -> httpx.Response:  # what h11 raises for "sk-x\n"
        raise httpx.LocalProtocolError("Illegal header value b'Bearer sk-hunter2 '")

    with pytest.raises(LLMUnreachable, match="RAGFORGE_LLM_API_KEY") as e:
        gateway(reject, api_key="sk-hunter2\n").chat(HI)
    assert "hunter2" not in str(e.value) and "Bearer" not in str(e.value)
