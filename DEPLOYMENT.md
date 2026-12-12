# PIPO — Deployment

## Deployment model (decision)
PIPO is a **local desktop assistant**: it needs your microphone, speakers, apps and files, so it runs on
your PC. There is **no hosted backend**. Cloud services are used only as optional providers (LLM, Edge TTS,
search/weather APIs) and are called directly from the PC. No cloud infrastructure was created.

Two supported distributions:

| Option | For | Status |
|---|---|---|
| **Source install** (`scripts/install.ps1` → `.venv`) | Developers; easiest updates (`git pull` + reinstall) | ✅ Verified from a clean copy (fresh venv, 1.7 min, doctor passes) |
| **One-folder Windows build** (`dist/PIPO/PIPO.exe`, PyInstaller) | Users without Python | ✅ Built (310 MB) and smoke-tested: doctor, web server, WebSocket turn, SAPI speech. Not code-signed. |

## 1. Source install (recommended)
Requirements: Windows 10/11, Python 3.11 (3.10–3.12 work), internet for the first install.
```powershell
git clone <repo> ; cd PIPO-AI-VOICE-ASSISTTANT
powershell -ExecutionPolicy Bypass -File scripts\install.ps1
notepad .env          # optional: GEMINI_API_KEY=...
.\scripts\run.ps1     # or double-click PIPO.bat
```
`install.ps1` creates `.venv`, installs `requirements.txt`, creates `.env` from `.env.example`,
downloads the Whisper `base` model (~145 MB, to `%USERPROFILE%\.cache\huggingface`) and runs
`python -m pipo doctor`.

For exact reproducibility use the lock file: `.venv\Scripts\pip install -r requirements.lock`.

**Update:** `git pull`, then `.venv\Scripts\pip install -r requirements.txt`. Your data in `data/` is untouched.

## 2. Windows executable (PyInstaller)
```powershell
.venv\Scripts\pip install -r requirements-dev.txt
cd packaging
..\.venv\Scripts\pyinstaller pipo.spec --noconfirm --distpath ..\dist --workpath ..\build
```
Output: `dist\PIPO\PIPO.exe` (+ `_internal\`). Zip the `dist\PIPO` folder to distribute it.
* Double-click `PIPO.exe` to start the UI in an app window. CLI subcommands still work: `PIPO.exe doctor`, `PIPO.exe chat`.
* Data and settings go to `%LOCALAPPDATA%\PIPO` (not next to the exe). Put `.env` in the folder you start PIPO from, or set environment variables.
* The Whisper model is downloaded on first use (not bundled), so the first launch needs internet.
* Not code-signed: Windows SmartScreen may warn on first run. Signing needs a certificate (not done).
* Bundling native dependencies: ctranslate2, onnxruntime, PortAudio (sounddevice), webrtcvad, miniaudio and
  the SAPI COM bindings are collected by `pipo.spec`. Verified to load in the frozen build.

## 3. Optional components
| Component | Install | Notes |
|---|---|---|
| Gemini LLM | key in `.env`: `GEMINI_API_KEY=` | Default model `gemini-3.5-flash-lite` via Google's OpenAI-compatible endpoint. |
| Groq LLM | key in `.env`: `GROQ_API_KEY=` | Default model `openai/gpt-oss-20b`. |
| Ollama (local LLM) | https://ollama.com → `ollama pull qwen2.5:3b` → `PIPO_LLM_PROVIDER=ollama` | ~2 GB model; fits 4 GB VRAM. `auto` mode uses Ollama when no key is set and it's running. |
| GPU Whisper | CUDA 12 cuBLAS + cuDNN 9 DLLs on PATH, then `PIPO_WHISPER_DEVICE=cuda` | Falls back to CPU automatically if loading fails. CPU `base` is already faster than real time. |
| More Edge voices | Settings › Voice (lists ~300 voices) | e.g. `en-IN-NeerjaNeural`, `hi-IN-SwaraNeural` |

## 4. Verification checklist (run after installing)
```powershell
.venv\Scripts\python -m pipo doctor --listen   # speak when asked
.venv\Scripts\python -m pytest -m "not network and not slow"
```
| Check | Result on the build machine (2026-12-12) |
|---|---|
| Clean installation | ✅ fresh venv in 1.7 min |
| Application startup | ✅ ~4.5 s to ready (Whisper load 1.1–1.5 s) |
| Audio-device detection | ✅ default mic and speaker found and listed in UI |
| Microphone capture | ⚠ stream opens and the UI listening/timeout flow works, but the device delivered **silence** (level 0). Most likely Windows microphone privacy for desktop apps or a muted mic: **needs a manual check** |
| Model availability | ✅ Whisper tiny/base/small download and load |
| Speech synthesis | ✅ Edge (1.1–1.5 s per sentence) and SAPI (0.14–0.43 s); real speaker playback succeeded |
| API connectivity | ✅ Open-Meteo, DuckDuckGo, Edge TTS |
| LLM connectivity | ⚠ **not verifiable here**: no key and no Ollama. Protocol verified against a local OpenAI-compatible server |
| Automation permissions | ✅ confirmations, allow-listed folders, Recycle Bin |
| Configuration persistence | ✅ settings.json round-trip; secrets never written |
| Error recovery | ✅ mic failure, TTS outage, LLM HTTP errors, network loss: reported, the app continues |

## 5. Logs and data
* `data/pipo.log` (rotating, 3 × 1 MB). API keys are redacted.
* `data/pipo.sqlite3`: history, facts, tool audit. Delete it to reset everything.
* `data/settings.json`: UI settings.
