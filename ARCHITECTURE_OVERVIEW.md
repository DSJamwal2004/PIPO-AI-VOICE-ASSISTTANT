# PIPO — Architecture Overview

## 1. Legacy architecture (as found)

```
PyQt5 GUI ──(writes Mic.data / reads Status.data, Responses.data every 5 ms)──┐
                                                                             ▼
Main.py worker thread ─ polls Mic.data ─► Selenium+Chrome WebSpeech (STT, Google cloud)
      │                                    │
      ▼                                    ▼
Cohere command-r-plus "DMM" classifier ─► "general/realtime/open/…" strings
      ├─► Groq llama3-70b (chat)          (decommissioned)
      ├─► googlesearch scrape → Groq      (decommissioned model)
      ├─► AppOpener / pywhatkit / keyboard (automation, no permissions)
      └─► subprocess ImageGeneration.py (polls file; typo'd path means it never runs)
edge-tts → Data/speech.mp3 → pygame (whole reply synthesised first)
```

The legacy code is kept unchanged under `legacy/` (see `legacy/README.md`).

## 2. New architecture (implemented)

A single local Python process (`python -m pipo`) with a small core and pluggable providers.
It is reached through a **local web UI** (FastAPI + WebSocket, bound to 127.0.0.1) or a **terminal
CLI**. Audio is captured and played **server-side** with `sounddevice`, so the assistant behaves
the same whichever interface is used.

```
        ┌────────────── Interfaces ──────────────┐
        │ Web UI (browser, 127.0.0.1)  │  CLI     │
        └──────────────┬───────────────┴────┬────┘
                       │ WebSocket events   │ direct calls
                       ▼                    ▼
              ┌──────────────── Assistant (engine.py) ────────────────┐
 Mic ─► Capture+VAD ─► STT ─► text ─►  Router (rules) ──┐             │
 (audio/)              (faster-whisper │                ▼             │
                        or Groq)       │       ToolRegistry ─► Permission/Confirm ─► Tool
                                       │                ▲             │
                                       └─► LLM provider ┘ (function calling, streamed)
                                           (Groq / Ollama / any OpenAI-compatible)
                       ◄──── sentence chunker ◄──── streamed tokens
 Speaker ◄─ Player ◄─ TTS queue (edge-tts online │ Windows SAPI offline)
                                       │
                                  MemoryStore (SQLite: conversations, messages, facts, audit log)
```

### Components

| Module | Responsibility |
|---|---|
| `pipo/config.py` | Settings: defaults, then `data/settings.json` (UI-editable, no secrets), then env / `.env` (secrets, legacy names). |
| `pipo/events.py` | Thread-safe event bus. Every state change, transcript, token, tool call and confirmation is an event. |
| `pipo/engine.py` | `Assistant`: one turn = route, then tools or LLM, then stream. Owns the state machine (idle, listening, transcribing, thinking, tool, speaking, error) and pending confirmations. |
| `pipo/router.py` | Deterministic intent rules for high-confidence commands (time, maths, open, search, volume, stop, memory, timers, confirm/cancel). Runs in microseconds with no network. |
| `pipo/llm/` | `LLMProvider` interface. `OpenAICompatProvider` covers Groq, Ollama, LM Studio, OpenRouter and OpenAI (streaming + tool calls over SSE with `httpx`). |
| `pipo/tools/` | `Tool` base (name, description, JSON-schema params validated by pydantic, `risk` level), `ToolRegistry`, built-in tools. |
| `pipo/memory.py` | SQLite store: conversations, messages, user-approved facts, tool audit log; trimming of the context window; clear/export. |
| `pipo/audio/` | `capture.py` (mic stream + webrtcvad endpointing), `stt.py` (faster-whisper local / Groq Whisper cloud), `tts.py` (edge-tts / SAPI), `player.py` (interruptible playback). |
| `pipo/voice.py` | Voice loop: push-to-talk, continuous conversation, optional wake phrase. Half-duplex: the mic is gated while PIPO speaks, so it never hears itself. |
| `pipo/server/` | FastAPI app, WebSocket protocol, static UI. Origin check + per-launch token. |
| `pipo/__main__.py` | CLI: `serve`, `chat`, `voice`, `devices`, `doctor`, `say`. |

### Request routing (intent recognition)
1. **Pending confirmation?** "yes / confirm / do it" executes it; anything else cancels it.
2. **Rule router**: deterministic, validated intents run their tool directly. This also covers "stop", "clear memory" and timers.
3. **LLM with tools**: everything else. The model sees the tool schemas and may call
   `web_search`, `get_weather`, `get_news`, `open_app`, `list_files`, etc. Every call is validated
   against its schema, checked against its risk level, and **never** passed to a shell.
4. **No LLM configured**: general questions fall back to a web-search summary, labelled as such.

### Risk levels
`SAFE` (time, maths, search, open website), `SENSITIVE` (close app, create files, run approved
script), `DESTRUCTIVE` (delete to Recycle Bin). SENSITIVE and DESTRUCTIVE need explicit
confirmation by voice ("yes") or a UI button. Unknown or ambiguous requests are never executed.

## 3. Architecture decision records

### ADR-1 STT: Selenium/Chrome Web Speech → faster-whisper (local), Groq Whisper (optional cloud)
- **Problem**: needs Chrome + driver download; busy-loop; cuts speech off; audio sent to Google without disclosure.
- **Alternatives**: openai-whisper (PyTorch, heavy), Vosk (lighter, clearly less accurate), cloud APIs (cost, privacy).
- **Decision**: faster-whisper (CTranslate2, int8 on CPU) is the default and runs fully offline. Groq's
  OpenAI-compatible `/audio/transcriptions` is an option for very low latency when a key is set.
- **Limitations**: first run downloads model weights (base ≈ 142 MB). CUDA needs cuBLAS/cuDNN DLLs; without them it falls back to CPU automatically.

### ADR-2 TTS: keep edge-tts, stream it, add offline SAPI fallback
- edge-tts was the existing choice: natural neural voices, free, and the benchmark showed ~1.2 s latency.
  It is an unofficial Microsoft endpoint and needs internet.
- **Change**: synthesise **per sentence** while the LLM is still generating; decode MP3 in memory
  (`miniaudio`); play through `sounddevice` with instant interrupt. Windows SAPI (`pyttsx3`) is the
  automatic offline fallback. Piper is a candidate for future higher-quality offline voices.

### ADR-3 LLM: Cohere + Groq (dead models) → provider abstraction over the OpenAI-compatible API
- One HTTP client covers Groq (free tier, very fast), Ollama (local, private) and any compatible
  service. Default: Groq `openai/gpt-oss-20b`, which Groq lists as a supported tool-calling model; swap
  to `openai/gpt-oss-120b` for higher quality. Local: Ollama `qwen2.5:3b` fits the 4 GB GTX 1650.
- The separate Cohere classifier call is **removed**: the rules plus native tool calling do the same
  routing in one LLM round-trip (or zero for rule-matched commands).

### ADR-4 UI: PyQt5 file-polling GUI → local web UI over WebSocket
- **Problem**: IPC through files polled every 5 ms; shows only the last message; dead buttons; 13 MB GIF.
- **Alternatives**: PySide6 rewrite (heavier to test, still needs a proper IPC layer); tray-only app.
- **Decision**: FastAPI server on 127.0.0.1 with a single-page UI: transcript, live state indicator,
  stop control, confirmations, memory and settings panels. It is testable and the app runs headless too.
  It opens in the default browser, or in an app-style window with `--app` (Edge/Chrome app mode).

### ADR-5 Real-time data: Google scraping → structured, keyless providers
- `ddgs` (DuckDuckGo) for web and news search, Open-Meteo for weather and geocoding (free, no key).
  Results carry sources, and failures are reported, not hidden.

### ADR-6 Memory: unbounded JSON log → SQLite
- Conversations, a bounded context window (last N turns within a character budget), explicit
  "remember that …" facts, a tool audit log, and clear/export controls.

### ADR-7 Image generation: removed from the default build
- The legacy endpoint (`api-inference.huggingface.co`) is retired and the code path could never run
  (typo'd IPC file). Re-adding it as a tool that needs a key is listed in the implementation plan backlog.

### ADR-8 Emotion/sentiment
- No emotion model exists in the repo. A model on the user's cache (`dair-ai/emotion` dataset) suggests
  past experiments outside this repository. Inferring mood is not part of this build, to avoid
  unsupported conclusions about the user. The router/LLM design leaves room for an optional module later.
