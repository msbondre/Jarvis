# JARVIS

A local-first, privacy-focused personal AI assistant for Windows (desktop + web).
All AI runs on your machine through [Ollama](https://ollama.com). No paid AI APIs, no cloud AI processing.

**Status: Phase 3 of 10 – Voice Input & Speech Recognition.** You can speak to JARVIS in the web UI: your
voice is recorded in the browser, transcribed locally with faster-whisper, and the text is sent to the local
Ollama model. JARVIS does not speak back yet (Phase 4); wake word, memory and automation come in later phases.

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
| `POST /api/stt/transcribe` | Upload audio (raw request body), receive the transcript – processed locally |
| `GET /api/stt/status` | Speech engine installed? model downloaded / loaded? active settings |

Interactive docs: http://127.0.0.1:8000/docs

**Speech-to-text** (`POST /api/stt/transcribe`): send the audio file *as the request body* with its
`Content-Type` (`audio/webm`, `audio/wav`, `audio/ogg`, mp3, m4a… – anything PyAV can decode, no ffmpeg install needed).
Audio is handled in memory and never stored or logged.

```powershell
curl.exe -X POST http://127.0.0.1:8000/api/stt/transcribe -H "Content-Type: audio/wav" --data-binary "@question.wav"
```
```json
{"text": "What is the capital of France?", "no_speech": false, "language": "en",
 "language_probability": 1.0, "duration_seconds": 2.49, "processing_ms": 855}
```
Silence is not an error: you get `"text": ""` with `"no_speech": true`. Error codes:

| HTTP | `code` | Meaning |
|---|---|---|
| 400 | `empty_audio` | No audio in the request body |
| 415 | `unsupported_audio` | Corrupt or undecodable audio / not an audio file |
| 422 | `audio_too_short` | Shorter than `JARVIS_STT_MIN_AUDIO_SECONDS` (0.3 s) |
| 413 | `audio_too_large` / `audio_too_long` | Over `JARVIS_STT_MAX_AUDIO_BYTES` (25 MB) / `JARVIS_STT_MAX_AUDIO_SECONDS` (120 s) |
| 503 | `stt_unavailable` | faster-whisper not installed, or the model can't be loaded (e.g. offline and not downloaded) |
| 500 | `transcription_failed` | The recognizer crashed on this audio |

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

### Speech settings

| Variable | Default | Purpose |
|---|---|---|
| `JARVIS_STT_MODEL` | `base.en` | `tiny.en` (fastest) · `base.en` · `small.en` (most accurate, ~3× slower). Use `tiny`/`base`/`small` (no `.en`) for other languages |
| `JARVIS_STT_DEVICE` / `_COMPUTE_TYPE` | `cpu` / `int8` | int8 is the fastest, lightest mode on CPU |
| `JARVIS_STT_CPU_THREADS` | `4` | Matches this CPU's 4 physical cores (`0` = library default) |
| `JARVIS_STT_LANGUAGE` | `en` | Empty = auto-detect (needs a multilingual model) |
| `JARVIS_STT_BEAM_SIZE` / `_VAD_FILTER` | `5` / `true` | Accuracy vs speed; skip silence |
| `JARVIS_STT_MODEL_DIR` | `data/models/whisper` | Where models are stored (git-ignored) |
| `JARVIS_STT_LOCAL_FILES_ONLY` | `false` | `true` = never use the network (model must already be downloaded) |
| `JARVIS_STT_PRELOAD` | `false` | Load the model at startup instead of on first use |
| `JARVIS_STT_MAX_AUDIO_BYTES` / `_MAX_AUDIO_SECONDS` / `_MIN_AUDIO_SECONDS` | 25 MB / 120 / 0.3 | Upload limits |

**Privacy:** audio never leaves your machine. The *only* network use is the **one-time download of the model
files** from Hugging Face on first use (`base.en` ≈ 145 MB). After that you can set
`JARVIS_STT_LOCAL_FILES_ONLY=true` to guarantee fully offline operation.

**Model choice (measured on this i7-1165G7, CPU, int8, 2.5–5.5 s spoken commands):** `tiny.en` ≈ 7–8× real-time,
`base.en` ≈ 4.7× (a 5 s command transcribes in ≈ 0.9 s), `small.en` ≈ 1.7× (≈ 2.5 s). `base.en` is the default: fast enough to
feel instant and noticeably more robust than `tiny.en` on real, noisy microphone speech, using ≈ 270 MB RAM. Switch to
`small.en` if accuracy matters more than latency.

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
| STT *(Phase 3, done)* | **faster-whisper** (`base.en`, CPU int8) via PyAV | Fully local; PyAV decodes browser audio without installing ffmpeg. `av` is pinned `<17` (faster-whisper 1.2.x breaks on newer PyAV) |
| Backend | **Python + FastAPI + Uvicorn** | Async, WebSocket-ready (streaming tokens/audio), auto API docs, Python owns the ML ecosystem |
| Config | pydantic-settings (`JARVIS_*` env / `.env`) | Typed, validated, one place |
| Local DB | **SQLite** (stdlib, WAL) + forward-only migrations | Zero install, private, single file; vector search later via embeddings stored in SQLite |
| LLM | **Ollama** over local HTTP | Already installed; swappable behind a service adapter |
| Web UI | **React + TypeScript + Vite** | Mainstream, small output (~70 kB gzip), typed API client |
| Desktop (Windows) | **pywebview** (Edge WebView2) | Reuses the exact web UI and backend; pure Python, no Rust/Electron (~100 MB+) needed |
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
| 3 Voice input ✅ | `services/stt.py`, `api/stt.py` (faster-whisper); mic recording + voice panel in `frontend/` |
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
│  │  ├─ api/stt.py        # /api/stt/transcribe, /api/stt/status
│  │  ├─ brain/chat.py     # validation, system prompt, delegates to Ollama
│  │  ├─ core/config.py    # settings
│  │  ├─ core/errors.py    # JarvisError hierarchy (code + HTTP status)
│  │  ├─ core/logging.py   # console + rotating file logs
│  │  ├─ db/database.py    # SQLite connection + migrations
│  │  ├─ services/ollama.py# async Ollama service (status, chat, streaming, error mapping)
│  │  └─ services/stt.py   # faster-whisper: decode, validate, transcribe in a worker thread
│  └─ tests/ test_health.py · test_chat.py (mocked Ollama) · test_stt.py (mocked Whisper)
├─ frontend/               # React + TypeScript + Vite
│  ├─ package.json · vite.config.ts · tsconfig.json · index.html
│  └─ src/ main.tsx · App.tsx · api.ts · VoicePanel.tsx · useRecorder.ts · styles.css · vite-env.d.ts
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
- **Microphone blocked**: click the lock icon in the address bar → allow Microphone, reload. Browsers only allow the mic on `http://127.0.0.1`/`localhost` or https – not on a LAN IP address.
- **First transcription is slow / fails**: the speech model downloads once (≈145 MB for `base.en`) and loads (~2 s). If you're offline and it's not downloaded you get `stt_unavailable`; check `GET /api/stt/status`.
- **`metadata_errors` error when transcribing**: PyAV is too new. `pip install "av>=14,<17"`.
- **Vite shows stale code / "does not provide an export"**: restart `npm run dev` (its file watcher can miss changes).
- **Desktop window**: the Phase 3 microphone flow was tested in Edge; microphone permission inside the pywebview/WebView2 desktop window has **not** been tested yet.
