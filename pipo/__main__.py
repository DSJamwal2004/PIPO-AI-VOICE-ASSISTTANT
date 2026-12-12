"""PIPO command line.

    python -m pipo                 start the web UI (default: serve)
    python -m pipo chat            text chat in the terminal (add --speak for voice output)
    python -m pipo voice           voice mode in the terminal (Enter to talk)
    python -m pipo devices         list audio devices
    python -m pipo mictest         live microphone level meter (find the right sensitivity)
    python -m pipo doctor          check microphone, speaker, models, LLM and network services
    python -m pipo say "hello"     speak a sentence with the configured TTS
"""

from __future__ import annotations

import argparse
import logging
import sys
import time
import webbrowser

from . import __version__
from .config import load_settings
from .logging_setup import setup_logging

log = logging.getLogger("pipo")


def _force_utf8() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
        except (AttributeError, ValueError):
            pass


def cmd_serve(args: argparse.Namespace) -> int:
    import uvicorn

    from .runtime import build_runtime
    from .server.app import create_app

    s = load_settings()
    if args.port:
        s.port = args.port
    rt = build_runtime(s, audio=not args.no_audio, voice=not args.no_audio)
    for w in rt.warnings:
        log.warning(w)
    if rt.stt is not None and getattr(rt.stt, "name", "") == "whisper" and not args.lazy:
        log.info("Loading Whisper '%s' model…", s.whisper_model)
        try:
            log.info("Whisper ready in %.1fs", rt.stt.load())
        except Exception as exc:  # keep the UI usable by text
            log.error("Whisper failed to load: %s", exc)
            rt.warnings.append(f"Speech recognition unavailable: {exc}")
    app = create_app(rt)
    url = f"http://{s.host}:{s.port}/"
    log.info("PIPO %s ready at %s (LLM: %s)", __version__, url, rt.llm_label())
    if not args.no_browser:
        def _open() -> None:
            time.sleep(1.0)
            if args.app and sys.platform == "win32":
                import shutil
                import subprocess

                for exe in ("msedge", "chrome"):
                    path = shutil.which(exe) or {
                        "msedge": r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"}.get(exe)
                    if path:
                        subprocess.Popen([path, f"--app={url}", "--window-size=1000,820"])
                        return
            webbrowser.open(url)
        import threading

        threading.Thread(target=_open, daemon=True).start()
    try:
        uvicorn.run(app, host=s.host, port=s.port, log_level="warning")
    finally:
        rt.shutdown()
    return 0


def cmd_chat(args: argparse.Namespace) -> int:
    from .runtime import build_runtime

    rt = build_runtime(audio=args.speak, voice=False)
    for w in rt.warnings:
        print(f"[!] {w}")
    name = rt.settings.assistant_name
    print(f"{name} {__version__}: LLM {rt.llm_label()}. Type 'quit' to exit.\n")

    def on_event(ev) -> None:
        if ev.type == "assistant_delta":
            print(ev.data["text"], end="", flush=True)
        elif ev.type == "confirm":
            print(f"\n[confirm] {ev.data['prompt']} (yes/no)")
        elif ev.type == "tool" and ev.data.get("status") == "running":
            print(f"  [tool] {ev.data['name']}")
        elif ev.type == "reminder":
            print(f"\n⏰ {ev.data['message']}\nYou: ", end="", flush=True)
        elif ev.type == "error":
            print(f"\n[error] {ev.data['message']}")

    rt.bus.subscribe(on_event)
    streamed = {"any": False}
    rt.bus.subscribe(lambda ev: streamed.__setitem__("any", True) if ev.type == "assistant_delta" else None)
    try:
        while True:
            try:
                text = input("You: ").strip()
            except EOFError:
                break
            if text.lower() in ("quit", "exit", ":q"):
                break
            if not text:
                continue
            streamed["any"] = False
            print(f"{name}: ", end="", flush=True)
            reply = rt.assistant.handle_text(text)
            print("" if streamed["any"] else reply)
            print()
            if args.speak:
                rt.assistant.wait_until_quiet(timeout=120)
    except KeyboardInterrupt:
        pass
    finally:
        rt.shutdown()
    return 0


def cmd_voice(args: argparse.Namespace) -> int:
    from .runtime import build_runtime

    s = load_settings()
    if args.conversation:
        s.activation = "conversation"
    rt = build_runtime(s, audio=True, voice=True)
    for w in rt.warnings:
        print(f"[!] {w}")
    if rt.voice is None:
        print("Voice input is unavailable.")
        return 1
    print(f"Loading speech recognition… ", end="", flush=True)
    print(f"ready in {rt.stt.load():.1f}s")
    print(f"LLM: {rt.llm_label()}. Press Enter to talk, Ctrl+C to quit.")

    def on_event(ev) -> None:
        t = ev.type
        if t == "state" and ev.data["state"] in ("listening", "transcribing", "thinking", "speaking"):
            print(f"  … {ev.data['state']}")
        elif t == "user":
            print(f"You: {ev.data['text']}")
        elif t == "assistant":
            print(f"{s.assistant_name}: {ev.data['text']}")
        elif t in ("info", "error"):
            print(f"[{t}] {ev.data['message']}")
        elif t == "confirm":
            print("[confirm] say 'yes' or 'no' after pressing Enter")

    rt.bus.subscribe(on_event)
    try:
        while True:
            input()
            rt.voice.activate()
            time.sleep(0.3)
            while rt.voice.active or rt.assistant.state not in ("idle", "error"):
                time.sleep(0.1)
    except (KeyboardInterrupt, EOFError):
        pass
    finally:
        rt.shutdown()
    return 0


def cmd_devices(args: argparse.Namespace) -> int:
    import sounddevice as sd

    print(sd.query_devices())
    print(f"\nDefault (input, output): {sd.default.device}")
    print("Set PIPO_INPUT_DEVICE / PIPO_OUTPUT_DEVICE (index or name part) or choose in the UI settings.")
    return 0


def cmd_say(args: argparse.Namespace) -> int:
    from .audio.player import AudioPlayer
    from .audio.tts import SapiTTS, create_tts

    s = load_settings()
    engine = create_tts(args.engine or s.tts_engine, s.tts_voice, s.tts_rate) or SapiTTS()
    t0 = time.perf_counter()
    audio, sr = engine.synthesize(" ".join(args.text))
    print(f"synthesised {len(audio) / sr:.1f}s of audio with {engine.name} in {time.perf_counter() - t0:.2f}s")
    AudioPlayer(s.output_device).play(audio, sr)
    return 0


def cmd_mictest(args: argparse.Namespace) -> int:
    from .doctor import run_mictest

    return run_mictest(args.seconds)


def cmd_doctor(args: argparse.Namespace) -> int:
    from .doctor import run_doctor

    return run_doctor(listen=args.listen, save=args.save)


def main(argv: list[str] | None = None) -> int:
    _force_utf8()
    p = argparse.ArgumentParser(prog="pipo", description="PIPO AI voice assistant")
    p.add_argument("--version", action="version", version=f"PIPO {__version__}")
    p.add_argument("--debug", action="store_true", help="verbose logging")
    sub = p.add_subparsers(dest="cmd")
    sp = sub.add_parser("serve", help="start the web UI (default)")
    sp.add_argument("--port", type=int, default=0)
    sp.add_argument("--no-browser", action="store_true")
    sp.add_argument("--app", action="store_true", help="open in an app-style Edge/Chrome window")
    sp.add_argument("--no-audio", action="store_true", help="text only (no mic/speaker)")
    sp.add_argument("--lazy", action="store_true", help="load Whisper on first use instead of at startup")
    sc = sub.add_parser("chat", help="text chat in the terminal")
    sc.add_argument("--speak", action="store_true", help="also speak replies")
    sv = sub.add_parser("voice", help="voice mode in the terminal")
    sv.add_argument("--conversation", action="store_true", help="keep listening after each reply")
    sub.add_parser("devices", help="list audio devices")
    sd_ = sub.add_parser("doctor", help="diagnose setup")
    sd_.add_argument("--listen", action="store_true", help="also record one sentence from the mic and transcribe it")
    sd_.add_argument("--save", action="store_true",
                     help="with --listen: read a test sentence and keep the recording as data/voice-sample.wav")
    sm = sub.add_parser("mictest", help="live microphone level meter")
    sm.add_argument("--seconds", type=float, default=8.0)
    ss = sub.add_parser("say", help="speak text with TTS")
    ss.add_argument("text", nargs="+")
    ss.add_argument("--engine", choices=["edge", "sapi"])
    args = p.parse_args(argv)
    setup_logging("DEBUG" if args.debug else "INFO", to_file=args.cmd in (None, "serve"))
    if args.cmd is None:
        args = p.parse_args(["serve"] + (argv or sys.argv[1:]))
    handlers = {"serve": cmd_serve, "chat": cmd_chat, "voice": cmd_voice, "devices": cmd_devices,
                "say": cmd_say, "doctor": cmd_doctor, "mictest": cmd_mictest}
    return handlers[args.cmd](args)


if __name__ == "__main__":
    sys.exit(main())
