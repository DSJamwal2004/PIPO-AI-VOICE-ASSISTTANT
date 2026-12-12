"""LLM client and the assistant engine, against a real local OpenAI-compatible HTTP server."""

import json
import time

from pipo.llm import LLMError, OpenAICompatProvider
from pipo.speech_text import SentenceChunker, speakable


# ------------------------------------------------------------------ provider
def test_stream_text_and_auth_header(fake_llm):
    fake_llm.script({"chunks": ["Hel", "lo ", "there."]})
    p = OpenAICompatProvider("custom", fake_llm.url, "fake-model", "secret-key")
    events = list(p.stream_chat([{"role": "user", "content": "hi"}]))
    assert "".join(e.text for e in events if e.kind == "text") == "Hello there."
    assert events[-1].kind == "done"
    assert fake_llm.requests[0]["_auth"] == "Bearer secret-key"
    assert fake_llm.requests[0]["stream"] is True
    assert "secret-key" not in repr(p)


def test_stream_tool_call_arguments_are_reassembled(fake_llm):
    fake_llm.script({"tool_calls": [{"name": "get_weather", "args": {"location": "Mumbai"}},
                                    {"name": "calculate", "args": {"expression": "2+2"}}]})
    p = OpenAICompatProvider("custom", fake_llm.url, "fake-model")
    calls = [e for e in p.stream_chat([{"role": "user", "content": "x"}], tools=[{"type": "function"}])
             if e.kind == "tool_calls"][0].tool_calls
    assert [(c.name, c.parsed_args()) for c in calls] == [("get_weather", {"location": "Mumbai"}),
                                                         ("calculate", {"expression": "2+2"})]


def test_http_errors_raise_llm_error(fake_llm):
    fake_llm.script({"status": 401, "error": "Invalid API Key"})
    p = OpenAICompatProvider("custom", fake_llm.url, "fake-model")
    try:
        list(p.stream_chat([{"role": "user", "content": "x"}]))
        raise AssertionError("expected LLMError")
    except LLMError as exc:
        assert "401" in str(exc) and "Invalid API Key" in str(exc)


def test_unreachable_and_health(fake_llm):
    p = OpenAICompatProvider("custom", "http://127.0.0.1:9/v1", "m", timeout=2)
    ok, detail = p.health()
    assert not ok and "cannot reach" in detail
    good = OpenAICompatProvider("custom", fake_llm.url, "fake-model")
    assert good.health()[0]
    wrong = OpenAICompatProvider("custom", fake_llm.url, "gpt-9000")
    ok, detail = wrong.health()
    assert not ok and "not offered" in detail


# ------------------------------------------------------------- speech text
def test_sentence_chunker_streams_sentences_early():
    c = SentenceChunker()
    out = []
    for piece in ["The capital", " of France is Paris. It is", " known for the Eiffel Tower. And", " more"]:
        out += c.feed(piece)
    out += c.flush()
    assert out == ["The capital of France is Paris.", "It is known for the Eiffel Tower.", "And more"]


def test_speakable_strips_markdown_and_code():
    s = speakable("**Bold** and `code`:\n```python\nprint(1)\n```\n- item one\nSee https://x.com now. 25°C")
    assert "**" not in s and "```" not in s and "https" not in s and "code on screen" in s
    assert "degrees Celsius" in s


# -------------------------------------------------------------------- engine
def test_rule_commands_bypass_llm(make_assistant, fake_llm):
    a = make_assistant()
    reply = a.handle_text("what is 6 times 7")
    assert reply.endswith("= 42") and fake_llm.requests == []
    assert a.speaker.said == ["6 * 7 = 42"]


def test_llm_chat_streams_and_speaks_by_sentence(make_assistant, fake_llm):
    fake_llm.script({"chunks": ["Python is a programming language. ", "It was created by Guido van Rossum."]})
    a = make_assistant()
    reply = a.handle_text("what is python")
    assert reply == "Python is a programming language. It was created by Guido van Rossum."
    assert a.speaker.said == ["Python is a programming language.", "It was created by Guido van Rossum."]
    deltas = [e for e in a.events if e.type == "assistant_delta"]
    assert len(deltas) == 2
    sent = fake_llm.requests[0]
    assert sent["messages"][0]["role"] == "system" and "Tester" in sent["messages"][0]["content"]
    assert sent["messages"][-1] == {"role": "user", "content": "what is python"}
    assert any(t["function"]["name"] == "web_search" for t in sent["tools"])


def test_follow_up_questions_carry_context(make_assistant, fake_llm):
    fake_llm.script({"text": "Akbar was a Mughal emperor."}, {"text": "He ruled from 1556 to 1605."})
    a = make_assistant()
    a.handle_text("who was akbar")
    a.handle_text("when did he rule")
    msgs = fake_llm.requests[1]["messages"]
    assert [m["content"] for m in msgs[1:]] == ["who was akbar", "Akbar was a Mughal emperor.", "when did he rule"]


def test_llm_tool_call_round_trip(make_assistant, fake_llm):
    fake_llm.script({"tool_calls": [{"name": "calculate", "args": {"expression": "1234*5678"}}]},
                    {"text": "That's 7,006,652."})
    a = make_assistant()
    reply = a.handle_text("multiply 1234 by 5678 and explain")
    assert reply == "That's 7,006,652."
    second = fake_llm.requests[1]["messages"]
    tool_msg = [m for m in second if m["role"] == "tool"][0]
    assert json.loads(tool_msg["content"])["data"]["result"] == 7006652
    assert second[-2]["tool_calls"][0]["function"]["name"] == "calculate"


def test_llm_invalid_tool_is_reported_back_not_executed(make_assistant, fake_llm):
    fake_llm.script({"tool_calls": [{"name": "run_shell", "args": {"cmd": "del /s C:\\"}}]},
                    {"text": "I can't do that."})
    a = make_assistant()
    assert a.handle_text("wipe my disk") == "I can't do that."
    tool_msg = [m for m in fake_llm.requests[1]["messages"] if m["role"] == "tool"][0]
    assert "Unknown tool" in tool_msg["content"]


def test_llm_destructive_tool_waits_for_confirmation(make_assistant, fake_llm, sandbox, monkeypatch):
    import send2trash

    trashed = []
    monkeypatch.setattr(send2trash, "send2trash", lambda p: trashed.append(p))
    target = sandbox / "docs" / "report.pdf"
    fake_llm.script({"tool_calls": [{"name": "delete_path", "args": {"path": str(target)}}]})
    a = make_assistant()
    reply = a.handle_text("delete the report pdf in docs")
    assert "Recycle Bin" in reply and trashed == []
    assert any(e.type == "confirm" for e in a.events)
    reply = a.handle_text("yes")
    assert trashed == [str(target.resolve())] and "Moved report.pdf" in reply
    assert len(fake_llm.requests) == 1  # confirmation is handled without another LLM call


def test_confirmation_can_be_declined_and_new_request_cancels(make_assistant, fake_llm, sandbox):
    a = make_assistant()
    a.handle_text("forget everything")
    assert a.pending is not None
    assert a.handle_text("no") == "Okay, I won't do that." and a.pending is None
    a.handle_text("forget everything")
    reply = a.handle_text("what is 2 plus 2")  # unrelated request drops the pending action
    assert a.pending is None and reply.endswith("= 4")


def test_llm_error_is_honest(make_assistant, fake_llm):
    fake_llm.script({"status": 500, "error": "model overloaded"})
    a = make_assistant()
    reply = a.handle_text("tell me something interesting")
    assert "couldn't reach the language model" in reply and "overloaded" in reply
    assert any(e.type == "error" for e in a.events)


def test_no_llm_fallback_is_labelled(make_assistant, monkeypatch):
    from pipo.tools import web

    class FakeDDGS:
        def text(self, q, max_results=5):
            return [{"title": "Delhi - Wikipedia", "href": "https://en.wikipedia.org/wiki/Delhi",
                     "body": "Delhi is the capital of India."}]

    monkeypatch.setattr(web, "_ddgs", lambda: FakeDDGS())
    a = make_assistant(with_llm=False)
    reply = a.handle_text("what is the capital of india?")
    assert "don't have a language model" in reply and "en.wikipedia.org" in reply
    assert "Hello, Tester" in a.handle_text("hello")
    assert "language model" in a.handle_text("write me a poem")


def test_stop_interrupts_speech_and_new_turn_interrupts_previous(make_assistant, fake_llm):
    a = make_assistant()
    a.handle_text("what time is it")
    stops = a.speaker.stops
    a.handle_text("stop")
    assert a.speaker.stops > stops
    assert "stop" not in [m["content"] for m in a.memory.current_messages()]


def test_timer_fires_and_is_announced(make_assistant):
    a = make_assistant()
    a.handle_text("set a timer for 1 second to stretch")
    time.sleep(1.6)
    assert any(e.type == "reminder" and e.data["message"] == "stretch" for e in a.events)
    assert "Reminder: stretch" in a.speaker.said


def test_exit_and_new_chat(make_assistant):
    a = make_assistant()
    a.handle_text("what time is it")
    assert "Goodbye" in a.handle_text("goodbye")
    assert any(e.type == "exit_conversation" for e in a.events)
    old = a.memory.conversation_id
    a.handle_text("new conversation")
    assert a.memory.conversation_id != old and a.memory.context_window(10, 1000) == []


def test_state_transitions(make_assistant, fake_llm):
    fake_llm.script({"tool_calls": [{"name": "get_datetime", "args": {}}]}, {"text": "It is noon."})
    a = make_assistant()
    a.handle_text("what's the time in a fancy way")
    states = [e.data["state"] for e in a.events if e.type == "state"]
    assert states[0] == "thinking" and "tool" in states and states[-1] == "idle"


def test_gemini_style_tool_calls_without_index_and_signature_echo(make_assistant, fake_llm):
    fake_llm.script({"gemini_style": True, "tool_calls": [{"name": "calculate", "args": {"expression": "6*7"}},
                                                          {"name": "get_datetime", "args": {}}]},
                    {"text": "42, and it's noon."})
    a = make_assistant()
    assert a.handle_text("what is six times seven and what time is it, in words") == "42, and it's noon."
    second = fake_llm.requests[1]["messages"]
    calls = [m for m in second if m.get("tool_calls")][0]["tool_calls"]
    assert [c["function"]["name"] for c in calls] == ["calculate", "get_datetime"]
    assert calls[0]["extra_content"]["google"]["thought_signature"] == "sig-0"
    assert [m["tool_call_id"] for m in second if m["role"] == "tool"] == ["gcall_0", "gcall_1"]


def test_gemini_preset_sends_reasoning_effort(fake_llm, settings):
    from pipo.llm import create_llm

    settings.llm_provider = "gemini"
    settings.llm_base_url = fake_llm.url
    settings.llm_model = ""
    settings.gemini_api_key = "AIza-test-key"
    fake_llm.models = ["gemini-3.5-flash-lite"]
    fake_llm.script({"text": "Hi."})
    llm = create_llm(settings)
    assert llm.model == "gemini-3.5-flash-lite"
    llm.complete([{"role": "user", "content": "hi"}])
    req = fake_llm.requests[0]
    assert req["reasoning_effort"] == "low" and req["_auth"] == "Bearer AIza-test-key"


def test_rate_limit_gives_clear_message(make_assistant, fake_llm):
    fake_llm.script({"status": 429, "body": [{"error": {"code": 429, "message": "quota", "details": [
        {"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": "38s"}]}}]})
    a = make_assistant()
    out = a.handle_text("tell me a story about a robot bird")
    assert "usage limit" in out and "39 seconds" in out


def test_llm_tool_loop_ends_with_a_real_answer(make_assistant, fake_llm):
    """A model that keeps calling tools gets one last round without tools, instead of PIPO saying 'Done.'."""
    from pipo.engine import MAX_TOOL_ROUNDS

    loop = {"tool_calls": [{"name": "calculate", "args": {"expression": "2+2"}}]}
    fake_llm.script(*([loop] * MAX_TOOL_ROUNDS), {"text": "It's 4."})
    a = make_assistant()
    assert a.handle_text("what is two plus two, keep checking") == "It's 4."
    assert len(fake_llm.requests) == MAX_TOOL_ROUNDS + 1
    assert "tools" not in fake_llm.requests[-1] and "tools" in fake_llm.requests[0]


def test_system_prompt_asks_for_the_users_language(make_assistant, fake_llm, settings):
    a = make_assistant()
    settings.language = "en,hi"
    assert "Devanagari" in a.system_prompt()
    settings.language = "en"
    assert "Devanagari" not in a.system_prompt()
