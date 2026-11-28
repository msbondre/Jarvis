# JARVIS

A local-first, privacy-focused personal AI assistant for Windows (desktop + web).
All AI runs on your machine through [Ollama](https://ollama.com). No paid AI APIs, no cloud AI processing.

**Status: Phase 7 of 10 – Memory & Personal Assistant.** A futuristic reactor-orb interface, identical in the browser
and in the native Windows window. Talk to JARVIS by clicking the mic **or hands-free: say “Hey Jarvis”** (opt-in, off
by default). Your voice is transcribed locally (faster-whisper), the reply streams in live from the local Ollama model,
and is **spoken back** in a natural voice (Piper). The orb shows what JARVIS is doing at every moment. **It now remembers things you ask it to (locally, in SQLite) and
keeps your tasks and reminders**, including Windows notifications when a reminder comes due. Automation comes in later
phases.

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

## The interface

One React app (`frontend/`) serves both the browser and the desktop window; the desktop shell only adds a native
window around it, so nothing is implemented twice. The backend serves the built UI at `http://127.0.0.1:8000`
(run `npm run build` in `frontend/` after changing UI code).

**Layout:** the reactor orb with state label and mic/voice controls on the left; the conversation on the right (stacked
on narrow windows and phones). Header: connection status (click for details), History, New conversation, Settings.

### Assistant states

The orb, the state label and the mic button all change with **one** state, derived in `frontend/src/useAssistant.ts`:

| State | When | Orb look | Mic button |
|---|---|---|---|
| **Idle** | Waiting for you; microphone **off** | Slow blue breathing, calm rings | 🎤 Start |
| **Waiting for wake word** | Hands-free is on: microphone open, listening for “Hey Jarvis” | Dim slate-blue, calm, one slow ripple (plus the red **Microphone live** indicator) | 🎤 Talk now |
| **Wake word detected** | The wake word was just heard | Mint flare for under a second (chime or “Yes?”) | ✕ Cancel |
| **Listening** | Recording your voice | Teal, ripples, **core pulses with your microphone level**, timer | ■ Stop & send |
| **Processing** | Transcribing, or waiting for the first word of the reply | Amber, fast spinning arc | ✕ Cancel |
| **Responding** | The reply is streaming in (or the voice is being prepared) | Indigo, fast counter-rotating ring; text appears live with a caret | ✕ Cancel |
| **Speaking** | JARVIS is talking | Cyan, **core pulses with the voice's loudness**; dimmed + "paused" tag when paused | 🎤 (talk over it to interrupt) |
| **Error** | Mic denied/missing, AI model offline, voice failed, backend offline | Red, rings stop and misalign | Retry / Dismiss |

Each state differs in colour **and** shape/motion **and** a text label, so it never relies on colour alone. With the
OS "reduce motion" setting on, animations stop but the colour, shape and label differences remain.

### Hands-free: “Hey Jarvis”

Hands-free is **off whenever JARVIS opens** and is never turned on by itself. Flip the **Hands-free** switch under the
orb (or press **Turn off** in the header any time).

```
 switch ON ─▶ microphone opens ─▶ WAITING ─ "Hey Jarvis" ─▶ chime ─▶ LISTENING ─ you stop talking ─▶ PROCESSING
      ▲                                                                                                  │
      └──────────────── back to WAITING ◀── SPEAKING ◀── RESPONDING (streamed reply) ◀───────────────────┘
```

- **Acknowledgement:** a short two-tone chime (default), or JARVIS says “Yes?”, or silence — your choice in **Settings → Hands-free**.
- **Your command** ends when you pause for ~1.2 s. If nothing is said within the **listening timeout** (6 s by default, adjustable 3–15 s in Settings) JARVIS says so and returns to waiting.
- **False wake-ups are handled**: a quiet room, ordinary conversation and noise don't trigger it; if a stray sound does, the timeout (or the speech recogniser finding no speech in what was recorded) just sends JARVIS back to waiting without sending anything to the AI.
- **While JARVIS is thinking or speaking it does not listen for the wake word**, so its own voice can't re-trigger it. Optional **barge-in** (Settings) lets the wake word interrupt it, but only on a much more confident match. Esc or the Cancel button always interrupt.
- **One microphone, no conflicts:** a single microphone stream feeds both the wake-word engine and the command recorder. The big mic button still works while hands-free is on (it records right away, no wake word needed) and reuses that same stream.
- **Only one window listens at a time** (a second browser tab or desktop window is told so, instead of fighting over the microphone).
- **Visible and controllable:** while the microphone is open the header shows a red **“Microphone live · listening for ‘Hey Jarvis’”** indicator with a Turn off button, the switch is on, and the page title says “Waiting for wake word”. Turning it off, closing the window, or any failure releases the microphone immediately.

**Privacy.** Wake-word detection and speech recognition run on this computer. Microphone audio travels only from your browser/desktop window to the JARVIS backend on `127.0.0.1` — nothing leaves the machine, **nothing is recorded or saved**, and audio is never logged (only counts and timings). The wake-word socket refuses connections from other websites.

**Choosing the wake word.** Settings → Hands-free → *Wake word*: Hey Jarvis (default), Alexa, Hey Mycroft or Hey Rhasspy (each downloads once, ≈1 MB). Set a default with `JARVIS_WAKE_MODEL`; a custom [openWakeWord](https://github.com/dscripka/openWakeWord) model is supported with `JARVIS_WAKE_MODEL_PATH` (+ `JARVIS_WAKE_PHRASE` for the name shown). Arbitrary new phrases need a model trained for them (openWakeWord's training notebook); they cannot be typed in.

**How well does it work?** Measured with 54 spoken “Hey Jarvis” clips (4 Piper voices at 3 speeds, 2 Windows voices) and 94 negative clips (near-miss phrases, ordinary speech, 8 kinds of noise/silence): **54/54 detected** at the default threshold; **no false triggers on any noise, silence, hum, clicks, tone or speech babble**. Honest caveats: it also fires on **“Jarvis” alone** and, for one voice, on **“Hey Travis”** (near-homophones); all of this is *synthetic* speech — real microphones, accents and noisy rooms will do worse, and I could not test with a human voice. If it misfires in your room raise `JARVIS_WAKE_THRESHOLD` (e.g. 0.7) or `JARVIS_WAKE_PATIENCE`; if it misses you, lower the threshold.

**Cost.** Detection takes ≈2.2 ms per 80 ms of audio (≈3% of one core). Measured live in the app: ≈8% of one core in the backend and ≈10% in the page while listening (≈1% / 4% when off), and ≈16 MB of extra memory (flat over a 3-minute soak; no growth). Turn it off when you don't need it.

**Licenses.** openWakeWord's code is Apache-2.0, but its **pre-trained wake-word models are CC BY-NC-SA 4.0 (non-commercial)** — fine for a personal assistant; train your own model for commercial use. JARVIS uses the same three small ONNX models through its own thin pipeline (`backend/jarvis/services/wakeword.py`) instead of `pip install openwakeword`, whose package imports scipy and scikit-learn (100+ MB) that inference never uses; the port was verified **frame-by-frame identical** to the reference implementation.

### Using it

- **Talk:** click the mic (allow microphone access once), speak, click again. Or type and press Enter. Or turn on **Hands-free** and say the wake word.
- **Esc** cancels whatever JARVIS is doing (recording, thinking, writing, speaking). **Cancel** keeps a half-written reply, marked "stopped".
- **Voice controls:** pause / resume / stop, volume slider, 🔊 Replay on every reply. Speed, voice and "speak replies aloud" are in **Settings**.
- **Conversations:** **New** starts a fresh conversation (the old one stays in **History**); **Clear** deletes the current one for good. Messages carry timestamps; scrolling up pauses auto-follow and shows a **Latest** button.
- **Privacy:** conversations, memories, tasks and reminders are stored in a local SQLite database (`data\jarvis.db`) and never leave your computer. Turn conversation saving off in **Settings** and they live only in the window, as before. Voice settings are saved in the browser / desktop profile.
- **Status:** the header pill turns green / amber / red. Amber explains what's missing (e.g. Ollama not running); red means the backend is unreachable (JARVIS retries automatically and recovers by itself).


### Memory, tasks and reminders (Phase 7)

The interface has four sections: **Assistant** (the orb and chat), **Memory**, **Tasks** and **Reminders**.

**Say it (typed or spoken).** These are handled by JARVIS itself, not by the AI model, so it can only tell you something
was saved *after* it really was. Anything that needs a yes/no asks first.

| Say | What happens |
|---|---|
| “Remember that my sister's name is Priya” | Saves it (a name, a preference or a note). Same topic again → *updates* the old one and tells you what it said before; same fact again → “I already remember that”. |
| “What do you remember about me?” / “…about my sister?” | Lists what is saved. |
| “Forget that I like tea” / “forget everything you know about me” | Asks “Forget …? yes / no” first. |
| “Remind me to call mom in 30 minutes” / “…tomorrow at 9 am” | Saves a reminder and says exactly when. No time given → it asks; only a day → it says which time it assumed. |
| “Add a task to buy milk” / “add a task to submit the report in 3 hours” | Saves a task (optional due date; tasks don't notify unless you tick *notify me* in the Tasks screen). |
| “What are my tasks / reminders / what's overdue?” | Lists them. |
| “Mark buy milk as done” / “I've finished my homework” (if such a task exists) / “done” (right after a reminder fires) | Completes it. |
| “Delete the task buy milk” / “cancel the reminder stretch” / “clear completed tasks” | Asks first. |
| “Snooze” / “snooze for 20 minutes” / “remind me again in 5 minutes” | Re-arms the reminder that just fired. |

**Memory rules.** Only what you ask for is stored, plus facts you mention in passing *if you allow it* (Settings →
*Facts I mention in chat*: **ask me first** (default, shows a Remember button), **remember automatically** (with an Undo), or
**never**). Passwords, card numbers and keys are refused (the Memory screen lets you override that for something you typed
yourself); health facts are only ever *suggested*, never saved automatically. One memory per topic (your name, where you live,
your favourite colour…), so contradictions can't pile up. Questions and “what if…” sentences are never learned.

**How memory reaches the model.** For each message JARVIS searches your memories (SQLite full-text search), picks the few
that are relevant (at most `JARVIS_MEMORY_CONTEXT_LIMIT`, within `JARVIS_MEMORY_CONTEXT_CHARS` characters) and adds only those to
the prompt – never the whole database. The reply shows “Used 2 saved memories” (expandable). **Settings → Use my saved memories** turns it off.
If the model *claims* it set a reminder or saved something, JARVIS appends a correction, because only the commands above do that.

**Reminders & notifications.** A background scheduler checks every few seconds. When a reminder is due: an alert appears in
every open JARVIS window (with *Done* / *Snooze*), a two-note chime plays, it can be read aloud (Settings), and a **Windows
notification** is raised by the backend so it still reaches you with no window open. Each reminder fires **exactly once**
(claimed atomically in the database, so even two JARVIS processes can't double-fire it). A reminder that came due while JARVIS
was off fires at the next start, flagged *overdue*, and is shown again when you open a window. The **Reminders** screen shows
whether in-app alerts are connected and the result of the last Windows notification, and has a **Send test notification** button
that reports what actually happened. The toast appears under the PowerShell app name (no installer is needed); Windows Focus
Assist / Do Not Disturb can hide it.

**Your data.** Everything is in `data\jarvis.db` (SQLite, WAL). Memory → **Export** downloads it as JSON; every delete asks first
and bulk deletes need an explicit confirmation on the API (`?confirm=true`). Before any schema upgrade the database is copied to
`data\backups\` (the newest `JARVIS_BACKUP_KEEP` are kept).

### Desktop app

`scripts\run-desktop.ps1` opens a native window (pywebview + the Edge WebView2 runtime that ships with Windows 11),
default 1240×820, minimum 760×560. It keeps a **persistent profile** in `data\webview` (git-ignored) so your
microphone permission and settings survive restarts, and enables text selection so you can copy replies.
Closing the window leaves a separately-started backend running.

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
| `POST /api/tts/stream` | Text in, speech out as Server-Sent Events, one WAV per sentence (playback starts after the first sentence) |
| `POST /api/tts/synthesize` | Text in, the whole utterance as one `audio/wav` file |
| `GET /api/tts/status` | Voice output enabled? Piper installed? installed voices, active voice/speed |
| `GET /api/wake/status` | Wake word available? models, phrase, threshold, command-capture timings, is a window listening |
| `GET/POST /api/memories`, `PATCH/DELETE /api/memories/{id}`, `DELETE /api/memories?confirm=true`, `GET /api/memories/export` | List/search, add, edit, delete one, delete all (needs `confirm=true`), export. Secrets → 422 `sensitive_content`; a second memory for the same topic → 409 `memory_conflict` |
| `GET/POST /api/tasks`, `PATCH/DELETE /api/tasks/{id}`, `POST /api/tasks/{id}/snooze`, `DELETE /api/tasks?confirm=true` | Tasks and reminders (`kind`), `due` as local ISO time, complete via `status:"done"`, snooze, clear *completed* items |
| `GET /api/conversations`, `GET/PATCH/DELETE /api/conversations/{id}`, `DELETE /api/conversations?confirm=true` | Saved conversations |
| `GET /api/events` | Server-Sent Events for open windows: `reminder_due`, `test_notification` |
| `GET /api/assistant`, `POST /api/assistant/test-notification` | Memory / history / scheduler / notification status; really raises a test notification and reports the result |
| `WS /api/wake/ws[?model=…]` | The wake-word engine: send 16 kHz mono 16-bit PCM frames, receive `{"type":"wake"}` events. One listener at a time; same-site origins only. Protocol documented at the top of `backend/jarvis/api/wake.py` |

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

**Text-to-speech** (`POST /api/tts/synthesize`, `POST /api/tts/stream`): body `{"text": "...", "voice": "en_GB-alan-medium", "speed": 1.0}`
(`voice` and `speed` optional; speed 0.5–2.0). Markdown is cleaned for speech: code blocks are replaced by one spoken note
("I've left the code on screen."), URLs/emoji/markers are dropped, list items and headings become separate sentences.

```powershell
curl.exe -X POST http://127.0.0.1:8000/api/tts/synthesize -H "Content-Type: application/json" -d "{\"text\":\"Good evening, sir.\"}" -o hello.wav
```
`/synthesize` returns the WAV plus headers `X-Audio-Duration`, `X-Chunks`, `X-Processing-Ms`. `/stream` sends
`data: {"index": 0, "sample_rate": 22050, "duration": 2.5, "audio": "<base64 WAV>"}` per sentence, then
`data: {"done": true, "chunks": N, ...}`; a failure after streaming began is a final `data: {"error": {...}}`.

| HTTP | `code` | Meaning |
|---|---|---|
| 503 | `tts_disabled` | `JARVIS_TTS_ENABLED=false` – JARVIS answers in text only |
| 503 | `tts_unavailable` | Piper not installed, or the voice can't be loaded/downloaded (e.g. offline) |
| 422 | `empty_text` / `invalid_voice` | Nothing speakable in the text / malformed voice id |
| 413 | `text_too_long` | Over `JARVIS_TTS_MAX_CHARS` (5000) |
| 500 | `synthesis_failed` | The voice crashed while synthesizing |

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

### Memory, history and reminder settings

| Variable | Default | Purpose |
|---|---|---|
| `JARVIS_MEMORY_ENABLED` / `JARVIS_HISTORY_ENABLED` / `JARVIS_REMINDERS_ENABLED` | `true` | Switch a whole feature off (the UI and the commands then say so) |
| `JARVIS_MEMORY_LEARNING` | `ask` | `ask` / `auto` / `off`: what to do with facts mentioned in chat (the UI setting overrides it) |
| `JARVIS_MEMORY_CONTEXT_LIMIT` / `_CONTEXT_CHARS` | `5` / `900` | Most memories / characters given to the model per message |
| `JARVIS_MEMORY_MAX_ITEMS` / `_MAX_TEXT_CHARS` | `2000` / `500` | Memory size limits |
| `JARVIS_REMINDER_POLL_SECONDS` | `10` | How often the scheduler looks for due reminders |
| `JARVIS_REMINDER_LATE_SECONDS` | `120` | Later than this counts as “overdue” when it fires |
| `JARVIS_REMINDER_TOAST` | `true` | Raise Windows notifications |
| `JARVIS_BACKUP_KEEP` | `3` | Database backups kept before schema upgrades |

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

### Wake word settings

| Variable | Default | Purpose |
|---|---|---|
| `JARVIS_WAKE_ENABLED` | `true` | Whether the feature is available at all (listening still starts **off** every time) |
| `JARVIS_WAKE_MODEL` | `hey_jarvis` | `hey_jarvis` · `alexa` · `hey_mycroft` · `hey_rhasspy` |
| `JARVIS_WAKE_MODEL_PATH` / `_PHRASE` | – | A custom openWakeWord `.onnx` model, and the name to show for it |
| `JARVIS_WAKE_THRESHOLD` | `0.5` | Score needed to count as the wake word (0.05–0.99). Higher = fewer false wakes, more misses |
| `JARVIS_WAKE_PATIENCE` | `1` | Consecutive 80 ms frames above the threshold required |
| `JARVIS_WAKE_COOLDOWN_SECONDS` | `2.0` | Ignore re-triggers right after a detection |
| `JARVIS_WAKE_STRICT_THRESHOLD` | `0.85` | The higher bar used while JARVIS speaks (barge-in) |
| `JARVIS_WAKE_ACK` | `chime` | `chime` · `voice` ("Yes?") · `none` — default; changeable in Settings |
| `JARVIS_WAKE_BARGE_IN` | `false` | Let the wake word interrupt JARVIS while it is speaking — default; changeable in Settings |
| `JARVIS_WAKE_LISTEN_TIMEOUT_SECONDS` | `6` | How long to wait for the command after the wake word (2–30) |
| `JARVIS_WAKE_SILENCE_SECONDS` | `1.2` | Silence that ends the command (0.4–5) |
| `JARVIS_WAKE_MAX_COMMAND_SECONDS` | `20` | Hard cap on one command (3–120) |
| `JARVIS_WAKE_MODEL_DIR` | `data/models/wakeword` | Where the models live (git-ignored; ≈1 MB each) |
| `JARVIS_WAKE_LOCAL_FILES_ONLY` | `false` | `true` = never download; the models must already be there |

### Voice output settings

| Variable | Default | Purpose |
|---|---|---|
| `JARVIS_TTS_ENABLED` | `true` | `false` = text-only replies (the UI explains why voice is off) |
| `JARVIS_TTS_VOICE` | `en_GB-alan-medium` | Any [Piper voice id](https://huggingface.co/rhasspy/piper-voices), e.g. `en_US-lessac-medium`, `en_US-ryan-high` |
| `JARVIS_TTS_SPEED` | `1.0` | Default speaking speed (the UI slider overrides it per request) |
| `JARVIS_TTS_MODEL_DIR` | `data/models/piper` | Where voices are stored (git-ignored) |
| `JARVIS_TTS_LOCAL_FILES_ONLY` | `false` | `true` = never use the network (voices must already be downloaded) |
| `JARVIS_TTS_PRELOAD` | `false` | Load the default voice at startup |
| `JARVIS_TTS_MAX_CHARS` | `5000` | Max text per request |
| `JARVIS_TTS_SENTENCE_PAUSE_SECONDS` | `0.12` | Pause after each sentence |

**Voice choice (measured on this i7-1165G7, CPU, 22 kHz medium voices):** all candidates synthesize 13–15× faster than real
time with the first sentence ready in ≈ 70 ms, use ≈ 63 MB on disk, and were understood word-for-word when fed back through
the local Whisper model. `en_GB-alan-medium` (British male, ≈ 170 words/min – a natural pace) is the default because it
suits the JARVIS persona. `en_US-lessac-medium` talks faster (≈ 210 wpm); `en_US-ryan-high` is a larger, higher-quality
model (121 MB) at ≈ 3× real time. **I can't judge how natural a voice *sounds*: compare them by ear** using the samples in
`data/tts-samples/` (git-ignored), or by switching the Voice dropdown. Download more voices with
`backend\.venv\Scripts\python.exe -m piper.download_voices <voice-id> --download-dir data\models\piper`.
Voices download once on first use (weights only, nothing you say is sent anywhere); afterwards set
`JARVIS_TTS_LOCAL_FILES_ONLY=true` for guaranteed offline operation.

**License note:** `piper-tts` is **GPL-3.0-or-later**. That's fine for a private personal assistant, but if you ever
distribute JARVIS you must comply with the GPL (or swap the TTS engine; it's isolated in `services/tts.py`).

**Why Server-Sent Events, not NDJSON, for the audio stream:** on this machine the browser buffers every streamed
response except `text/event-stream` until it ends (measured: NDJSON first data after ≈ 12 s, SSE after ≈ 10 ms; curl is
unaffected, so it looks like security software scanning browser traffic). SSE keeps first speech ≈ 0.2–0.4 s after the
reply appears. Don't change the stream's content type.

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
| TTS *(Phase 4, done)* | **Piper** (`en_GB-alan-medium`, ONNX, CPU) | Fully local, ≈ 14× faster than real time, first sentence in ≈ 70 ms, 63 MB. GPL-3.0 licensed |
| STT *(Phase 3, done)* | **faster-whisper** (`base.en`, CPU int8) via PyAV | Fully local; PyAV decodes browser audio without installing ffmpeg. `av` is pinned `<17` (faster-whisper 1.2.x breaks on newer PyAV) |
| Backend | **Python + FastAPI + Uvicorn** | Async, WebSocket-ready (streaming tokens/audio), auto API docs, Python owns the ML ecosystem |
| Config | pydantic-settings (`JARVIS_*` env / `.env`) | Typed, validated, one place |
| Local DB | **SQLite** (stdlib, WAL) + forward-only migrations | Zero install, private, single file; vector search later via embeddings stored in SQLite |
| LLM | **Ollama** over local HTTP | Already installed; swappable behind a service adapter |
| Web UI | **React + TypeScript + Vite** | Mainstream, small output (~70 kB gzip), typed API client |
| Desktop (Windows) | **pywebview** (Edge WebView2) | Reuses the exact web UI and backend; pure Python, no Rust/Electron (~100 MB+) needed |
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
| 4 Voice output ✅ | `services/tts.py`, `services/speech_text.py`, `api/tts.py` (Piper); player + controls in `frontend/` |
| 5 Interface ✅ | Reactor-orb UI, state machine, live-streamed replies, session conversations (frontend only; backend unchanged) |
| 6 Wake word / real-time ✅ | `services/wakeword.py`, `api/wake.py` (WebSocket); `frontend/src/wake/` (one shared microphone, endpointing, hooks) |
| 7 Memory & assistant ✅ | `services/memory.py` · `tasks.py` · `conversations.py` · `scheduler.py` · `toast.py` · `events.py` · `timeparse.py`, `brain/facts.py` · `commands.py`, `api/assistant.py`; DB migrations 1–3; Memory / Tasks / Reminders screens |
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
│  │  ├─ api/tts.py        # /api/tts/stream (SSE), /api/tts/synthesize, /api/tts/status
│  │  ├─ brain/chat.py     # one turn: command? -> else prompt + relevant memories -> Ollama -> honesty guard -> save
│  │  ├─ brain/commands.py # explicit commands (remember / remind / task / forget...) handled by code, with confirmations
│  │  ├─ brain/facts.py    # pattern-based fact extraction, secret detection, FTS query building
│  │  ├─ api/assistant.py  # memories, tasks, conversations, events (SSE), assistant status
│  │  ├─ services/memory.py · tasks.py · conversations.py   # SQLite-backed stores
│  │  ├─ services/scheduler.py · toast.py · events.py       # reminder loop, Windows notifications, in-process event bus
│  │  ├─ services/timeparse.py                              # "in 30 minutes", "tomorrow at 9 am"...
│  │  ├─ core/config.py    # settings
│  │  ├─ core/errors.py    # JarvisError hierarchy (code + HTTP status)
│  │  ├─ core/logging.py   # console + rotating file logs
│  │  ├─ db/database.py    # SQLite connection + migrations
│  │  ├─ services/ollama.py# async Ollama service (status, chat, streaming, error mapping)
│  │  ├─ services/stt.py   # faster-whisper: decode, validate, transcribe in a worker thread
│  │  ├─ services/tts.py   # Piper: sentence-by-sentence synthesis in a worker thread, cancel-safe
│  │  ├─ services/speech_text.py  # Markdown -> speakable text (code blocks, URLs, lists)
│  │  ├─ services/wakeword.py     # wake word: streaming feature pipeline + detector on 3 ONNX models
│  │  └─ api/wake.py              # /api/wake/status and the /api/wake/ws WebSocket
│  └─ tests/ test_health.py · test_chat.py (mocked Ollama) · test_stt.py (mocked Whisper) · test_tts.py (mocked voice + real Piper) · test_wakeword.py (fake + real models) · test_database.py · test_memory.py · test_facts.py · test_timeparse.py · test_tasks.py · test_scheduler.py · test_commands.py · test_assistant_api.py
├─ frontend/               # React + TypeScript + Vite
│  ├─ package.json · vite.config.ts · tsconfig.json · index.html
│  └─ src/
│     ├─ App.tsx · main.tsx · styles.css          # shell + the whole visual design
│     ├─ components/ Orb · Stage · Header · Conversation · Popover · icons · MemoryPanel · TasksPanel · ReminderAlerts · ConfirmDialog
│     ├─ useAssistantData.ts (memories / tasks / saved conversations) · useReminders.ts (live reminder alerts)
│     ├─ useAssistant.ts   # THE state machine: mic/wake word -> STT -> streamed chat -> voice; derives the 8 states
│     ├─ useConversations.ts · usePrefs.ts · useStatus.ts · useSpeech.ts · useRecorder.ts
│     ├─ wake/ micSession (ONE shared mic + AudioWorklet) · wakeClient (WebSocket) · commandCapture (endpointing,
│     │        pure logic) · useWakeWord (the hands-free engine) · pcm (worklet source, WAV encoder)
│     └─ api.ts · sse.ts · speech.ts (Web Audio player + chime)
├─ desktop/
│  ├─ main.py              # pywebview shell (--check for headless test)
│  └─ requirements.txt
├─ scripts/ setup.ps1 · run-web.ps1 · run-desktop.ps1
└─ data/                   # created at runtime (db, logs) – git-ignored
```

## Troubleshooting

- **A reminder didn't notify me**: open **Reminders** and read the notification line; press **Send test notification**. “not connected” = this window lost its link to the backend (it reconnects by itself). Windows Focus Assist / Do Not Disturb hides toasts; the in-app alert and the Reminders list still show it.
- **“JARVIS_REMINDERS_ENABLED=false” / “Memory is turned off”**: the feature is switched off in your `.env`.
- **JARVIS didn't remember something I said in passing**: by default it only *asks* (a Remember button under the reply). Change *Facts I mention in chat* in Settings, or say “remember that …”.
- **The model ignores a memory**: a small local model sometimes does. The Memory tab shows what is stored; the reply says which memories were handed to the model.

- **Health shows `degraded`**: Ollama isn't reachable, or the model isn't installed. Check `GET /api/chat/status`; start Ollama (`ollama serve`), set `JARVIS_OLLAMA_BASE_URL`, or `ollama pull <model>`.
- **First chat after idle is slow (several seconds)**: Ollama is loading the model into RAM (`load_ms` in the stats). Later replies are fast; `JARVIS_OLLAMA_KEEP_ALIVE` controls how long it stays loaded.
- **Blank page at `/`**: the UI isn't built. Run `cd frontend; npm run build`.
- **Desktop window doesn't open**: install it with `scripts\setup.ps1 -Desktop`; requires the Edge WebView2 runtime (ships with Windows 11).
- **Port 8000 in use**: set `JARVIS_PORT` in `.env`.
- **Microphone blocked**: click the lock icon in the address bar → allow Microphone, reload. Browsers only allow the mic on `http://127.0.0.1`/`localhost` or https – not on a LAN IP address.
- **First transcription is slow / fails**: the speech model downloads once (≈145 MB for `base.en`) and loads (~2 s). If you're offline and it's not downloaded you get `stt_unavailable`; check `GET /api/stt/status`.
- **`metadata_errors` error when transcribing**: PyAV is too new. `pip install "av>=14,<17"`.
- **Hands-free switch is greyed out**: the reason is printed under it — backend offline, the wake word turned off on the server, speech recognition missing, or another JARVIS window already listening.
- **"Hey Jarvis" isn't noticed**: check the red *Microphone live* indicator is showing and the orb says *Waiting for wake word*; speak at normal volume about an arm's length from the microphone; lower `JARVIS_WAKE_THRESHOLD` (try 0.35). It only listens while JARVIS is idle.
- **It wakes up by itself**: raise `JARVIS_WAKE_THRESHOLD` (try 0.7) and/or `JARVIS_WAKE_PATIENCE=2`; "Jarvis" and "Hey Travis" are known look-alikes.
- **"Could not load the wake-word model"**: the models download once (≈1 MB each) on first use; check your connection, or put the `.onnx` files in `data\models\wakeword` and set `JARVIS_WAKE_LOCAL_FILES_ONLY=true`.
- **The wake-word socket fails through `npm run dev`**: the Vite proxy needs `ws: true` (already set in `vite.config.ts`); restart `npm run dev` after changing it.
- **Vite shows stale code / "does not provide an export"**: restart `npm run dev` (its file watcher can miss changes).
- **No sound**: click anywhere on the page / the mic once (browsers only allow audio after a click), check the Volume slider and "Speak replies aloud", and check `GET /api/tts/status`. If the Voice row says "off", `JARVIS_TTS_ENABLED=false`.
- **First spoken reply is slower**: the voice loads once (≈ 1 s) and a new voice downloads once (≈ 63 MB).
- **Voice pace / speed**: use the Speed slider (applies to the next reply) or `JARVIS_TTS_SPEED`.
- **Desktop window and the microphone**: the microphone, speech recognition and voice playback were verified inside the real desktop window with a *simulated* microphone and the permission prompt auto-accepted. The genuine WebView2 permission prompt (and your real microphone) have not been tried; if no prompt appears, check Windows Settings → Privacy → Microphone → "Let desktop apps access your microphone".
- **Orb animation cost**: idle animates at 24 fps and costs roughly 4% renderer + 9–18% GPU-process of one core on Iris Xe; if you want it gone entirely, turn on Windows "Animation effects: off" (reduced motion).
