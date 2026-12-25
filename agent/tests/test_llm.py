"""No test calls a real provider: every reply is faked."""
import json

import httpx
import pytest

from app.llm import LLM, LLMUnavailable, Settings

ASK = [{"role": "user", "content": "Why is it slow?"}]


def ok(content="done", **message):
    return httpx.Response(200, json={
        "model": "m", "choices": [{"message": {"content": content, **message}}],
        "usage": {"prompt_tokens": 10, "completion_tokens": 5},
    })


def tool_reply(arguments):
    return ok(None, tool_calls=[{"id": "c1", "type": "function",
                                 "function": {"name": "compare_versions", "arguments": arguments}}])


@pytest.fixture
def make(tmp_path):
    """Build an LLM that answers with the given replies, one after another."""
    def build(*replies, **settings):
        queue, sent, waits = list(replies), [], []

        def handler(request):
            sent.append(json.loads(request.content))
            reply = queue.pop(0)
            if isinstance(reply, Exception):
                raise reply
            return reply

        options = {"api_key": "secret-key", "cache_dir": str(tmp_path), **settings}
        llm = LLM(Settings(**options), transport=httpx.MockTransport(handler), sleep=waits.append)
        llm.sent, llm.waits = sent, waits
        return llm
    return build


def test_reads_text_and_token_counts(make):
    reply = make(ok("Redis is down")).chat(ASK)
    assert (reply.content, reply.input_tokens, reply.output_tokens) == ("Redis is down", 10, 5)


def test_reads_a_tool_call(make):
    reply = make(tool_reply('{"minutes": 10}')).chat(ASK, tools=[{"type": "function"}])
    assert (reply.tool_calls[0].name, reply.tool_calls[0].arguments) == ("compare_versions", {"minutes": 10})
    assert reply.message["tool_calls"][0]["id"] == "c1"


@pytest.mark.parametrize("arguments", ["{broken", "[1, 2]"])
def test_bad_tool_arguments_are_reported_not_raised(make, arguments):
    call = make(tool_reply(arguments)).chat(ASK).tool_calls[0]
    assert call.arguments == {} and call.error


def test_same_question_is_answered_from_the_cache(make):
    llm = make(ok("first"))
    assert llm.chat(ASK).from_cache is False
    again = llm.chat(ASK)
    assert (again.content, again.from_cache, len(llm.sent)) == ("first", True, 1)


def test_a_different_question_is_not_answered_from_the_cache(make):
    llm = make(ok("one"), ok("two"))
    llm.chat(ASK)
    assert llm.chat([{"role": "user", "content": "Something else"}]).content == "two"


def test_cache_only_never_calls_the_provider(make):
    llm = make(cache_mode="only")
    with pytest.raises(LLMUnavailable, match="No saved answer"):
        llm.chat(ASK)
    assert llm.sent == []


def test_waits_as_long_as_the_provider_asks(make):
    llm = make(httpx.Response(429, headers={"retry-after": "20"}), ok())
    assert llm.chat(ASK).content == "done"
    assert llm.waits == [20.0]


def test_stops_at_once_when_the_daily_limit_is_reached(make):
    llm = make(httpx.Response(429, headers={"retry-after": "3600"}))
    with pytest.raises(LLMUnavailable, match="3600 seconds"):
        llm.chat(ASK)
    assert llm.waits == []


def test_retries_server_and_network_errors(make):
    llm = make(httpx.Response(503), httpx.ConnectError("no network"), ok())
    assert llm.chat(ASK).content == "done"
    assert len(llm.waits) == 2 and llm.waits[1] > llm.waits[0]


def test_gives_up_after_the_last_attempt(make):
    llm = make(*[httpx.Response(500)] * 4)
    with pytest.raises(LLMUnavailable, match="after 4 attempts"):
        llm.chat(ASK)
    assert len(llm.sent) == 4 and len(llm.waits) == 3


@pytest.mark.parametrize("code", ["tool_use_failed", "json_validate_failed", "output_parse_failed"])
def test_asks_again_when_the_model_writes_broken_output(make, code):
    llm = make(httpx.Response(400, json={"error": {"code": code}}), ok())
    assert llm.chat(ASK).content == "done"


def test_the_reason_is_named_when_every_answer_was_broken(make):
    llm = make(*[httpx.Response(400, json={"error": {"code": "tool_use_failed"}})] * 4)
    with pytest.raises(LLMUnavailable, match="HTTP 400 tool_use_failed"):
        llm.chat(ASK)


@pytest.mark.parametrize("status", [400, 401, 413])
def test_does_not_repeat_a_request_that_cannot_work(make, status):
    llm = make(httpx.Response(status, text="refused"))
    with pytest.raises(LLMUnavailable, match=f"HTTP {status}"):
        llm.chat(ASK)
    assert len(llm.sent) == 1


def test_unreadable_reply_is_unavailable_and_not_saved(make, tmp_path):
    with pytest.raises(LLMUnavailable):
        make(httpx.Response(200, json={"choices": []})).chat(ASK)
    assert list(tmp_path.iterdir()) == []


def test_missing_key_is_a_clear_error(make):
    with pytest.raises(LLMUnavailable, match="GROQ_API_KEY is empty"):
        make(api_key="").chat(ASK)


def test_the_key_is_not_printed(make):
    assert "secret-key" not in repr(make().settings)


def test_tools_and_schema_together_are_refused(make):
    with pytest.raises(ValueError):
        make().chat(ASK, tools=[{}], schema={"type": "object"})


def test_unknown_cache_mode_is_refused():
    with pytest.raises(ValueError, match="LLM_CACHE"):
        Settings(cache_mode="onyl")
