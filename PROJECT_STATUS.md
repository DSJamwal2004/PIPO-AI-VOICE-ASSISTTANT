# PIPO — Project Status

Updated 2026-12-12, end of the v2.0 rebuild. "Verified" means covered by passing tests or a manual check
(see `TEST_REPORT.md`).

## Working (verified)
| Feature | Notes |
|---|---|
| App start (web UI, CLI, packaged exe) | ~4.5 s cold start; runs from any directory |
| Offline speech-to-text | faster-whisper base; accurate on varied voices, speeds and noise |
| VAD endpointing, pauses, noise | webrtcvad + adaptive floor |
| Streaming TTS + interruption | Edge neural, SAPI fallback |
| Multiple consecutive voice turns | E2E test, 3 turns without restart |
| Intent routing | rules + LLM tool calling |
| Real-time weather / news / web search | live, with sources |
| Desktop automation | apps, websites, YouTube, media keys, lock, files, notes, approved scripts |
| Confirmation for sensitive/destructive actions | voice "yes"/"no" or UI card |
| Memory | bounded context, facts, history on/off, export, clear |
| Timers / reminders | announced by voice and in the UI |
| Activation modes | push-to-talk, conversation, opt-in local wake word |
| Security | localhost + token + Origin check, path allowlist, no shell, log redaction, pip-audit clean |
| Packaging | install script (clean install verified), PyInstaller build verified |

## Implemented, needs your environment to verify
| Feature | Blocker |
|---|---|
| LLM conversation with a real model | ✅ Verified live with Gemini on 2026-12-12 (see TEST_REPORT). Protocol verified with a local compatible server |
| Physical microphone speech | Mic delivered silence here: check Windows microphone privacy / mute |
| Groq cloud STT, CUDA Whisper | key / CUDA libraries |

## Removed or not included (deliberate)
| Item | Reason |
|---|---|
| Selenium/Chrome STT, Cohere classifier, PyQt5 file-polling GUI | Replaced (see ARCHITECTURE_OVERVIEW ADRs) |
| Image generation | Legacy endpoint retired and code path never ran; backlog item |
| Voice barge-in while speaking | Needs echo cancellation; button/hotkey interrupt instead |
| Emotion/sentiment detection | No existing model in the repo; avoided unsupported inferences about the user |

## Backlog
Piper offline neural TTS · openWakeWord low-power wake word · AEC for full-duplex barge-in · image
generation tool (HF, key required) · code signing / installer (MSIX/Inno Setup) · global OS hotkey.
