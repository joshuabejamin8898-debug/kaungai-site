# Kaung AI — Daisy chat website for kaungai.cv

A Muse-like AI chat site. Same 11 models as Kaung's Telegram bot
Daisy (@Thorfinxbot), same Daisy persona, clean light UI, mobile-first
for his Android phone. No fake or hardcoded replies ever — if every
model fails, the site says so honestly.

## Files

- `app.py` — FastAPI backend. Imports `omni` from the vendored
  `omni.py` in this same directory and the Daisy persona from
  `instructions.txt` in this same directory. No key, token or
  surrogate is copied into any file here.
- `omni.py` — vendored copy of the Telegram bot's model registry
  and chat engine (`~/workspace/own-bot/omni.py`, copied verbatim
  Dec 11, 2026). It resolves keys via Muse's connectors on this
  machine, and via the `NVIDIA_API_KEY` env var on Render (set by
  `app.py` from the environment). It contains no real key — only
  the `hsurr:` surrogate scheme name in its resolver code.
- `instructions.txt` — vendored copy of the Daisy persona
  (`~/workspace/own-bot/instructions.txt`, copied verbatim
  Dec 11, 2026). Persona text only, no secrets.
- `static/index.html` — the whole frontend in one self-contained file
  (sidebar, model picker, welcome screen, streaming chat, Markdown,
  copy/stop/new-chat, chat history in localStorage).
- `static/daisy.jpg` — Daisy's avatar (copied from
  `~/workspace/own-bot/muse-pfp.jpg`, the red-haired avatar).
- `requirements.txt` — fastapi, uvicorn, httpx, pydantic.
- `render.yaml` — Render free-tier service definition.

## Models (exactly the bot's registry)

Default: **nemotron-lightning** (NVIDIA, fast, verified working).

| Model | Via | Works here (this VM) | Works on Render |
|---|---|---|---|
| gemini-flash-lite | OmniRoute | **No — blocked** since Dec 8, 2026 (403 billing). Shown as unavailable, never the default, skipped in the fallback chain. | No |
| nemotron-lightning | NVIDIA direct | Yes | Yes (needs NVIDIA_API_KEY) |
| nemotron-ultra | NVIDIA direct | Yes | Yes |
| nemotron-reasoning | NVIDIA direct | Yes | Yes |
| nemotron-bolt | NVIDIA direct | Yes | Yes |
| kimi | NVIDIA direct | Yes | Yes |
| glm-flash | NVIDIA direct | Yes | Yes |
| mistral-large | NVIDIA direct | Yes | Yes |
| duckduckgo (GPT-4o mini keyless) | OmniRoute | Yes | No (no local OmniRoute on Render) |
| step5-preview | NVIDIA direct | Yes | Yes |
| deepseek-v4-flash | DeepSeek web chat | Yes (via Muse connector) | No (Render cannot see the Muse connector) |

Fallback chain (from `omni.py` `chain_order`, Gemini skipped in
practice): chosen model first, then nemotron-lightning, then
duckduckgo.

## Run locally (this VM)

System Python has no httpx, so use the own-bot venv (it already has
httpx; fastapi + uvicorn were installed into it on Dec 11, 2026):

```bash
cd ~/workspace/kaungai-site
/home/hatch/workspace/own-bot/.venv/bin/python -m uvicorn app:app --host 127.0.0.1 --port 8000
```

Then open http://127.0.0.1:8000/ and check:

```bash
curl http://127.0.0.1:8000/health
curl http://127.0.0.1:8000/api/models
curl -N -X POST http://127.0.0.1:8000/api/chat \
  -H 'Content-Type: application/json' \
  -d '{"model":"nemotron-lightning","messages":[{"role":"user","content":"say hello in one short sentence"}]}'
```

Note: the backend needs OmniRoute running on localhost:20128 for the
OmniRoute models, and the NVIDIA / DeepSeek connectors for those
models — exactly like the Telegram bot. If a provider is down, the
chat falls back to the next model in the chain instead of inventing
an answer.

## Deploy free on Render (not done yet)

1. Push this folder to a GitHub repo (e.g. `kaungai-site`) — it is
   self-contained: `omni.py` and `instructions.txt` are vendored in
   the repo, so Render never needs `~/workspace/own-bot`.
2. In Render, create a new Web Service from that repo (or use
   `render.yaml` — Blueprint). Free plan.
3. **Kaung must set the env var himself in the Render dashboard:**
   `NVIDIA_API_KEY` = his NVIDIA API key (starts `nvapi-`). He
   creates it at build.nvidia.com (free tier) on his own phone and
   pastes it into Render's Environment tab — never in chat, never
   in a file. Render cannot see Muse's stored copy of the key.
4. Deploy. Render gives a URL like
   `https://kaungai-daisy-chat.onrender.com`.
5. Honest limits on Render: only the NVIDIA-direct models work
   (lightning, ultra, reasoning, bolt, kimi, glm-flash,
   mistral-large, step5-preview). Gemini stays blocked everywhere
   until a new Gemini key exists. DuckDuckGo keyless and DeepSeek
   do not work on Render (they need this machine's OmniRoute /
   connector). Free Render sleeps after inactivity, so the first
   chat after a pause can take ~30–60 seconds to wake up.

## Point kaungai.cv at it (not done yet — no DNS change made)

In ola.cv, open the kaungai.cv domain → DNS settings:

- If the site is on Render: add a **CNAME** record, host `@`,
  value = the Render hostname (e.g.
  `kaungai-daisy-chat.onrender.com`), then in Render add the
  custom domain `kaungai.cv` and follow its verification steps.
- If the site is on GitHub Pages instead: add the **A** records
  GitHub Pages gives, plus a CNAME for `www` — only if Kaung
  chooses that host instead.

DNS changes take minutes to hours to spread. Until then,
kaungai.cv stays "inactive" (registered, no site attached), which
is normal and not a problem.

## What is NOT done

- No DNS change, no Render deploy, no GitHub push — those need
  Kaung's go-ahead (and his NVIDIA key, entered by him in Render).
- Nothing in the Telegram bot, the shop, or the Outline VPN was
  touched.
