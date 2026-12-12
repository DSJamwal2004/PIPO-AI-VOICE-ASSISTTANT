"""Memory store and configuration."""

import json

import pytest

from pipo import config as cfg
from pipo.memory import MemoryStore


def test_context_window_bounds_and_order(tmp_path):
    m = MemoryStore(tmp_path / "m.db")
    for i in range(30):
        m.add_message("user", f"question {i}")
        m.add_message("assistant", f"answer {i}")
    win = m.context_window(turns=3, max_chars=10_000)
    assert [x["content"] for x in win] == ["question 27", "answer 27", "question 28", "answer 28",
                                           "question 29", "answer 29"]
    win = m.context_window(turns=12, max_chars=25)
    assert win[0]["role"] == "user" and sum(len(x["content"]) for x in win) <= 25 + 12


def test_new_conversation_isolates_context(tmp_path):
    m = MemoryStore(tmp_path / "m.db")
    m.add_message("user", "my name is Asha")
    m.new_conversation()
    assert m.context_window(10, 10_000) == []
    assert len(m.list_conversations()) == 1  # the first one is still stored


def test_history_persists_and_clears(tmp_path):
    m = MemoryStore(tmp_path / "m.db")
    m.add_message("user", "hello")
    m.add_message("assistant", "hi")
    m.close()
    m2 = MemoryStore(tmp_path / "m.db")
    convs = m2.list_conversations()
    assert convs[0]["title"] == "hello" and convs[0]["n"] == 2
    assert m2.clear_history() == 2
    assert m2.list_conversations() == []


def test_save_history_off_keeps_ram_only(tmp_path):
    m = MemoryStore(tmp_path / "m.db", save_history=False)
    m.add_message("user", "secret thing")
    assert m.context_window(5, 1000)[0]["content"] == "secret thing"
    assert m.list_conversations() == []


def test_facts_dedupe_and_forget(tmp_path):
    m = MemoryStore(tmp_path / "m.db")
    assert m.add_fact("I live in Bhopal.")
    assert not m.add_fact("I live in  Bhopal")
    assert m.forget_matching("bhopal") == ["I live in Bhopal"]
    assert m.list_facts() == []


def test_export(tmp_path):
    m = MemoryStore(tmp_path / "m.db")
    m.add_fact("likes tea")
    m.add_message("user", "x")
    data = m.export()
    assert data["facts"][0]["text"] == "likes tea" and data["conversations"][0]["messages"][0]["content"] == "x"


# -------------------------------------------------------------------- config
def test_env_overrides_file_and_secrets_never_saved(monkeypatch):
    cfg.settings_path().write_text(json.dumps({"assistant_name": "Jarvis", "port": 9000, "groq_api_key": "leak"}))
    monkeypatch.setenv("PIPO_PORT", "9100")
    monkeypatch.setenv("GROQ_API_KEY", "gsk_testkey123456")
    s = cfg.load_settings()
    assert s.assistant_name == "Jarvis" and s.port == 9100 and s.groq_api_key == "gsk_testkey123456"
    cfg.save_settings(s)
    saved = cfg.settings_path().read_text()
    assert "gsk_" not in saved and "groq_api_key" not in saved and "leak" not in saved


def test_legacy_env_file_names(monkeypatch, tmp_path):
    env = tmp_path / ".env"
    env.write_text("Username=Himanshu\nAssistantname=PIPPO\nGroqAPIKey=gsk_legacy99999999\nInputLanguage=en-US\n")
    monkeypatch.setattr(cfg, "_env_file", lambda: env)
    monkeypatch.delenv("Username", raising=False)
    s = cfg.load_settings()
    assert (s.user_name, s.assistant_name, s.language) == ("Himanshu", "PIPPO", "en")
    assert s.resolved_llm()[0] == "groq" and s.resolved_llm()[3] == "gsk_legacy99999999"


def test_os_username_variable_is_not_used_as_user_name(monkeypatch):
    monkeypatch.setenv("USERNAME", "osaccount")
    assert cfg.load_settings().user_name == ""


def test_gemini_key_selects_gemini(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "AIzaSyTest123456789")
    s = cfg.load_settings()
    provider, base, model, key = s.resolved_llm()
    assert provider == "gemini" and base == "https://generativelanguage.googleapis.com/v1beta/openai"
    assert model == "gemini-3.5-flash-lite" and key == "AIzaSyTest123456789"
    assert s.llm_extra_body("gemini") == {"reasoning_effort": "low"}
    cfg.save_settings(s)
    assert "AIza" not in cfg.settings_path().read_text()


def test_resolved_llm_presets():
    s = cfg.Settings()
    assert s.resolved_llm()[0] == "ollama"
    s.groq_api_key = "k"
    assert s.resolved_llm()[:3] == ("groq", "https://api.groq.com/openai/v1", "openai/gpt-oss-20b")
    s.llm_provider = "none"
    assert s.resolved_llm()[0] == "none"


def test_ui_updates_whitelisted():
    s = cfg.Settings()
    assert cfg.apply_updates(s, {"memory_turns": "5", "save_history": False}) == ["memory_turns", "save_history"]
    assert s.memory_turns == 5
    with pytest.raises(ValueError):
        cfg.apply_updates(s, {"allowed_dirs": ["C:/"]})
    with pytest.raises(ValueError):
        cfg.apply_updates(s, {"scripts": {"x": "evil.ps1"}})


def test_log_redaction():
    from pipo.logging_setup import redact

    out = redact("key gsk_abcdefghijklmnop and Bearer abc.def.ghijkl api_key=supersecret1 AIzaSyD-abcdefghijklmnop")
    assert "AIzaSyD-abcdefghijklmnop" not in out
    assert "gsk_abcdefghijklmnop" not in out and "abc.def.ghijkl" not in out and "supersecret1" not in out


def test_language_list_is_normalised(monkeypatch):
    monkeypatch.setenv("PIPO_LANGUAGE", "en-IN, hi-IN, en")
    assert cfg.load_settings(use_file=False).language == "en,hi"
    monkeypatch.setenv("PIPO_LANGUAGE", "auto")
    assert cfg.load_settings(use_file=False).language == "auto"
