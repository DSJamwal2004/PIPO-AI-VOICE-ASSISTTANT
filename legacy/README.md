# Legacy PIPO code (pre-2026-12 rebuild)

This is the original implementation, kept for reference. It is **not used** by the new `pipo` package
and does not run as-is: its Groq/Cohere models are decommissioned and STT depends on Selenium + Chrome.
See `../PROJECT_AUDIT.md` for the defects found.

`Data/ChatLog.json` and `Frontend/FIles/*.data` contain past conversations with personal names.
Consider deleting them, and purging them from git history, before publishing the repository.
