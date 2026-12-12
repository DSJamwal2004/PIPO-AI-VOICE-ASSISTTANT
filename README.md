# PIPO — Personal Intelligent Processing Operator

A local-first AI voice assistant for Windows that understands **English and Hindi**. You talk to it; it
listens with on-device speech recognition, works out what you want, and either answers or does it: open
apps and websites, check live weather and news, search the web, set reminders, manage files and control
media. It replies in a natural voice, in the language you spoke, and you can interrupt it at any time.

![PIPO answering a weather question in English and a question in Hindi](docs/screenshot.png)

> **Version 2.0** (December 2026) is a ground-up rebuild. The original implementation is kept in
> [`legacy/`](legacy/README.md); see [`PROJECT_AUDIT.md`](PROJECT_AUDIT.md) for why.

## What works (verified, see [TEST_REPORT.md](TEST_REPORT.md))

| Capability | How |
|---|---|
| 🎙 Speech-to-text, **offline** | faster-whisper on your PC: `small` on an NVIDIA GPU (~0.7–1 s per request on a GTX 1650), `base` on CPU (~0.8 s). Beam search plus name hints ("Words to listen for") for places and names it would otherwise mishear |
| 🇮🇳 English + Hindi | Detects Hindi or English per request (English is kept for Indian-accented English unless the speech is clearly Hindi); Hinglish works; Hindi replies in Devanagari with a Hindi voice |
| 🎧 Browser mic capture | The open page captures the mic with the browser's noise suppression and automatic gain, and streams it to the local Whisper. Bluetooth headsets are paired automatically (WASAPI) |
| 🔇 End-of-speech detection | webrtcvad + adaptive noise floor; waits 1.3 s of silence (configurable) so pauses and earbud dropouts don't cut you off; ignores steady background noise |
| 🗣 Natural voice output | Edge neural voices (online), **streamed sentence by sentence** while the answer is generated; Windows SAPI offline fallback; instant interrupt |
| 🧠 Conversation + follow-ups | Gemini by default; any OpenAI-compatible LLM works (Groq, Ollama, LM Studio, OpenRouter, OpenAI). Streaming, native tool calling, bounded context window, clear message when the free tier's rate limit is hit |
| 🧭 Intent routing | Deterministic rules for commands (≈40 µs, no network), LLM tool calling for everything else; every tool call schema-validated |
| 🌦 Real-time info | Live weather (Open-Meteo), news and web search (DuckDuckGo) with **sources**; failures reported, never invented |
| 💻 Desktop automation | Open/close apps (Start Menu index), websites, YouTube, volume/media keys, lock screen, files and folders, notes, approved scripts |
| 🛡 Safety | Risk levels; sensitive and destructive actions **require confirmation**; deletes go to the Recycle Bin; file access limited to your folders; no shell tool; audit log |
| 🧾 Memory you control | Conversation history (SQLite, can be switched off), explicit "remember that…" facts, view, export and clear from the UI or by voice |
| ⏰ Timers and reminders | "remind me in 10 minutes to check the oven" |
| 🖥 UI | Local web app: animated winged robot-chick mascot (inspired by Pippo from *Doraemon: Nobita and the New Steel Troops ~Winged Angels~*) that reacts to each state, transcript, confirmation cards, sources, history, memory, activity log, settings |

**Needs your input:** a language model. Set a Gemini API key or install Ollama (below). Without one,
PIPO still does all commands and real-time lookups, and answers general questions with a labelled
web-search fallback.

## Quick start

```powershell
# 1. Install (Python 3.11 recommended; creates .venv, downloads the Whisper model, runs diagnostics)
powershell -ExecutionPolicy Bypass -File scripts\install.ps1

# 2. Add an LLM: edit .env and set GEMINI_API_KEY=...   (key: https://aistudio.google.com/apikey)
#    or, fully local: install Ollama (https://ollama.com), then:  ollama pull qwen2.5:3b

# 3. Run (opens an app-style window at http://127.0.0.1:8765)
.\scripts\run.ps1          # or double-click PIPO.bat
```

Press **Space** (or click PIPO) and speak, in English or Hindi. The first time, allow microphone access
in the browser. PIPO stops listening when you pause. Press **Esc** or ■ to interrupt it. You can also type.

Optional, for faster and more accurate recognition: with an NVIDIA GPU and the CUDA 12 toolkit installed,
PIPO uses the GPU automatically.

### Other ways to run
```powershell
.venv\Scripts\python -m pipo chat            # text chat in the terminal (--speak for voice replies)
.venv\Scripts\python -m pipo voice           # voice in the terminal: Enter to talk (--conversation)
.venv\Scripts\python -m pipo doctor --listen # check mic, speaker, models, LLM, network
.venv\Scripts\python -m pipo devices         # list audio devices
.venv\Scripts\python -m pipo say "Hello"     # test the voice
```

## Things to say

| Say | What happens |
|---|---|
| "What's the weather in Pune?" / "Latest news about cricket" | Live data, read out, with sources shown |
| "Who won yesterday's match?" \* | LLM searches the web, then answers with the source |
| "Open Spotify" · "Open github.com" · "Close Notepad" | Launch app or site; closing asks first |
| "Search YouTube for lo-fi music" · "Play Afsanay by Young Stunners" | Opens in your browser |
| "Volume up" · "Mute" · "Next song" · "Lock my computer" | Media and system keys |
| "Remind me in 10 minutes to check the oven" · "Cancel all timers" | Timers |
| "What is 1234 times 5678?" · "Square root of 144" | Exact maths (safe evaluator) |
| "Remember that my sister's birthday is 5 March" · "What do you remember about me?" | Long-term facts |
| "जम्मू में आज मौसम कैसा है?" · "क्रोम ब्राउज़र खोल दो" \* | Same tools, answered in Hindi |
| "Write a leave application for tomorrow" \* | Written by the LLM, saved to `Documents\PIPO`, opened in Notepad |
| "Find my resume" \* · "What's in my downloads?" \* · "Open my downloads folder" · "Delete Downloads\old.zip" \* | File tools; delete asks first and uses the Recycle Bin |
| "Stop" · "Yes" / "No" · "New conversation" · "Goodbye" | Conversation control |

\* Needs an LLM: these are understood through tool calling rather than fixed rules. Everything else works without one.

## Activation modes
* **Push-to-talk** (default): one request per press.
* **Conversation**: keeps listening after each reply, until you stay silent twice or say "goodbye".
* **Wake word** (opt-in, Settings): says "hey PIPO …". While it's on, the mic listens continuously but
  **only locally** (Whisper). Utterances that don't start with the wake phrase are discarded, never stored
  or sent anywhere. A permanent badge shows that this mode is on. It's disabled when cloud STT is selected.

PIPO never listens while it is speaking (half-duplex), so it can't hear its own voice.

## Configuration
Settings live in `data/settings.json` (UI-editable) and environment variables / `.env` (secrets).
See [`.env.example`](.env.example) for every option. Old `.env` names from v1 (`GroqAPIKey`, `Username`,
`Assistantname`, `AssistantVoice`, `InputLanguage`) are still read.

| Area | Key settings |
|---|---|
| LLM | `GEMINI_API_KEY`, `PIPO_LLM_PROVIDER` (auto/gemini/groq/ollama/openai/openrouter/custom/none), `PIPO_LLM_MODEL`, `PIPO_LLM_BASE_URL` |
| STT | `PIPO_STT_ENGINE` (whisper/groq), `PIPO_WHISPER_MODEL` (auto/tiny/base/small/medium), `PIPO_STT_HINTS`, `PIPO_MIC_SOURCE` (auto/browser/system), `PIPO_LANGUAGE` (default `en,hi`: detects Hindi or English per request; `en`, `hi` or `auto` also work) |
| TTS | `PIPO_TTS_ENGINE` (edge/sapi/none), `PIPO_TTS_VOICE` (e.g. `en-IN-NeerjaNeural`), `PIPO_TTS_VOICE_HI` (default `hi-IN-SwaraNeural`) |
| Audio | `PIPO_INPUT_DEVICE`, `PIPO_OUTPUT_DEVICE` (index or name part) |
| Automation | in `data/settings.json`: `allowed_dirs`, `notes_dir`, `apps` (alias → path), `scripts` (name → path, the allowlist) |

Example `data/settings.json` additions:
```json
{
  "apps": {"my editor": "C:\\Program Files\\Notepad++\\notepad++.exe"},
  "scripts": {"backup": "C:\\Users\\me\\scripts\\backup.ps1"}
}
```

### Choosing an LLM
| Option | Cost | Privacy | Notes |
|---|---|---|---|
| **Gemini** `gemini-3.5-flash-lite` (default with `GEMINI_API_KEY`) | free tier with limits, then paid | transcript + context sent to Google | fastest stable Gemini; reasoning set to "low" for voice latency. Try `gemini-4-hydrogen` for harder tasks |
| Groq `openai/gpt-oss-20b` | free tier | transcript + context sent to Groq | set `GROQ_API_KEY` |
| **Ollama** `qwen2.5:3b` | free | fully local | fits a 4 GB GPU (GTX 1650); slower, less capable |
| OpenRouter / OpenAI / LM Studio | varies | provider-dependent | set provider + model (+ base URL) |

Model names change often (Groq retired the v1 models; Google retires Gemini versions regularly). If a model disappears, `pipo doctor` lists the available ones.

## Privacy
| Data | Where it goes |
|---|---|
| Microphone audio | Processed **in memory** on this PC by Whisper; never saved. With browser capture it travels only from the page to PIPO on `127.0.0.1`, and the mic is opened only while PIPO is listening. Sent to Groq only if you choose Groq STT. |
| Your words (transcript) | Sent to the LLM provider you configure (none if Ollama/local). |
| PIPO's replies | Sent to Microsoft's Edge TTS service to be voiced (switch to `sapi` for offline). |
| Searches / weather | Query text goes to DuckDuckGo / Open-Meteo. |
| History, facts, audit log | `data/pipo.sqlite3` on this PC. Clear or export it from the UI. |

The web UI binds to `127.0.0.1` only and requires a per-launch token, so other websites can't drive PIPO.

## Project structure
```
pipo/
  __main__.py      CLI (serve, chat, voice, doctor, devices, say)
  config.py        settings, .env, presets          runtime.py   wiring
  engine.py        assistant turn logic, state, confirmations, LLM tool loop
  router.py        deterministic intent rules        speech_text.py  sentence streaming for TTS
  memory.py        SQLite history, facts, audit      voice.py     activation modes, mic→STT loop
  llm/             OpenAI-compatible streaming client with tool calls
  audio/           capture.py (mic + VAD), stt.py (Whisper/Groq), tts.py (Edge/SAPI + Speaker), player.py
  tools/           base.py (schemas, risk, registry), utility, web, system, files, timers
  server/          FastAPI app + static web UI
tests/             205 tests: unit, integration (fake LLM server), audio (neural-TTS speech incl. Hindi), live, E2E
scripts/           install.ps1, run.ps1        packaging/   PyInstaller spec
legacy/            original v1 code (reference only)
```

## Development
```powershell
.venv\Scripts\python -m pip install -r requirements-dev.txt
.venv\Scripts\python -m pytest                          # all tests (needs internet for 'network' ones)
.venv\Scripts\python -m pytest -m "not network and not slow"   # offline subset (~35 s)
```
Add a tool: subclass `pipo.tools.base.Tool` (name, description, pydantic `Params`, `risk`, `run`) and
register it in `pipo/tools/__init__.py`. Both the LLM and the confirmation system pick it up automatically.

## Troubleshooting
| Symptom | Fix |
|---|---|
| PIPO listens but never hears you; doctor says "level 0" | Windows **Settings › Privacy & security › Microphone**: enable "Let desktop apps access your microphone". Check the mic isn't muted; choose the right mic in Settings. |
| "No microphone found" | Plug in a mic or select one in Settings (`pipo devices` lists them). |
| Speaks English when you used Hindi, or the reverse | Settings › Languages should be `en,hi`. English is preferred unless the speech is clearly Hindi; Hindi replies use the "Voice for Hindi replies" (Settings). `medium` spells Hindi better but is slower. |
| "No language model configured" | Set `GEMINI_API_KEY` in `.env` or run Ollama; restart PIPO. |
| Earbuds: you hear PIPO but it doesn't hear you | PIPO uses the headset's own mic automatically. If PIPO was already running when you connected the earbuds, restart it. You can also choose the mic in Settings › Audio. |
| Choosing how the mic is captured | **Settings › Microphone source**. With `auto` (default), the open PIPO page captures the mic in the browser, with noise suppression and automatic gain, and streams it to PIPO's local Whisper. With `system`, PIPO opens the device itself; terminal voice mode always does this. The first time, the browser asks for microphone permission. |
| PIPO mishears words or names | Add the names to **Settings › Words to listen for** (e.g. `Jammu, Rahul`) and set your default city. With an NVIDIA GPU, choose the `small` or `medium` Whisper model. To check what PIPO hears, run `python -m pipo doctor --listen --save`. It saves your test sentence only on this PC. |
| PIPO doesn't notice you speaking | Run `python -m pipo mictest`, then lower `PIPO_VAD_MIN_LEVEL` as it suggests. |
| "model … not offered" | The provider retired the model: pick one from the list `pipo doctor` prints. |
| Voice output silent / robotic | Edge TTS needs internet; PIPO falls back to Windows voices automatically. Check the speaker in Settings. |
| Whisper slow | On CPU use `base` or `tiny`. With an NVIDIA GPU install the CUDA 12 toolkit; `auto` then picks the GPU. |
| Wrong app opens | Add an alias in `data/settings.json` → `apps`. |

More in [DEPLOYMENT.md](DEPLOYMENT.md).

## Status and known limitations
PIPO is a personal project, used daily on one Windows 11 laptop. What has and hasn't been verified is
recorded in [TEST_REPORT.md](TEST_REPORT.md) and [PROJECT_STATUS.md](PROJECT_STATUS.md).

* Windows only, single user, runs locally (it controls the PC it runs on, so it is not meant to be hosted).
* The free Gemini tier allows about 15 requests a minute; PIPO says so when the limit is hit.
* Spoken replies use Microsoft Edge's online voices through `edge-tts`, an unofficial interface that could change;
  Windows voices are the offline fallback.
* Bluetooth earbud mics are low quality; recognition is noticeably better with a wired headset or the laptop mic.
* Hindi spelling from `small` is rough (the LLM still understands it); `medium` is better but about 2.5x slower.
* Built-in commands that work without an LLM (timers, opening apps) need English phrasing; in Hindi the LLM handles them.

The [project documents](PROJECT_AUDIT.md) ([architecture](ARCHITECTURE_OVERVIEW.md), [risk register](RISK_REGISTER.md),
[implementation plan](IMPLEMENTATION_PLAN.md)) describe the v2 rebuild.

## License
MIT
