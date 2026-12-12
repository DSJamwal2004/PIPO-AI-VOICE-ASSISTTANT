"""Utility tools: date/time, calculator, memory facts, conversation history, timers."""

from __future__ import annotations

import ast
import datetime as dt
import math
import operator

from pydantic import BaseModel, Field

from .base import Risk, Tool, ToolContext, ToolResult


class GetDateTime(Tool):
    name = "get_datetime"
    description = "Get the current local date, time and weekday on the user's computer."

    def run(self, params: BaseModel, ctx: ToolContext) -> ToolResult:
        now = dt.datetime.now().astimezone()
        say = now.strftime("It's %I:%M %p on %A, %d %B %Y.").replace(" 0", " ", 1)
        return ToolResult(True, say, {"iso": now.isoformat(timespec="seconds"), "timezone": str(now.tzinfo)})


# ---------------------------------------------------------------- calculator
_BIN = {
    ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv, ast.Mod: operator.mod, ast.Pow: operator.pow,
}
_UN = {ast.UAdd: operator.pos, ast.USub: operator.neg}
_FUNCS = {
    "sqrt": math.sqrt, "sin": math.sin, "cos": math.cos, "tan": math.tan, "log": math.log,
    "log10": math.log10, "log2": math.log2, "exp": math.exp, "abs": abs, "round": round,
    "floor": math.floor, "ceil": math.ceil, "factorial": math.factorial, "radians": math.radians,
    "degrees": math.degrees, "asin": math.asin, "acos": math.acos, "atan": math.atan,
}
_CONSTS = {"pi": math.pi, "e": math.e, "tau": math.tau}


class CalcError(ValueError):
    pass


def safe_eval(expr: str) -> float | int:
    """Evaluate an arithmetic expression without ``eval`` (AST whitelist)."""
    expr = expr.replace("^", "**").replace("×", "*").replace("÷", "/").replace(",", "")
    if len(expr) > 200:
        raise CalcError("expression too long")
    try:
        tree = ast.parse(expr, mode="eval")
    except SyntaxError:
        raise CalcError("I couldn't parse that expression") from None

    def ev(node: ast.AST) -> float | int:
        if isinstance(node, ast.Expression):
            return ev(node.body)
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)) and not isinstance(node.value, bool):
            return node.value
        if isinstance(node, ast.BinOp) and type(node.op) in _BIN:
            left, right = ev(node.left), ev(node.right)
            if isinstance(node.op, ast.Pow) and abs(right) > 1000:
                raise CalcError("exponent too large")
            return _BIN[type(node.op)](left, right)
        if isinstance(node, ast.UnaryOp) and type(node.op) in _UN:
            return _UN[type(node.op)](ev(node.operand))
        if isinstance(node, ast.Name) and node.id in _CONSTS:
            return _CONSTS[node.id]
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in _FUNCS and not node.keywords:
            args = [ev(a) for a in node.args]
            if node.func.id == "factorial" and (args[0] > 1000 or args[0] != int(args[0])):
                raise CalcError("factorial argument must be a whole number up to 1000")
            return _FUNCS[node.func.id](*args)
        raise CalcError("unsupported expression")

    try:
        return ev(tree)
    except ZeroDivisionError:
        raise CalcError("division by zero") from None
    except (OverflowError, ValueError) as exc:
        raise CalcError(str(exc)) from None


def format_number(x: float | int) -> str:
    if isinstance(x, float):
        if x.is_integer() and abs(x) < 1e15:
            return str(int(x))
        return f"{x:.10g}"
    return str(x)


class CalcParams(BaseModel):
    expression: str = Field(..., description="Arithmetic expression, e.g. '(12.5*3)/7' or 'sqrt(2)'.")


class Calculate(Tool):
    name = "calculate"
    description = "Evaluate an arithmetic expression exactly (+ - * / ** %, sqrt, sin, log, pi...)."
    Params = CalcParams

    def run(self, params: CalcParams, ctx: ToolContext) -> ToolResult:
        try:
            value = safe_eval(params.expression)
        except CalcError as exc:
            return ToolResult(False, f"I couldn't calculate that: {exc}.")
        return ToolResult(True, f"{params.expression} = {format_number(value)}", {"result": value})


# -------------------------------------------------------------------- memory
class RememberParams(BaseModel):
    fact: str = Field(..., min_length=2, max_length=500, description="The fact to remember about the user.")


class Remember(Tool):
    name = "remember_fact"
    description = ("Store a fact in long-term memory. ONLY use when the user explicitly asks you to "
                   "remember something.")
    Params = RememberParams

    def run(self, params: RememberParams, ctx: ToolContext) -> ToolResult:
        added = ctx.memory.add_fact(params.fact)
        return ToolResult(True, "Got it, I'll remember that." if added else "I already know that.")


class RecallMemory(Tool):
    name = "list_memories"
    description = "List the facts the user has asked PIPO to remember."

    def run(self, params: BaseModel, ctx: ToolContext) -> ToolResult:
        facts = [f["text"] for f in ctx.memory.list_facts()]
        if not facts:
            return ToolResult(True, "I haven't been asked to remember anything yet.", {"facts": []})
        return ToolResult(True, "Here's what I remember: " + "; ".join(facts) + ".", {"facts": facts})


class ForgetParams(BaseModel):
    query: str = Field(..., min_length=2, description="Text identifying the fact(s) to forget.")


class ForgetFact(Tool):
    name = "forget_fact"
    description = "Delete remembered facts that contain the given text."
    Params = ForgetParams
    risk = Risk.SENSITIVE

    def confirm_prompt(self, params: ForgetParams) -> str:
        return f"Should I forget everything I remember about \"{params.query}\"?"

    def run(self, params: ForgetParams, ctx: ToolContext) -> ToolResult:
        removed = ctx.memory.forget_matching(params.query)
        if not removed:
            return ToolResult(False, f"I don't have any memory matching \"{params.query}\".")
        return ToolResult(True, f"Forgotten {len(removed)} item(s).", {"removed": removed})


class ClearMemoryParams(BaseModel):
    what: str = Field("history", pattern="^(history|facts|all)$",
                      description="'history' = conversations, 'facts' = remembered facts, 'all' = both.")


class ClearMemory(Tool):
    name = "clear_memory"
    description = "Delete stored conversation history and/or remembered facts."
    Params = ClearMemoryParams
    risk = Risk.DESTRUCTIVE

    def confirm_prompt(self, params: ClearMemoryParams) -> str:
        label = {"history": "all saved conversation history", "facts": "everything you asked me to remember",
                 "all": "all conversation history and remembered facts"}[params.what]
        return f"This permanently deletes {label}. Are you sure?"

    def run(self, params: ClearMemoryParams, ctx: ToolContext) -> ToolResult:
        parts = []
        if params.what in ("history", "all"):
            ctx.memory.clear_history()
            parts.append("conversation history")
        if params.what in ("facts", "all"):
            ctx.memory.clear_facts()
            parts.append("remembered facts")
        return ToolResult(True, f"Done. I've cleared {' and '.join(parts)}.")


# -------------------------------------------------------------------- timers
class TimerParams(BaseModel):
    seconds: int = Field(..., ge=1, le=7 * 24 * 3600, description="Delay in seconds.")
    message: str = Field("Time's up", max_length=200, description="What to say when the timer fires.")


class SetTimer(Tool):
    name = "set_timer"
    description = "Set a timer or reminder that PIPO will announce after the given number of seconds."
    Params = TimerParams

    def run(self, params: TimerParams, ctx: ToolContext) -> ToolResult:
        if ctx.timers is None:
            return ToolResult(False, "Timers aren't available in this mode.")
        t = ctx.timers.add(params.seconds, params.message)
        return ToolResult(True, f"Okay, I'll remind you in {human_duration(params.seconds)}: {params.message}.",
                          {"id": t.id, "due": t.due})


class ListTimers(Tool):
    name = "list_timers"
    description = "List active timers and reminders."

    def run(self, params: BaseModel, ctx: ToolContext) -> ToolResult:
        if ctx.timers is None:
            return ToolResult(False, "Timers aren't available in this mode.")
        items = ctx.timers.list()
        if not items:
            return ToolResult(True, "You have no active timers.", {"timers": []})
        import time as _t
        desc = "; ".join(f"{t.message} in {human_duration(int(t.due - _t.time()))}" for t in items)
        return ToolResult(True, f"Active timers: {desc}.", {"timers": [t.__dict__ for t in items]})


class CancelTimers(Tool):
    name = "cancel_timers"
    description = "Cancel all active timers and reminders."

    def run(self, params: BaseModel, ctx: ToolContext) -> ToolResult:
        if ctx.timers is None:
            return ToolResult(False, "Timers aren't available in this mode.")
        n = ctx.timers.cancel_all()
        return ToolResult(True, f"Cancelled {n} timer(s)." if n else "There were no timers to cancel.")


def human_duration(seconds: int) -> str:
    seconds = max(0, int(seconds))
    parts = []
    for unit, size in (("day", 86400), ("hour", 3600), ("minute", 60), ("second", 1)):
        if seconds >= size:
            n, seconds = divmod(seconds, size)
            parts.append(f"{n} {unit}{'s' if n != 1 else ''}")
    return " and ".join(parts[:2]) if parts else "0 seconds"
