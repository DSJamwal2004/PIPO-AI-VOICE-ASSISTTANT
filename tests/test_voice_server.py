"""Voice loop (with a scripted microphone) and the web server / WebSocket API."""

import threading
import time

import numpy as np
import pytest
from fastapi.testclient import TestClient

from pipo.audio.capture import MicError
from pipo.audio.stt import Transcript
from pipo.voice import VoiceLoop, strip_wake_phrase


class ScriptedMic:
    """Returns pre-scripted 'utterances' (strings stand for audio) or raises."""

    def __init__(self, script):
        self.script = list(script)
        self.device = None
        self.cfg = None
        self.listens = 0

    def listen(self, cfg=None):
        self.listens += 1
        time.sleep(0.02)
        if not self.script:
            return None
        item = self.script.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    def abort(self):
        pass

    def finish(self):
        pass


class EchoSTT:
    name = "fake"

    def transcribe(self, audio, initial_prompt=None):
        text = "" if audio is None else str(audio)
        return Transcript(text, "en", 0.01, 1.0)

    def load(self):
        return 0.0


def make_loop(assistant, settings, script):
    loop = VoiceLoop(assistant, settings, assistant.bus, EchoSTT())
    loop.mic = ScriptedMic(script)
    return loop


def wait_for(cond, timeout=5):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.02)
    return False


def users(a):
    return [e.data["text"] for e in a.events if e.type == "user"]


def test_push_to_talk_single_turn(make_assistant, settings):
    a = make_assistant()
    loop = make_loop(a, settings, ["what is 2 plus 3"])
    loop.activate()
    assert wait_for(lambda: any(e.type == "assistant" for e in a.events))
    assert users(a) == ["what is 2 plus 3"] and a.speaker.said[-1].endswith("= 5")
    assert wait_for(lambda: a.state == "idle")


def test_conversation_mode_multiple_turns_then_pauses(make_assistant, settings):
    settings.activation = "conversation"
    a = make_assistant()
    loop = make_loop(a, settings, ["what is 1 plus 1", "what is 2 plus 2", "what time is it", None, None])
    loop.activate()
    assert wait_for(lambda: any("paused" in e.data.get("message", "") for e in a.events if e.type == "info"))
    assert users(a) == ["what is 1 plus 1", "what is 2 plus 2", "what time is it"]


def test_goodbye_ends_conversation_mode(make_assistant, settings):
    settings.activation = "conversation"
    a = make_assistant()
    loop = make_loop(a, settings, ["what is 1 plus 1", "goodbye", "what is 3 plus 3"])
    loop.activate()
    assert wait_for(lambda: any(e.type == "exit_conversation" for e in a.events))
    time.sleep(0.3)
    assert "what is 3 plus 3" not in users(a)


def test_unclear_speech_gives_feedback(make_assistant, settings):
    a = make_assistant()
    loop = make_loop(a, settings, [""])
    loop.activate()
    assert wait_for(lambda: "Sorry, I didn't catch that." in a.speaker.said)


def test_microphone_failure_is_reported_not_fatal(make_assistant, settings):
    a = make_assistant()
    loop = make_loop(a, settings, [MicError("Cannot open microphone: device unavailable")])
    loop.activate()
    assert wait_for(lambda: any(e.type == "error" and "microphone" in e.data["message"] for e in a.events))
    assert a.state == "error"
    loop.mic.script = ["what is 4 plus 4"]  # recovers on the next activation
    loop.activate()
    assert wait_for(lambda: any(s.endswith("= 8") for s in a.speaker.said))


def test_wake_word_mode_only_acts_when_addressed(make_assistant, settings):
    a = make_assistant()
    loop = make_loop(a, settings, ["the tv is too loud", "hey pipo what is 5 plus 5", "random chatter"])
    loop.set_wake_mode(True)
    assert wait_for(lambda: any(s.endswith("= 10") for s in a.speaker.said))
    time.sleep(0.3)
    loop.set_wake_mode(False)
    assert users(a) == ["what is 5 plus 5"]  # the other utterances were discarded


def test_wake_mode_refuses_cloud_stt(make_assistant, settings):
    settings.stt_engine = "groq"
    a = make_assistant()
    loop = make_loop(a, settings, [])
    loop.set_wake_mode(True)
    assert not loop._wake_enabled and any(e.type == "error" for e in a.events)


@pytest.mark.parametrize("text,matched,rest", [
    ("Hey Pipo, what's the time?", True, "what's the time?"),
    ("hey peepo open notepad", True, "open notepad"),
    ("OK Pipo", True, ""),
    ("pipo set a timer", True, "set a timer"),
    ("I was talking to my friend", False, "I was talking to my friend"),
])
def test_strip_wake_phrase(text, matched, rest):
    assert strip_wake_phrase(text, ["hey pipo", "ok pipo", "pipo"]) == (matched, rest)


# -------------------------------------------------------------------- server
@pytest.fixture
def client(settings, tmp_path):
    from pipo.runtime import build_runtime
    from pipo.server.app import create_app

    rt = build_runtime(settings, audio=False, voice=False, db_path=str(tmp_path / "s.db"))
    app = create_app(rt, token="test-token")
    with TestClient(app) as c:
        c.rt = rt
        yield c
    rt.shutdown()


def recv_until(ws, type_, limit=50):
    for _ in range(limit):
        m = ws.receive_json()
        if m["type"] == type_:
            return m
    raise AssertionError(f"no {type_} message")


def test_index_embeds_token_and_security_headers(client):
    r = client.get("/")
    assert r.status_code == 200 and "test-token" in r.text
    assert r.headers["x-frame-options"] == "DENY" and r.headers["cache-control"] == "no-store"
    assert client.get("/api/health").json()["ok"] is True
    assert client.get("/docs").status_code == 404


def test_websocket_rejects_missing_token_and_foreign_origin(client):
    from starlette.websockets import WebSocketDisconnect

    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("/ws?token=wrong") as ws:
            ws.receive_json()
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("/ws?token=test-token", headers={"origin": "https://evil.example"}) as ws:
            ws.receive_json()


def test_websocket_text_turn_and_events(client):
    with client.websocket_connect("/ws?token=test-token", headers={"origin": "http://127.0.0.1:8765"}) as ws:
        hello = ws.receive_json()
        assert hello["type"] == "hello" and "llm_api_key" not in hello["settings"]
        ws.send_json({"type": "text", "text": "what is 9 times 9"})
        assert recv_until(ws, "assistant")["text"].endswith("= 81")


def test_websocket_confirmation_flow(client):
    with client.websocket_connect("/ws?token=test-token") as ws:
        ws.receive_json()
        ws.send_json({"type": "text", "text": "remember that I like chess"})
        recv_until(ws, "assistant")
        ws.send_json({"type": "text", "text": "forget everything"})
        assert "permanently deletes" in recv_until(ws, "confirm")["prompt"]
        ws.send_json({"type": "confirm", "accept": True})
        recv_until(ws, "confirm_resolved")
        assert "cleared" in recv_until(ws, "assistant")["text"]
        ws.send_json({"type": "memory", "action": "facts"})
        assert recv_until(ws, "facts")["facts"] == []


def test_websocket_settings_whitelist(client):
    with client.websocket_connect("/ws?token=test-token") as ws:
        ws.receive_json()
        ws.send_json({"type": "settings", "updates": {"assistant_name": "Nova", "memory_turns": "8"}})
        assert recv_until(ws, "settings_saved")["changed"] == ["assistant_name", "memory_turns"]
        assert client.rt.settings.assistant_name == "Nova"
        ws.send_json({"type": "settings", "updates": {"allowed_dirs": ["C:/"]}})
        assert "cannot be changed" in recv_until(ws, "error")["message"]


def test_websocket_mic_without_voice_reports_error(client):
    with client.websocket_connect("/ws?token=test-token") as ws:
        ws.receive_json()
        ws.send_json({"type": "mic"})
        assert "unavailable" in recv_until(ws, "error")["message"]


def test_websocket_browser_microphone_round_trip(settings, tmp_path):
    """Page declares it can capture → PIPO asks for audio → page streams 16 kHz PCM → Whisper → reply."""
    from .test_audio import noise, synth, trim

    from pipo.audio.stt import WhisperSTT
    from pipo.runtime import build_runtime
    from pipo.server.app import create_app

    rt = build_runtime(settings, audio=False, voice=False, db_path=str(tmp_path / "b.db"))
    rt.voice = VoiceLoop(rt.assistant, settings, rt.bus, WhisperSTT("base", device="cpu", beam_size=1))
    app = create_app(rt, token="t")
    speech = np.concatenate([noise(0.4, 0.001), trim(synth("What is twelve times eight?")), noise(1.6, 0.001, 2)])
    pcm = (np.clip(speech, -1, 1) * 32767).astype("<i2").tobytes()
    try:
        with TestClient(app) as c, c.websocket_connect("/ws?token=t", headers={"origin": "http://testserver"}) as ws:
            recv_until(ws, "hello")
            page = recv_until(ws, "page")["id"]
            ws.send_json({"type": "mic_capable"})
            ws.send_json({"type": "mic"})
            start = recv_until(ws, "mic_capture")
            assert start["active"] is True and start["page"] == page
            for i in range(0, len(pcm), 960):
                ws.send_bytes(pcm[i:i + 960])
            seen = []
            for _ in range(600):
                seen.append(ws.receive_json())
                if seen[-1]["type"] == "assistant":
                    break
            transcript = next(m for m in seen if m["type"] == "transcript")
            assert "12" in transcript["text"] or "twelve" in transcript["text"].lower()
            assert "96" in seen[-1]["text"]
            # capture was switched off when listening ended, before PIPO answered
            assert any(m["type"] == "mic_capture" and m["active"] is False for m in seen)
    finally:
        rt.shutdown()
