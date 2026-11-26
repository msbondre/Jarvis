# JARVIS

A local-first, privacy-focused personal AI assistant for Windows (desktop + web).
All AI runs on your machine through [Ollama](https://ollama.com). No paid AI APIs, no cloud AI processing.

**Status: Phase 2 of 10 – Core AI Brain (Ollama).** The backend can hold a conversation with the local
model (single reply or streaming), with health/status checks and clear error handling. The web UI is still the
Phase 1 status page; voice, memory and automation come in later phases.

---

## Quick start

Prerequisites (already verified on this machine): Python 3.11+, Node.js 20+, Ollama running locally.

```powershell
# one-time setup (backend venv, frontend build; add -Desktop to also install the desktop shell)
scripts\setup.ps1 -Desktop

# web: backend serves API + UI at http://127.0.0.1:8000
scripts\run-web.ps1

# desktop: native window; starts the backend automatically
scripts\run-desktop.ps1
```

Tests: `cd backend; .\.venv\Scripts\python.exe -m pytest`

Frontend development with hot reload (backend must be running):
`cd frontend; npm run dev` → http://127.0.0.1:5173 (proxies `/api` to the backend).

Configuration: copy `.env.example` to `.env`; every setting is a `JARVIS_*` variable
(see `backend/jarvis/core/config.py`).

### API

| Endpoint | Purpose |
|---|---|
| `GET /api/ping` | Cheap liveness probe (no DB/Ollama access) |
| `GET /api/health` | Status (`ok`/`degraded`/`error`), version, uptime, database and Ollama state. `degraded` = backend fine, but Ollama is unreachable or the configured model isn't installed |
| `GET /api/chat/status` | Ollama connection + whether the configured model is installed |
| `POST /api/chat` | Send a conversation, receive one complete reply |
| `POST /api/chat/stream` | Same request, reply streamed as Server-Sent Events |

Interactive docs: http://127.0.0.1:8000/docs

**Chat request** (the server is stateless in Phase 2: send the conversation so far each time; the last message must be from `user`; clients may not send `system` messages – the server adds JARVIS's system prompt):

```http
POST /api/chat
{"messages": [
  {"role": "user", "content": "My name is Tony."},
  {"role": "assistant", "content": "Nice to meet you, Tony."},
  {"role": "user", "content": "What is my name?"}
], "temperature": 0.7}          // temperature optional (0-2)
```

```json
{"message": {"role": "assistant", "content": "Your name is Tony."},
 "model": "qwen2.5:1.5b",
 "stats": {"total_ms": 957, "load_ms": 32, "prompt_tokens": 71,
           "completion_tokens": 12, "tokens_per_second": 20.5}}
```

**Streaming** (`POST /api/chat/stream`, same body) returns `text/event-stream`; each event is `data: {json}`:

```
data: {"type": "delta", "content": "Your "}
data: {"type": "delta", "content": "name is Tony."}
data: {"type": "done", "model": "qwen2.5:1.5b", "stats": {...}}
```
If something fails *after* streaming began, the last event is `{"type": "error", "error": {...}}`.

**Errors** always use `{"error": {"code": "...", "message": "..."}}`:

| HTTP | `code` | Meaning |
|---|---|---|
| 422 | `invalid_request` | Failed a configured limit or rule (last message not `user`, too many/long messages). Malformed bodies return FastAPI's standard 422 `detail` list |
| 404 | `model_not_found` | Configured model not installed – message includes the `ollama pull` command |
| 503 | `ollama_unavailable` | Cannot connect to Ollama / connection lost |
| 504 | `ollama_timeout` | Ollama didn't respond within `JARVIS_OLLAMA_CHAT_TIMEOUT_SECONDS` |
| 502 | `ollama_error` | Ollama returned an error or unreadable response |

### Chat settings (all via `JARVIS_*` env vars or `.env`; see `.env.example`)

| Variable | Default | Purpose |
|---|---|---|
| `JARVIS_OLLAMA_BASE_URL` | `http://127.0.0.1:11434` | Ollama server |
| `JARVIS_OLLAMA_MODEL` | `qwen2.5:1.5b` | Chat model |
| `JARVIS_OLLAMA_TIMEOUT_SECONDS` | `3` | Connect / status-probe timeout |
| `JARVIS_OLLAMA_CHAT_TIMEOUT_SECONDS` | `120` | Max wait for model output |
| `JARVIS_OLLAMA_KEEP_ALIVE` / `_NUM_CTX` | `5m` / `4096` | Model residency / context window |
| `JARVIS_SYSTEM_PROMPT` | JARVIS persona | System prompt added to every chat |
| `JARVIS_CHAT_TEMPERATURE` / `_MAX_TOKENS` | `0.7` / `1024` | Sampling / reply length cap |
| `JARVIS_CHAT_MAX_MESSAGES` / `_MAX_MESSAGE_CHARS` | `40` / `8000` | Input limits |

Logs (`data/logs/jarvis.log`) record model, message count, token counts and timings – **never message content**.

---

## Detected environment (Phase 1 inspection)

| Item | Finding | Consequence |
|---|---|---|
| CPU / RAM | i7-1165G7 (4C/8T), 15.4 GB | CPU-only inference; small quantised models |
| GPU | Intel Iris Xe only, no NVIDIA/CUDA | No GPU acceleration assumed anywhere |
| Software | Python 3.13, Node 24, Git, Ollama 0.40 | Python + Node stack |
| Missing | Rust/Cargo, ffmpeg | Tauri rejected; audio must not require ffmpeg |
| Ollama models | `qwen2.5:1.5b`, `nomic-embed-text` | Chat model + embedding model (for Phase 7 memory) already present |

Model sizes and STT/TTS engine choices for Phases 2–4 must be benchmarked on this CPU; nothing is assumed.

---

## Final technology stack

| Concern | Choice | Why |
|---|---|---|
| Backend | **Python + FastAPI + Uvicorn** | Async, WebSocket-ready (streaming tokens/audio), auto API docs, Python owns the ML ecosystem |
| Config | pydantic-settings (`JARVIS_*` env / `.env`) | Typed, validated, one place |
| Local DB | **SQLite** (stdlib, WAL) + forward-only migrations | Zero install, private, single file; vector search later via embeddings stored in SQLite |
| LLM | **Ollama** over local HTTP | Already installed; swappable behind a service adapter |
| Web UI | **React + TypeScript + Vite** | Mainstream, small output (~70 kB gzip), typed API client |
| Desktop (Windows) | **pywebview** (Edge WebView2) | Reuses the exact web UI and backend; pure Python, no Rust/Electron (~100 MB+) needed |
| STT *(Phase 3)* | faster-whisper (CPU, int8) | Local, accurate, CPU-friendly – to be benchmarked |
| TTS *(Phase 4)* | Piper (ONNX) candidate | Natural, offline, CPU real-time – to be benchmarked |
| Wake word *(Phase 6)* | openWakeWord candidate | Local, lightweight |
| Agents *(Phase 8–9)* | In-house tool registry with approval gate; MCP optional | Keeps the permission model under our control |

Phase 1 installs only 4 Python packages (fastapi, uvicorn, pydantic-settings, httpx) and 2 npm runtime packages (react, react-dom).

### Lessons taken from the reference repositories

- **Nethran76/Jarvis** – good: local LLM/STT, confirmation dialogs for risky writes, allowlisted apps. Avoid: one 42 KB file with global state, blocking TTS on the listener path, bare `except`, unpinned deps.
- **wolfbomb/PersonalJarvis** – good: plugin-style providers (brain / stt / tts / tool), risk levels (safe/monitor/ask/block). Avoid: huge scope and heavy native dependency tree, cloud-provider-first design that contradicts "local only".
- Our design: small modules behind interfaces, a plugin-like registry for tools and engines, an approval gate for sensitive actions, local-only defaults.

---

## Architecture

```
 ┌────────────────────┐   ┌────────────────────┐
 │  Desktop shell     │   │  Browser           │
 │  pywebview window  │   │  http://127.0.0.1  │
 └─────────┬──────────┘   └─────────┬──────────┘
           │   same React/TS web UI (frontend/)   │
           └──────────────┬───────────────────────┘
                          │  HTTP  +  WebSocket (Phase 5-6: events, audio, tokens)
              ┌───────────▼────────────────────────────────────┐
              │  FastAPI backend  (backend/jarvis)  127.0.0.1   │
              │  ┌───────────────── api/ ─────────────────────┐ │
              │  │ routers: health · chat · voice · memory …  │ │
              │  └───────────────────┬────────────────────────┘ │
              │  ┌───────────────────▼────────────────────────┐ │
              │  │ core/  config · logging · (events, approval)│ │
              │  └───┬───────┬────────┬────────┬────────┬─────┘ │
              │   brain/   voice/   memory/  agents/  automation/│  ← future phases
              │   (P2)   (P3,4,6)    (P7)    (P8)      (P9)      │
              │  ┌───────────────────▼────────────────────────┐ │
              │  │ services/  Ollama adapter · STT/TTS engines │ │
              │  └─────┬─────────────────────────┬────────────┘ │
              │  ┌─────▼────────┐          ┌─────▼────────────┐ │
              │  │ db/ SQLite   │          │ data/ logs, audio │ │
              │  └──────────────┘          └──────────────────┘ │
              └───────────┬────────────────────────────────────┘
                          │ localhost only
                    ┌─────▼──────┐
                    │  Ollama    │  (local LLM + embeddings)
                    └────────────┘
```

**Principles**

1. **One backend, many clients.** Browser and desktop are thin shells over the same API and the same built UI; no logic lives in a client.
2. **Local only.** The server binds to `127.0.0.1`; the only outbound calls are to local Ollama. User data lives in `data/` (git-ignored).
3. **Layering.** `api` → `core`/feature modules → `services` → `db`. Feature modules never import from `api`; engines (LLM, STT, TTS) sit behind small interfaces so they can be swapped or mocked.
4. **Approval gate.** Anything sensitive (file writes/deletes, running programs, system control) will go through a single approval mechanism in `core/` (Phase 9), never ad hoc.
5. **Additive growth.** Each phase adds a module and routers; DB changes are append-only migrations in `db/database.py`.

### Phase → module map

| Phase | Adds |
|---|---|
| 2 Core AI brain ✅ | `jarvis/brain/` + `services/ollama.py`; `/api/chat`, `/api/chat/stream`, `/api/chat/status` |
| 3 Voice input | `jarvis/voice/stt.py` (faster-whisper, VAD) |
| 4 Voice output | `jarvis/voice/tts.py` (Piper) |
| 5 Interface | Real chat/voice UI in `frontend/`, WebSocket endpoint |
| 6 Wake word / real-time | `jarvis/voice/wakeword.py`, streaming voice loop |
| 7 Memory | `jarvis/memory/`, conversation/memory/reminder migrations, embeddings |
| 8 Intelligence | `jarvis/agents/` tool registry, web search, coding helpers |
| 9 Control | `jarvis/automation/` + approval gate |
| 10 Hardening | Packaging, performance tuning, end-to-end tests |

Packages for future phases are intentionally **not** created yet (no empty scaffolding).

---

## Project structure

```
Jarvis/
├─ README.md
├─ .env.example            # optional overrides (copy to .env)
├─ .gitignore
├─ backend/
│  ├─ pyproject.toml       # project + pytest config
│  ├─ requirements.txt / requirements-dev.txt
│  ├─ jarvis/
│  │  ├─ __init__.py       # version
│  │  ├─ __main__.py       # python -m jarvis
│  │  ├─ main.py           # FastAPI app factory, static UI serving
│  │  ├─ api/health.py     # /api/ping, /api/health
│  │  ├─ api/chat.py       # /api/chat, /api/chat/stream, /api/chat/status
│  │  ├─ brain/chat.py     # validation, system prompt, delegates to Ollama
│  │  ├─ core/config.py    # settings
│  │  ├─ core/errors.py    # JarvisError hierarchy (code + HTTP status)
│  │  ├─ core/logging.py   # console + rotating file logs
│  │  ├─ db/database.py    # SQLite connection + migrations
│  │  └─ services/ollama.py# async Ollama service (status, chat, streaming, error mapping)
│  └─ tests/ test_health.py · test_chat.py (mocked Ollama)
├─ frontend/               # React + TypeScript + Vite
│  ├─ package.json · vite.config.ts · tsconfig.json · index.html
│  └─ src/ main.tsx · App.tsx · api.ts · styles.css · vite-env.d.ts
├─ desktop/
│  ├─ main.py              # pywebview shell (--check for headless test)
│  └─ requirements.txt
├─ scripts/ setup.ps1 · run-web.ps1 · run-desktop.ps1
└─ data/                   # created at runtime (db, logs) – git-ignored
```

## Troubleshooting

- **Health shows `degraded`**: Ollama isn't reachable, or the model isn't installed. Check `GET /api/chat/status`; start Ollama (`ollama serve`), set `JARVIS_OLLAMA_BASE_URL`, or `ollama pull <model>`.
- **First chat after idle is slow (several seconds)**: Ollama is loading the model into RAM (`load_ms` in the stats). Later replies are fast; `JARVIS_OLLAMA_KEEP_ALIVE` controls how long it stays loaded.
- **Blank page at `/`**: the UI isn't built. Run `cd frontend; npm run build`.
- **Desktop window doesn't open**: install it with `scripts\setup.ps1 -Desktop`; requires the Edge WebView2 runtime (ships with Windows 11).
- **Port 8000 in use**: set `JARVIS_PORT` in `.env`.
