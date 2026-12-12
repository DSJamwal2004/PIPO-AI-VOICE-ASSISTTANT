"""Local web UI + WebSocket API.

Security: binds to 127.0.0.1; the WebSocket requires a per-launch random token (embedded in the page
served by this process) and an Origin header from this server. That blocks other websites open in the
browser from driving the assistant (cross-site WebSocket hijacking).
"""

from __future__ import annotations

import asyncio
import json
import logging
import secrets
from pathlib import Path
from typing import Any

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from .. import __version__
from ..config import apply_updates
from ..events import Event
from ..runtime import Runtime

log = logging.getLogger(__name__)
STATIC = Path(__file__).parent / "static"


def create_app(rt: Runtime, token: str | None = None) -> FastAPI:
    app = FastAPI(title="PIPO", version=__version__, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.token = token or secrets.token_urlsafe(24)
    app.state.rt = rt
    app.mount("/static", StaticFiles(directory=STATIC), name="static")

    @app.middleware("http")
    async def no_cache_static(request, call_next):
        response = await call_next(request)
        if request.url.path.startswith("/static/"):
            response.headers["Cache-Control"] = "no-cache"  # revalidate so UI updates apply immediately
        return response

    def allowed_origin(origin: str | None) -> bool:
        if origin is None:  # non-browser clients (tests, CLI tools) send no Origin
            return True
        port = rt.settings.port
        return origin in {f"http://127.0.0.1:{port}", f"http://localhost:{port}", "http://testserver"}

    @app.get("/", response_class=HTMLResponse)
    def index() -> HTMLResponse:
        html = (STATIC / "index.html").read_text(encoding="utf-8")
        html = html.replace("__PIPO_TOKEN__", app.state.token).replace("__PIPO_VERSION__", __version__)
        return HTMLResponse(html, headers={"Cache-Control": "no-store", "X-Frame-Options": "DENY",
                                           "Referrer-Policy": "no-referrer"})

    @app.get("/api/health")
    def health() -> JSONResponse:
        return JSONResponse({"ok": True, "version": __version__, "state": rt.assistant.state})

    @app.websocket("/ws")
    async def ws_endpoint(ws: WebSocket) -> None:
        if ws.query_params.get("token") != app.state.token or not allowed_origin(ws.headers.get("origin")):
            await ws.close(code=4403)
            return
        await ws.accept()
        loop = asyncio.get_running_loop()
        out: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=2000)

        def on_event(ev: Event) -> None:
            def put() -> None:
                if not out.full():
                    out.put_nowait(ev.to_dict())
            loop.call_soon_threadsafe(put)

        unsubscribe = rt.bus.subscribe(on_event)
        await ws.send_json(snapshot(rt))

        async def sender() -> None:
            while True:
                msg = await out.get()
                await ws.send_json(msg)

        send_task = asyncio.create_task(sender())
        bmic = rt.voice.browser_mic if rt.voice is not None else None
        page_id = secrets.token_hex(6)
        await ws.send_json({"type": "page", "id": page_id})
        capable = False
        try:
            while True:
                frame = await ws.receive()
                if frame.get("type") == "websocket.disconnect":
                    break
                if frame.get("bytes") is not None:  # microphone audio from the page: 16 kHz mono int16
                    if bmic is not None and capable:
                        bmic.push(frame["bytes"], page_id)
                    continue
                try:
                    msg = json.loads(frame.get("text") or "")
                except json.JSONDecodeError:
                    continue
                if msg.get("type") == "mic_capable":
                    if bmic is not None and not capable:
                        capable = True
                        bmic.add_page(page_id)
                    continue
                if msg.get("type") == "mic_info":
                    if bmic is not None:
                        bmic.set_label(str(msg.get("label", ""))[:120], page_id)
                    continue
                if msg.get("type") == "mic_error":
                    if bmic is not None:
                        bmic.fail(str(msg.get("message", ""))[:300], page_id)
                    continue
                if msg.get("type") == "mic" and bmic is not None:
                    bmic.claim(page_id)
                reply = await handle_client_message(rt, msg)
                if reply is not None:
                    await ws.send_json(reply)
        except WebSocketDisconnect:
            pass
        finally:
            if capable and bmic is not None:
                bmic.remove_page(page_id)
            unsubscribe()
            send_task.cancel()

    return app


def snapshot(rt: Runtime) -> dict[str, Any]:
    timers = rt.assistant.timers.list()
    return {
        "type": "hello",
        "settings": rt.settings.public_dict(),
        "state": rt.assistant.state,
        "llm": rt.llm_label(),
        "voice_available": rt.voice is not None,
        "tts_available": rt.speaker is not None and rt.speaker.enabled,
        "warnings": rt.warnings,
        "messages": [{"role": m["role"], "content": m["content"], "ts": m["ts"]} for m in rt.memory.current_messages()],
        "facts": rt.memory.list_facts(),
        "timers": [t.__dict__ for t in timers],
        "wake_mode": bool(rt.voice and rt.voice._wake_enabled),
        "pending": ({"prompt": rt.assistant.pending.prompt, "tool": rt.assistant.pending.tool.name}
                    if rt.assistant.pending else None),
    }


async def handle_client_message(rt: Runtime, msg: dict[str, Any]) -> dict[str, Any] | None:
    t = msg.get("type")
    a = rt.assistant
    if t == "text":
        text = str(msg.get("text", ""))[:4000]
        asyncio.get_running_loop().run_in_executor(None, a.handle_text, text, "text")
        return None
    if t == "mic":
        if rt.voice is None:
            return {"type": "error", "message": "Voice input is unavailable (see warnings)."}
        from ..events import State

        if a.state == State.LISTENING and rt.voice._active:
            rt.voice.finish_utterance()
        elif a.state == State.SPEAKING:
            a.stop()
            rt.voice.activate()
        else:
            rt.voice.activate()
        return None
    if t == "mic_cancel":
        if rt.voice is not None:
            rt.voice.deactivate()
        return None
    if t == "stop":
        a.stop()
        if rt.voice is not None and rt.voice._active:
            rt.voice.deactivate()
        return None
    if t == "confirm":
        asyncio.get_running_loop().run_in_executor(None, a.confirm, bool(msg.get("accept")))
        return None
    if t == "wake":
        if rt.voice is None:
            return {"type": "error", "message": "Voice input is unavailable."}
        rt.voice.set_wake_mode(bool(msg.get("enabled")))
        return None
    if t == "new_chat":
        rt.memory.new_conversation()
        return {"type": "new_conversation", "id": rt.memory.conversation_id}
    if t == "settings":
        try:
            changed = apply_updates(rt.settings, dict(msg.get("updates") or {}))
        except (ValueError, TypeError) as exc:
            return {"type": "error", "message": f"Invalid setting: {exc}"}
        await asyncio.get_running_loop().run_in_executor(None, rt.apply_settings, changed)
        return {"type": "settings_saved", "changed": changed}
    if t == "memory":
        action = msg.get("action")
        if action == "clear_history":
            n = rt.memory.clear_history()
            return {"type": "memory_cleared", "what": "history", "count": n}
        if action == "clear_facts":
            n = rt.memory.clear_facts()
            return {"type": "memory_cleared", "what": "facts", "count": n, "facts": []}
        if action == "delete_fact":
            rt.memory.delete_fact(int(msg.get("id", -1)))
            return {"type": "facts", "facts": rt.memory.list_facts()}
        if action == "facts":
            return {"type": "facts", "facts": rt.memory.list_facts()}
        return {"type": "error", "message": "unknown memory action"}
    if t == "conversations":
        return {"type": "conversations", "items": rt.memory.list_conversations()}
    if t == "conversation":
        return {"type": "conversation", "id": msg.get("id"), "messages": rt.memory.get_conversation(int(msg.get("id", 0)))}
    if t == "audit":
        return {"type": "audit", "items": rt.memory.recent_audit(100)}
    if t == "devices":
        return {"type": "devices", **list_devices()}
    if t == "voices":
        return {"type": "voices", "voices": await asyncio.get_running_loop().run_in_executor(None, list_voices)}
    if t == "export":
        return {"type": "export", "data": rt.memory.export()}
    return {"type": "error", "message": f"unknown message type {t!r}"}


def list_devices() -> dict[str, Any]:
    try:
        import sounddevice as sd

        devs = sd.query_devices()
        hostapis = sd.query_hostapis()
        ins, outs = [], []
        for i, d in enumerate(devs):
            api = hostapis[d["hostapi"]]["name"]
            if api not in ("MME", "Windows WASAPI"):
                continue  # keep the list short and usable
            item = {"index": i, "name": d["name"], "api": api}
            if d["max_input_channels"] > 0:
                ins.append(item)
            if d["max_output_channels"] > 0:
                outs.append(item)
        return {"inputs": ins, "outputs": outs, "default": list(sd.default.device)}
    except Exception as exc:
        return {"inputs": [], "outputs": [], "error": str(exc)}


_VOICE_CACHE: list[dict[str, str]] = []


def list_voices() -> list[dict[str, str]]:
    if not _VOICE_CACHE:
        try:
            from ..audio.tts import EdgeTTS

            for v in EdgeTTS.list_voices():
                _VOICE_CACHE.append({"name": v["ShortName"], "locale": v["Locale"], "gender": v.get("Gender", "")})
        except Exception as exc:
            log.warning("could not list voices: %s", exc)
    return _VOICE_CACHE
