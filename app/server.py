"""Local API + live event stream for the UI. Bound to 127.0.0.1 and protected by
a random per-launch token so other websites in your browser can't read it."""
from __future__ import annotations

import asyncio
import base64
import json
import secrets
import sys
import threading
import time
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from . import window
from .assistant import assistant
from .audio import list_input_devices
from .config import DEFAULTS, PROVIDERS, config
from .llm import (_CLASSES, LLMError, auto_select, auto_select_account, friendly_error,
                  stream_resilient)
from .memory import extract_text, memory

TOKEN = secrets.token_urlsafe(24)
STATIC = Path(__file__).parent / "static"

app = FastAPI(title="Ultimator Meeting Companion", docs_url=None, redoc_url=None, openapi_url=None)
app.mount("/static", StaticFiles(directory=STATIC), name="static")

_clients: set[WebSocket] = set()
_loop: asyncio.AbstractEventLoop | None = None


# ---------- event broadcast (called from worker threads) ----------
async def _send_all(event: dict) -> None:
    data = json.dumps(event)
    dead = []
    for ws in list(_clients):
        try:
            await ws.send_text(data)
        except Exception:
            dead.append(ws)
    for ws in dead:
        _clients.discard(ws)


def broadcast(event: dict) -> None:
    if _loop is not None and _clients:
        asyncio.run_coroutine_threadsafe(_send_all(event), _loop)


assistant.emit = broadcast


@app.on_event("startup")
async def _startup() -> None:
    global _loop
    _loop = asyncio.get_running_loop()


@app.middleware("http")
async def _auth(request: Request, call_next):
    if request.url.path.startswith("/api/"):
        if request.headers.get("x-token") != TOKEN:
            return JSONResponse({"detail": "unauthorized"}, status_code=401)
    return await call_next(request)


@app.get("/")
async def index():
    return FileResponse(STATIC / "index.html")


@app.websocket("/ws")
async def ws_endpoint(ws: WebSocket):
    if ws.query_params.get("token") != TOKEN:
        await ws.close(code=4401)
        return
    await ws.accept()
    _clients.add(ws)
    await ws.send_text(json.dumps({"type": "snapshot", **assistant.snapshot()}))
    try:
        while True:
            await ws.receive_text()
    except WebSocketDisconnect:
        pass
    finally:
        _clients.discard(ws)


# ---------- meeting ----------
@app.get("/api/state")
async def state():
    return {**assistant.snapshot(), "accounts": config.accounts(), "providers": PROVIDERS,
            "settings": {k: config.get(k) for k in DEFAULTS if k not in ("accounts",)}}


@app.post("/api/meeting/start")
async def meeting_start(body: dict):
    assistant.start(body.get("title", ""))
    return {"ok": True}


@app.post("/api/meeting/stop")
async def meeting_stop():
    assistant.stop()
    return {"ok": True}


@app.post("/api/ask")
async def ask(body: dict):
    q = (body.get("question") or "").strip()
    return {"id": assistant.answer(q or None)}


@app.post("/api/answer-now")
async def answer_now():
    return {"id": assistant.answer_now()}


@app.post("/api/mode")
async def set_mode(body: dict):
    try:
        assistant.set_mode(str(body.get("mode") or ""))
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"ok": True, "mode": body["mode"]}


# ---------- settings ----------
@app.post("/api/settings")
async def save_settings(body: dict):
    config.update(body)
    if any(k in body for k in ("hide_from_screen_share", "hide_taskbar_icon", "always_on_top")):
        window.apply_window_prefs()
    return {"ok": True}


@app.get("/api/devices")
async def devices():
    return await asyncio.to_thread(list_input_devices)


# ---------- accounts ----------
@app.post("/api/accounts")
async def upsert_account(body: dict):
    try:
        acc = config.upsert_account(body)
    except ValueError as e:
        raise HTTPException(400, str(e))
    picked = None
    if not acc.get("model") or (body.get("api_key") and not body.get("working")):
        # no model chosen, or a new key that hasn't been tested: find one that works
        try:
            picked = await asyncio.to_thread(auto_select_account, acc["id"])
        except Exception as e:
            return {"account": config.account(acc["id"]), "accounts": config.accounts(),
                    "warning": friendly_error(e)}
    return {"account": config.account(acc["id"]), "accounts": config.accounts(), "picked": picked}


@app.delete("/api/accounts/{account_id}")
async def delete_account(account_id: str):
    config.delete_account(account_id)
    return {"accounts": config.accounts()}


@app.post("/api/accounts/{account_id}/activate")
async def activate_account(account_id: str):
    try:
        config.set_active(account_id)
    except ValueError as e:
        raise HTTPException(404, str(e))
    broadcast({"type": "account_changed", "active_account": account_id})
    return {"ok": True}


@app.post("/api/models/auto")
async def models_auto(body: dict):
    """Test the best candidate models for a key (just typed, or a saved account's) and pick one that works."""
    provider = body.get("provider")
    if provider not in _CLASSES:
        raise HTTPException(400, "Unknown provider")
    key = (body.get("api_key") or "").strip() or (config.get_api_key(body["id"]) if body.get("id") else None)
    if not key and provider != "openai_compatible":
        raise HTTPException(400, "Paste an API key first")
    acc = {"id": body.get("id") or "tmp", "label": "tmp", "provider": provider,
           "model": "", "base_url": body.get("base_url") or ""}
    try:
        return await asyncio.to_thread(auto_select, acc, key)
    except Exception as e:
        raise HTTPException(400, friendly_error(e) if not isinstance(e, LLMError) else str(e))


@app.post("/api/accounts/{account_id}/test")
async def test_account(account_id: str):
    acc = config.account(account_id)
    if not acc:
        raise HTTPException(404, "No such account")
    info: dict = {}

    def run():
        t = time.time()
        out = "".join(stream_resilient("Reply with exactly: OK", "Ping", account=acc, max_tokens=20, info=info))
        return out, time.time() - t

    try:
        out, secs = await asyncio.to_thread(run)
    except Exception as e:
        return {"ok": False, "error": str(e) if isinstance(e, LLMError) else friendly_error(e)}
    model = info.get("model")
    note = f" (switched to {model})" if info.get("fallback") else ""
    return {"ok": True, "reply": out.strip()[:100], "model": model, "secs": round(secs, 1),
            "message": f"{model} answered in {secs:.1f}s{note}", "accounts": config.accounts()}


# ---------- memory ----------
@app.get("/api/meetings")
async def meetings():
    return memory.list_meetings()


@app.get("/api/meetings/{meeting_id}")
async def meeting(meeting_id: int):
    m = memory.get_meeting(meeting_id)
    if not m:
        raise HTTPException(404, "Not found")
    return m


@app.delete("/api/meetings/{meeting_id}")
async def delete_meeting(meeting_id: int):
    if assistant.running and assistant.meeting_id == meeting_id:
        raise HTTPException(409, "Stop the meeting first")
    memory.delete_meeting(meeting_id)
    return {"ok": True}


_reindex_timers: dict[int, threading.Timer] = {}
_reindex_lock = threading.Lock()


def _schedule_reindex(meeting_id: int) -> None:
    """Re-embed an edited meeting so answers use the corrected text. Debounced, so a burst
    of edits triggers one re-index."""
    with _reindex_lock:
        t = _reindex_timers.pop(meeting_id, None)
        if t:
            t.cancel()
        t = threading.Timer(1.5, memory.index_meeting, args=(meeting_id,))
        t.daemon = True
        _reindex_timers[meeting_id] = t
        t.start()


def _editable(meeting_id: int | None) -> int:
    if meeting_id is None:
        raise HTTPException(404, "Not found")
    if (assistant.running or assistant.starting) and assistant.meeting_id == meeting_id:
        raise HTTPException(409, "This meeting is still running. Stop it first, then edit.")
    return meeting_id


def _text(body: dict, key: str) -> str | None:
    v = body.get(key)
    return None if v is None else str(v).strip()


@app.patch("/api/meetings/{meeting_id}")
async def edit_meeting(meeting_id: int, body: dict):
    _editable(meeting_id)
    title = _text(body, "title")
    if title is not None and not title:
        raise HTTPException(400, "Title can't be empty")
    if not memory.update_meeting(meeting_id, title=title, summary=_text(body, "summary")):
        raise HTTPException(404, "Not found")
    _schedule_reindex(meeting_id)
    return memory.get_meeting(meeting_id)


@app.patch("/api/utterances/{utt_id}")
async def edit_utterance(utt_id: int, body: dict):
    text = _text(body, "text")
    if not text:
        raise HTTPException(400, "Text can't be empty. Delete the line instead.")
    with memory.lock:
        mid = memory._row_meeting("utterances", utt_id)
    _editable(mid)
    memory.update_utterance(utt_id, text)
    _schedule_reindex(mid)
    return {"ok": True}


@app.delete("/api/utterances/{utt_id}")
async def delete_utterance(utt_id: int):
    with memory.lock:
        mid = memory._row_meeting("utterances", utt_id)
    _editable(mid)
    memory.delete_utterance(utt_id)
    _schedule_reindex(mid)
    return {"ok": True}


@app.patch("/api/qa/{qa_id}")
async def edit_qa(qa_id: int, body: dict):
    with memory.lock:
        mid = memory._row_meeting("qa", qa_id)
    _editable(mid)
    memory.update_qa(qa_id, question=_text(body, "question"), answer=_text(body, "answer"))
    return {"ok": True}


@app.delete("/api/qa/{qa_id}")
async def delete_qa(qa_id: int):
    with memory.lock:
        mid = memory._row_meeting("qa", qa_id)
    _editable(mid)
    memory.delete_qa(qa_id)
    return {"ok": True}


@app.post("/api/meetings/{meeting_id}/resummarize")
async def resummarize(meeting_id: int):
    threading.Thread(target=assistant.summarize, args=(meeting_id,), daemon=True).start()
    return {"ok": True}


@app.get("/api/docs")
async def docs():
    return memory.list_docs()


@app.post("/api/docs")
async def add_doc(body: dict):
    name = (body.get("name") or "Note").strip()
    if body.get("data_b64"):
        content = extract_text(name, base64.b64decode(body["data_b64"]))
        kind = "doc"
    else:
        content = body.get("content") or ""
        kind = "note"
    if not content.strip():
        raise HTTPException(400, "No text found in that file")
    doc_id = await asyncio.to_thread(memory.add_document, name, kind, content)
    return {"id": doc_id}


@app.delete("/api/docs/{doc_id}")
async def delete_doc(doc_id: int):
    memory.delete_doc(doc_id)
    return {"ok": True}


# ---------- full reset ----------
# Two confirmations: the UI asks "are you sure?", then the user must type a random
# 4-digit code issued here. The code is checked server-side, expires, and works once.
_reset_code: dict = {"code": None, "expires": 0.0}


def _not_running() -> None:
    if assistant.running or assistant.starting:
        raise HTTPException(409, "Stop the meeting first, then reset.")


@app.post("/api/reset/code")
async def reset_code():
    _not_running()
    _reset_code["code"] = f"{secrets.randbelow(9000) + 1000}"
    _reset_code["expires"] = time.time() + 180
    return {"code": _reset_code["code"]}


@app.post("/api/reset")
async def reset_all(body: dict):
    _not_running()
    code, expected = str(body.get("code") or "").strip(), _reset_code["code"]
    if not expected or time.time() > _reset_code["expires"]:
        raise HTTPException(400, "That code expired. Start the reset again.")
    if code != expected:
        raise HTTPException(400, "Wrong code. Nothing was reset.")
    _reset_code["code"] = None  # one use only
    from . import llm
    with _reindex_lock:
        for t in _reindex_timers.values():
            t.cancel()
        _reindex_timers.clear()
    assistant.reset()
    await asyncio.to_thread(memory.reset_all)
    config.reset()
    llm.reset_state()
    for s in {id(sys.stdout): sys.stdout, id(sys.stderr): sys.stderr}.values():
        # the log holds transcript text, so clear it too (only when logging to our file)
        if str(getattr(s, "name", "")).endswith("app.log"):
            try:
                s.flush()
                s.truncate(0)
            except Exception:
                pass
    print("[reset] app reset to first-launch state", flush=True)
    broadcast({"type": "reset"})
    return {"ok": True}


@app.post("/api/window/hide")
async def hide_window():
    window.toggle()
    return {"ok": True}
