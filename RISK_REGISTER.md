# PIPO — Risk Register

| ID | Sev | Category | Risk | Mitigation (implemented unless noted) | Residual |
|---|---|---|---|---|---|
| R1 | Critical | Security | Voice/LLM-driven automation runs harmful actions (deletes, arbitrary commands) | No shell tool. Each tool has a pydantic schema and a risk level. SENSITIVE/DESTRUCTIVE actions need explicit confirmation. Deletes go to the Recycle Bin, only inside allowed folders. Scripts only from an explicit allowlist. Audit log in SQLite. | Low |
| R2 | High | Security | Other websites in the user's browser talk to the local server (cross-site WebSocket hijacking) and trigger actions | Server binds 127.0.0.1 only. WebSocket `Origin` must match. A per-launch random token is required on the socket. | Low |
| R3 | High | Privacy | Conversations with real names are committed to git (`Data/ChatLog.json`, `Frontend/FIles/*.data`) | Moved under `legacy/`. The new `data/` directory is gitignored. **The files remain in git history**, so the user should decide whether to rewrite history before publishing (not done: irreversible). | Medium |
| R4 | High | Privacy | Covert listening / audio retention | The mic opens only on explicit activation (button, hotkey, CLI) or in opt-in wake/conversation mode, with a visible "listening" state. Audio is kept in memory only and never written to disk. | Low |
| R5 | High | Privacy | Cloud providers receive data | Documented in README "Privacy" section. Defaults: STT local (faster-whisper). TTS edge-tts sends **response text** to Microsoft (switch to SAPI for offline). The LLM provider receives the transcript and context (use Ollama for full local). | Medium (user choice) |
| R6 | High | Operational | LLM model deprecations (already broke the legacy app) | Model name is configuration. `doctor` command checks provider reachability. Errors are surfaced to the user. | Medium |
| R7 | Medium | Reliability | Mic missing or unplugged, or audio driver errors | Capture errors are caught and reported as an `error` state. The assistant stays usable by text. `devices` command lists devices; device is configurable. | Low |
| R8 | Medium | Reliability | edge-tts is an unofficial endpoint and may break or rate-limit | Automatic fallback to Windows SAPI. | Low |
| R9 | Medium | Reliability | DuckDuckGo rate limits / scraping changes | Errors are reported honestly ("I couldn't reach the search service"). Never fabricated. | Medium |
| R10 | Medium | Security | Secrets leaking into logs | Logging filter redacts API keys and bearer tokens. Keys are never stored in `settings.json`. | Low |
| R11 | Medium | Accuracy | Misrecognised speech triggers the wrong action | Risky actions need confirmation. Opening apps uses a fuzzy match with a threshold and asks when unsure. | Low |
| R12 | Medium | Accuracy | LLM presents stale knowledge as current | System prompt requires tools for current facts and saying when something can't be verified. Search results carry sources. | Medium |
| R13 | Low | Performance | Whisper model load time / RAM | Lazy load once and reuse. `base` int8 ≈ 0.3 GB RAM. Configurable model size. | Low |
| R14 | Low | Supply chain | Dependency vulnerabilities | `pip-audit` run (see TEST_REPORT). Minimum versions pinned. | Low |
| R15 | Medium | Echo | Assistant hears itself through the speakers | Half-duplex: capture is gated while speaking. Barge-in uses the UI button, hotkey or "stop" only. | Low |
