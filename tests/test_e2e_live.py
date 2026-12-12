"""End-to-end and live-provider tests.

* network: real Open-Meteo / DuckDuckGo / edge-tts calls.
* E2E: synthetic speech → frame pipeline + VAD → Whisper → router/LLM/tools → real TTS → player,
  several turns in a row, with no restart.
* audio_hw: real speaker playback; runs only with PIPO_HW_TESTS=1.
"""

import os
import time

import numpy as np
import pytest

from pipo.config import Settings
from pipo.events import EventBus
from pipo.memory import MemoryStore
from pipo.tools import ToolContext, build_registry

from .test_audio import FakePlayer, endpoint, noise, silence, synth, wer


@pytest.fixture
def live_ctx(tmp_path):
    s = Settings()
    mem = MemoryStore(tmp_path / "l.db")
    yield build_registry(s), ToolContext(s, mem, EventBus())
    mem.close()


def run(reg, ctx, tool_name, **args):
    tool, params = reg.validate(tool_name, args)
    return reg.execute(tool, params, ctx)


@pytest.mark.network
def test_live_weather(live_ctx):
    reg, ctx = live_ctx
    res = run(reg, ctx, "get_weather", location="Bhopal")
    assert res.ok, res.say
    assert "°C" in res.say and res.data["observed"] and "Bhopal" in res.data["place"]
    bad = run(reg, ctx, "get_weather", location="Qwxzzyplace")
    assert not bad.ok and "couldn't find" in bad.say


@pytest.mark.network
def test_live_web_search_has_sources(live_ctx):
    reg, ctx = live_ctx
    res = run(reg, ctx, "web_search", query="Python programming language", max_results=3)
    assert res.ok, res.say
    assert res.sources and all(s["url"].startswith("http") for s in res.sources)


@pytest.mark.network
def test_live_news(live_ctx):
    reg, ctx = live_ctx
    res = run(reg, ctx, "get_news", topic="technology")
    assert res.ok, res.say
    assert res.data["articles"] and res.data["articles"][0]["url"].startswith("http")


def test_network_failure_is_reported(live_ctx, monkeypatch):
    import httpx

    reg, ctx = live_ctx

    def boom(*a, **k):
        raise httpx.ConnectError("offline")

    monkeypatch.setattr(httpx.Client, "get", boom)
    res = run(reg, ctx, "get_weather", location="Paris")
    assert not res.ok and "couldn't reach the weather service" in res.say


@pytest.mark.network
@pytest.mark.slow
def test_end_to_end_voice_turns(tmp_path, fake_llm, settings):
    """Three consecutive spoken requests through the full pipeline without restarting anything."""
    from pipo.audio.stt import WhisperSTT
    from pipo.audio.tts import EdgeTTS, Speaker
    from pipo.engine import Assistant
    from pipo.llm import create_llm

    stt = WhisperSTT("base", "cpu", "int8", "en")
    player = FakePlayer()
    bus = EventBus()
    events = []
    bus.subscribe(events.append)
    speaker = Speaker(EdgeTTS("en-US-AriaNeural"), player)
    assistant = Assistant(settings, bus, MemoryStore(tmp_path / "e2e.db"), build_registry(settings),
                          create_llm(settings), speaker)
    fake_llm.script({"text": "Photosynthesis is how plants turn sunlight into food. They use carbon dioxide and water."},
                    {"text": "It happens mainly in the leaves."})
    turns = [
        ("What is twelve times eight?", lambda r: r.endswith("= 96")),
        ("Explain photosynthesis.", lambda r: r.startswith("Photosynthesis")),
        ("Where does it happen?", lambda r: "leaves" in r),
    ]
    timings = []
    for spoken, check in turns:
        audio_in = np.concatenate([noise(0.6, 0.003), synth(spoken), noise(1.2, 0.003, 5)])
        t0 = time.perf_counter()
        ep = endpoint(audio_in)
        tr = stt.transcribe(ep.audio())
        t_stt = time.perf_counter() - t0
        assert wer(spoken, tr.text) <= 0.34, tr.text
        reply = assistant.handle_text(tr.text, source="voice")
        assert check(reply), (tr.text, reply)
        t_reply = time.perf_counter() - t0
        assert speaker.wait_idle(30)
        timings.append((tr.text, round(t_stt, 2), round(t_reply, 2)))
    print("\nE2E timings (transcript, stt_s, reply_ready_s):", timings)
    # follow-up context reached the LLM
    last = fake_llm.requests[-1]["messages"]
    assert any("Photosynthesis is how plants" in m.get("content", "") for m in last if m["role"] == "assistant")
    assert len(player.played) >= 4  # several sentences were actually synthesised and played
    assistant.shutdown()


@pytest.mark.audio_hw
@pytest.mark.skipif(os.environ.get("PIPO_HW_TESTS") != "1", reason="set PIPO_HW_TESTS=1 to use the real speaker")
def test_real_speaker_playback():
    from pipo.audio.player import AudioPlayer
    from pipo.audio.tts import EdgeTTS

    audio, sr = EdgeTTS().synthesize("PIPO speaker test.")
    assert AudioPlayer().play(audio * 0.5, sr) is True
