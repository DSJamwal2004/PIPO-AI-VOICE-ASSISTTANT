"""`python -m pipo doctor`: verify each subsystem and print what to fix."""

from __future__ import annotations

import platform
import sys
import time

from .config import data_dir, load_settings

OK, WARN, FAIL = "✔", "!", "✘"


def _line(mark: str, label: str, detail: str = "") -> None:
    print(f" {mark} {label:<26} {detail}")


def run_doctor(listen: bool = False, save: bool = False) -> int:
    s = load_settings()
    problems = 0
    print(f"PIPO doctor: Python {platform.python_version()} on {platform.system()} {platform.release()}")
    print(f"   data dir: {data_dir()}\n")

    # Dependencies
    for mod in ("numpy", "sounddevice", "faster_whisper", "webrtcvad", "edge_tts", "miniaudio", "fastapi", "ddgs"):
        try:
            __import__(mod)
            _line(OK, f"import {mod}")
        except Exception as exc:
            _line(FAIL, f"import {mod}", str(exc))
            problems += 1

    # Audio devices
    try:
        import sounddevice as sd

        from .audio.player import pick_input_device

        di, do = sd.default.device
        _line(OK if di is not None and di >= 0 else FAIL, "default microphone",
              sd.query_devices(di)["name"] if di is not None and di >= 0 else "none found")
        mic_dev = pick_input_device(s.input_device, s.output_device)
        if mic_dev is not None and mic_dev != di:
            _line(OK, "PIPO will listen on", sd.query_devices(mic_dev)["name"]
                  + ("" if s.input_device else "  (headset mic paired with headset output)"))
        _line(OK if do is not None and do >= 0 else FAIL, "default speaker",
              sd.query_devices(do)["name"] if do is not None and do >= 0 else "none found")
    except Exception as exc:
        _line(FAIL, "audio devices", str(exc))
        problems += 1

    # Mic capture
    try:
        import numpy as np
        import sounddevice as sd

        from .audio.player import pick_input_device

        mic_dev = pick_input_device(s.input_device, s.output_device)
        try:
            rec = sd.rec(int(0.5 * 16000), samplerate=16000, channels=1, dtype="int16", device=mic_dev)
        except sd.PortAudioError:  # e.g. 44.1 kHz-only MME headset endpoint
            sr = int(sd.query_devices(mic_dev, "input")["default_samplerate"])
            rec = sd.rec(int(0.5 * sr), samplerate=sr, channels=1, dtype="int16", device=mic_dev)
        sd.wait()
        rms = float(np.sqrt(np.mean(rec.astype(np.float32) ** 2)))
        _line(OK if rms > 1 else WARN, "microphone capture", f"0.5 s recorded, level {rms:.0f}"
              + ("" if rms > 1 else " (silent: muted or blocked by Windows privacy settings?)"))
    except Exception as exc:
        _line(FAIL, "microphone capture", f"{exc}  →  check Settings › Privacy › Microphone")
        problems += 1

    # STT
    stt = None
    try:
        from .audio.stt import create_stt

        stt = create_stt(s)
        t = stt.load()
        _line(OK, f"STT ({stt.name})", f"model '{getattr(stt, 'model_name', getattr(stt, 'model', ''))}' ready in {t:.1f}s")
    except Exception as exc:
        _line(FAIL, "STT", str(exc))
        problems += 1

    # TTS
    try:
        from .audio.tts import create_tts

        tts = create_tts(s.tts_engine, s.tts_voice, s.tts_rate, s.tts_voice_hi)
        if tts is None:
            _line(WARN, "TTS", "disabled")
        else:
            t0 = time.perf_counter()
            audio, sr = tts.synthesize("Testing.")
            _line(OK, f"TTS ({tts.name})", f"{len(audio) / sr:.1f}s audio in {time.perf_counter() - t0:.2f}s")
    except Exception as exc:
        _line(FAIL, "TTS", f"{exc} (offline fallback: Windows SAPI)")
        problems += 1

    # Round trip
    if listen and stt is not None:
        try:
            from .audio.capture import EndpointConfig, Microphone

            if save:
                print("   Read this sentence aloud now:\n   “What is the weather in Jammu today? Set a timer for ten minutes.”")
            else:
                print("   Say something now (up to 8 s)…")
            audio = Microphone(s.input_device, EndpointConfig(listen_timeout_s=8, max_utterance_s=8,
                                                                              min_level=s.vad_min_level),
                               output_device=s.output_device).listen()
            if audio is None:
                _line(WARN, "mic → STT", "no speech detected")
            else:
                from .audio.stt import build_prompt

                tr = stt.transcribe(audio, initial_prompt=build_prompt(s))
                _line(OK, "mic → STT", f"“{tr.text}” ({tr.audio_seconds:.1f}s audio, {tr.seconds:.2f}s)")
                if save:
                    import wave

                    import numpy as np

                    path = data_dir() / "voice-sample.wav"
                    with wave.open(str(path), "wb") as w:
                        w.setnchannels(1)
                        w.setsampwidth(2)
                        w.setframerate(16000)
                        w.writeframes((np.clip(audio, -1, 1) * 32767).astype("<i2").tobytes())
                    print(f"   Saved your recording to {path} (only on this PC; delete it any time).")
        except Exception as exc:
            _line(FAIL, "mic → STT", str(exc))
            problems += 1

    # LLM
    provider, base, model, key = s.resolved_llm()
    if provider == "none":
        _line(WARN, "LLM", "disabled (llm_provider=none)")
    else:
        from .llm import OpenAICompatProvider

        llm = OpenAICompatProvider(provider, base, model, key)
        if provider in ("gemini", "groq", "openai", "openrouter") and not key:
            _line(WARN, "LLM", f"{provider}: no API key. Set GEMINI_API_KEY (or PIPO_LLM_API_KEY) in .env")
        else:
            ok, detail = llm.health()
            _line(OK if ok else WARN, f"LLM ({provider})", detail)
            if not ok and provider == "ollama":
                print("     → Install Ollama (https://ollama.com) and run: ollama pull qwen2.5:3b, or set GEMINI_API_KEY.")
        llm.close()

    # Real-time services
    import httpx

    for label, url in (("weather (Open-Meteo)", "https://api.open-meteo.com/v1/forecast?latitude=0&longitude=0&current=temperature_2m"),
                       ("search (DuckDuckGo)", "https://duckduckgo.com/")):
        try:
            r = httpx.get(url, timeout=8)
            _line(OK if r.status_code < 400 else WARN, label, f"HTTP {r.status_code}")
        except Exception as exc:
            _line(WARN, label, f"unreachable ({exc.__class__.__name__})")

    print(f"\n{'All core checks passed.' if not problems else f'{problems} problem(s) found.'}")
    return 0 if not problems else 1


def run_mictest(seconds: float = 8.0) -> int:
    """Live microphone level meter. Nothing is recorded to disk."""
    import numpy as np
    import sounddevice as sd

    from .audio.player import pick_input_device

    s = load_settings()
    dev = pick_input_device(s.input_device, s.output_device)
    name = sd.query_devices(dev if dev is not None else sd.default.device[0])["name"]
    print(f"Microphone: {name}\nSpeak normally for {seconds:.0f} seconds, e.g. “Hey PIPO, what's the weather today?”\n")
    levels: list[float] = []
    block = 1600  # 100 ms at 16 kHz

    def cb(indata, frames, t, status):
        levels.append(float(np.sqrt(np.mean(indata[:, 0].astype(np.float32) ** 2))))

    try:
        with sd.InputStream(samplerate=16000, channels=1, dtype="int16", blocksize=block, device=dev, callback=cb):
            shown = 0
            end = time.time() + seconds
            while time.time() < end:
                time.sleep(0.1)
                while shown < len(levels):
                    lv = levels[shown]
                    bar = "█" * min(50, int(lv / 40))
                    print(f"\r {lv:7.0f} {bar:<50}", end="", flush=True)
                    shown += 1
    except Exception as exc:
        print(f"Cannot open microphone: {exc}")
        return 1
    print()
    if not levels:
        print("No audio received.")
        return 1
    arr = np.array(levels)
    quiet, loud = np.percentile(arr, 20), np.percentile(arr, 95)
    print(f"\nBackground ≈ {quiet:.0f}, speech peaks ≈ {loud:.0f}, PIPO speech threshold = {s.vad_min_level}")
    if loud < 5:
        print("✘ Essentially silent: the mic is muted, blocked or the wrong device. Check Windows Sound › Input.")
        return 1
    if loud < s.vad_min_level * 1.5:
        suggestion = max(5, int(loud / 3))
        print(f"! Your speech is quiet for the current threshold. Set PIPO_VAD_MIN_LEVEL={suggestion} in .env "
              f"(or 'vad_min_level' in Settings), or raise the mic level in Windows Sound settings.")
        return 1
    print("✔ Speech level is fine.")
    return 0


if __name__ == "__main__":
    sys.exit(run_doctor())
