# PIPO — Project Audit (Phase One)

Audit date: 2026-12-12. Scope: every file in the repository as of commit `a6116e9` ("Initial commit").
Method: read every source file and trace the execution paths; probe the machine's hardware, audio
devices and network services. **Verified** = observed in code or by running something.
**Suspected** = inferred, not reproduced.

## 1. What the project actually is

A Windows-only Python desktop app (PyQt5) with a background worker thread. The GUI and the worker
**talk only by polling small text files** in `Frontend/FIles/*.data` (mic on/off, status, last response).

| Component | File | Real technology (verified) |
|---|---|---|
| Entry point / orchestration | `Main.py` | Thread loop that polls `Mic.data` and calls the pipeline below |
| Intent classification ("DMM") | `Backend/Model.py` | Cohere `command-r-plus` called with a few-shot prompt; output parsed as comma-separated `"<func> <args>"` strings |
| Chat | `Backend/Chatbot.py` | Groq `llama3-70b-8192`, full chat log replayed each turn |
| "Realtime" answers | `Backend/RealtimeSearchEngine.py` | `googlesearch-python` scraping of Google, results pasted into a Groq prompt |
| Speech-to-text | `Backend/SpeechToText.py` | **Selenium driving Chrome** to a local HTML page that uses the browser's Web Speech API (`webkitSpeechRecognition`), so audio goes to Google |
| Text-to-speech | `Backend/TextToSpeech.py` | `edge-tts` to `Data/speech.mp3`, played with `pygame.mixer` |
| Automation | `Backend/Automation.py` | `AppOpener`, `pywhatkit`, `webbrowser`, `keyboard` media keys, a Groq "content writer" |
| Image generation | `Backend/ImageGeneration.py` | Hugging Face Inference API (SDXL), started as a subprocess that polls a file |
| GUI | `Frontend/GUI.py` | PyQt5 frameless window, 13 MB GIF, timers polling files every **5 ms** |

### README vs reality (verified)
The README claims **BERT, mBERT, spaCy and GPT-2** with "~94% accuracy" and "~1.2 s latency".
**None of these models, datasets, training scripts or metrics exist in the repository.** The code
uses cloud APIs only (Cohere, Groq, Google, Microsoft Edge TTS). There is no trained-model work to
keep. The accuracy and latency numbers have nothing behind them.

## 2. Findings by area

Severity: **C** Critical · **H** High · **M** Medium · **L** Low.

### 2.1 Voice input / STT
| # | Sev | Finding | Status |
|---|---|---|---|
| V1 | C | STT depends on Selenium + Chrome + `webdriver-manager`, which downloads a ChromeDriver binary at import time. No Chrome means the app cannot start. | Verified (code) |
| V2 | C | `SpeechRecognition()` busy-loops with `while True: … except: pass`, no sleep and no timeout. It pegs a CPU core and never returns if nothing is heard. | Verified (code) |
| V3 | H | It returns as soon as **any** text appears, which cuts the user off mid-sentence. No end-of-speech detection or VAD. | Verified (code) |
| V4 | H | Audio is sent to Google's Web Speech service with no disclosure. Chrome is started with `--use-fake-ui-for-media-stream`, which **suppresses the mic permission prompt**. | Verified (code) |
| V5 | M | No device selection, sample-rate, buffer or noise handling. Everything is left to Chrome. | Verified |
| V6 | M | `Data/Voice.html` is rewritten on every import, and the committed copy has `lang='hi'`. | Verified |
| V7 | M | Non-English input is translated through `mtranslate`, a Google Translate scraper. | Verified |

### 2.2 TTS
| # | Sev | Finding | Status |
|---|---|---|---|
| T1 | H | The whole response is synthesised to an MP3 **before** playback starts, and `pygame.mixer` is set up and torn down on every utterance. | Verified |
| T2 | H | For long answers it speaks only the first 2 sentences, then one of 20 canned "check the chat screen, sir" lines. | Verified |
| T3 | M | `exit(1)` at import if `AssistantVoice` is unset, which kills the whole app. | Verified |
| T4 | M | No offline fallback. Without internet there is no speech output. | Verified |
| T5 | L | `func` callback misuse: `func(False)` is called with a lambda that takes no arguments, which raises inside `finally`. | Verified (code) |
| T6 | M | No interruption control from the UI. | Verified |

### 2.3 AI / NLP
| # | Sev | Finding | Status |
|---|---|---|---|
| A1 | C | Groq models `llama3-70b-8192` and `mixtral-8x7b-32768` have been **decommissioned** by Groq. Even `llama-3.3-70b-versatile` was retired on 2026-08-16. Chat, search and content writing all fail. | Verified via Groq deprecation docs |
| A2 | C | `Chatbot.ChatBot` responds to *any* exception by **wiping the chat log and recursing forever** (no base case). With a bad key or a dead model this is unbounded recursion and data loss. | Verified (code) |
| A3 | H | `Model.FirstLayerDMM` recursion branch: `newresponse = …` is never returned, so it returns `None` and the caller crashes iterating `None`. | Verified (code) |
| A4 | H | Classification costs a full cloud LLM round-trip (Cohere) **before** the answer call (Groq). That is two serial network calls per utterance, plus a third for search. | Verified |
| A5 | H | Context is the **entire** history every turn, with no truncation. Prompt size grows without bound until requests fail. | Verified |
| A6 | M | The "general" and "realtime" paths share one history but use different system prompts. Search results are appended to a module-level list (`SystemChatBot.append`), which leaks into later turns if an exception skips the `pop()`. | Verified |
| A7 | M | The system prompt forces "Reply in only English" and claims the bot "has real-time up-to-date information", which encourages it to invent current facts. | Verified |
| A8 | L | No streaming to the user. Streamed chunks are concatenated and returned whole. | Verified |

### 2.4 Real-time information
| # | Sev | Finding | Status |
|---|---|---|---|
| R1 | H | `googlesearch-python` scrapes Google HTML. It breaks often and is rate-limited or captcha'd. | Suspected (common failure mode); not reproduced |
| R2 | H | No weather or news provider. Everything goes through "search then LLM". | Verified |
| R3 | M | No sources returned to the user and no failure messages. Exceptions propagate and kill the worker turn. | Verified |
| R4 | L | Time/date is injected as text, which works. | Verified |

### 2.5 Automation (security-sensitive)
| # | Sev | Finding | Status |
|---|---|---|---|
| S1 | C | `Automation.py` reads `os.environ['Username']` at import, but `.env` is loaded with `dotenv_values` (which never sets `os.environ`). **KeyError at import, so the whole app fails to start** unless the OS user variable happens to exist. | Verified (code); on Windows `USERNAME` exists case-insensitively, so it may start "by accident" |
| S2 | H | `OpenApp` fallback scrapes Google and opens the **first link found** for any unknown name, so arbitrary sites open from misheard speech. Crashes with `IndexError` when there is no link. | Verified (code) |
| S3 | H | `Content()` builds a file path from LLM/user text without sanitising it (`Data\{topic}.txt`). Path traversal and invalid filenames are possible. | Verified (code) |
| S4 | M | `CloseApp` silently ignores anything containing "chrome", and `close(match_closest=True)` may close the wrong process. No confirmation for closing apps. | Verified |
| S5 | M | "unmute" sends the same toggle key as "mute". | Verified |
| S6 | M | No permission model, confirmation step, audit log, or schema for actions. | Verified |
| S7 | L | Reminder intent is classified but **never implemented**. | Verified |

### 2.6 Memory / conversation
| # | Sev | Finding | Status |
|---|---|---|---|
| M1 | H | `Data/ChatLog.json` holds real conversations with **real people's names and is committed to git**. Generated images of a real politician are committed too. | Verified |
| M2 | H | No sessions, no clearing from the UI, no persistent preferences, no summarisation. Exceptions wipe history (A2). | Verified |
| M3 | M | The GUI shows only the *last* response, by watching `Responses.data` for changes. | Verified |

### 2.7 Architecture, UI, packaging
| # | Sev | Finding | Status |
|---|---|---|---|
| P1 | H | IPC through text files polled every 5 ms by two QTimers and a 100 ms worker loop: CPU waste plus race conditions. | Verified |
| P2 | H | Hard-coded Windows paths that depend on the current directory (`Data\…`, `Frontend\Files`; the directory on disk is `FIles`). Running from any other directory fails. | Verified |
| P3 | H | Image-generation request writes to `ImageGeneratioin.data` (typo), so the subprocess never sees requests. | Verified (code) |
| P4 | M | No `.env.example`, no pinned versions, `Requirements.txt` misses `pywin32`/`comtypes` and the README says `requirements.txt`. | Verified |
| P5 | M | `__pycache__/*.pyc` committed, and `.gitignore` repeats `.env` four times. | Verified |
| P6 | M | No tests, no logging (only `print`), no packaging, no CI. | Verified |
| P7 | L | GUI references images that do not exist (`voice.png`, `mic.png`). | Verified |

## 3. Environment (verified on this machine)
- Windows 11, AMD Ryzen 5 5600H (6C/12T), 15.3 GB RAM, NVIDIA GTX 1650 **4 GB**.
- Python 3.14 (default) and 3.11. ML wheels (ctranslate2, onnxruntime) are most reliable on 3.11, so the project venv uses 3.11.
- Audio: default input "Microphone Array (AMD Audio Device)", default output "Speaker (Realtek)". `sounddevice` enumerates all devices correctly.
- Ollama: **not installed**. No `.env` present, so **no LLM API keys are available** to this audit.
- Network probes: edge-tts synthesis works (~1.2 s for a short sentence); DuckDuckGo search and news work through `ddgs`; Open-Meteo weather works with no key.

## 4. Conclusion
The current app **cannot run** on this machine: its LLM models are decommissioned, STT needs
Selenium + Chrome, and there are several import-time crashes. There are no local models or training
assets to keep. The parts worth keeping are the **product concept**, the **intent categories**, the
**edge-tts voice choice**, the **assets** and the **Groq provider choice**. A rebuild around a clean core
is justified. See `IMPLEMENTATION_PLAN.md` and `ARCHITECTURE_OVERVIEW.md`. The legacy code is kept
under `legacy/` for reference.
