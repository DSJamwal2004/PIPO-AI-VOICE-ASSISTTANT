"""Tool framework, safety policy and the built-in tools (no network, no real side effects)."""

from pathlib import Path

import pytest

from pipo.config import Settings
from pipo.events import EventBus
from pipo.memory import MemoryStore
from pipo.tools import NeedsConfirmation, Risk, ToolContext, ToolError, build_registry
from pipo.tools import system as sysmod
from pipo.tools import web as webmod
from pipo.tools.utility import CalcError, human_duration, safe_eval


@pytest.fixture
def ctx(settings, tmp_path):
    mem = MemoryStore(tmp_path / "t.db")
    yield ToolContext(settings, mem, EventBus())
    mem.close()


@pytest.fixture
def reg(settings):
    return build_registry(settings)


def run(reg, ctx, tool_name, confirmed=False, **args):
    tool, params = reg.validate(tool_name, args)
    return reg.execute(tool, params, ctx, confirmed=confirmed)


# ------------------------------------------------------------------ registry
def test_every_tool_has_valid_schema_and_risk(reg):
    names = set()
    for schema in reg.llm_schemas():
        fn = schema["function"]
        assert fn["name"] and fn["description"] and fn["parameters"]["type"] == "object"
        names.add(fn["name"])
    assert {"web_search", "get_weather", "open_app", "delete_path", "calculate"} <= names
    risky = {t.name: t.risk for t in reg.all() if t.risk is not Risk.SAFE}
    assert risky == {"close_app": Risk.SENSITIVE, "run_script": Risk.SENSITIVE, "create_folder": Risk.SENSITIVE,
                     "forget_fact": Risk.SENSITIVE, "delete_path": Risk.DESTRUCTIVE, "clear_memory": Risk.DESTRUCTIVE}


def test_unknown_tool_and_bad_args_are_rejected(reg):
    with pytest.raises(ToolError):
        reg.validate("format_c_drive", {})
    with pytest.raises(ToolError):
        reg.validate("set_timer", {"seconds": -5})
    with pytest.raises(ToolError):
        reg.validate("system_control", {"action": "shutdown_now"})
    with pytest.raises(ToolError):
        reg.validate("clear_memory", {"what": "everything; rm -rf"})


def test_sensitive_tools_require_confirmation(reg, ctx, sandbox):
    target = sandbox / "docs" / "notes.txt"
    with pytest.raises(NeedsConfirmation) as exc:
        run(reg, ctx, "delete_path", path=str(target))
    assert "Recycle Bin" in exc.value.pending.prompt
    assert target.exists()  # nothing happened without confirmation


def test_tool_exceptions_become_failed_results(reg, ctx, monkeypatch):
    monkeypatch.setattr(webmod, "_ddgs", lambda: (_ for _ in ()).throw(RuntimeError("network down")))
    res = run(reg, ctx, "web_search", query="anything")
    assert not res.ok and "couldn't reach" in res.say
    audit = ctx.memory.recent_audit()
    assert audit[0]["tool"] == "web_search" and audit[0]["status"] == "failed"


# --------------------------------------------------------------- calculator
@pytest.mark.parametrize("expr,val", [("2+3*4", 14), ("(2+3)*4", 20), ("2^10", 1024), ("sqrt(16)", 4.0),
                                      ("10/4", 2.5), ("-3**2", -9), ("factorial(5)", 120), ("pi*2", 6.283185307179586)])
def test_safe_eval(expr, val):
    assert safe_eval(expr) == pytest.approx(val)


@pytest.mark.parametrize("expr", ["__import__('os').system('calc')", "open('x')", "1/0", "9**9999999",
                                  "a+b", "[1,2]", "factorial(100000)", "().__class__"])
def test_safe_eval_rejects(expr):
    with pytest.raises(CalcError):
        safe_eval(expr)


def test_human_duration():
    assert human_duration(3725) == "1 hour and 2 minutes"
    assert human_duration(1) == "1 second"


# --------------------------------------------------------------------- files
def test_list_and_search_files_inside_sandbox(reg, ctx, sandbox):
    res = run(reg, ctx, "list_files", folder=str(sandbox / "docs"))
    assert res.ok and {i["name"] for i in res.data["items"]} == {"report.pdf", "notes.txt"}
    res = run(reg, ctx, "search_files", query="report")
    assert res.ok and res.data["matches"][0].endswith("report.pdf")


@pytest.mark.parametrize("path", ["C:/Windows/System32", "../../..", "%WINDIR%"])
def test_paths_outside_allowed_dirs_are_denied(reg, ctx, path):
    res = run(reg, ctx, "list_files", folder=path)
    assert not res.ok and "not allowed" in res.say


def test_delete_goes_to_recycle_bin_after_confirmation(reg, ctx, sandbox, monkeypatch):
    trashed = []
    import send2trash

    monkeypatch.setattr(send2trash, "send2trash", lambda p: trashed.append(p))
    target = sandbox / "docs" / "notes.txt"
    res = run(reg, ctx, "delete_path", confirmed=True, path=str(target))
    assert res.ok and trashed == [str(target.resolve())]


def test_delete_refuses_root_and_outside(reg, ctx, sandbox):
    assert not run(reg, ctx, "delete_path", confirmed=True, path=str(sandbox)).ok
    assert not run(reg, ctx, "delete_path", confirmed=True, path="C:/Windows/notepad.exe").ok
    assert not run(reg, ctx, "delete_path", confirmed=True, path=str(sandbox / "missing.txt")).ok


def test_open_path_refuses_executables(reg, ctx, sandbox):
    res = run(reg, ctx, "open_path", path=str(sandbox / "tool.exe"))
    assert not res.ok and "programs or scripts" in res.say


def test_create_note_sanitises_name_and_never_overwrites(reg, ctx, sandbox):
    r1 = run(reg, ctx, "create_note", title="../../evil:name?", content="one", open_after=False)
    r2 = run(reg, ctx, "create_note", title="../../evil:name?", content="two", open_after=False)
    p1, p2 = Path(r1.data["path"]), Path(r2.data["path"])
    assert p1.parent == p2.parent == Path(ctx.settings.notes_dir)
    assert p1 != p2 and p1.read_text() == "one" and p2.read_text() == "two"
    assert ".." not in p1.name and ":" not in p1.name


def test_create_folder(reg, ctx, sandbox):
    res = run(reg, ctx, "create_folder", confirmed=True, path=str(sandbox / "new" / "deep"))
    assert res.ok and (sandbox / "new" / "deep").is_dir()
    assert not run(reg, ctx, "create_folder", confirmed=True, path=str(sandbox / "new")).ok  # exists


# ---------------------------------------------------------------- web / apps
def test_open_website_validates_scheme(reg, ctx, monkeypatch):
    opened = []
    monkeypatch.setattr(webmod, "_open_url", lambda u: opened.append(u) or True)
    assert run(reg, ctx, "open_website", url="github.com").ok
    assert opened == ["https://github.com"]
    for bad in ("javascript:alert(1)", "file:///C:/Windows/system32/calc.exe", "not a url", "ftp://x.org"):
        assert not run(reg, ctx, "open_website", url=bad).ok
    assert len(opened) == 1


def test_browser_search_url_encoding(reg, ctx, monkeypatch):
    opened = []
    monkeypatch.setattr(webmod, "_open_url", lambda u: opened.append(u) or True)
    run(reg, ctx, "open_search_in_browser", query="a&b c", site="youtube")
    assert opened == ["https://www.youtube.com/results?search_query=a%26b+c"]


def test_app_index_resolution(monkeypatch):
    idx = sysmod.AppIndex({"my editor": r"C:\Tools\editor.exe"})
    monkeypatch.setattr(idx, "start_menu", lambda: {"google chrome": "chrome.lnk", "spotify": "spotify.lnk",
                                                    "visual studio code": "code.lnk", "microsoft teams": "teams.lnk"})
    assert idx.resolve("notepad")[0] == "notepad.exe"
    assert idx.resolve("the calculator app")[0] == "calc.exe"
    assert idx.resolve("chrome")[0] == "chrome.lnk"
    assert idx.resolve("Spotify")[0] == "spotify.lnk"
    assert idx.resolve("my editor")[0] == r"C:\Tools\editor.exe"
    assert idx.resolve("spotfy")[0] == "spotify.lnk"  # small mishearing
    target, suggestions = idx.resolve("photoshop")
    assert target is None


def test_open_unknown_app_does_not_open_random_links(reg, ctx, monkeypatch):
    opened = []
    monkeypatch.setattr(sysmod, "_open_url", lambda u: opened.append(u) or True)
    tool = reg.get("open_app")
    monkeypatch.setattr(tool.index, "start_menu", lambda: {})
    res = run(reg, ctx, "open_app", name="definitely not an app")
    assert not res.ok and opened == []
    res = run(reg, ctx, "open_app", name="youtube")  # known site fallback is fine
    assert res.ok and opened == ["https://www.youtube.com"]


def test_close_app_protects_system_processes(reg, ctx, monkeypatch):
    monkeypatch.setattr(sysmod, "running_processes", lambda: ["explorer.exe", "notepad.exe"])
    monkeypatch.setattr(sysmod, "IS_WINDOWS", True)
    assert "protected" in run(reg, ctx, "close_app", confirmed=True, name="explorer").say
    assert "isn't" in run(reg, ctx, "close_app", confirmed=True, name="photoshop").say or \
        "doesn't seem" in run(reg, ctx, "close_app", confirmed=True, name="photoshop").say


def test_run_script_allowlist(reg, ctx, sandbox):
    assert "No scripts are approved" in run(reg, ctx, "run_script", confirmed=True, name="backup").say
    ctx.settings.scripts = {"backup": str(sandbox / "missing.ps1")}
    assert "no longer exists" in run(reg, ctx, "run_script", confirmed=True, name="backup").say
    assert "isn't an approved" in run(reg, ctx, "run_script", confirmed=True, name="format disk").say


def test_weather_without_city_asks(reg, ctx):
    ctx.settings.default_city = ""
    res = run(reg, ctx, "get_weather")
    assert not res.ok and "Which city" in res.say


def test_memory_tools(reg, ctx):
    assert run(reg, ctx, "remember_fact", fact="I like green tea").ok
    assert "green tea" in run(reg, ctx, "list_memories").say
    assert run(reg, ctx, "forget_fact", confirmed=True, query="green tea").ok
    assert "haven't been asked" in run(reg, ctx, "list_memories").say


def test_tool_schemas_keep_parameters_named_title(settings):
    """Regression: stripping pydantic "title" annotations must not delete a parameter called "title"
    (Gemini rejected create_note because "title" was required but missing from properties)."""
    from pipo.tools import build_registry

    for schema in build_registry(settings).llm_schemas():
        params = schema["function"]["parameters"]
        for req in params.get("required", []):
            assert req in params["properties"], (schema["function"]["name"], req)
        assert "title" not in params
