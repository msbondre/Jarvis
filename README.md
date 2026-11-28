# JARVIS

A local-first, privacy-focused personal AI assistant for Windows (desktop window + browser).
All AI runs on your computer through [Ollama](https://ollama.com). No paid AI APIs, no cloud AI processing, no account.

**Status: all 10 phases are built (v0.1.0).** Talk to it with the mic or hands-free (“Hey Jarvis”, opt-in); your voice is
transcribed locally (faster-whisper), the reply streams in from the local model and is spoken back (Piper). It remembers what
you ask it to, keeps tasks and reminders (with Windows notifications), searches the web only when you allow it, can connect
to Google Calendar / Gmail (read-only, optional), and can act on the computer (open/close apps, work with files, drive a
browser, multi-step workflows) behind a permission system with an emergency **Stop**.
See [Known limitations and testing status](#known-limitations-and-testing-status) for exactly what has and has not been verified.

## Contents

[System requirements](#system-requirements) · [Install](#install) · [Ollama](#ollama-the-local-ai) · [One-time downloads](#one-time-downloads-and-offline-use) ·
[Start JARVIS](#start-jarvis) · [Configuration](#configuration) · [Using it](#the-interface) · [Backup and recovery](#backup-and-recovery) ·
[Privacy and security](#privacy-and-security) · [Performance](#performance) · [Troubleshooting](#troubleshooting) ·
[Known limitations](#known-limitations-and-testing-status) · [Architecture](#architecture)

## System requirements

| | Needed | Notes |
|---|---|---|
| OS | **Windows 11** (Windows 10 should work but was **not tested**) | The desktop window uses the WebView2 runtime (included with Windows 11) |
| Python | **3.11 or newer** | From [python.org](https://www.python.org/downloads/) (tick “Add python.exe to PATH”) |
| Node.js | **20 or newer** (LTS) | Only to *build* the web interface once; not needed to run it |
| [Ollama](https://ollama.com/download) | current version | Runs the chat model; JARVIS starts without it, but chat won't work |
| Disk | ≈ 2.5 GB | Python packages ≈ 0.4 GB, chat model ≈ 1 GB, speech/voice/wake-word models ≈ 0.2 GB, web tooling ≈ 0.1 GB |
| RAM | 16 GB (what it was built and measured on; 8 GB is expected to work but was **not tested**) | Measured: idle JARVIS ≈ 90 MB; speech model ≈ +270 MB; the automated browser ≈ 0.8 GB while open; plus Ollama's own memory for the chat model (not measured here) |
| CPU | Any modern 4-core | No GPU is used or needed. Developed and measured on an i7-1165G7 (4 cores / 8 threads), 16 GB, Iris Xe |
| Internet | Only for installing and the one-time downloads | Afterwards chat and voice work fully offline (web search and Google need internet by nature) |
| Optional | Microsoft Edge or Chrome | For browser automation. A microphone and speakers for voice |

## Install

From a PowerShell window in the project folder:

```powershell
scripts\setup.ps1 -Desktop -Models
```

That one command creates `backend\.venv`, installs the Python packages, builds the web interface, downloads the speech,
voice and wake-word models (≈ 205 MB, one time) and finishes with a health check that says what, if anything, is still missing.
It can be re-run any time; it never changes anything outside the project folder.

| Option | Meaning |
|---|---|
| `-Desktop` | also install the native-window shell (pywebview) |
| `-Models` | also download the speech / voice / wake-word models now, so voice works offline from the start |
| `-Dev` | also install the test tools (pytest …) |
| `-SkipFrontend` | don't build the web interface (when it is already built and Node.js isn't installed) |

If PowerShell refuses to run scripts: `powershell -ExecutionPolicy Bypass -File scripts\setup.ps1 -Desktop -Models`.
The script stops with a plain message (and the link to get it) if Python 3.11+ or Node.js is missing; a missing Ollama is
only a warning.

`scripts\doctor.ps1` can be run at any time: it checks Python, packages, the web interface, the data folder, the database,
the network binding, the port, Ollama and its model, the downloaded models, the automation browser and WebView2, prints
OK / WARN / FAIL for each with the command that fixes it, and **changes nothing**.

## Ollama (the local AI)

1. Install Ollama from <https://ollama.com/download> (it then runs in the background).
2. Download the chat model once (≈ 1 GB): `ollama pull qwen2.5:1.5b`

`qwen2.5:1.5b` is the default because it is the largest model that stays responsive on a CPU-only laptop (≈ 19 tokens/s on the
reference machine). Another model works too: `ollama pull <name>` then set `JARVIS_OLLAMA_MODEL=<name>`. Larger models are
slower on a CPU; they are not tuned for or tested here. The header status pill explains if Ollama is off or the model is missing, and
JARVIS recovers by itself when Ollama comes back.

## One-time downloads and offline use

| What | Size | When it downloads | Where |
|---|---|---|---|
| Chat model (`ollama pull qwen2.5:1.5b`) | ≈ 1 GB | by you, once | Ollama's own folder |
| Speech recognition (faster-whisper `base.en`) | 141 MB | first use, or `scripts\setup.ps1 -Models` | `data\models\whisper` |
| Voice (Piper `en_GB-alan-medium`) | 60 MB | first use, or `-Models` | `data\models\piper` |
| Wake word (“Hey Jarvis” + 2 helper models) | 4 MB | first use of hands-free, or `-Models` | `data\models\wakeword` |

Only model weights are downloaded; nothing you say or type is ever sent. Once they are on disk **JARVIS works with no
internet**. To guarantee it never tries the network for models, set `JARVIS_STT_LOCAL_FILES_ONLY=true`,
`JARVIS_TTS_LOCAL_FILES_ONLY=true` and `JARVIS_WAKE_LOCAL_FILES_ONLY=true`. The health check's “Offline readiness” line says
whether everything needed is on disk.

## Start JARVIS

| | Command | What you get |
|---|---|---|
| **Browser** | `scripts\run-web.ps1` | Starts the server and opens <http://127.0.0.1:8000>. Stop with Ctrl+C. If JARVIS is already running it just opens the page (`-NoBrowser` to skip) |
| **Desktop app** | `scripts\run-desktop.ps1` | A native window, **no console**, starts and stops the server itself. `-Console` keeps a console for troubleshooting |
| **Shortcut** | `scripts\install-shortcut.ps1` | Adds a “JARVIS” icon to the Desktop and Start menu that opens the desktop app (`-Remove` deletes it) |

Closing the desktop window stops everything it started; the data is never lost (SQLite, written safely). Logs are in
`data\logs\` (`jarvis.log` and, for the no-console launch, `desktop-console.log`); they never contain what you said or typed.
If the desktop app cannot start it shows a message box naming the problem instead of silently doing nothing.

## Configuration

Everything works with the built-in defaults. To change a setting copy `.env.example` to `.env` and uncomment the line;
every setting is a `JARVIS_*` environment variable (all are listed in `.env.example` and in the tables below; the full
list with limits is in `backend/jarvis/core/config.py`). Restart JARVIS after changing `.env`.

Most useful settings: `JARVIS_PORT`, `JARVIS_OLLAMA_MODEL`, `JARVIS_STT_MODEL` (`tiny.en` faster, `small.en` more accurate),
`JARVIS_TTS_VOICE`, `JARVIS_WAKE_THRESHOLD`, `JARVIS_WEB_SEARCH` (`off`/`ask`/`on`), `JARVIS_FILES_ROOTS` (the folders JARVIS may
touch), `JARVIS_AUTOMATION_DESKTOP` (keyboard/mouse control, **off** by default), `JARVIS_DATA_DIR` (where everything is stored).
Security-related: `JARVIS_HOST`, `JARVIS_ALLOW_REMOTE_ACCESS`, `JARVIS_ALLOWED_HOSTS` (see [Privacy and security](#privacy-and-security)).

Developers: tests are `cd backend; .\.venv\Scripts\python.exe -m pytest` (install with `-Dev`); frontend hot reload is
`cd frontend; npm run dev` → <http://127.0.0.1:5173> (proxies `/api` to a running backend).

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

### Tools, internet search and integrations (Phase 8)

JARVIS now understands ordinary wording and picks a **tool** itself. The tool does the work and the reply is written
**from the tool's real result**, so JARVIS only says something worked when the operation confirmed it. (Phase 7's exact
commands such as “remind me to …” still come first.)

| You say (examples) | Tool | What happens |
|---|---|---|
| “What time is it?” / “what day is it” | `datetime.now` | Reads the clock |
| “How much RAM do I have?” / “and the disk?” / “what processor is this” | `system.info` | Reads OS, CPU, RAM, disk, uptime, battery |
| “Find my resume pdf” / “where is the budget spreadsheet” | `files.search` | Searches file **names** (never contents) in the folders you allowed |
| “What do I have to do tomorrow?” / “anything due this week?” / “what about reminders?” | `tasks.list` | Lists your tasks and reminders |
| “What's my sister called?” / “do you remember my favourite colour?” | `memory.search` | Answers from saved memory; if nothing is saved it says so instead of inventing |
| “Search the web for …” / “google …” / “what's the weather today?” | `web.search` | See *Internet search* below |
| “What's on my calendar tomorrow?” / “do I have new emails?” | `calendar.list`, `gmail.unread` | Only after you connect Google |
| “Add lunch with Sam to my calendar tomorrow at 1 pm for 45 minutes” | `calendar.create` | **Always asks yes/no first** |

**Follow-ups and questions.** “And tomorrow?”, “what about reminders?”, “and the disk?”, “and pdfs?” refer to the request right
before them. If a detail is missing JARVIS asks (“What is the file called?”, “What day and time?”). A follow-up only ever
refers to the *previous* turn. “What is my name?” after you said it earlier in the same chat is answered by the model from the
conversation; the model also still gets the few relevant memories as before.

**Permissions.** Every tool declares one level: `read_local`, `network`, `external_read`, `external_write`. The registry enforces
them in one place: a switched-off or unconfigured tool says why and does nothing; `external_write` **cannot** run without your yes;
an inferred internet search waits for your yes; a crash inside a tool becomes a plain “that failed, nothing was done”.
`GET /api/tools` lists every tool, its level and whether it can run right now. Switch tools off with `JARVIS_TOOLS_DISABLED=["files.search"]`
or all with `JARVIS_TOOLS_ENABLED=false`.

**Internet search (off unless you allow it).** Three modes (Settings → Connections → Internet search, or `JARVIS_WEB_SEARCH`):
**ask** (default): a question that needs current information (“who won yesterday”, “weather today”) makes JARVIS ask first
(“Search the web for …? Only that phrase is sent”), whereas an explicit “search the web for …” goes straight ahead;
**on**: it searches by itself when needed; **off**: never connects (the server value is a hard limit the UI cannot loosen).
Rules that are enforced in code and covered by tests:
- Only the **search phrase** leaves your computer: no memories, no conversation history, no personal data; a phrase that looks like a
  password, card number or key is refused before anything is sent; the User-Agent is generic.
- The local model writes the answer **only from the retrieved results** (titles and snippets), cites them as [1], [2], and the reply is
  labelled **From the web** with clickable source links. Answers from the model's own knowledge are never labelled that way, and a
  time-sensitive question answered without the internet gets a note that it may be out of date.
- Providers are modular and tried in order (`JARVIS_WEB_PROVIDERS`): `duckduckgo` (default, no account or key), `searxng` (your own
  instance, `JARVIS_SEARXNG_URL`), `wikipedia` (needs your own contact in `JARVIS_WEB_CONTACT`: Wikimedia refuses anonymous clients and
  JARVIS will not invent an identity for you).

**Google (optional, off until you set it up).** Calendar (read + add events) and Gmail (**read-only**: sender and subject of unread mail).
Sending email and editing/deleting events are **not implemented**. To connect:
1. In Google Cloud Console create a project, enable the *Google Calendar API* and *Gmail API*, configure the consent screen (add yourself as a test user) and create an
   OAuth client of type **Desktop app**.
2. Put its id and secret in your `.env`: `JARVIS_GOOGLE_CLIENT_ID=…` and `JARVIS_GOOGLE_CLIENT_SECRET=…` (and register the redirect
   `http://127.0.0.1:8000/api/integrations/google/callback` if Google asks for one), then restart JARVIS.
3. Settings → Connections → **Connect Google**, approve on Google's own page. Disconnect any time (this also revokes the token).

Security: no passwords ever; OAuth 2.0 with PKCE and a one-time `state`; the refresh token is **encrypted with Windows DPAPI** (tied to your
Windows account) before it touches `data\secrets\`; access tokens stay in memory; tokens and the client secret are never returned by the API,
logged, or put in a prompt. **Status of this integration: implemented and tested against mocked Google endpoints only. It has NOT been run against a real
Google account** (no credentials were available), so treat the first connection as a test.

**Deferred:** sending email, editing or deleting calendar events, opening/reading files, an LLM-based tool planner (the router is deliberately
rule-based: a 1.5B model is unreliable at choosing tools), fetching full web pages (answers use search snippets only).

### Computer control and automation (Phase 9)

JARVIS can now do things on your Windows computer. **Everything it can do is a typed, validated action. There is no shell and no
way to run a command line or code, and what the language model writes is never turned into an action** (only *your* words are
read as commands). Each action has a risk class; the dangerous ones always wait for your yes, and nothing can switch that off.

| Risk | Examples | What happens |
|---|---|---|
| **safe** | open an app from your Start Menu, list running apps, read a document, create a folder, copy a file, volume, navigate/read a web page | runs right away |
| **sensitive** | close an app, rename or move files, organize a folder, lock the PC, submit a web form or click a buy/send button, type or click with the keyboard/mouse, any multi-step workflow | **asks first**, showing exactly what will happen |
| **destructive** | delete (to the Recycle Bin), force-close an app | **asks first**, separately, with a warning; can never be part of a workflow |

**Say it** (typed or spoken; voice goes through the same speech-to-text and the confirmation is a spoken “yes”):

| You say | What happens |
|---|---|
| “Open Chrome” / “launch Notepad” / “open Calculator” | Starts the app from your Start Menu (asks “which one?” if several match; shell-type programs such as PowerShell ask first) |
| “Close Chrome” / “force close Chrome” | Asks the app to close politely (it can offer to save) / ends it (destructive) |
| “What apps are running?” / “which window am I in?” | Lists open windows / the active one |
| “Open github.com” / “open my portfolio website” / “open Downloads” / “open the file plan.pdf” | Opens it with its normal program. “My portfolio website” is looked up in your memories (or JARVIS asks for the address) |
| “Create a folder named JARVIS” (“on my desktop”) / “create a file notes.txt” | Creates it; never replaces anything |
| “Find my project files” / “find the folder reports” / “find my files containing the words invoice” | Search by name, type, or text inside documents |
| “Read notes.txt” / “read letter.docx” | Reads text, Markdown, CSV, JSON, Word, Excel and PowerPoint files (not PDF) |
| “Rename old.txt to new.txt” / “move report.pdf to Documents” / “copy …” | Asks (rename/move) and never overwrites; “undo” puts moves back |
| “Delete the file old.txt” | Sends it to the **Recycle Bin** after a destructive confirmation |
| “Organize files in my Downloads folder” | Shows the plan (“I'll move 14 files: Images (6), Documents (5)…”), asks, then does it; files still downloading, subfolders and unknown types are left alone; **“undo that”** restores them |
| “Go to example.com” / “click the Sign up button” / “type “cats” into the search box” / “what's on the page” / “close the browser” | Drives a browser JARVIS starts itself |
| “Type hello world” / “press ctrl+s” / “click at 500 300” | Keyboard and mouse into the window you are in (**off by default**) |
| “Open Notepad and then type hello” / “create a folder A and then create a folder B” | A workflow: one confirmation listing every step, a live status bar, stops at the first failure |
| “Stop” | Emergency stop (see below) |

**Safety rules (enforced in code, covered by tests):**
- *Files:* only inside the folders you allow (`JARVIS_FILES_ROOTS`, default Documents, Desktop, Downloads). `..` traversal, network (UNC) paths, alternate data streams, Windows device names (`CON`, `NUL`…), the folders themselves, and
  **symlink/junction escapes** are refused. Nothing is ever overwritten (a free name is chosen or the action is refused). Delete = Recycle Bin. JARVIS won't create programs or scripts (`.exe`, `.bat`, `.ps1`…) or open them.
- *Apps:* only entries from your Start Menu, a few Windows built-ins, and apps you add in `JARVIS_APPS_EXTRA`; no arguments. JARVIS itself and core Windows processes can't be closed or killed.
- *Browser:* its **own empty profile** (`data\browser-profile`), never your real browser, cookies or saved passwords. http/https only; **no localhost or private-network addresses** unless you set `JARVIS_AUTOMATION_ALLOW_LOCAL_URLS=true` (so a page can't be steered at JARVIS's own API or your router);
  never types into **password or card fields**; on a **CAPTCHA / “verify you are human”** page it stops and hands over to you; clicking anything that submits a form, buys, sends or deletes asks first. It closes itself after 10 idle minutes (it uses ~800 MB while open).
- *Keyboard and mouse:* **off unless `JARVIS_AUTOMATION_DESKTOP=true`.** Input goes only to the window that was active when you asked (checked before it starts and every few characters; if focus moves, it stops); never into JARVIS's own window; no Windows key; Alt+F4, Ctrl+Alt+Del, Ctrl+Shift+Esc refused; throwing the mouse into the top-left corner stops it.
- *Audit:* every action is logged (`GET /api/automation/log`: tool, risk, outcome, short summary, never typed text or file contents).

**Stopping automation immediately:** the red **Stop** button in the status bar, the **Esc** key, saying or typing **“stop”**, or `POST /api/automation/stop`. It sets a flag that every long operation checks between items, cancels the running workflow, and nothing after the current moment runs (measured: the bar showed “Stopped” in under 100 ms).
The status bar shows every step as it happens (✓ done, ✕ failed with the reason, – skipped, ■ stopped).

**Honest limits:** Windows only. Opening an app confirms a new window appeared, otherwise it says it can't see one yet. Volume works in steps (Windows doesn't expose the level without extra libraries); “mute” toggles. PDF reading, screenshots, shutdown/restart and changing system settings are not implemented. A program running as administrator can't be controlled by keyboard/mouse (Windows blocks it).

### Desktop app

`scripts\run-desktop.ps1` opens a native window with no console (pywebview + the Edge WebView2 runtime that ships with Windows 11),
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
| `GET /api/automation`, `POST /api/automation/stop`, `GET /api/automation/log` | Computer-control status and the current/last run, the **emergency Stop**, the audit log. Live progress arrives on `GET /api/events` as `automation` events |
| `GET /api/tools` | Every tool with its permission level and whether it can run now (and why not) |
| `GET /api/integrations`, `POST /api/integrations/google/connect`, `GET /api/integrations/google/callback`, `DELETE /api/integrations/google` | Web/Google/file-search status (never a token or secret), start the Google sign-in, OAuth redirect target, disconnect and revoke |
| `POST /api/chat[/stream]` extras | Request field `web: off|ask|on`; stream events `tools` (what ran, outcome, ms, whether JARVIS awaits your yes) and `sources` (links; `online: true` for web answers) |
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

### Tools, internet and Google settings

| Variable | Default | Purpose |
|---|---|---|
| `JARVIS_TOOLS_ENABLED` / `JARVIS_TOOLS_DISABLED` | `true` / `[]` | Switch the tool system, or single tools (e.g. `["files.search"]`), off |
| `JARVIS_TOOL_TIMEOUT_SECONDS` | `15` | A tool that takes longer is stopped |
| `JARVIS_FILES_ROOTS` | your Documents, Desktop, Downloads | Folders file search may look in (JSON list) |
| `JARVIS_FILES_SEARCH_SECONDS` / `_MAX_RESULTS` | `5` / `12` | File search time and result limits |
| `JARVIS_WEB_SEARCH` | `ask` | `off` / `ask` / `on` (see above) |
| `JARVIS_WEB_PROVIDERS` | `["duckduckgo","wikipedia"]` | Search providers in order; `searxng` is also available |
| `JARVIS_WEB_TIMEOUT_SECONDS` / `_MAX_RESULTS` | `8` / `5` | Per-request timeout, results used |
| `JARVIS_WEB_CONTACT` / `JARVIS_SEARXNG_URL` | empty | Your contact (enables Wikipedia) / your SearXNG address |
| `JARVIS_GOOGLE_CLIENT_ID` / `_CLIENT_SECRET` | empty | Optional Google connection (secret is read from env/.env only) |
| `JARVIS_PUBLIC_BASE_URL` | `http://127.0.0.1:8000` | Where Google redirects back to |

### Computer control settings

| Variable | Default | Purpose |
|---|---|---|
| `JARVIS_AUTOMATION_ENABLED` | `true` | Master switch for all of Phase 9 |
| `JARVIS_AUTOMATION_BROWSER` | `true` | The automated browser (own profile) |
| `JARVIS_AUTOMATION_DESKTOP` | `false` | **Keyboard and mouse control. Off until you turn it on** |
| `JARVIS_AUTOMATION_ALLOW_LOCAL_URLS` | `false` | Let the automated browser open localhost / private addresses |
| `JARVIS_APPS_EXTRA` | `{}` | Apps you add: `{"my tool":"C:\\tools\\tool.exe"}` |
| `JARVIS_BROWSER_PATH` / `JARVIS_BROWSER_HEADLESS` | auto / `false` | Which browser exe; hide its window |
| `JARVIS_BROWSER_IDLE_MINUTES` | `10` | Auto-close the unused automated browser |
| `JARVIS_FILES_ROOTS` | Documents, Desktop, Downloads | The only folders file actions may touch |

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
2. **Local only.** The server binds to `127.0.0.1` (and refuses other binds unless explicitly allowed) and checks every request's Host/Origin. Outbound calls are only to local Ollama, plus what you opt into (model downloads, web search, Google). User data lives in `data/` (git-ignored).
3. **Layering.** `api` → `core`/feature modules → `services` → `db`. Feature modules never import from `api`; engines (LLM, STT, TTS) sit behind small interfaces so they can be swapped or mocked.
4. **Approval gate.** Anything sensitive (file writes/deletes, closing programs, system control) goes through one confirmation mechanism in the tool registry, never ad hoc.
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
| 8 Intelligence ✅ | `tools/` (base, registry, builtin, web), `integrations/google.py`, `brain/router.py` + `brain/agent.py`, `api/tools.py`; chips, sources and confirmations in the UI |
| 9 Control ✅ | `automation/` (paths, apps, files, browser, desktop, controller, hub, tools), tool risk classes + confirmation, `api/automation.py`; status bar + Stop in the UI |
| 10 Release ✅ | `core/security.py` (request guard), `core/tls.py`, `core/lifecycle.py`, per-thread DB connections, `maintenance.py` (backup/restore), `doctor.py`, `prefetch.py`, PowerShell scripts, reliability + security + deployment tests |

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
│  │  ├─ api/tools.py      # /api/tools, /api/integrations (+ Google OAuth callback)
│  │  ├─ brain/router.py   # natural wording -> which tool + arguments (rules, follow-ups, clarifying questions)
│  │  ├─ brain/agent.py    # runs the plan through the registry; confirmations; replies built from tool results
│  │  ├─ tools/            # base.py (contract, permissions) · registry.py (enforcement) · builtin.py · web.py (providers)
│  │  ├─ integrations/google.py  # OAuth+PKCE, DPAPI-encrypted token store, Calendar/Gmail tools
│  │  ├─ automation/       # paths.py (PathGuard) · apps.py · files.py · browser.py (CDP) · desktop.py (SendInput) · controller.py (runs, Stop) · journal.py · hub.py · tools.py
│  │  ├─ services/memory.py · tasks.py · conversations.py   # SQLite-backed stores
│  │  ├─ services/scheduler.py · toast.py · events.py       # reminder loop, Windows notifications, in-process event bus
│  │  ├─ services/timeparse.py                              # "in 30 minutes", "tomorrow at 9 am"...
│  │  ├─ core/config.py    # settings
│  │  ├─ core/errors.py    # JarvisError hierarchy (code + HTTP status)
│  │  ├─ core/logging.py   # console + rotating file logs (rotation never crashes on a locked file)
│  │  ├─ core/security.py  # LocalOnlyGuard: Host/Origin checks, security headers, CSP
│  │  ├─ core/tls.py · core/lifecycle.py   # shared verified TLS context · shutdown signal for long-lived streams
│  │  ├─ doctor.py · maintenance.py · prefetch.py   # health check · backup/restore · one-time model download (python -m jarvis.<name>)
│  │  ├─ db/database.py    # SQLite connection + migrations
│  │  ├─ services/ollama.py# async Ollama service (status, chat, streaming, error mapping)
│  │  ├─ services/stt.py   # faster-whisper: decode, validate, transcribe in a worker thread
│  │  ├─ services/tts.py   # Piper: sentence-by-sentence synthesis in a worker thread, cancel-safe
│  │  ├─ services/speech_text.py  # Markdown -> speakable text (code blocks, URLs, lists)
│  │  ├─ services/wakeword.py     # wake word: streaming feature pipeline + detector on 3 ONNX models
│  │  └─ api/wake.py              # /api/wake/status and the /api/wake/ws WebSocket
│  └─ tests/ test_health.py · test_chat.py (mocked Ollama) · test_stt.py (mocked Whisper) · test_tts.py (mocked voice + real Piper) · test_wakeword.py (fake + real models) · test_database.py · test_memory.py · test_facts.py · test_timeparse.py · test_tasks.py · test_scheduler.py · test_commands.py · test_assistant_api.py · test_tools.py · test_agent_api.py · test_automation.py · test_automation_api.py · test_security.py · test_reliability.py · test_deploy.py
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
├─ scripts/ setup.ps1 · run-web.ps1 · run-desktop.ps1 · doctor.ps1 · backup.ps1 · restore.ps1 · install-shortcut.ps1 · _common.ps1
└─ data/                   # created at runtime (db, logs) – git-ignored
```

## Backup and recovery

Your data (memories, tasks, reminders, saved conversations, the automation log and the undo journal) is one SQLite file,
`data\jarvis.db`. Settings you changed in the UI live in the browser/desktop profile (`data\webview`), not in the database.

| Task | Command |
|---|---|
| Back up now (safe while JARVIS is running) | `scripts\backup.ps1` → `data\backups\manual\jarvis-backup-<time>.zip` |
| Also include the encrypted Google sign-in | `scripts\backup.ps1 -IncludeSecrets` (it is encrypted for *your* Windows account, so it only works there) |
| List backups | `scripts\restore.ps1` |
| Restore one (close JARVIS first) | `scripts\restore.ps1 -Archive data\backups\manual\jarvis-backup-….zip` |

- A backup is a consistent snapshot taken with SQLite's online-backup API, checked for corruption before it is saved (a damaged
  database is never “backed up”), and written under a temporary name so a half-written file can never look valid.
- **A restore can itself be undone**: the data being replaced is saved first (into `data\backups\manual`, or kept as
  `damaged-….db` if it was corrupt). A restore refuses to run while JARVIS is running, and refuses a backup that is damaged, not a
  JARVIS backup, or made by a *newer* JARVIS. Nothing is changed when it refuses.
- JARVIS also copies the database to `data\backups\` automatically **before every schema upgrade** (the newest
  `JARVIS_BACKUP_KEEP`, default 3, are kept). If the database ever fails its integrity check at start-up, JARVIS says so and does not overwrite
  it; restore a backup.
- Not backed up (they can be downloaded or recreated): the models, logs, and the automated browser's profile.
- To move JARVIS to another PC: install it there, copy a backup zip across, and restore it.

## Privacy and security

**Local-first.** Chat, speech recognition, voice, wake-word detection and memory all run on this computer. The only things that
can leave it, and only when you allow them: the one-time model downloads (weights only), an internet search (the search phrase
only: never memories or conversation history, secrets are refused, `JARVIS_WEB_SEARCH=off` forbids it), and Google
Calendar/Gmail if you connect them. No telemetry, no analytics, nothing is uploaded.

**The local API is protected even though it has no login.** A web page you visit could otherwise try to talk to
`http://127.0.0.1:8000` from your own browser (cross-site request forgery) or trick the browser into addressing it under another
name (DNS rebinding), and with action-capable chat that would be dangerous. So every request is checked:
- the `Host` must be `127.0.0.1`, `localhost` or `::1` (plus anything you list in `JARVIS_ALLOWED_HOSTS`);
- a state-changing request (POST, PUT, PATCH, DELETE) that a browser marks as coming from another site (its `Origin` isn't a JARVIS page, is `null`, or `Sec-Fetch-Site` says `cross-site`) is refused with 403; programs that send no `Origin` (scripts, curl) are not browsers on another site and are unaffected;
- responses carry a strict Content-Security-Policy, `X-Frame-Options: DENY`, `nosniff`, and no-referrer headers;
- the wake-word WebSocket gets the same Host check and has its own same-site `Origin` check.

**JARVIS refuses to be exposed to the network by accident.** It binds to `127.0.0.1`. If `JARVIS_HOST` is anything else,
start-up stops with a clear message unless you also set `JARVIS_ALLOW_REMOTE_ACCESS=true` (then anyone who can reach the port can use
JARVIS and everything it can do; computer control is switched off for non-local binds). Don't, unless you put it behind
something that authenticates.

**Sensitive actions always ask.** Every tool has a risk class (safe / sensitive / destructive); sensitive and destructive ones
(closing apps, moving/renaming/deleting files, submitting web forms, keyboard/mouse input, workflows, calendar writes) wait for
your explicit yes, shown with exactly what will happen, and the language model's output can never create an action: only your own
words are read as commands. Files are limited to the folders in `JARVIS_FILES_ROOTS`, deletes go to the Recycle Bin, nothing is overwritten,
the automated browser uses its own empty profile (never your passwords or cookies), keyboard/mouse control is off unless you enable
it, and the red **Stop** button / Esc / saying “stop” halts everything. Details are in [Computer control](#computer-control-and-automation-phase-9).

**Secrets.** No passwords are stored. The Google refresh token is encrypted with Windows DPAPI (tied to your account); client secrets
and tokens are never returned by the API, logged or put in a prompt. Logs contain timings and counts, never message content or audio.
`.env`, `data\`, models, databases, logs and backups are in `.gitignore` and are never committed.

**Other hardening:** HTTPS connections verify certificates against the Windows certificate store; Office files from untrusted
places are read with XML entity expansion refused; downloads of models must be HTTPS; a crashing request returns a plain JSON error
and is logged without its contents.

## Performance

Measured on the reference machine (i7-1165G7, 16 GB, CPU only), before → after the Phase 10 work where something changed:

| What | Result |
|---|---|
| Server start to ready | 3.25 s → **2.70 s** |
| Database access (a read) | 14.8 ms → **0.002 ms** (one connection kept per thread instead of reopening it every call) |
| Page load (UI visible) | ≈ 700 ms → **≈ 410–550 ms** |
| First hands-free transcription | 4.5 s → **1.0 s** (speech models are prepared when hands-free is switched on, only if already downloaded) |
| First spoken reply | 1.26 s → **0.43 s** |
| Chat speed (qwen2.5:1.5b, CPU) | ≈ 19 tokens/s. Different thread counts and context sizes were measured and none beat the defaults, so they were left alone |
| Idle | ≈ 90 MB RAM, ≈ 0.2 % CPU |
| Listening for “Hey Jarvis” | ≈ 1 % of the whole CPU |
| Speech model | `base.en`: a 5 s command transcribes in ≈ 0.9 s |
| Shutdown | ≈ 1.2 s, clean, even with the page connected |

Tips: `JARVIS_STT_MODEL=tiny.en` is ≈ 1.6× faster than `base.en`; turn off hands-free when you don't need it; turn on Windows
“Animation effects: off” to stop the orb animation entirely.

## Known limitations and testing status

This section is deliberately blunt: it separates what a computer verified from what a person has verified.

### Automated testing (done; repeat any time)

- **Backend test suite:** `cd backend; .\.venv\Scripts\python.exe -m pytest` → **825 passed, 4 skipped (about 3 minutes)**. It covers the API, database and
  migrations, memory, tasks and reminders, tools, the agent and its confirmations, file/app/browser automation (including real
  Edge and a real Calculator), security, shutdown and failure handling, backup/restore and the health check, and real Piper /
  wake-word models. The skipped tests are opt-in because they touch the real world: real keyboard and mouse input
  (`JARVIS_TEST_DESKTOP=1`), a real notification (`JARVIS_TEST_REAL_TOAST=1`), the live internet (`JARVIS_TEST_LIVE_WEB=1`) and a
  Wikipedia contact (`JARVIS_TEST_WEB_CONTACT`).
- **Browser end-to-end runs** (a scripted real Microsoft Edge against a real backend, the real Ollama model and real Windows
  features; scripts are not part of the repository): chat, voice states and error recovery **10/10**, hands-free wake word **17/17**,
  memory/tasks/reminders **20/20** (including a real backend restart), tools and a real DuckDuckGo search **14/14**, computer
  control and emergency Stop **17/17**. These used a **simulated microphone** (audio played from files).
- **Desktop app:** launched through `scripts\run-desktop.ps1` (no console); the native window titled “JARVIS” opened, the backend
  came up, and closing the window ended every process. Hands-free and speech inside the desktop window were checked in an
  earlier phase with a simulated microphone.
- **Install:** `scripts\setup.ps1` was run for real both on this working copy (re-run) and on a fresh copy without `.venv`,
  `node_modules` or `data` (then the model download with the prefetch tool). *Pip's download cache was warm, so the time a first
  install takes on a slow connection was not measured.*

### Not verified by a human (no manual testing has been done)

No person has sat at the machine and used JARVIS. That means these are **untested**:

- **Speaking to it with a real microphone** (your voice, accent, room noise) and how the voices *sound* through real speakers. The wake-word
  results are from synthetic speech; real-world accuracy will be lower. “Jarvis” alone and “Hey Travis” can trigger it.
- That the **Windows notification is actually seen** (the test confirms the call succeeded; Focus Assist can hide toasts).
- **Google Calendar / Gmail against a real Google account**: only tested against mocked Google endpoints.
- **Keyboard and mouse control** in real applications (the opt-in real-input test was not run in this phase).
- **Windows 10**, **8 GB RAM machines**, other CPUs, models other than `qwen2.5:1.5b` / `base.en` / `en_GB-alan-medium`.
- Very long sessions (days). A few minutes' soak was measured; no memory growth was seen.
- The **Wikipedia** search provider (needs your own contact; skipped) and the **SearXNG** provider.

### Limitations by design

- Windows only. Not designed for several users or for network access (it has no login: see [Privacy and security](#privacy-and-security)).
- The chat model is small (1.5 B parameters) so it is fast on a CPU but makes mistakes; commands, tools, memory and confirmations are
  handled by code, not by the model, for that reason. The model's output never becomes an action.
- Internet search uses result snippets, not full pages, and depends on DuckDuckGo's page layout (a change there can break it until updated).
- Google is read-only for mail; no sending, no editing or deleting of calendar events.
- Not implemented: reading PDFs, screenshots, shutdown/restart, changing Windows settings, controlling programs that run as administrator.
- Only one JARVIS window listens for the wake word at a time. Hands-free is always off when JARVIS starts.
- Piper (the voice engine) is GPL-3.0 and the pre-trained wake-word models are CC BY-NC-SA 4.0 (non-commercial): fine for personal use, see above before distributing.

## Troubleshooting

- **First, run `scripts\doctor.ps1`**: it checks everything below that can be checked and prints the fix for each problem.
- **The desktop app doesn't appear**: run `scripts\run-desktop.ps1 -Console` to see the error, or read `data\logs\desktop-console.log`. If it can't start it shows a message box.
- **“Forbidden host” / 403 in the browser or from a script**: JARVIS only answers requests addressed to `127.0.0.1`, `localhost` or `::1` and refuses requests from other websites. Use `http://127.0.0.1:8000`, or add the name to `JARVIS_ALLOWED_HOSTS` (e.g. `["jarvis.local"]`).
- **JARVIS stops at start-up complaining about `JARVIS_HOST`**: it won't listen beyond this computer unless `JARVIS_ALLOW_REMOTE_ACCESS=true` (see Privacy and security).
- **“The database failed its integrity check” at start-up**: JARVIS won't overwrite it. Run `scripts\restore.ps1` to list backups and restore one (see Backup and recovery).
- **PowerShell says scripts are disabled**: `powershell -ExecutionPolicy Bypass -File scripts\setup.ps1 -Desktop -Models`.
- **Voice downloads fail or you're offline**: run `scripts\setup.ps1 -Models` once while online; the health check's “Offline readiness” line confirms when nothing more is needed.
- **“Keyboard and mouse control is off”**: it is off by default. Set `JARVIS_AUTOMATION_DESKTOP=true` and restart if you want “type …”, “press …” and “click at …”.
- **JARVIS asked “which one?”**: several apps or files matched; say the number (or press its button).
- **“I can't see its window yet”** after opening an app: it was started, but no new window appeared within 6 seconds (it may still be loading, or be a background app).
- **The automated browser won't open a page**: localhost/private addresses are blocked unless `JARVIS_AUTOMATION_ALLOW_LOCAL_URLS=true`; sites needing a sign-in need you to sign in inside that window; CAPTCHA pages are left to you.
- **Memory use jumps ~800 MB**: that is the automated browser; say “close the browser” (it also closes itself after 10 idle minutes).
- **Something was moved wrongly**: say “undo that” (it puts back what the last organize/move changed). Deleted files are in the Recycle Bin.

- **JARVIS asks before searching the web**: that is the default (`ask`). Say “search the web for …” to go straight ahead, or set Settings → Internet search → *Search by itself when needed*.
- **“I couldn't reach any internet search provider”**: you may be offline, or DuckDuckGo changed its page (the parser reads its plain-HTML results). Try `JARVIS_WEB_PROVIDERS=["searxng"]` with your own SearXNG, and check `GET /api/tools`.
- **Wikipedia is skipped**: it needs your own contact in `JARVIS_WEB_CONTACT` (Wikimedia blocks anonymous clients).
- **Web answers feel thin**: JARVIS summarises search *snippets* with a small local model; open the source links for details.
- **“Google isn't set up / isn't connected yet”**: see the Google section above; Settings → Connections shows which step is missing.
- **File search finds nothing**: it only looks in `JARVIS_FILES_ROOTS` (default Documents, Desktop, Downloads), by file *name*, and skips `node_modules`, `.git`, `AppData` and hidden folders.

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
