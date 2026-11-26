# JARVIS

A local-first, privacy-focused personal AI assistant for Windows (desktop + web).
All AI runs on your machine through [Ollama](https://ollama.com). No paid AI APIs, no cloud AI processing.

**Status: Phase 1 of 10 – Architecture & Project Foundation.** Only the backend skeleton, a health check,
a minimal web UI and a desktop shell exist. The AI brain, voice, memory and automation come in later phases.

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

### API (Phase 1)

| Endpoint | Purpose |
|---|---|
| `GET /api/ping` | Cheap liveness probe (no DB/Ollama access) |
| `GET /api/health` | Status (`ok`/`degraded`/`error`), version, uptime, database and Ollama state. `degraded` = backend fine, Ollama unreachable |

Interactive docs: http://127.0.0.1:8000/docs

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
| 2 Core AI brain | `jarvis/brain/` (chat, streaming, prompts) using `services/ollama.py`; `/api/chat` |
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
│  │  ├─ core/config.py    # settings
│  │  ├─ core/logging.py   # console + rotating file logs
│  │  ├─ db/database.py    # SQLite connection + migrations
│  │  └─ services/ollama.py# Ollama adapter (reachability, models)
│  └─ tests/test_health.py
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

- **Health shows `degraded`**: Ollama isn't reachable. Start it (`ollama serve`) or set `JARVIS_OLLAMA_BASE_URL`.
- **Blank page at `/`**: the UI isn't built. Run `cd frontend; npm run build`.
- **Desktop window doesn't open**: install it with `scripts\setup.ps1 -Desktop`; requires the Edge WebView2 runtime (ships with Windows 11).
- **Port 8000 in use**: set `JARVIS_PORT` in `.env`.
