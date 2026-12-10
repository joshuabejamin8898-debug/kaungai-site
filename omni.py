"""Chat completions through the local OmniRoute server (httpx only).

Models (verified Dec 8, 2026):
  primary:  gemini/gemini-flash-lite-latest  (Kaung's Gemini key, via OmniRoute)
  nvidia:   nvidia/nemotron-3.5-lightning-30b-a3b
            (Kaung's NVIDIA key, direct NVIDIA API — OmniRoute routes
            nvidia/* model IDs to the g4f-nvidia provider instead, so the
            bot calls https://integrate.api.nvidia.com/v1 directly.
            Vision middle step: nvidia/nemotron-3.5-super-vl-120b-a12b.)
  fallback: duckduckgo-web/gpt-4o-mini       (keyless, via OmniRoute)
  deepseek: DeepSeek-V4.1-Flash (free web chat, via its private API;
            thinking stays OFF — with thinking on, the whole reply
            lands in the THINK fragment and the visible answer comes
            back empty, checked Dec 9, 2026 on both "default" and
            "expert" model types)

The NVIDIA step only switches in when the primary fails, and the
fallback only when NVIDIA also fails — it is not "no limit": each
free provider has its own daily/minute caps (NVIDIA: ~40 req/min).

Images: sent as a base64 data-URI image_url part (OpenAI chat format).
OmniRoute passes it through to the provider; Gemini accepts images.

Voice: HONEST LIMIT, read this before touching it. Telegram voice
messages are OGG Opus files. This module tries the OpenAI chat format
``input_audio`` part against the primary model, then the fallback.
If the provider rejects audio input (400/404/422, or an explicit
"unsupported" error), it raises AudioNotSupported and the bot tells
the user plainly that it cannot listen to voice messages yet. No
fake transcription is ever produced: a reply is only ever the model's
real response to real audio, or an honest "I can't hear this" message.
If OmniRoute (or a provider behind it) gains audio support later,
this is the one place that needs changing.
"""

import asyncio
import json
import os

# httpx crashes on this machine's bracketed-IPv6 NO_PROXY entries.
os.environ["NO_PROXY"] = "localhost,127.0.0.1"
os.environ["no_proxy"] = "localhost,127.0.0.1"

import httpx

PRIMARY_MODEL = "gemini/gemini-flash-lite-latest"
NVIDIA_MODEL = "nvidia/nemotron-3.5-lightning-30b-a3b"
NVIDIA_VISION_MODEL = "nvidia/nemotron-3.5-super-vl-120b-a12b"
FALLBACK_MODEL = "duckduckgo-web/gpt-4o-mini"

# Model registry for /models: key -> label, short description, how to
# call it ("omni" = through OmniRoute on localhost, "nvidia" = direct
# NVIDIA API call, "deepseek" = DeepSeek free web chat via its private
# API) and the upstream model id. Every entry was verified live on
# Dec 8, 2026 with a one-word reply test, except the vision models
# which were verified with a one-pixel image test; DeepSeek was
# verified live on Dec 9, 2026 the same way.
MODELS = {
    "gemini-flash-lite": {
        "label": "Gemini Flash Lite",
        "desc": "Google, fast, default",
        "via": "omni",
        "model": "gemini/gemini-flash-lite-latest",
        "vision": True,
    },
    "nemotron-lightning": {
        "label": "Nemotron Lightning",
        "desc": "NVIDIA, fast chat",
        "via": "nvidia",
        "model": "nvidia/nemotron-3.5-lightning-30b-a3b",
    },
    "nemotron-ultra": {
        "label": "Nemotron Ultra 550B",
        "desc": "NVIDIA, strongest reasoning, slower",
        "via": "nvidia",
        "model": "nvidia/nemotron-3-ultra-550b-a55b",
    },
    "nemotron-reasoning": {
        "label": "Nemotron Reasoning",
        "desc": "NVIDIA, thinks step by step",
        "via": "nvidia",
        "model": "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning",
    },
    "nemotron-bolt": {
        "label": "Nemotron Bolt E4B",
        "desc": "NVIDIA, fast thinking model",
        "via": "nvidia",
        "model": "nvidia/nemotron-3.5-bolt-e4b",
    },
    "kimi": {
        "label": "Kimi K3.1 Pro",
        "desc": "Moonshot, long context",
        "via": "nvidia",
        "model": "moonshotai/kimi-k3.1-pro",
    },
    "glm-flash": {
        "label": "GLM Flash",
        "desc": "Z.ai, fast general chat",
        "via": "nvidia",
        "model": "z-ai/glm-5.3-flash",
    },
    "mistral-large": {
        "label": "Mistral Large",
        "desc": "Mistral, strong general chat",
        "via": "nvidia",
        "model": "mistralai/mistral-large-4-1t-a52b",
    },
    "duckduckgo": {
        "label": "GPT-4o mini (keyless)",
        "desc": "DuckDuckGo, no key needed",
        "via": "omni",
        "model": "duckduckgo-web/gpt-4o-mini",
    },
    "step5-preview": {
        "label": "Step 5 Preview",
        "desc": "StepFun, sees photos",
        "via": "nvidia",
        "model": "stepfun-ai/step-5-preview",
        "vision": True,
    },
    "deepseek-v4-flash": {
        "label": "DeepSeek V4.1 Flash",
        "desc": "DeepSeek web chat, free",
        "via": "deepseek",
        "model": "deepseek-v4.1-flash",
    },
}

# Fallback order when the chosen model fails. The chosen model goes
# first; the rest of this list follow in order, minus duplicates.
DEFAULT_CHAIN = ["gemini-flash-lite", "nemotron-lightning", "duckduckgo"]
DEFAULT_MODEL = "gemini-flash-lite"


def chain_order(primary=None):
    """Try order for a chat turn: chosen model first, then the chain."""
    order = []
    if primary in MODELS:
        order.append(primary)
    for key in DEFAULT_CHAIN:
        if key not in order:
            order.append(key)
    return order

NVIDIA_URL = "https://integrate.api.nvidia.com/v1/chat/completions"
NVIDIA_CONNECTOR = "custom.nvidia"

DEEPSEEK_CONNECTOR = "custom.deepseek-web"
DEEPSEEK_BIN = ("/home/hatch/workspace/custom-connectors/"
                "custom.deepseek-web/bin")

DEFAULT_URL = "http://localhost:20128/v1/chat/completions"


def _resolve_nvidia_surrogate():
    """Fetch the raw ``hsurr:`` surrogate for the NVIDIA API key.

    The key lives in the registered connection custom.nvidia and is
    never in any file. Unlike the Telegram token (raw in the URL
    path), the NVIDIA surrogate goes in the Authorization header,
    exactly like the Gemini helper does. Raises RuntimeError with a
    plain message (no credential material) when it cannot be fetched.
    """
    import sys

    bin_dir = "/opt/muse/skills/custom-connector-setup/bin"
    if bin_dir not in sys.path:
        sys.path.insert(0, bin_dir)
    try:
        from dynamic_credentials import dynamic_credential_entry
    except ImportError as exc:  # noqa: BLE001 - surface plainly
        raise RuntimeError(
            "dynamic_credentials helper not found; cannot resolve the "
            "NVIDIA API key"
        ) from exc
    try:
        entry = dynamic_credential_entry(NVIDIA_CONNECTOR)
    except Exception as exc:  # noqa: BLE001 - surface plainly
        raise RuntimeError(
            "Could not fetch the NVIDIA API key surrogate from the "
            "connected connector (custom.nvidia). "
            "Check the connector, then retry."
        ) from exc
    surrogate = (entry.get("surrogate") or "").strip()
    if not surrogate.startswith("hsurr:"):
        raise RuntimeError(
            "Connector returned a value that is not a surrogate; "
            "not using it."
        )
    return surrogate


def _resolve_deepseek_surrogate():
    """Fetch the raw ``hsurr:`` surrogate for the DeepSeek web token.

    The token lives in the registered connection custom.deepseek-web
    and is never in any file. The surrogate goes in the Authorization
    header, exactly like the NVIDIA one. Raises RuntimeError with a
    plain message (no credential material) when it cannot be fetched.
    """
    import sys

    bin_dir = "/opt/muse/skills/custom-connector-setup/bin"
    if bin_dir not in sys.path:
        sys.path.insert(0, bin_dir)
    try:
        from dynamic_credentials import dynamic_credential_entry
    except ImportError as exc:  # noqa: BLE001 - surface plainly
        raise RuntimeError(
            "dynamic_credentials helper not found; cannot resolve the "
            "DeepSeek web token"
        ) from exc
    try:
        entry = dynamic_credential_entry(DEEPSEEK_CONNECTOR)
    except Exception as exc:  # noqa: BLE001 - surface plainly
        raise RuntimeError(
            "Could not fetch the DeepSeek web token surrogate from the "
            "connected connector (custom.deepseek-web). "
            "Check the connector, then retry."
        ) from exc
    surrogate = (entry.get("surrogate") or "").strip()
    if not surrogate.startswith("hsurr:"):
        raise RuntimeError(
            "Connector returned a value that is not a surrogate; "
            "not using it."
        )
    return surrogate


def _deepseek_prompt(messages):
    """Build the single prompt the DeepSeek web chat gets.

    The web API takes one prompt per turn (no system role), so the
    system prompt is prepended to the user's text — that is how the
    Daisy persona, the language rule and the no-emoji rule reach
    DeepSeek. The chat history rides along as a transcript, so
    DeepSeek remembers earlier turns exactly like the other models
    (before this fix only the last user message was sent and every
    reply felt disconnected — no continuity). Image parts are
    dropped: DeepSeek has no vision here. Pure, so the self-test
    can exercise it.
    """
    system = ""
    turns = []  # (label, text) in order; label "User" or "Daisy"
    for m in messages:
        role = m.get("role")
        content = m.get("content", "")
        if role == "system":
            if isinstance(content, str):
                system = content
        elif role in ("user", "assistant"):
            if isinstance(content, list):
                text = " ".join(
                    p.get("text", "") for p in content
                    if isinstance(p, dict) and p.get("type") == "text")
            elif isinstance(content, str):
                text = content
            else:
                text = ""
            text = text.strip()
            if text:
                turns.append(("User" if role == "user" else "Daisy", text))
    if not turns:
        return system.strip()
    if len(turns) == 1:
        # No history: exactly the old shape (system + current text).
        body = turns[0][1]
    else:
        lines = ["Conversation so far:"]
        for label, text in turns:
            lines.append(f"{label}: {text}")
        body = "\n".join(lines)
    if system:
        return f"{system}\n\n{body}".strip()
    return body


def _deepseek_sync(messages, token):
    """One DeepSeek web chat turn (sync; run via asyncio.to_thread).

    Thinking stays OFF: with thinking on, DeepSeek puts the whole
    reply in the THINK fragment and the visible answer comes back
    empty (checked Dec 9, 2026 on both "default" and "expert"), and
    the bot treats an empty answer as a failure — so thinking on
    would mean the user never gets a DeepSeek answer. Returns
    (answer, reasoning); reasoning is "" when nothing thought.
    """
    import sys

    if DEEPSEEK_BIN not in sys.path:
        sys.path.insert(0, DEEPSEEK_BIN)
    from deepseek_chat import bootstrap_cookies
    from deepseek_client import DeepSeekClient

    prompt = _deepseek_prompt(messages)
    cookies = bootstrap_cookies()
    with DeepSeekClient(cookies, token=token) as ds:
        sid = ds.create_session()
        answer_parts = []
        reasoning_parts = []
        for ev in ds.completion(prompt, chat_session_id=sid,
                                thinking=False):
            if ev.kind == "delta":
                answer_parts.append(ev.text)
            elif ev.kind == "think_delta":
                reasoning_parts.append(ev.text)
            elif ev.kind == "close":
                break
        return ("".join(answer_parts).strip(),
                "".join(reasoning_parts).strip())





def reasoning_from_message(message):
    """Real reasoning trace from an API reply, or "".

    The API returns the model's own chain-of-thought in
    ``reasoning_content`` when the model thought; it is absent (or
    empty) when it did not. Bolt exposes none at all (checked
    2026-12-09, normal and streaming replies), while the Reasoning
    model and Lightning do. Never invent one: empty means the caller
    shows no thinking message.
    """
    if not isinstance(message, dict):
        return ""
    return (message.get("reasoning_content") or "").strip()


def sse_line_deltas(line):
    """Parse one SSE ``data:`` line from a chat stream.

    Returns a list of (content_delta, reasoning_delta) pairs —
    usually zero or one. ``[DONE]`` and non-data lines give [].
    Kept pure so the self-test can exercise it offline.
    """
    if not line.startswith("data:"):
        return []
    data = line[5:].strip()
    if not data or data == "[DONE]":
        return []
    try:
        chunk = json.loads(data)
    except ValueError:
        return []
    choices = chunk.get("choices") or []
    if not choices:
        return []
    delta = choices[0].get("delta") or {}
    return [(delta.get("content") or "",
             delta.get("reasoning_content") or "")]


class AudioNotSupported(RuntimeError):
    """Raised when no model behind OmniRoute accepts audio input."""


class Omni:
    def __init__(self, url=DEFAULT_URL, api_key=None, timeout=120):
        self.url = url
        self.api_key = api_key or ""
        self.timeout = timeout
        self._client = None
        self._nvidia_token = None
        self._deepseek_token = None

    def _headers(self):
        # OmniRoute on localhost needs no auth; only send a key when one
        # was actually configured in .env.
        if self.api_key:
            return {"Authorization": f"Bearer {self.api_key}"}
        return {}

    async def _http(self):
        if self._client is None:
            self._client = httpx.AsyncClient(timeout=self.timeout)
        return self._client

    async def close(self):
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    async def _complete(self, model, messages):
        client = await self._http()
        r = await client.post(
            self.url,
            json={"model": model, "messages": messages},
            headers=self._headers(),
        )
        r.raise_for_status()
        data = r.json()
        message = data["choices"][0]["message"]
        content = (message.get("content") or "")
        return content.strip(), reasoning_from_message(message)

    async def _nvidia_surrogate(self):
        """Cached NVIDIA surrogate; fetched lazily, never logged."""
        if not self._nvidia_token:
            self._nvidia_token = await asyncio.to_thread(
                _resolve_nvidia_surrogate)
        return self._nvidia_token

    async def _nvidia_complete(self, model, messages):
        """Chat via the NVIDIA API directly (bypasses OmniRoute).

        Returns (answer, reasoning). Refreshes the surrogate once on
        a 401, in case it expired.
        """
        client = await self._http()
        token = await self._nvidia_surrogate()
        r = await client.post(
            NVIDIA_URL,
            json={"model": model, "messages": messages},
            headers={"Authorization": f"Bearer {token}"},
        )
        if r.status_code == 401:
            self._nvidia_token = None
            token = await self._nvidia_surrogate()
            r = await client.post(
                NVIDIA_URL,
                json={"model": model, "messages": messages},
                headers={"Authorization": f"Bearer {token}"},
            )
        r.raise_for_status()
        data = r.json()
        message = data["choices"][0]["message"]
        content = (message.get("content") or "")
        return content.strip(), reasoning_from_message(message)

    async def _deepseek_surrogate(self):
        """Cached DeepSeek surrogate; fetched lazily, never logged."""
        if not self._deepseek_token:
            self._deepseek_token = await asyncio.to_thread(
                _resolve_deepseek_surrogate)
        return self._deepseek_token

    async def _deepseek_complete(self, messages):
        """Chat via DeepSeek's free web chat (V4.1-Flash).

        Returns (answer, reasoning). The sync web client runs in a
        thread; thinking stays OFF (see _deepseek_sync). Refreshes
        the surrogate once on a 401, in case it expired.
        """
        token = await self._deepseek_surrogate()
        try:
            return await asyncio.to_thread(_deepseek_sync, messages, token)
        except httpx.HTTPStatusError as exc:
            if (exc.response is not None
                    and exc.response.status_code == 401):
                self._deepseek_token = None
                token = await self._deepseek_surrogate()
                return await asyncio.to_thread(
                    _deepseek_sync, messages, token)
            raise

    async def _deepseek_stream(self, messages):
        """Stream one DeepSeek turn: the web client has no true
        streaming in this bot path, so the full answer is yielded as
        a single chunk (plus any real reasoning, when present)."""
        answer, reasoning = await self._deepseek_complete(messages)
        if answer or reasoning:
            yield answer, reasoning

    async def _run_model(self, key, messages):
        """One attempt at one registry model, via its own path.

        Returns (answer, reasoning).
        """
        entry = MODELS[key]
        if entry["via"] == "nvidia":
            return await self._nvidia_complete(entry["model"], messages)
        if entry["via"] == "deepseek":
            return await self._deepseek_complete(messages)
        return await self._complete(entry["model"], messages)





    async def _stream_sse(self, url, payload, headers):
        """Yield (content, reasoning) deltas from an SSE chat stream."""
        client = await self._http()
        async with client.stream("POST", url, json=payload,
                                 headers=headers) as resp:
            resp.raise_for_status()
            async for line in resp.aiter_lines():
                for content, reasoning in sse_line_deltas(line):
                    if content or reasoning:
                        yield content, reasoning

    async def _complete_stream(self, model, messages):
        """Stream one model through OmniRoute."""
        async for item in self._stream_sse(
                self.url,
                {"model": model, "messages": messages, "stream": True},
                self._headers()):
            yield item

    async def _nvidia_stream(self, model, messages):
        """Stream one model through the NVIDIA API directly."""
        payload = {"model": model, "messages": messages, "stream": True}
        token = await self._nvidia_surrogate()
        yielded = False
        try:
            async for item in self._stream_sse(
                    NVIDIA_URL, payload,
                    {"Authorization": f"Bearer {token}"}):
                yielded = True
                yield item
        except httpx.HTTPStatusError as exc:
            # A 401 before the first chunk means the surrogate
            # expired: refresh once and retry the whole stream.
            if exc.response.status_code == 401 and not yielded:
                self._nvidia_token = None
                token = await self._nvidia_surrogate()
                async for item in self._stream_sse(
                        NVIDIA_URL, payload,
                        {"Authorization": f"Bearer {token}"}):
                    yield item
            else:
                raise

    async def _run_model_stream(self, key, messages):
        """Stream one attempt at one registry model."""
        entry = MODELS[key]
        if entry["via"] == "nvidia":
            async for item in self._nvidia_stream(entry["model"], messages):
                yield item
        elif entry["via"] == "deepseek":
            async for item in self._deepseek_stream(messages):
                yield item
        else:
            async for item in self._complete_stream(entry["model"],
                                                    messages):
                yield item

    async def chat_stream(self, messages, primary=None):
        """Stream the chat, yielding (content, reasoning) deltas.

        Tries models in chain order; a model wins once it yields its
        first chunk. When a model fails before its first chunk the
        next one is tried; when it fails mid-stream the error is
        raised so the caller can fall back to a full completion.
        """
        last_error = None
        for key in chain_order(primary):
            yielded = False
            try:
                async for content, reasoning in self._run_model_stream(
                        key, messages):
                    yielded = True
                    yield content, reasoning
                if yielded:
                    return
                last_error = RuntimeError(f"{key} streamed nothing")
            except Exception as exc:  # noqa: BLE001 - try the next model
                if yielded:
                    raise
                last_error = exc
        raise last_error

    async def chat(self, messages, primary=None):
        """Plain text chat: chosen model first, then the rest of the
        chain. Raises the last error only when every model fails."""
        answer, _ = await self.chat_with_reasoning(messages, primary)
        return answer

    async def chat_with_reasoning(self, messages, primary=None):
        """Plain text chat plus the answering model's real reasoning.

        Returns (answer, reasoning). Reasoning is "" when the model
        that answered did not think — the caller then shows no
        thinking message at all.
        """
        last_error = None
        for key in chain_order(primary):
            try:
                ans, reason = await self._run_model(key, messages)
                if ans:
                    return ans, reason
                # An empty answer is a failure, not a reply: a model
                # that answers "" must not swallow the turn; the next
                # model gets a chance.
                last_error = RuntimeError(f"{key} answered empty")
            except Exception as exc:  # noqa: BLE001 - try the next model
                last_error = exc
        raise last_error

    async def chat_with_image(self, messages, image_b64, mime="image/jpeg",
                              primary=None):
        """Chat about a photo. ``messages`` ends with the user's text turn;
        the image is attached to that turn as an image_url part.

        The user's chosen model answers first when it can see photos
        (a vision model, Dec 9, 2026 — so the file they sent really
        reaches the model they picked); otherwise the usual vision
        chain answers: Gemini, then NVIDIA Super VL, then the keyless
        fallback. Raises the last error only when every model fails.
        """
        image_part = {
            "type": "image_url",
            "image_url": {"url": f"data:{mime};base64,{image_b64}"},
        }
        with_image = []
        for msg in messages:
            with_image.append(dict(msg))
        last = with_image[-1]
        content = last.get("content", "")
        last["content"] = [
            {"type": "text", "text": content if isinstance(content, str)
             else ""},
            image_part,
        ]
        attempts = []
        if primary in MODELS and MODELS[primary].get("vision"):
            attempts.append(("key", primary))
        attempts.append(("omni", PRIMARY_MODEL))
        attempts.append(("nvidia", NVIDIA_VISION_MODEL))
        attempts.append(("omni", FALLBACK_MODEL))
        tried = set()
        last_error = None
        for kind, target in attempts:
            model_id = (MODELS[target]["model"] if kind == "key"
                        else target)
            if model_id in tried:
                continue
            tried.add(model_id)
            try:
                if kind == "key":
                    answer, _ = await self._run_model(target, with_image)
                elif kind == "nvidia":
                    answer, _ = await self._nvidia_complete(
                        target, with_image)
                else:
                    answer, _ = await self._complete(target, with_image)
                return answer
            except Exception as exc:  # noqa: BLE001 - try the next model
                last_error = exc
        raise last_error

    async def chat_with_audio(self, messages, audio_b64, fmt="ogg"):
        """Chat about a voice message. Best-effort: tries ``input_audio``.

        Raises AudioNotSupported when both models reject audio input,
        so the caller can answer honestly instead of inventing a reply.
        """
        audio_part = {
            "type": "input_audio",
            "input_audio": {"data": audio_b64, "format": fmt},
        }
        with_audio = []
        for msg in messages:
            with_audio.append(dict(msg))
        last = with_audio[-1]
        content = last.get("content", "")
        last["content"] = [
            {"type": "text", "text": content if isinstance(content, str)
             else ""},
            audio_part,
        ]
        errors = []
        for model in (PRIMARY_MODEL, FALLBACK_MODEL):
            try:
                answer, _ = await self._complete(model, with_audio)
                return answer
            except Exception as exc:  # noqa: BLE001 - fall through to next
                errors.append(str(exc))
        raise AudioNotSupported(
            "No model behind OmniRoute accepted the audio input "
            f"(tried {PRIMARY_MODEL}, {FALLBACK_MODEL}). "
            f"Last errors: {errors[-1][:200]}"
        )


def build_text_messages(system_prompt, history, user_text):
    """Assemble the messages list for a plain text turn."""
    messages = [{"role": "system", "content": system_prompt}]
    messages.extend(history)
    messages.append({"role": "user", "content": user_text})
    return messages
