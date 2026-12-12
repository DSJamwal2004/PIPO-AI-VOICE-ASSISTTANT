"""Tool framework: schemas, risk levels, validation, confirmation and audit."""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from enum import Enum
from typing import TYPE_CHECKING, Any, ClassVar

from pydantic import BaseModel, ValidationError

if TYPE_CHECKING:  # pragma: no cover
    from ..config import Settings
    from ..events import EventBus
    from ..memory import MemoryStore
    from .timers import TimerService

log = logging.getLogger(__name__)


class Risk(str, Enum):
    SAFE = "safe"  # read-only or trivially reversible (open a website, tell the time)
    SENSITIVE = "sensitive"  # changes state the user may care about (close an app, run a script)
    DESTRUCTIVE = "destructive"  # removes data (delete to Recycle Bin, clear memory)


@dataclass
class ToolResult:
    ok: bool
    say: str  # short, speakable summary for the user
    data: dict[str, Any] = field(default_factory=dict)  # structured payload (sent to the LLM)
    sources: list[dict[str, str]] = field(default_factory=list)  # [{"title":..., "url":...}]

    def for_llm(self) -> dict[str, Any]:
        out: dict[str, Any] = {"ok": self.ok, "summary": self.say}
        if self.data:
            out["data"] = self.data
        if self.sources:
            out["sources"] = self.sources
        return out


@dataclass
class ToolContext:
    settings: "Settings"
    memory: "MemoryStore"
    bus: "EventBus"
    timers: "TimerService | None" = None


class NoParams(BaseModel):
    pass


class Tool:
    """Subclass and set ``name``, ``description``, ``risk``, ``Params``; implement :meth:`run`."""

    name: ClassVar[str]
    description: ClassVar[str]
    risk: ClassVar[Risk] = Risk.SAFE
    Params: ClassVar[type[BaseModel]] = NoParams
    expose_to_llm: ClassVar[bool] = True

    def run(self, params: BaseModel, ctx: ToolContext) -> ToolResult:  # pragma: no cover - abstract
        raise NotImplementedError

    def confirm_prompt(self, params: BaseModel) -> str:
        return f"Do you want me to run {self.name.replace('_', ' ')}?"

    def check(self, params: BaseModel, ctx: ToolContext) -> str | None:
        """Pre-flight validation beyond the schema (paths, allowlists). Return an error message or None."""
        return None

    @classmethod
    def openai_schema(cls) -> dict[str, Any]:
        schema = cls.Params.model_json_schema()
        _strip_titles(schema)
        schema.setdefault("properties", {})
        schema.setdefault("type", "object")
        return {
            "type": "function",
            "function": {"name": cls.name, "description": cls.description, "parameters": schema},
        }


def _strip_titles(node: Any, is_properties: bool = False) -> None:
    """Remove pydantic's auto-generated "title" annotations, but never a *parameter* named title."""
    if isinstance(node, dict):
        if not is_properties:
            node.pop("title", None)
        for k, v in node.items():
            _strip_titles(v, is_properties=(k == "properties" and not is_properties))
    elif isinstance(node, list):
        for v in node:
            _strip_titles(v)


@dataclass
class PendingAction:
    tool: Tool
    params: BaseModel
    prompt: str
    created: float = field(default_factory=time.time)
    tool_call_id: str | None = None

    def expired(self, ttl: float = 120.0) -> bool:
        return time.time() - self.created > ttl


class NeedsConfirmation(Exception):
    def __init__(self, pending: PendingAction):
        super().__init__(pending.prompt)
        self.pending = pending


class ToolError(Exception):
    """Raised for invalid tool requests (unknown tool, bad arguments, failed pre-checks)."""


class ToolRegistry:
    def __init__(self) -> None:
        self._tools: dict[str, Tool] = {}

    def register(self, tool: Tool) -> None:
        if tool.name in self._tools:
            raise ValueError(f"Duplicate tool name: {tool.name}")
        self._tools[tool.name] = tool

    def get(self, name: str) -> Tool:
        try:
            return self._tools[name]
        except KeyError:
            raise ToolError(f"Unknown tool '{name}'") from None

    def names(self) -> list[str]:
        return sorted(self._tools)

    def all(self) -> list[Tool]:
        return [self._tools[n] for n in self.names()]

    def llm_schemas(self) -> list[dict[str, Any]]:
        return [t.openai_schema() for t in self.all() if t.expose_to_llm]

    def validate(self, name: str, args: dict[str, Any] | None) -> tuple[Tool, BaseModel]:
        tool = self.get(name)
        try:
            params = tool.Params.model_validate(args or {})
        except ValidationError as exc:
            errs = "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors())
            raise ToolError(f"Invalid arguments for {name}: {errs}") from None
        return tool, params

    def execute(
        self,
        tool: Tool,
        params: BaseModel,
        ctx: ToolContext,
        *,
        confirmed: bool = False,
        tool_call_id: str | None = None,
    ) -> ToolResult:
        """Run a validated tool, enforcing its risk policy.

        Raises :class:`NeedsConfirmation` for SENSITIVE/DESTRUCTIVE tools unless ``confirmed``.
        Never raises for runtime failures: those become ``ToolResult(ok=False)``.
        """
        problem = tool.check(params, ctx)
        if problem:
            ctx.memory.audit(tool.name, params.model_dump(), "rejected", problem)
            return ToolResult(False, problem)
        if tool.risk is not Risk.SAFE and not confirmed:
            raise NeedsConfirmation(PendingAction(tool, params, tool.confirm_prompt(params), tool_call_id=tool_call_id))
        ctx.bus.emit("tool", name=tool.name, args=params.model_dump(), status="running")
        t0 = time.perf_counter()
        try:
            result = tool.run(params, ctx)
        except Exception as exc:  # tools must not crash the assistant
            log.exception("Tool %s failed", tool.name)
            result = ToolResult(False, f"Sorry, {tool.name.replace('_', ' ')} failed: {exc}")
        ms = int((time.perf_counter() - t0) * 1000)
        ctx.bus.emit("tool", name=tool.name, status="ok" if result.ok else "failed", ms=ms, say=result.say,
                     sources=result.sources)
        ctx.memory.audit(tool.name, params.model_dump(), "ok" if result.ok else "failed", result.say[:500])
        return result
