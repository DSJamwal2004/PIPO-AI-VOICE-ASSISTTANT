# PIPO — Test Report

Date: 2026-12-12 · Machine: Windows 11, Ryzen 5 5600H, 16 GB RAM, GTX 1650 4 GB · Python 3.11.0 (.venv)

**Result: 180 passed, 0 failed** (`PIPO_HW_TESTS=1 pytest`, 90 s). Without hardware/network:
`pytest -m "not network and not slow"`: 161 passed, 1 skipped, 18 deselected.

## Environment and method
* **Speech input** came from **synthetic speech**: real neural voices (edge-tts: US, UK, Indian English;
  male and female; normal, +35 % and −30 % speed). It was fed through the *same* 30 ms frame / VAD / Whisper
  path the microphone uses, with added white noise where stated. This makes STT tests repeatable.
* **LLM** tests use a real local HTTP server that speaks the OpenAI-compatible streaming protocol
  (SSE, chunked tool-call arguments, error codes). No real LLM was available (see *Unverified*).
* **Live** tests call real Open-Meteo, DuckDuckGo and Edge TTS.
* **Hardware**: real speaker playback (`PIPO_HW_TESTS=1`), real microphone opening via the UI and `pipo doctor`.

## Results by area

### Speech recognition (`tests/test_audio.py`)
| Case | Reference → hypothesis | WER* | STT time / audio |
|---|---|---|---|
| Clear (US male) | What is the weather like in Delhi today? → identical | 0.00 | 0.65 s / 3.0 s |
| Clear (US female) | Set a timer for five minutes. → "…for 5 minutes." | 0.00 | 0.62 s / 2.8 s |
| Indian English | Open Spotify and play some relaxing music. → identical | 0.00 | 0.63 s / 4.1 s |
| British | Who won the last football world cup? → identical | 0.00 | 0.64 s / 3.0 s |
| **Fast speech** (+35 %) | Remind me in ten minutes to call my mother. → "…in 10 minutes…" | 0.00 | 0.66 s / 2.4 s |
| **Slow speech** (−30 %) | Explain how photosynthesis works. → identical | 0.00 | 0.62 s / 4.5 s |
| **Background noise** (~15 dB SNR) | Search the web for the latest space news. → identical (capitalisation aside) | 0.00 | — |
| Empty / silent audio | → "" (no hallucination) | — | — |
| Full path: noise floor → VAD → Whisper | Open notepad please. | ≤ 0.34 | — |

\*WER after normalising digits vs. number words. Earlier benchmark: `tiny` 0.33 s, `small` 2.1 s for the same clips with no accuracy gain, so `base` is the default.

### Endpointing / VAD
| Case | Result |
|---|---|
| 3 s silence | Times out, no false trigger ✅ |
| 4 s steady white noise | No false trigger ✅ (adaptive noise floor) |
| Utterance with 1 s leading / 2 s trailing silence | Captured length ≈ speech length ✅ |
| 0.6 s mid-sentence pause | **Not** cut off ✅ |
| 1.2 s pause | Utterance ends ✅ (0.9 s threshold) |
| Very long utterance | Capped at `max_utterance_s` ✅ |
| Speech over noise | Detected ✅ |

### Text-to-speech
| Case | Result |
|---|---|
| Edge TTS short sentence | ✅ 24 kHz audio, 1.1–1.5 s synthesis |
| Invalid voice | ✅ raises TTSError (falls back to SAPI at runtime) |
| SAPI offline | ✅ 0.14–0.43 s |
| Multiple responses in sequence | ✅ played in order; state speaking → idle |
| Interruption (`stop`) | ✅ playback aborted in < 0.5 s, queue dropped |
| Primary engine failure | ✅ fallback engine used, no error surfaced |
| Failure without fallback | ✅ error event reported |
| Unavailable output device | ✅ AudioDeviceError |
| Real speaker playback | ✅ (hardware test) |

### Conversational AI and routing (`tests/test_llm_engine.py`, `tests/test_router.py`)
| Case | Result |
|---|---|
| 47 router utterances (commands vs. LLM-bound questions) | ✅ all routed as expected; arguments validate against tool schemas |
| Greeting / no-LLM fallback | ✅ honest, labelled web fallback with source |
| General question via LLM | ✅ streamed; spoken sentence by sentence |
| **Follow-up** ("who was akbar" → "when did he rule") | ✅ previous turns sent as context |
| LLM tool call (calculate) round trip | ✅ result fed back; final answer spoken |
| LLM requests a non-existent tool ("run_shell") | ✅ rejected, error returned to the model, nothing executed |
| LLM requests a destructive tool | ✅ waits for "yes"; executes only after confirmation, without a second LLM call |
| Confirmation declined / superseded by a new request | ✅ cancelled |
| LLM HTTP 401/500, unreachable, wrong model name | ✅ clear error spoken and shown |
| Calculations | ✅ exact; injection attempts rejected (`__import__`, huge powers, …) |
| Timers fire and are announced | ✅ |
| "Goodbye", "new conversation", "stop" | ✅ |
| State machine | ✅ thinking → tool → idle |

### Real-time information (`tests/test_e2e_live.py`, live)
| Case | Result |
|---|---|
| Weather (Bhopal) | ✅ live temperature, conditions, observation time, source |
| Unknown place | ✅ "I couldn't find a place called …" |
| Web search | ✅ results with http(s) sources (relative redirect links filtered out) |
| News | ✅ recent articles with source and URL |
| Network failure (simulated) | ✅ "couldn't reach the weather service", nothing invented |

### Automation and safety (`tests/test_tools.py`)
| Case | Result |
|---|---|
| Risk table | ✅ close_app, run_script, create_folder, forget_fact = SENSITIVE; delete_path, clear_memory = DESTRUCTIVE |
| Destructive without confirmation | ✅ blocked, file untouched |
| Delete after confirmation | ✅ Recycle Bin (send2trash) |
| Paths outside allowed folders (`C:/Windows/System32`, `../../..`, `%WINDIR%`) | ✅ denied |
| Deleting an allowed root folder | ✅ refused |
| Opening .exe via file tool | ✅ refused |
| Note filename injection (`../../evil:name?`) | ✅ sanitised; never overwrites |
| Website validation (`javascript:`, `file:`, `ftp:`) | ✅ rejected |
| Unknown app | ✅ "couldn't find", no random web link opened (legacy bug fixed) |
| Closing protected processes (explorer) | ✅ refused |
| Scripts not on the allowlist | ✅ refused |
| Invalid arguments / unknown tools | ✅ ToolError |
| Tool crash | ✅ becomes a failed result plus an audit entry |

### Voice loop, server, end to end (`tests/test_voice_server.py`, `tests/test_e2e_live.py`)
| Case | Result |
|---|---|
| Push-to-talk turn | ✅ |
| Conversation mode: 3 turns, then pause after 2 silent listens | ✅ |
| "Goodbye" ends conversation mode | ✅ |
| Unintelligible speech | ✅ "Sorry, I didn't catch that." |
| Mic failure, then recovery on next activation | ✅ |
| Wake word: ignores non-addressed speech, acts on "hey pipo …" | ✅ |
| Wake mode refused with cloud STT | ✅ |
| Web UI token / foreign Origin rejected | ✅ (CSWSH protection) |
| WebSocket text turn, confirmation flow, settings whitelist | ✅ |
| **E2E: 3 consecutive spoken turns** (speech → VAD → Whisper → router/LLM → Edge TTS → player) | ✅ answers correct, follow-up context kept, no restart. Reply ready ≈ 0.65 s after end of speech (after model load) |

### Manual UI checks (browser pane)
Text turns, weather, memory, destructive-action confirmation card → Yes, activity log, settings panel
(devices, ~300 voices), mic activation → *Listening* → 8 s timeout → "I didn't hear anything". ✅
Fixed during these checks: state stuck on "Running…" after a confirmation prompt; duplicate prompt bubble;
settings drawer overflow; stale cached CSS; page not recovering after a server restart (token change).

## Performance (measured)
| Metric | Value |
|---|---|
| Import + runtime build | 0.6 s + 2.4 s |
| Whisper `base` load (cached) | 1.1–1.5 s |
| Rule routing | ~42 µs per utterance |
| Rule-matched turn (e.g. time) | 13 ms |
| STT (`base`, CPU int8) | ~0.15 × real time |
| Edge TTS first sentence | 1.1–1.5 s (network). Later sentences are synthesised while earlier ones play |
| SAPI TTS | 0.14–0.43 s |
| Server process memory | ~200 MB working set (Whisper base loaded) |
| GPU | not used by default. CPU is sufficient; CUDA is opt-in |

Bottleneck: first-sentence TTS latency over the network (~1.2 s). Mitigation: early first-chunk release
(≥20 chars), pipelined synthesis. Users who want lower latency can pick `sapi` at some cost to voice quality.

## Security checks
* `pip-audit`: setuptools 65.5.0 in the venv had 9 advisories → upgraded; **no known vulnerabilities** now.
* No `eval`/shell execution of model output; subprocess calls use argument lists only.
* Secrets: env-only, redacted in logs, excluded from `settings.json` and WebSocket payloads (tested).

## Fixes made because of failing tests
| Failure | Fix |
|---|---|
| "cancel all timers" not routed | `\btimer\b` didn't match plural: regex fixed |
| "square root of 144" fell through | function-call normalisation (`sqrt 144` → `sqrt(144)`) |
| OS `USERNAME` became the user's name | legacy names are read from the `.env` file only |
| Search returned relative `/go/v1/...` links | only http(s) results kept |
| "No results found" reported as an outage | treated as an empty result |
| Short sentences merged in speech stream | chunk threshold tuned (24 chars) |
| UI stuck in "speaking" if synthesis failed | Speaker always signals idle |

## Unverified / remaining
| Item | Why | How to verify |
|---|---|---|
| **Real spoken input through the physical mic** | The laptop mic delivered digital silence (level 0) to every app here. Likely Windows privacy for desktop apps or a hardware mute | Enable mic access, then `python -m pipo doctor --listen` and speak |
| **Real LLM quality and tool-calling with Gemini/Ollama** | No API key yet | Add `GEMINI_API_KEY`; Gemini-style streamed tool calls (no index, thought signatures) are covered by a protocol test; run `pipo doctor`, then ask a follow-up and a "search the web" question |
| Groq cloud STT | needs key | `PIPO_STT_ENGINE=groq` |
| Different microphones / Bluetooth headsets | single machine | choose the device in Settings |
| CUDA Whisper | cuDNN not installed | see DEPLOYMENT.md |
| Barge-in by voice while PIPO speaks | deliberately not supported (no echo cancellation); interrupt with Space/Esc/■ or "stop" in the next turn | — |


## Update 2026-12-12: Gemini, quiet microphones, Pippo-style UI

- **Gemini provider** added (`GEMINI_API_KEY`, OpenAI-compatible endpoint, default `gemini-3.5-flash-lite`,
  `reasoning_effort: low`). Tests: key selection and secret not saved to settings, `AIza…` keys redacted in logs,
  request carries the Bearer key and `reasoning_effort`, and Gemini-style streamed tool calls (no `index`,
  `extra_content.google.thought_signature` echoed back on the next request). Not yet run against the real API: no key here.
- **Microphone**: the user confirmed the mic works, and PIPO transcribed live speech in the UI ("What is that I actually don't?").
  A 1.5 s probe of the AMD mic array measured a background RMS of only 0.5, so speech from this array is quiet. The
  fixed 150 speech threshold was lowered to a configurable `vad_min_level` (default 40), and quiet utterances
  are now gain-normalised before Whisper. Test: speech scaled to 1.5 % of full scale is detected and boosted.
  New `python -m pipo mictest` shows live levels and suggests a threshold.
- **Empty search/news results** are no longer logged as "failed" in the activity feed.
- **UI**: a new winged robot-chick mascot replaces the orb, with a sky theme for light mode and a night-sky theme for dark mode.
  Each state was checked in the browser: idle blink, listening (sound rings, antenna glow follows mic level),
  thinking/transcribing (dots orbit the antenna), tool (focused eyes, wing buzz), speaking (beak moves),
  error (X eyes), and happy eyes after a reply.
- Suite: **184 passed, 1 skipped** (hardware test not enabled) in 92 s.
- **Headset microphones**: with Bluetooth earbuds connected, Windows kept the laptop mic array as the default
  input, so PIPO played through the earbuds but listened to the laptop. When no mic is configured, PIPO now uses
  the input whose name matches the output device (e.g. "Headset (Smokin' Buds)" for "Headphones (Smokin' Buds)").
  Unit tests cover the pairing, truncated MME names, the laptop-speaker case and a configured mic taking precedence.
  On this PC `pipo doctor` now reports "PIPO will listen on Headset (Smokin' Buds)", and a 2 s probe of that
  device returned real signal (RMS 350–760). Recognition of speech through the earbuds is untested: it needs the user to speak.
  Suite: 188 passed, 1 skipped.

## Update 2026-12-12: live Gemini verification (user's key)

- `pipo doctor`: `LLM (gemini) ok (gemini-3.5-flash-lite)`. The health check now handles Gemini's `models/` id prefix.
- **Bug found only against the real API:** Gemini rejected every tool-enabled request (HTTP 400, "requires unspecified
  property 'title'"). `_strip_titles` removed pydantic's title annotations and also deleted `create_note`'s real
  `title` parameter. It is fixed now, with a regression test that every required parameter exists. All 25 tool schemas were then accepted in one request (HTTP 200).
- Live conversation (5 turns, isolated data dir):
  - Plain answer: 1.25 s.
  - Follow-up "when did he paint it": resolved from context, answered with `web_search` and a cited source, 10.2 s.
  - Mumbai weather: `get_weather`, 3.9 s.
  - Note creation: `create_note`, 2.6 s. The test note was then deleted.
  - Two-sentence explanation: 1.1 s.
- **Free-tier quota:** 15 requests/min per model for `gemini-3.5-flash-lite`. HTTP 429 now produces a spoken
  "usage limit… try again in about N seconds" message (parses Google's RetryInfo / Retry-After). Tested.
- Suite: 190 passed, 1 skipped.

## Update 2026-12-12: real-voice tests with Bluetooth earbuds

Opt-in voice samples (`pipo doctor --listen --save`, recordings deleted afterwards):

- **Driver:** the earbud mic opened through MME/DirectSound delivered near-silence (peaks 6–82), while WASAPI delivered normal speech (peak ~594).
  `prefer_wasapi()` now opens the WASAPI version of whichever mic is chosen, with unit tests.
- **Earbud gating:** the earbuds' own noise gate sends pure digital zeros mid-sentence. End-of-speech silence went from 0.9 s to 1.3 s,
  and captured audio went from 2.1 s (cut off) to the full 4.7 s.
- **Model, on the user's real recording:**
  - base on CPU: wrong in 0.8 s.
  - small on CPU: correct in 2.5 s.
  - small on the GTX 1650: correct in 0.7 s.
  - medium on GPU: 1.6 s.
  - large-v3-turbo on GPU: 2.0 s, with a worse second sentence.
  - New default `whisper_model=auto` gives small on CUDA and base on CPU. CUDA comes from the installed CUDA Toolkit 12.6. A warm-up decode at load time
    falls back to CPU if the GPU libraries fail.
- Decoding now uses beam 5 and passes a vocabulary prompt (assistant name, default city, "Words to listen for").
- Remaining limit: after a 1.7 s gate gap the earbuds' audio was too faint for any model to recognise.
- Suite: 192 passed, 1 skipped.

## Update 2026-12-12: browser microphone capture

- New `mic_source` setting (auto | browser | system). With **auto**, the PIPO page captures audio with getUserMedia, using echo cancellation,
  noise suppression and automatic gain. An AudioWorklet converts it to 16 kHz mono int16 and sends it as 30 ms binary WebSocket frames.
  The server runs the same Endpointer and local Whisper on it. Nothing is stored, and capture runs only while PIPO is listening, plus a 1.5 s grace period
  so the next turn can reuse it.
- The page picks the browser device whose label matches the mic PIPO would choose (e.g. the paired headset).
- Exactly one page captures: the page where Talk was last pressed, else the newest. Frames from other pages are ignored.
- Errors are reported: blocked permission, no audio within 5 s, or the capturing page closing.
- Tests:
  - Unit tests for streamed speech, blocked permission, no audio, frames outside listening, and the owner page.
  - A WebSocket round trip: page streams synthesised "What is twelve times eight?", Whisper transcribes it, and PIPO answers 96.
  - Suite: 198 passed, 1 skipped.
- Not yet verified: capture quality with the user's earbuds in a real browser. That needs the user to try it.

## Update 2026-12-12: Hindi + English

`language` now defaults to `en,hi`. Whisper detects the language, choosing only between the listed ones and
keeping English unless Hindi is at least 10x likelier. Gemini is told to reply in the user's language, and
sentences that are mostly Devanagari are spoken with `tts_voice_hi` (hi-IN-SwaraNeural).

Measured with neural-TTS speech degraded to headset quality (8 kHz band, low level, noise), Whisper small on the GTX 1650:
- **Language chosen correctly for 9 of 9 sentences**, covering Hindi, Indian-accented English, US English and Hinglish.
  Before the 10x rule, "What is the weather in Jammu today?" in an Indian accent was detected as Hindi.
- Hindi spelling from small is rough ("दारत के प्रदान मंत्री" for "भारत के प्रधानमंत्री"), but understandable to the LLM.
  medium spells it better, at about 2.5-3 s per request instead of about 1 s.
- Name hints are skipped for Hindi decoding: with them, Whisper echoed the hint text back instead of the speech.

Live Gemini checks:
- "भारत की राजधानी क्या है?" → "भारत की राजधानी नई दिल्ली है।"
- "जम्मु में आज मौसम कैसा है?" → called get_weather(location="Jammu") and answered in Hindi.
- An English question got an English answer.
- The Hindi voice synthesised the reply.

Tests: 205 passed, 1 skipped (new: language parsing and choice, Hindi voice choice, Hindi/English Whisper
recognition, the system-prompt language rule, and settings normalisation).
**Not yet verified:** the user's own Hindi speech through the earbuds.
