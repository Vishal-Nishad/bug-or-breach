"""No test calls a real provider: every reply is faked."""
import json

import httpx
import pytest

from app.llm import LLM, BadOutput, LimitReached, LLMUnavailable, Settings

ASK = [{"role": "user", "content": "Why is it slow?"}]


def ok(content="done", **message):
    return httpx.Response(200, json={
        "model": "m", "choices": [{"message": {"content": content, **message}}],
        "usage": {"prompt_tokens": 10, "completion_tokens": 5},
    })


def tool_reply(arguments):
    return ok(None, tool_calls=[{"id": "c1", "type": "function",
                                 "function": {"name": "compare_versions", "arguments": arguments}}])


class Saved(dict):
    """Answers from before, as the evaluation keeps them."""
    put = dict.__setitem__


@pytest.fixture
def make():
    """Build an LLM that answers with the given replies, one after another."""
    def build(*replies, saved=None, **settings):
        queue, sent, waits = list(replies), [], []

        def handler(request):
            sent.append(json.loads(request.content))
            reply = queue.pop(0)
            if isinstance(reply, Exception):
                raise reply
            return reply

        options = {"api_key": "secret-key", **settings}
        llm = LLM(Settings(**options), transport=httpx.MockTransport(handler), sleep=waits.append, saved=saved)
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


def test_without_saved_answers_every_question_is_asked(make):
    """So it is on the live system, where the evidence changes every second."""
    llm = make(ok("one"), ok("two"))
    assert [llm.chat(ASK).content, llm.chat(ASK).content] == ["one", "two"]


def test_a_saved_answer_is_used_again_and_costs_the_same(make):
    saved = Saved()
    first, again = make(ok("first"), saved=saved), make(saved=saved)
    assert first.chat(ASK).is_saved is False
    reply = again.chat(ASK)
    assert (reply.content, reply.is_saved, again.sent) == ("first", True, [])
    # The evaluation reports calls and tokens, and they must not depend on when the answer was given
    assert (again.calls, again.tokens, again.seconds) == (first.calls, first.tokens, first.seconds) == (1, 15, first.seconds)


@pytest.mark.parametrize("change", [{"model": "another"}, {"temperature": 0.9}, {"api_url": "https://else.where/chat"}])
def test_an_answer_only_fits_to_exactly_the_same_question(make, change):
    saved = Saved()
    make(ok("old"), saved=saved).chat(ASK)
    assert make(ok("new"), saved=saved, **change).chat(ASK).content == "new"
    assert make(ok("new"), saved=saved).chat([{"role": "user", "content": "Something else"}]).content == "new"


def test_a_model_that_cannot_write_a_valid_answer_is_saved_too(make):
    saved = Saved()
    with pytest.raises(BadOutput):
        make(*[httpx.Response(400, json={"error": {"code": "tool_use_failed"}})] * 4, saved=saved).chat(ASK)
    with pytest.raises(BadOutput, match="tool_use_failed"):
        make(saved=saved).chat(ASK)


@pytest.mark.parametrize("problem", [httpx.Response(429, headers={"retry-after": "3600"}), httpx.Response(401),
                                     httpx.Response(200, json={"choices": []})])
def test_a_problem_of_the_provider_is_not_saved(make, problem):
    saved = Saved()
    with pytest.raises(LLMUnavailable):
        make(problem, saved=saved).chat(ASK)
    assert saved == {}


def test_waits_as_long_as_the_provider_asks(make):
    llm = make(httpx.Response(429, headers={"retry-after": "20"}), ok())
    assert llm.chat(ASK).content == "done"
    assert llm.waits == [20.0]


def test_stops_at_once_when_the_daily_limit_is_reached(make):
    llm = make(httpx.Response(429, headers={"retry-after": "3600"}))
    with pytest.raises(LimitReached, match="3600 seconds"):
        llm.chat(ASK)
    assert llm.waits == []


def test_waiting_for_a_limit_is_not_a_failed_try(make):
    """On the free plan, the first real evaluation had two limits and one broken answer, and then no tries were left."""
    limit = httpx.Response(429, headers={"retry-after": "9"})
    llm = make(limit, limit, httpx.Response(500), limit, httpx.Response(500), limit, httpx.Response(500), ok())
    assert llm.chat(ASK).content == "done"


def test_all_waits_for_a_limit_together_are_not_too_long(make):
    llm = make(*[httpx.Response(429, headers={"retry-after": "25"})] * 3)
    with pytest.raises(LimitReached):
        llm.chat(ASK)
    assert llm.waits == [25.0, 25.0]  # a third one would be more than 65 seconds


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


def test_the_words_of_the_provider_stay_in_the_log(make, caplog):
    """They have the ID of the account in them, and the report of the agent is on a page that strangers can see."""
    error = {"error": {"message": "Request too large in organization `org_123`", "code": "rate_limit_exceeded"}}
    with pytest.raises(LLMUnavailable) as e:
        make(httpx.Response(413, json=error)).chat(ASK)
    assert str(e.value) == "HTTP 413 rate_limit_exceeded" and "org_123" in caplog.text


@pytest.mark.parametrize("status", [400, 401, 413])
def test_does_not_repeat_a_request_that_cannot_work(make, status):
    llm = make(httpx.Response(status, text="refused"))
    with pytest.raises(LLMUnavailable, match=f"HTTP {status}"):
        llm.chat(ASK)
    assert len(llm.sent) == 1


def test_unreadable_reply_is_unavailable(make):
    with pytest.raises(LLMUnavailable):
        make(httpx.Response(200, text="no json")).chat(ASK)


def test_missing_key_is_a_clear_error(make):
    with pytest.raises(LLMUnavailable, match="GROQ_API_KEY is empty"):
        make(api_key="").chat(ASK)


def test_the_key_is_not_printed(make):
    assert "secret-key" not in repr(make().settings)


def test_tools_and_schema_together_are_refused(make):
    with pytest.raises(ValueError):
        make().chat(ASK, tools=[{}], schema={"type": "object"})

