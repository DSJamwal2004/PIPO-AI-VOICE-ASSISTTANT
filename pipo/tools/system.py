"""Desktop/system tools (Windows-first): apps, media/volume keys, lock screen, approved scripts.

No tool accepts a free-form command line. Apps are resolved from a known list, user-configured aliases
and the Start Menu index; scripts must be on the user's allowlist (``settings.scripts``).
"""

from __future__ import annotations

import csv
import difflib
import io
import logging
import os
import subprocess
import sys
import threading
from pathlib import Path

from pydantic import BaseModel, Field

from .base import Risk, Tool, ToolContext, ToolResult
from .web import _open_url

log = logging.getLogger(__name__)
IS_WINDOWS = sys.platform == "win32"

BUILTIN_APPS: dict[str, str] = {
    "notepad": "notepad.exe",
    "calculator": "calc.exe",
    "calc": "calc.exe",
    "paint": "mspaint.exe",
    "file explorer": "explorer.exe",
    "explorer": "explorer.exe",
    "files": "explorer.exe",
    "task manager": "taskmgr.exe",
    "command prompt": "cmd.exe",
    "terminal": "wt.exe",
    "windows terminal": "wt.exe",
    "powershell": "powershell.exe",
    "settings": "ms-settings:",
    "control panel": "control.exe",
    "snipping tool": "ms-screenclip:",
    "camera": "microsoft.windows.camera:",
    "microsoft store": "ms-windows-store:",
    "store": "ms-windows-store:",
    "clock": "ms-clock:",
    "alarms": "ms-clock:",
    "photos": "ms-photos:",
}

KNOWN_SITES: dict[str, str] = {
    "youtube": "https://www.youtube.com", "google": "https://www.google.com", "gmail": "https://mail.google.com",
    "github": "https://github.com", "facebook": "https://www.facebook.com", "instagram": "https://www.instagram.com",
    "twitter": "https://x.com", "x": "https://x.com", "linkedin": "https://www.linkedin.com",
    "wikipedia": "https://www.wikipedia.org", "reddit": "https://www.reddit.com", "amazon": "https://www.amazon.in",
    "netflix": "https://www.netflix.com", "whatsapp": "https://web.whatsapp.com", "chatgpt": "https://chatgpt.com",
    "claude": "https://claude.ai", "stack overflow": "https://stackoverflow.com", "spotify": "https://open.spotify.com",
    "google maps": "https://maps.google.com", "maps": "https://maps.google.com", "outlook": "https://outlook.live.com",
    "drive": "https://drive.google.com", "google drive": "https://drive.google.com",
}

# spoken name -> process image name, for closing apps
PROCESS_ALIASES = {
    "word": "winword.exe", "microsoft word": "winword.exe", "excel": "excel.exe", "powerpoint": "powerpnt.exe",
    "edge": "msedge.exe", "microsoft edge": "msedge.exe", "chrome": "chrome.exe", "google chrome": "chrome.exe",
    "firefox": "firefox.exe", "vs code": "Code.exe", "vscode": "Code.exe", "visual studio code": "Code.exe",
    "calculator": "CalculatorApp.exe", "notepad": "notepad.exe", "paint": "mspaint.exe", "spotify": "Spotify.exe",
    "telegram": "Telegram.exe", "discord": "Discord.exe", "teams": "ms-teams.exe", "vlc": "vlc.exe",
    "task manager": "Taskmgr.exe", "whatsapp": "WhatsApp.exe",
}
PROTECTED_PROCESSES = {
    "explorer.exe", "svchost.exe", "csrss.exe", "winlogon.exe", "lsass.exe", "services.exe", "smss.exe",
    "wininit.exe", "dwm.exe", "system", "python.exe", "pythonw.exe", "pipo.exe", "conhost.exe",
}


def _norm(name: str) -> str:
    name = name.lower().strip().strip(".!?")
    for prefix in ("the ", "my ", "app ", "application "):
        name = name.removeprefix(prefix)
    for suffix in (" app", " application", " program"):
        name = name.removesuffix(suffix)
    return " ".join(name.split())


class AppIndex:
    """Index of launchable apps: built-ins, user aliases and Start Menu shortcuts."""

    def __init__(self, extra: dict[str, str] | None = None) -> None:
        self._extra = {_norm(k): v for k, v in (extra or {}).items()}
        self._start_menu: dict[str, str] | None = None
        self._lock = threading.Lock()

    def start_menu(self) -> dict[str, str]:
        with self._lock:
            if self._start_menu is None:
                self._start_menu = {}
                roots = [Path(os.environ.get("APPDATA", "")) / "Microsoft/Windows/Start Menu/Programs",
                         Path(os.environ.get("PROGRAMDATA", "")) / "Microsoft/Windows/Start Menu/Programs"]
                for root in roots:
                    if not root.is_dir():
                        continue
                    for p in root.rglob("*"):
                        if p.suffix.lower() in (".lnk", ".url") and "uninstall" not in p.stem.lower():
                            self._start_menu.setdefault(_norm(p.stem), str(p))
            return self._start_menu

    def resolve(self, name: str) -> tuple[str | None, list[str]]:
        """Return (target, suggestions). Target is None if no confident match."""
        key = _norm(name)
        for table in (self._extra, BUILTIN_APPS):
            if key in table:
                return table[key], []
        sm = self.start_menu()
        if key in sm:
            return sm[key], []
        # whole-word containment, e.g. "chrome" -> "google chrome"
        contains = [n for n in sm if f" {key} " in f" {n} "]
        if len(contains) == 1:
            return sm[contains[0]], []
        if contains:
            contains.sort(key=len)
            if len(contains[0]) <= len(key) + 12:
                return sm[contains[0]], contains[1:4]
        close = difflib.get_close_matches(key, list(sm) + list(self._extra) + list(BUILTIN_APPS), n=3, cutoff=0.6)
        if close and difflib.SequenceMatcher(None, key, close[0]).ratio() >= 0.85:
            c = close[0]
            return (self._extra.get(c) or BUILTIN_APPS.get(c) or sm[c]), close[1:]
        return None, close


class OpenAppParams(BaseModel):
    name: str = Field(..., min_length=1, max_length=100, description="Application name, e.g. 'notepad', 'spotify'.")


class OpenApp(Tool):
    name = "open_app"
    description = ("Launch an installed desktop application by name (Start Menu apps, built-in Windows apps). "
                   "If no app matches but a well-known website does, opens the website.")
    Params = OpenAppParams

    def __init__(self, index: AppIndex) -> None:
        self.index = index

    def run(self, params: OpenAppParams, ctx: ToolContext) -> ToolResult:
        target, suggestions = self.index.resolve(params.name)
        if target is None:
            site = KNOWN_SITES.get(_norm(params.name))
            if site:
                _open_url(site)
                return ToolResult(True, f"Opening {params.name} in your browser.", {"url": site})
            hint = f" Did you mean {', or '.join(suggestions)}?" if suggestions else ""
            return ToolResult(False, f"I couldn't find an app called {params.name}.{hint}", {"suggestions": suggestions})
        if not IS_WINDOWS:
            return ToolResult(False, "Opening desktop apps is only supported on Windows in this version.")
        try:
            os.startfile(target)  # type: ignore[attr-defined]  # no shell parsing of user text
        except OSError as exc:
            return ToolResult(False, f"I found {params.name} but couldn't start it: {exc.strerror or exc}.")
        return ToolResult(True, f"Opening {params.name}.", {"target": target})


def running_processes() -> list[str]:
    if not IS_WINDOWS:
        return []
    out = subprocess.run(["tasklist", "/FO", "CSV", "/NH"], capture_output=True, text=True, timeout=10,
                         creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
    return sorted({row[0] for row in csv.reader(io.StringIO(out)) if row})


def resolve_process(name: str, running: list[str]) -> str | None:
    key = _norm(name)
    image = PROCESS_ALIASES.get(key)
    lower = {r.lower(): r for r in running}
    if image and image.lower() in lower:
        return lower[image.lower()]
    for cand in (key.replace(" ", "") + ".exe", key + ".exe"):
        if cand in lower:
            return lower[cand]
    close = difflib.get_close_matches(key.replace(" ", "") + ".exe", list(lower), n=1, cutoff=0.85)
    return lower[close[0]] if close else None


class CloseAppParams(BaseModel):
    name: str = Field(..., min_length=1, max_length=100, description="Application to close, e.g. 'notepad'.")


class CloseApp(Tool):
    name = "close_app"
    description = "Close a running application gracefully (asks the app to exit; unsaved work prompts stay)."
    Params = CloseAppParams
    risk = Risk.SENSITIVE

    def confirm_prompt(self, params: CloseAppParams) -> str:
        return f"Close {params.name}? Any unsaved work there might be lost."

    def check(self, params: CloseAppParams, ctx: ToolContext) -> str | None:
        if not IS_WINDOWS:
            return "Closing apps is only supported on Windows in this version."
        image = resolve_process(params.name, running_processes())
        if image is None:
            return f"{params.name} doesn't seem to be running."
        if image.lower() in PROTECTED_PROCESSES:
            return f"I won't close {image}; it's a protected system process."
        return None

    def run(self, params: CloseAppParams, ctx: ToolContext) -> ToolResult:
        image = resolve_process(params.name, running_processes())
        if image is None:
            return ToolResult(False, f"{params.name} is no longer running.")
        proc = subprocess.run(["taskkill", "/IM", image], capture_output=True, text=True, timeout=15,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if proc.returncode != 0:
            return ToolResult(False, f"Windows refused to close {params.name}.", {"stderr": proc.stderr.strip()[:300]})
        return ToolResult(True, f"Closed {params.name}.", {"image": image})


# ------------------------------------------------------------- media / volume
VK = {"mute": 0xAD, "volume_down": 0xAE, "volume_up": 0xAF, "next": 0xB0, "previous": 0xB1,
      "stop_media": 0xB2, "play_pause": 0xB3}


def press_key(vk: int, times: int = 1) -> None:
    import ctypes

    user32 = ctypes.windll.user32  # type: ignore[attr-defined]
    for _ in range(times):
        user32.keybd_event(vk, 0, 0, 0)
        user32.keybd_event(vk, 0, 2, 0)  # KEYEVENTF_KEYUP


class SystemParams(BaseModel):
    action: str = Field(..., pattern="^(volume_up|volume_down|mute|play_pause|next|previous|stop_media|lock_screen)$",
                        description="volume_up/volume_down (about 10%), mute (toggles mute), media keys, lock_screen.")
    steps: int = Field(5, ge=1, le=50, description="Key presses for volume changes (each about 2%).")


class SystemControl(Tool):
    name = "system_control"
    description = "Control system volume, media playback keys, or lock the screen."
    Params = SystemParams

    def run(self, params: SystemParams, ctx: ToolContext) -> ToolResult:
        if not IS_WINDOWS:
            return ToolResult(False, "System controls are only supported on Windows in this version.")
        if params.action == "lock_screen":
            import ctypes

            ctypes.windll.user32.LockWorkStation()  # type: ignore[attr-defined]
            return ToolResult(True, "Locking the screen.")
        times = params.steps if params.action.startswith("volume") else 1
        press_key(VK[params.action], times)
        say = {"volume_up": "Volume up.", "volume_down": "Volume down.", "mute": "Toggled mute.",
               "play_pause": "Toggled play and pause.", "next": "Next track.", "previous": "Previous track.",
               "stop_media": "Stopped playback."}[params.action]
        return ToolResult(True, say)


# -------------------------------------------------------------------- scripts
class ScriptParams(BaseModel):
    name: str = Field(..., min_length=1, max_length=100, description="Name of an approved script.")


class RunScript(Tool):
    name = "run_script"
    description = "Run one of the user's pre-approved scripts by name (allowlist in settings). Lists none otherwise."
    Params = ScriptParams
    risk = Risk.SENSITIVE

    def _lookup(self, name: str, ctx: ToolContext) -> tuple[str, str] | None:
        scripts = {_norm(k): (k, v) for k, v in ctx.settings.scripts.items()}
        return scripts.get(_norm(name))

    def confirm_prompt(self, params: ScriptParams) -> str:
        return f"Run the approved script \"{params.name}\"?"

    def check(self, params: ScriptParams, ctx: ToolContext) -> str | None:
        hit = self._lookup(params.name, ctx)
        if not ctx.settings.scripts:
            return "No scripts are approved yet. Add them under \"scripts\" in data/settings.json."
        if hit is None:
            return f"\"{params.name}\" isn't an approved script. Approved: {', '.join(ctx.settings.scripts)}."
        if not Path(hit[1]).is_file():
            return f"The script file for \"{hit[0]}\" no longer exists."
        return None

    def run(self, params: ScriptParams, ctx: ToolContext) -> ToolResult:
        hit = self._lookup(params.name, ctx)
        assert hit
        label, path = hit
        ext = Path(path).suffix.lower()
        if ext == ".ps1":
            argv = ["powershell.exe", "-NoProfile", "-File", path]
        elif ext in (".bat", ".cmd"):
            argv = ["cmd.exe", "/c", path]
        elif ext == ".py":
            argv = ["py" if getattr(sys, "frozen", False) else sys.executable, path]
        else:
            argv = [path]
        proc = subprocess.Popen(argv, cwd=str(Path(path).parent), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return ToolResult(True, f"Started {label}.", {"pid": proc.pid, "argv": argv})
