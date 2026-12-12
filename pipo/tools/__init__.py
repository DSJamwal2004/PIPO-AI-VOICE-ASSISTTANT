"""Tool registry factory."""

from __future__ import annotations

from ..config import Settings
from .base import NeedsConfirmation, PendingAction, Risk, Tool, ToolContext, ToolError, ToolRegistry, ToolResult
from .files import CreateFolder, CreateNote, DeletePath, ListFiles, OpenPath, SearchFiles
from .system import AppIndex, CloseApp, OpenApp, RunScript, SystemControl
from .utility import (Calculate, CancelTimers, ClearMemory, ForgetFact, GetDateTime, ListTimers, RecallMemory,
                      Remember, SetTimer)
from .web import BrowserSearch, GetNews, GetWeather, OpenWebsite, PlayYouTube, WebSearch

__all__ = ["NeedsConfirmation", "PendingAction", "Risk", "Tool", "ToolContext", "ToolError", "ToolRegistry",
           "ToolResult", "build_registry"]


def build_registry(settings: Settings) -> ToolRegistry:
    reg = ToolRegistry()
    for tool in (
        GetDateTime(), Calculate(), Remember(), RecallMemory(), ForgetFact(), ClearMemory(),
        SetTimer(), ListTimers(), CancelTimers(),
        WebSearch(), GetNews(), GetWeather(), OpenWebsite(), BrowserSearch(), PlayYouTube(),
        OpenApp(AppIndex(settings.apps)), CloseApp(), SystemControl(), RunScript(),
        ListFiles(), SearchFiles(), OpenPath(), CreateNote(), CreateFolder(), DeletePath(),
    ):
        reg.register(tool)
    return reg
