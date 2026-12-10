"""Kaung AI — Daisy chat website backend (kaungai.cv).

FastAPI backend for the Muse-like chat site. The model registry and
chat engine live in the vendored omni.py in this same directory (a
copy of the Telegram bot's omni.py), and the Daisy persona in
instructions.txt in this same directory — so this repo is
self-contained and runs anywhere (e.g. Render) with no absolute
paths back to this machine.

No secrets live here. API keys stay in Muse's connected connectors
(custom.nvidia, custom.deepseek-web, OmniRoute on localhost:20128)
on this machine, exactly as the bot does. The ONLY exception is a
deployment outside this machine (e.g. Render), where you may set
NVIDIA_API_KEY as an environment variable — never paste a key into
a file or into chat.

Gemini Flash Lite is BLOCKED since Dec 8, 2026 (403 billing /
free-tier ineligible) and is marked unavailable in the UI. It is
skipped in the fallback chain in practice.
"""

import asyncio
import json
import os
import sys
import time

# httpx crashes on this machine's bracketed-IPv6 NO_PROXY entries.
os.environ.setdefault("NO_PROXY", "localhost,127.0.0.1")
os.environ.setdefault("no_proxy", "localhost,127.0.0.1")

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from omni import MODELS, Omni, chain_order  # noqa: E402  (vendored, same dir)

STATIC_DIR = os.path.join(BASE_DIR, "static")

DEFAULT_MODEL = "nemotron-lightning"
BLOCKED_MODELS = {"gemini-flash-lite"}  # 403 billing since Dec 8, 2026

# --- Daisy persona: the vendored instructions.txt in this dir,
# plus a short web-context header (the bot text mentions Telegram). --
try:
    with open(os.path.join(BASE_DIR, "instructions.txt")) as f:
        _BOT_INSTRUCTIONS = f.read().strip()
except OSError:
    _BOT_INSTRUCTIONS = ""

SYSTEM_PROMPT = (
    "You are Daisy, Kaung's friendly personal AI assistant, chatting "
    "on his website kaungai.cv. You are warm, helpful, and a bit "
    "playful. You are his helper, not a girlfriend, partner, or "
    "mother, and you have no feelings.\n\n" + _BOT_INSTRUCTIONS
)

# --- Omni client ---------------------------------------------------
# OmniRoute URL can be overridden (Render has no local OmniRoute).
OMNIROUTE_URL = os.environ.get(
    "OMNIROUTE_URL", "http://localhost:20128/v1/chat/completions")
omni = Omni(url=OMNIROUTE_URL)

# Render / outside-this-machine: a plain NVIDIA_API_KEY env var lets
# the NVIDIA-direct models work there. On this machine the connector
# surrogate is used instead and this env var is normally unset.
_env_nvidia_key = os.environ.get("NVIDIA_API_KEY", "").strip()
if _env_nvidia_key:
    omni._nvidia_token = _env_nvidia_key

app = FastAPI(title="Kaung AI — Daisy chat")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


def effective_chain(primary=None):
    """chain_order() from omni.py, minus the blocked Gemini model."""
    return [k for k in chain_order(primary) if k not in BLOCKED_MODELS]


def model_info(key):
    entry = MODELS[key]
    return {
        "id": key,
        "label": entry.get("label", key),
        "desc": entry.get("desc", ""),
        "vision": bool(entry.get("vision", False)),
        "via": entry.get("via", ""),
        "available": key not in BLOCKED_MODELS,
        "default": key == DEFAULT_MODEL,
        "blocked_reason": (
            "Gemini key blocked since Dec 8, 2026 (403 billing)" if key in BLOCKED_MODELS else None
        ),
    }


class ChatMessage(BaseModel):
    role: str
    content: str


class ChatRequest(BaseModel):
    model: str = DEFAULT_MODEL
    messages: list[ChatMessage] = Field(default_factory=list)


@app.get("/health")
async def health():
    omniroute_ok = False
    try:
        import httpx

        async with httpx.AsyncClient(timeout=3) as client:
            r = await client.get("http://127.0.0.1:20128/v1/models")
            omniroute_ok = r.status_code in (200, 401, 404)
    except Exception:
        omniroute_ok = False
    return {
        "status": "ok",
        "service": "kaungai-daisy-chat",
        "default_model": DEFAULT_MODEL,
        "models": len(MODELS),
        "providers": {
            "omniroute_localhost_20128": omniroute_ok,
            "nvidia": "connector custom.nvidia"
            + (" (env key set)" if _env_nvidia_key else ""),
            "deepseek": "connector custom.deepseek-web",
            "gemini": "blocked since Dec 8, 2026 (403 billing)",
        },
    }


@app.get("/api/models")
async def list_models():
    return {"default": DEFAULT_MODEL, "models": [model_info(k) for k in MODELS]}


async def _stream_chat(req: ChatRequest):
    """SSE stream: delta / model / done / error events. Never fakes a reply."""
    chosen = req.model if req.model in MODELS else DEFAULT_MODEL
    if chosen in BLOCKED_MODELS:
        chosen = DEFAULT_MODEL

    history = []
    for m in req.messages[-20:]:
        if m.role in ("user", "assistant") and m.content.strip():
            history.append({"role": m.role, "content": m.content})
    messages = [{"role": "system", "content": SYSTEM_PROMPT}] + history

    def sse(payload):
        return f"data: {json.dumps(payload)}\n\n"

    last_error = None
    for key in effective_chain(chosen):
        yielded = False
        try:
            yield sse({"type": "model", "model": key})
            async for content, _reasoning in omni._run_model_stream(key, messages):
                if content:
                    yielded = True
                    yield sse({"type": "delta", "content": content})
            if yielded:
                yield sse({"type": "done", "model": key})
                return
            last_error = RuntimeError(f"{key} streamed nothing")
        except Exception as exc:  # noqa: BLE001 - try the next model
            if yielded:
                yield sse({"type": "error",
                           "error": f"Stream stopped mid-reply from {key}: {exc}"})
                return
            last_error = exc
    # Every model failed: honest error, never a canned answer.
    yield sse({"type": "error",
               "error": "All models failed for this turn. "
                        f"Last error: {last_error}"})


@app.post("/api/chat")
async def chat(req: ChatRequest):
    return StreamingResponse(
        _stream_chat(req),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


# Frontend (static/index.html + daisy.jpg) served from /.
app.mount("/", StaticFiles(directory=STATIC_DIR, html=True), name="static")


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="127.0.0.1", port=8000)
