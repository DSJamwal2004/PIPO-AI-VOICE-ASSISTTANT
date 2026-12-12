# PIPO — Implementation Plan

Priorities: P0 = needed for a working assistant, P1 = important, P2 = backlog.
Status reflects the end of this work session; see `PROJECT_STATUS.md` and `TEST_REPORT.md`.

## Measurements behind the decisions (this machine, CPU int8)
| Whisper model | 3–4.6 s of speech → transcription time | Accuracy on 3 test phrases |
|---|---|---|
| tiny (75 MB) | 0.33–0.37 s | 2/3 exact (misheard "lo-fi") |
| **base (142 MB)** | **0.63–0.66 s** | 2/3 exact (misheard "lo-fi") |
| small (494 MB) | 2.0–2.2 s | 2/3 exact (misheard "lo-fi") |

So `base` is the default: good accuracy at about 0.15 × real-time. `tiny` is offered for slow machines.
edge-tts: about 1.2 s to synthesise a short sentence (network). Per-sentence streaming hides most of that.

## Phase plan
| # | Pri | Work item | Outcome |
|---|---|---|---|
| 1 | P0 | Move the legacy code to `legacy/`, untrack `__pycache__` and personal chat logs from the working tree, fix `.gitignore` | Clean base; nothing lost (git history + `legacy/`) |
| 2 | P0 | `pipo` package skeleton, config (with legacy `.env` names), logging with secret redaction | Starts from any directory |
| 3 | P0 | Event bus + `Assistant` engine + state machine | One turn pipeline |
| 4 | P0 | Tool framework (schema validation, risk levels, confirmation, audit log) | Safe automation |
| 5 | P0 | Built-in tools: time/date, calculator (AST-safe), weather, web search, news, open website, web/YouTube search, open app (Start-menu index, no shell), close app (confirm), volume/media keys, files (list/search/create note; delete to Recycle Bin with confirm), timers/reminders, memory tools, allowlisted scripts (confirm) | Real capabilities |
| 6 | P0 | Rule router for deterministic intents | Zero-latency commands, works without an LLM |
| 7 | P0 | OpenAI-compatible LLM provider: streaming + tool calls; Groq/Ollama presets | General intelligence |
| 8 | P0 | SQLite memory: conversations, bounded context, facts, clear/export | Follow-ups, user control |
| 9 | P0 | Audio: capture + VAD endpointing, faster-whisper STT, edge-tts/SAPI TTS, interruptible player, sentence-streamed speech | Voice loop |
| 10 | P0 | Voice loop modes: push-to-talk, conversation mode, wake phrase (opt-in); half-duplex anti-echo | Hands-free use |
| 11 | P0 | Web UI + WebSocket API (origin check + token), CLI | Usable interface |
| 12 | P0 | Tests: unit, integration (fake OpenAI-compatible server), audio pipeline (synthetic speech → STT), live network probes | Verified behaviour |
| 13 | P1 | Packaging: `install.ps1`/`run.ps1` launchers; PyInstaller spec, attempted and reported honestly | Easy install |
| 14 | P1 | Documentation: README, DEPLOYMENT, TEST_REPORT, `.env.example` | Handover |
| 15 | P2 | Piper offline neural TTS provider | Backlog |
| 16 | P2 | Image generation tool (HF router, key required) | Backlog |
| 17 | P2 | openWakeWord low-power wake word | Backlog |
| 18 | P2 | Acoustic echo cancellation for full-duplex barge-in | Backlog |
| 19 | P2 | Optional sentiment-aware tone adaptation | Backlog |

## Status at end of session
Items 1–14 are **done and tested** (13: install script verified on a clean copy; PyInstaller build verified).
Items 15–19 remain in the backlog.

## Blockers that need the user
- **LLM key or local model**: no `.env` and no Ollama on this machine. Either put a free Groq key in `.env`
  (`GROQ_API_KEY`), or install Ollama and run `ollama pull qwen2.5:3b`. Everything else works without it,
  and general questions fall back to web search.
- **Physical mic/speaker test**: needs a person to speak. Component tests use synthetic speech.
