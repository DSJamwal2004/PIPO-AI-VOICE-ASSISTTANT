"""File tools, confined to the user's allowed folders (settings.allowed_dirs + notes_dir).

* Reading (list/search/open folder or document) is SAFE.
* Creating folders is SENSITIVE; deleting is DESTRUCTIVE and goes to the Recycle Bin (send2trash).
* Executables and scripts are never opened by these tools.
"""

from __future__ import annotations

import datetime as dt
import fnmatch
import os
import re
import sys
from pathlib import Path

from pydantic import BaseModel, Field

from .base import Risk, Tool, ToolContext, ToolResult

FOLDER_ALIASES = {
    "documents": "Documents", "my documents": "Documents", "desktop": "Desktop", "downloads": "Downloads",
    "music": "Music", "pictures": "Pictures", "photos": "Pictures", "videos": "Videos", "home": "",
}
EXECUTABLE_EXT = {".exe", ".bat", ".cmd", ".ps1", ".vbs", ".js", ".jse", ".wsf", ".msi", ".com", ".scr",
                  ".lnk", ".reg", ".hta", ".py", ".pyw", ".jar", ".cpl", ".msc"}
MAX_SCAN = 20000


def allowed_roots(ctx: ToolContext) -> list[Path]:
    roots = [Path(p) for p in ctx.settings.allowed_dirs] + [Path(ctx.settings.notes_dir)]
    return [r.expanduser().resolve() for r in roots]


def resolve_user_path(raw: str, ctx: ToolContext) -> Path:
    raw = raw.strip().strip("\"'")
    key = raw.lower().strip()
    if key in FOLDER_ALIASES:
        return (Path.home() / FOLDER_ALIASES[key]).resolve()
    if key in ("notes", "pipo notes", "pipo"):
        return Path(ctx.settings.notes_dir).expanduser().resolve()
    p = Path(os.path.expandvars(raw)).expanduser()
    if not p.is_absolute():
        first = p.parts[0].lower() if p.parts else ""
        if first in FOLDER_ALIASES:
            p = Path.home() / FOLDER_ALIASES[first] / Path(*p.parts[1:])
        else:
            p = Path.home() / p
    return p.resolve()


def is_allowed(path: Path, ctx: ToolContext) -> bool:
    return any(path == r or path.is_relative_to(r) for r in allowed_roots(ctx))


def _deny(path: Path, ctx: ToolContext) -> str:
    return (f"I'm not allowed to touch {path}. Allowed folders: "
            + ", ".join(str(r) for r in allowed_roots(ctx)) + ".")


def safe_filename(name: str, default: str = "note") -> str:
    name = re.sub(r"[<>:\"/\\|?*\x00-\x1f]", "", name).strip(" .")
    name = re.sub(r"\s+", " ", name)[:80]
    if name.upper() in {"CON", "PRN", "AUX", "NUL"} | {f"COM{i}" for i in range(10)} | {f"LPT{i}" for i in range(10)}:
        name = "_" + name
    return name or default


class ListParams(BaseModel):
    folder: str = Field("documents", description="Folder name ('downloads', 'desktop', ...) or a path.")
    pattern: str = Field("*", max_length=100, description="Glob pattern, e.g. '*.pdf'.")
    limit: int = Field(25, ge=1, le=200)


class ListFiles(Tool):
    name = "list_files"
    description = "List files in one of the user's folders (newest first)."
    Params = ListParams

    def run(self, params: ListParams, ctx: ToolContext) -> ToolResult:
        folder = resolve_user_path(params.folder, ctx)
        if not is_allowed(folder, ctx):
            return ToolResult(False, _deny(folder, ctx))
        if not folder.is_dir():
            return ToolResult(False, f"The folder {folder} doesn't exist.")
        entries = [p for p in folder.iterdir() if fnmatch.fnmatch(p.name.lower(), params.pattern.lower())]
        entries.sort(key=lambda p: p.stat().st_mtime if p.exists() else 0, reverse=True)
        items = [{"name": p.name, "type": "folder" if p.is_dir() else "file",
                  "modified": dt.datetime.fromtimestamp(p.stat().st_mtime).isoformat(timespec="minutes")}
                 for p in entries[: params.limit]]
        if not items:
            return ToolResult(True, f"No matching files in {folder.name or folder}.", {"folder": str(folder), "items": []})
        names = ", ".join(i["name"] for i in items[:5])
        return ToolResult(True, f"{len(entries)} item(s) in {folder.name}. Most recent: {names}.",
                          {"folder": str(folder), "items": items, "total": len(entries)})


class SearchFilesParams(BaseModel):
    query: str = Field(..., min_length=1, max_length=100, description="Part of the file name to look for.")
    folder: str = Field("home", description="Where to search; defaults to all allowed folders.")
    limit: int = Field(20, ge=1, le=100)


class SearchFiles(Tool):
    name = "search_files"
    description = "Find files by name in the user's allowed folders."
    Params = SearchFilesParams

    def run(self, params: SearchFilesParams, ctx: ToolContext) -> ToolResult:
        if params.folder.lower() in ("home", "", "everywhere", "all"):
            roots = [r for r in allowed_roots(ctx) if r.is_dir()]
        else:
            root = resolve_user_path(params.folder, ctx)
            if not is_allowed(root, ctx):
                return ToolResult(False, _deny(root, ctx))
            roots = [root]
        q = params.query.lower()
        hits: list[str] = []
        scanned = 0
        for root in roots:
            for dirpath, dirnames, filenames in os.walk(root):
                dirnames[:] = [d for d in dirnames if not d.startswith(".") and d not in ("node_modules", "__pycache__")]
                for f in filenames:
                    scanned += 1
                    if q in f.lower():
                        hits.append(str(Path(dirpath) / f))
                        if len(hits) >= params.limit:
                            break
                if len(hits) >= params.limit or scanned > MAX_SCAN:
                    break
        if not hits:
            return ToolResult(True, f"I didn't find any files matching \"{params.query}\".", {"matches": []})
        return ToolResult(True, f"Found {len(hits)} file(s) matching \"{params.query}\", for example {Path(hits[0]).name}.",
                          {"matches": hits, "truncated": scanned > MAX_SCAN})


class OpenPathParams(BaseModel):
    path: str = Field(..., min_length=1, description="Folder alias or path of a folder/document to open.")


class OpenPath(Tool):
    name = "open_path"
    description = "Open a folder in File Explorer, or a document (not programs or scripts) with its default app."
    Params = OpenPathParams

    def check(self, params: OpenPathParams, ctx: ToolContext) -> str | None:
        p = resolve_user_path(params.path, ctx)
        if not is_allowed(p, ctx):
            return _deny(p, ctx)
        if not p.exists():
            return f"{p} doesn't exist."
        if p.is_file() and p.suffix.lower() in EXECUTABLE_EXT:
            return "For safety I don't open programs or scripts this way."
        return None

    def run(self, params: OpenPathParams, ctx: ToolContext) -> ToolResult:
        p = resolve_user_path(params.path, ctx)
        if sys.platform != "win32":
            return ToolResult(False, "Opening files is only supported on Windows in this version.")
        os.startfile(str(p))  # type: ignore[attr-defined]
        return ToolResult(True, f"Opening {p.name or p}.", {"path": str(p)})


class NoteParams(BaseModel):
    title: str = Field(..., min_length=1, max_length=120)
    content: str = Field(..., min_length=1, max_length=200_000)
    open_after: bool = Field(True, description="Open the note in Notepad afterwards.")


class CreateNote(Tool):
    name = "create_note"
    description = ("Save text (notes, letters, essays, code the user asked you to write) as a new .txt file in the "
                   "PIPO notes folder and optionally open it. Never overwrites existing files.")
    Params = NoteParams

    def run(self, params: NoteParams, ctx: ToolContext) -> ToolResult:
        folder = Path(ctx.settings.notes_dir).expanduser()
        folder.mkdir(parents=True, exist_ok=True)
        base = safe_filename(params.title)
        path = folder / f"{base}.txt"
        n = 2
        while path.exists():
            path = folder / f"{base} ({n}).txt"
            n += 1
        path.write_text(params.content, encoding="utf-8")
        if params.open_after and sys.platform == "win32":
            os.startfile(str(path))  # type: ignore[attr-defined]  # .txt only -> default editor
        return ToolResult(True, f"Saved \"{path.name}\" in your PIPO notes folder.", {"path": str(path)})


class FolderParams(BaseModel):
    path: str = Field(..., min_length=1, description="Folder to create, e.g. 'documents/projects/new'.")


class CreateFolder(Tool):
    name = "create_folder"
    description = "Create a new folder inside the user's allowed folders."
    Params = FolderParams
    risk = Risk.SENSITIVE

    def confirm_prompt(self, params: FolderParams) -> str:
        return f"Create the folder \"{params.path}\"?"

    def check(self, params: FolderParams, ctx: ToolContext) -> str | None:
        p = resolve_user_path(params.path, ctx)
        if not is_allowed(p, ctx):
            return _deny(p, ctx)
        if p.exists():
            return f"{p} already exists."
        return None

    def run(self, params: FolderParams, ctx: ToolContext) -> ToolResult:
        p = resolve_user_path(params.path, ctx)
        p.mkdir(parents=True, exist_ok=False)
        return ToolResult(True, f"Created the folder {p.name}.", {"path": str(p)})


class DeleteParams(BaseModel):
    path: str = Field(..., min_length=1, description="Exact file or folder path to move to the Recycle Bin.")


class DeletePath(Tool):
    name = "delete_path"
    description = ("Move a file or folder to the Recycle Bin (recoverable). Requires the exact path; "
                   "always requires the user's confirmation.")
    Params = DeleteParams
    risk = Risk.DESTRUCTIVE

    def confirm_prompt(self, params: DeleteParams) -> str:
        return f"Move \"{params.path}\" to the Recycle Bin?"

    def check(self, params: DeleteParams, ctx: ToolContext) -> str | None:
        p = resolve_user_path(params.path, ctx)
        if not is_allowed(p, ctx):
            return _deny(p, ctx)
        if p in allowed_roots(ctx) or p == Path.home().resolve():
            return "I won't delete a whole top-level folder."
        if not p.exists():
            return f"{p} doesn't exist."
        return None

    def run(self, params: DeleteParams, ctx: ToolContext) -> ToolResult:
        from send2trash import send2trash

        p = resolve_user_path(params.path, ctx)
        send2trash(str(p))
        return ToolResult(True, f"Moved {p.name} to the Recycle Bin.", {"path": str(p)})
