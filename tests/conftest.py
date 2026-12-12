"""Shared fixtures: isolated data dir, a scriptable fake OpenAI-compatible server, runtimes."""

from __future__ import annotations

import json
import os
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


@pytest.fixture(autouse=True)
def isolated_env(tmp_path, monkeypatch):
    """Every test gets its own data dir and no real secrets / .env influence."""
    monkeypatch.setenv("PIPO_DATA_DIR", str(tmp_path / "data"))
    for k in list(os.environ):
        if k.startswith("PIPO_") and k != "PIPO_DATA_DIR" or k in ("GROQ_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY"):
            monkeypatch.delenv(k, raising=False)
    monkeypatch.chdir(tmp_path)
    import pipo.config as cfg

    monkeypatch.setattr(cfg, "_env_file", lambda: None)
    yield


class FakeLLM:
    """A tiny OpenAI-compatible server. Queue responses with .script(); inspect .requests."""

    def __init__(self) -> None:
        self.requests: list[dict] = []
        self.responses: list[dict] = []
        self.models = ["fake-model"]
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):  # silence
                pass

            def do_GET(self):
                if self.path.endswith("/models"):
                    body = json.dumps({"data": [{"id": m} for m in fake.models]}).encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(body)
                else:
                    self.send_response(404)
                    self.end_headers()

            def do_POST(self):
                length = int(self.headers.get("Content-Length", 0))
                req = json.loads(self.rfile.read(length) or b"{}")
                req["_auth"] = self.headers.get("Authorization")
                fake.requests.append(req)
                resp = fake.responses.pop(0) if fake.responses else {"text": "OK."}
                if resp.get("status", 200) != 200:
                    self.send_response(resp["status"])
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(json.dumps(resp.get("body") or {"error": {"message": resp.get("error", "boom")}}).encode())
                    return
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()

                def emit(obj):
                    self.wfile.write(f"data: {json.dumps(obj)}\n\n".encode())
                    self.wfile.flush()

                for piece in resp.get("chunks") or ([resp["text"]] if resp.get("text") else []):
                    emit({"choices": [{"index": 0, "delta": {"content": piece}}]})
                for i, call in enumerate(resp.get("tool_calls", [])):
                    args = json.dumps(call["args"])
                    if resp.get("gemini_style"):
                        # Gemini: no "index", whole call in one delta, plus a thought signature to echo back
                        tc = {"id": f"gcall_{i}", "type": "function",
                              "function": {"name": call["name"], "arguments": args},
                              "extra_content": {"google": {"thought_signature": f"sig-{i}"}}}
                        emit({"choices": [{"index": 0, "delta": {"tool_calls": [tc]}}]})
                        continue
                    # split arguments across two deltas like real providers do
                    emit({"choices": [{"index": 0, "delta": {"tool_calls": [
                        {"index": i, "id": f"call_{i}", "type": "function",
                         "function": {"name": call["name"], "arguments": args[: len(args) // 2]}}]}}]})
                    emit({"choices": [{"index": 0, "delta": {"tool_calls": [
                        {"index": i, "function": {"arguments": args[len(args) // 2:]}}]}}]})
                finish = "tool_calls" if resp.get("tool_calls") else "stop"
                emit({"choices": [{"index": 0, "delta": {}, "finish_reason": finish}]})
                self.wfile.write(b"data: [DONE]\n\n")

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/v1"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def script(self, *responses: dict) -> None:
        self.responses.extend(responses)

    def close(self) -> None:
        self.server.shutdown()


@pytest.fixture
def fake_llm():
    f = FakeLLM()
    yield f
    f.close()


@pytest.fixture
def sandbox(tmp_path):
    d = tmp_path / "sandbox"
    (d / "docs").mkdir(parents=True)
    (d / "docs" / "report.pdf").write_text("pdf")
    (d / "docs" / "notes.txt").write_text("hello")
    (d / "tool.exe").write_text("MZ")
    return d


@pytest.fixture
def settings(sandbox, fake_llm):
    from pipo.config import Settings

    s = Settings()
    s.llm_provider = "custom"
    s.llm_base_url = fake_llm.url
    s.llm_model = "fake-model"
    s.allowed_dirs = [str(sandbox)]
    s.notes_dir = str(sandbox / "notes")
    s.user_name = "Tester"
    return s


class RecordingSpeaker:
    """Stands in for audio.tts.Speaker: records what would be spoken."""

    def __init__(self):
        self.said: list[str] = []
        self.stops = 0
        self.enabled = True
        self.speaking = False
        self.on_state = lambda s: None
        self.on_error = lambda m: None

    def say(self, text):
        self.said.append(text)

    def stop(self):
        self.stops += 1

    def wait_idle(self, timeout=None):
        return True


@pytest.fixture
def make_assistant(settings, tmp_path):
    from pipo.engine import Assistant
    from pipo.events import EventBus
    from pipo.llm import create_llm
    from pipo.memory import MemoryStore
    from pipo.tools import build_registry

    created = []

    def _make(with_llm=True, speaker=True):
        bus = EventBus()
        events = []
        bus.subscribe(events.append)
        mem = MemoryStore(tmp_path / f"m{len(created)}.db")
        llm = create_llm(settings) if with_llm else None
        spk = RecordingSpeaker() if speaker else None
        a = Assistant(settings, bus, mem, build_registry(settings), llm, spk)
        a.events = events  # type: ignore[attr-defined]
        created.append(a)
        return a

    yield _make
    for a in created:
        a.shutdown()
