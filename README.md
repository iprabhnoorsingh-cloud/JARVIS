# J.A.R.V.I.S — Cross-Platform Voice Assistant (macOS & Windows), 3D Knowledge Galaxy & Creator Studio

A privacy-first AI desktop assistant for **macOS** and **Windows 10 / 11** combining an interactive **3D Knowledge Galaxy** (`Three.js` + `3d-force-graph`), voice & hands-free control, **multi-provider Cloud APIs + local Ollama + Colab Cloud GPU**, **Email / Calendar / Reminders / WhatsApp Desktop** automation, a **4-tier safety policy engine with Recycle Bin / Trash undo ledger**, **persistent bi-temporal memory**, a **citation-grounded PDF/Syllabus Study Workspace**, and a **Zero-Video-Token Remotion YouTube Shorts & Reels Studio**.

---

## Full macOS & Windows 10 / 11 Parity

| Capability | macOS | Windows 10 / 11 |
|---|---|---|
| **Desktop App Launcher** | Native `/Applications/JARVIS.app` (Spotlight / Launchpad / Dock) | 1-click `setup_windows.bat` → **Desktop & Start Menu `JARVIS`** shortcut (`JARVIS.ico` + frameless Chrome/Edge `--app` window via silent `pythonw.exe`) |
| **AI Brains & Memory** | Gemini, Claude, OpenAI, Groq, Grok, DeepSeek, OpenRouter, Custom, Colab GPU, Local Ollama + SQLite Persistent Chat History | **Identical** — all 8 Cloud API providers, Colab GPU, Windows Ollama + SQLite Persistent Chat History |
| **3D Knowledge Galaxy & Study PDFs** | Interactive WebGL Galaxy, `/remember`, FTS5 PDF/Markdown/BibTeX RAG, Socratic Quizzing, Anki CSV export | **Identical** |
| **Reminders & Calendar** | Native EventKit (`<50 ms`) + JXA Apple Reminders/Calendar | Built-in SQLite Reminders & Calendar (`jarvis_state.db`) + Windows Toast notifications + optional Outlook Classic COM sync |
| **Email (24h Briefing, Search, Drafts, Commitments, Writing Style)** | Read-only Apple Mail SQLite + AppleScript + optional IMAP | **Built-in IMAP Connector** (Gmail App Password, Outlook/Hotmail, iCloud, Yahoo, Custom in the HUD) + Outlook Classic COM + `mailto:` |
| **WhatsApp Messages, Calls & Briefings** | `whatsapp://` + macOS Accessibility + Read-Only SQLite Contacts | `whatsapp://` + PowerShell UI Automation (`SendKeys` / Voice Call / Sidebar) + Windows WhatsApp SQLite & `.csv`/`.vcf` Contacts |
| **Safety Policy & "Undo That"** | 4-Tier Policy Engine + Taint Wall + macOS Finder Trash | 4-Tier Policy Engine + Taint Wall + native **Windows Recycle Bin** (`SHFileOperationW`) |
| **Everyday Computer Pilot & Music** | New Chrome/browser tabs, Spotify / Apple Music / YouTube / YouTube Music playback with saved default + per-command override, Volume/Dark Mode/Screenshots (+ Undo), Timers, Clipboard, Safe Files, **Screen Vision** (`"what's on my screen?"`), & **Universal Tool-Calling for ALL AI Brains** | **Identical** — Chrome/Edge tabs, Win32 media keys & volume, Windows Light/Dark theme, Pillow/PowerShell screenshots (+ Recycle Bin Undo), Timers, Clipboard, Safe Files, **Screen Vision**, & Universal Tool-Calling |
| **Live Web Search, Weather & News** | Keyless Open-Meteo, Google News RSS, DDGS failover, `open` browser | **Identical** (`os.startfile` native browser launch) |
| **YouTube Shorts & Reels Studio** | Remotion React/TS + free `edge-tts` Neural TTS (offline `say` fallback) + YouTube API v3 | Remotion React/TS (`npx.cmd`) + free `edge-tts` Neural TTS (offline **Windows SAPI** fallback) + YouTube API v3 |

---

## Quick Start — Windows 10 / 11 (1-Click Setup)

### Prerequisites (Windows)
- **Windows 10 or 11**
- **Python 3.10+** — install from [python.org](https://www.python.org/downloads/) (check **"Add python.exe to PATH"**) or run:
  ```powershell
  winget install Python.Python.3.12
  ```
- **Google Chrome** or **Microsoft Edge** (already pre-installed on Windows 10/11 — used for the frameless desktop app window & voice mic)
- *(Optional, for offline local LLM)* **Ollama for Windows**: [ollama.com/download](https://ollama.com/download)
- *(Optional, for Remotion Shorts Studio)* **Node.js LTS & `ffmpeg`**:
  ```powershell
  winget install OpenJS.NodeJS.LTS Gyan.FFmpeg
  ```

### Step-by-Step on Windows

#### Option A — 1-Click Installer (Recommended)
1. **Clone or download the repo:**
   ```powershell
   git clone https://github.com/iprabhnoorsingh-cloud/JARVIS.git
   cd JARVIS
   ```
2. **Run `setup_windows.bat`:**
   Double-click **`setup_windows.bat`** (or run `.\setup_windows.bat` in PowerShell / Command Prompt).
   - *If Windows SmartScreen shows a warning on `.bat` files, click **More info → Run anyway** (or use Option B below).*
   - Creates `.venv` and installs `requirements.txt` (macOS-only `pyobjc` packages are skipped automatically).
   - Copies safe starter templates (`config.json`, `contacts.json`, `aliases.json`, `profile.md`).
   - Builds the 3D Knowledge Galaxy (`build.py`).
   - Installs `remotion_studio` packages automatically if Node.js is present.
   - Creates **Desktop** and **Start Menu** **`JARVIS`** shortcuts with the glowing `JARVIS.ico` icon.

#### Option B — Manual PowerShell Setup
```powershell
git clone https://github.com/iprabhnoorsingh-cloud/JARVIS.git
cd JARVIS

py -3 -m venv .venv
.venv\Scripts\python.exe -m pip install --upgrade pip
.venv\Scripts\python.exe -m pip install -r requirements.txt

copy config.example.json config.json
copy contacts.example.json contacts.json
copy aliases.example.json aliases.json
copy profile.example.md profile.md

.venv\Scripts\python.exe build.py
.venv\Scripts\python.exe scripts\create_windows_shortcut.py
```

#### Launching & Windows-Specific Extra Steps
1. **Launch JARVIS anytime:**
   Press the **Windows Key**, type **`JARVIS`**, and hit **Enter** (or double-click the Desktop icon / `JARVIS.bat`). No black console window opens — `.venv\Scripts\pythonw.exe` starts `server.py` silently in the background and opens Chrome/Edge in frameless desktop app mode. *(Press `Ctrl+R` inside the window to reload the HUD; logs are saved at `%LOCALAPPDATA%\JARVIS\server.log`.)*
2. **Connect your AI Brain (required if not using local Ollama):**
   - Click **`GPU: LOCAL`** in the top-right bar → under **Cloud API Key**, pick **Google Gemini (AI Studio)** (free tier, no card) or **Groq** / **Claude** / **OpenAI**, paste your key, and click **Connect API**.
3. **Connect Email on Windows (different from macOS):**
   - On macOS, Apple Mail works automatically. On Windows, click **`GPU: LOCAL`** → scroll to **Email Inbox Connector** → select **Gmail (App Password)** or **Outlook** → enter your email & 16-character App Password → click **Connect Inbox**. *(Classic Outlook Desktop users also get automatic COM fallback; `mailto:` drafts always work.)*
4. **WhatsApp Desktop on Windows:**
   - Install **WhatsApp** from the **Microsoft Store** and sign in once so the `whatsapp://` protocol handler and PowerShell UI Automation can auto-send, place voice calls, and read chat briefings. *(Without the Desktop app, JARVIS falls back to WhatsApp Web in your browser.)*
5. **Import Your Contacts on Windows:**
   - Export your contacts from [contacts.google.com](https://contacts.google.com) (**Export → Google CSV** or **vCard**) or Outlook, then run:
     ```powershell
     .venv\Scripts\python.exe sync_contacts.py path\to\contacts.csv --merge
     ```
   - Or sync from Windows Outlook Contacts + WhatsApp Desktop directly: `.venv\Scripts\python.exe sync_contacts.py --all`
6. **Stopping Background Server (Windows):**
   - Run `taskkill /IM pythonw.exe /F` in Command Prompt/PowerShell if you ever want to stop the silent background server manually.

---

## Quick Start — macOS

### Prerequisites (macOS)
- **macOS 13+** (Apple Silicon recommended), **Python 3.9+**, **Homebrew**, **Google Chrome**
- *(Optional, for local offline LLM)* **Ollama**: [ollama.com/download](https://ollama.com/download)
- *(Optional, for Remotion Shorts Studio)*:
  ```bash
  brew install node ffmpeg
  ```

### Step-by-Step on macOS
```bash
git clone https://github.com/iprabhnoorsingh-cloud/JARVIS.git
cd JARVIS

python3 -m venv .venv
.venv/bin/pip install --upgrade pip
.venv/bin/pip install -r requirements.txt

cp config.example.json config.json
cp contacts.example.json contacts.json
cp aliases.example.json aliases.json
cp profile.example.md profile.md

.venv/bin/python build.py
```

*(Optional — Remotion Shorts Studio)*:
```bash
cd remotion_studio && npm install && cd ..
```

**Build & Install Native `/Applications/JARVIS.app` (Recommended):**
```bash
.venv/bin/python scripts/build_jarvis_app.py
```
Then open **JARVIS** from Spotlight (`Cmd+Space` → `JARVIS`), Launchpad, or `/Applications`.

*(Or run directly from Terminal: `OLLAMA_MAX_LOADED_MODELS=1 .venv/bin/python server.py` and open `http://127.0.0.1:4700/` in Chrome.)*

---

## Configuring Your AI Model (Cloud API, Local Ollama, or Colab Cloud GPU)

All brains live in local gitignored `config.json` (reloaded live — no restart needed).

### Option 1: 1-Click Cloud API Keys (Recommended — Free & Paid Options)
Click **`GPU: LOCAL`** in the top-right bar of JARVIS, choose any provider, paste your key, and click **Connect API**. Your key stays strictly in local `config.json` (HTTP 403 blocked), chat history & learned facts persist across restarts in SQLite (`jarvis_state.db`), and JARVIS automatically falls back to local Ollama if you go offline.

| Provider | Where to Get a Key | Default Model | Notes |
|---|---|---|---|
| **Google Gemini (AI Studio)** | [aistudio.google.com/apikey](https://aistudio.google.com/apikey) | `gemini-4-hydrogen` | Free daily tier (no card) + native Interactions `v1` API, 1M context |
| **Groq** | [console.groq.com/keys](https://console.groq.com/keys) | `openai/gpt-oss-120b` | Free tier (no card), ultra-fast `<0.5s` voice latency |
| **Anthropic Claude** | [console.anthropic.com](https://console.anthropic.com/) | `claude-sonnet-4-5` | Native Anthropic SDK (`claude-sonnet-4-5`, `claude-opus-4-6`, `claude-haiku-4-5`) |
| **OpenAI (ChatGPT)** | [platform.openai.com/api-keys](https://platform.openai.com/api-keys) | `gpt-4.1-mini` | Supports `gpt-4.1`, `gpt-4.1-mini`, `gpt-4o`, `o4-mini` |
| **xAI Grok** | [console.x.ai](https://console.x.ai/) | `grok-3-mini` | Supports `grok-3-mini`, `grok-3` |
| **DeepSeek** | [platform.deepseek.com](https://platform.deepseek.com/) | `deepseek-chat` | Supports `deepseek-chat`, `deepseek-reasoner` |
| **OpenRouter** | [openrouter.ai/keys](https://openrouter.ai/keys) | `openrouter/auto` | Single key for 200+ models including `:free` open models |
| **Custom** | Any OpenAI-compatible URL | Any model ID | Works with Together, Fireworks, Mistral, LM Studio, or vLLM |

### Option 2: 100% Local Offline LLM via Ollama (macOS & Windows)
1. Install [Ollama](https://ollama.com/download) and pull a model:
   ```bash
   ollama pull qwen3.5:9b
   # or lightweight fallback:
   ollama pull dolphin3:8b
   ```
2. Keep `"boot_brain": "normal"` in `config.json` (or click **Use Local Model** inside the HUD).

### Option 3: Google Colab Cloud GPU (`gemma4:26b` / `gemma4:31b`)
1. Upload `scripts/jarvis_colab_gpu.ipynb` to [colab.research.google.com](https://colab.research.google.com/).
2. Select **Runtime → Change runtime type → T4** (`gemma4:12b`) or **L4** (`gemma4:26b`) with **Standard RAM**, then click **Run all**.
3. Copy the single `jarvis-gpu://https://...|token|model` line from Cell 3, open **`GPU: LOCAL`** in JARVIS, paste, and click **Connect Cloud GPU**.

---

## Connecting Email Inbox (Windows & macOS)

- **macOS (Apple Mail):** Works automatically via strictly read-only SQLite (`Envelope Index`) + AppleScript fallback.
- **Windows & macOS Gmail / Outlook / iCloud (IMAP):**
  1. For Gmail, create a 16-character **App Password** at [myaccount.google.com/apppasswords](https://myaccount.google.com/apppasswords) *(requires 2-Step Verification enabled)*.
  2. Open **`GPU: LOCAL`** in JARVIS → scroll to **Email Inbox Connector** → select **Gmail (App Password)** (or **Outlook / iCloud / Custom**) → enter your email and App Password → click **Connect Inbox**.
  3. Supports 24-hour priority triage briefings, compound-name inbox search (`"Code Astra"` ↔ `"CodeAstra"`), `"read it"` follow-ups, Sent-mail Writing Style learning, Bilateral Commitments tracking, and safe Drafts saving (never auto-sent).

---

## Adding & Syncing Contacts (WhatsApp, Mail & Calls)

JARVIS reads contacts strictly from your local, gitignored `contacts.json` (plus optional nicknames in `aliases.json`).

- **Windows & macOS — Import Google Contacts or Outlook `.csv` / `.vcf`:**
  1. Export from [contacts.google.com](https://contacts.google.com) (**Export → Google CSV** or **vCard**) or Outlook.
  2. Run:
     ```bash
     # macOS
     .venv/bin/python sync_contacts.py path/to/contacts.csv --merge
     # Windows
     .venv\Scripts\python.exe sync_contacts.py path\to\contacts.csv --merge
     ```
- **macOS Contacts + WhatsApp Desktop SQLite (Read-Only):**
  ```bash
  .venv/bin/python sync_contacts.py --all
  ```
- **Windows Outlook Contacts + WhatsApp Desktop (Read-Only):**
  ```powershell
  .venv\Scripts\python.exe sync_contacts.py --all
  ```
- **Nicknames (`aliases.json`):** Map `"mom": "Full Name"` and re-run `sync_contacts.py`.

---

## YouTube Shorts & Reels Studio (Optional, $0 Video Tokens)

1. Once `ffmpeg` and `remotion_studio` (`npm install`) are installed, open **`STUDIO`** in the HUD or say:
   - *"Brainstorm 5 YouTube Shorts ideas about local AI"*
   - *"Write a reel script about how I automated my workflow"*
   - *"Render reel 1"* — renders 1080×1920 MP4 locally via React + Remotion + free `edge-tts` Neural TTS with word-synced kinetic captions.
2. **Optional YouTube Data API v3 Upload:** Create a free Desktop OAuth Client ID at [console.cloud.google.com](https://console.cloud.google.com/), save it as `youtube_client_secret.json` in the repo root, and click **`STUDIO` → `Connect YouTube`**. All uploads require Tier 3 explicit confirmation.

---

## Quick Voice Commands Reference

| Category | Example Commands |
|---|---|
| **Browser, Music & Media** | *"Open a new Chrome tab and search Python decorators"* · *"Open GitHub"* · *"Play Starboy"* (uses your saved default) · *"Play Blinding Lights from YouTube"* (one-off override) · *"Change my music app from Spotify to Apple Music"* · *"Pause music"* / *"Next track"* |
| **Computer Pilot & Screen Vision** | *"Open VS Code"* · *"Close Spotify"* (Tier 3 confirm) · *"Set volume to 40%"* · *"Toggle dark mode"* · *"Take a screenshot"* · *"Undo that"* · *"Start a 25 minute timer"* · *"Battery and CPU status"* · *"Summarize my clipboard"* · *"What's on my screen?"* · *"Open VS Code, play lo-fi beats on YouTube, set volume to 35%, and start a 25 minute timer"* (works with Gemini, Claude, ChatGPT, Groq, Colab & Ollama!) |
| **WhatsApp & Calls** | *"Send a text to Alex telling him I'll be late"* · *"Message Mom saying I reached safely"* · *"Call Alex on WhatsApp"* · *"Check my WhatsApp"* · *"Summarize my WhatsApp groups"* |
| **Email** | *"What are the important mails I received in the past 24 hours?"* · *"Check my email if I received anything from CodeAstra"* · *"Read the first email"* · *"Send an email to Alex saying..."* |
| **Briefings & Commitments** | *"Give me my morning briefing"* · *"Prep me for my next meeting"* · *"What am I waiting on?"* · *"Check my commitments"* · *"Draft a follow-up for commitment 1"* |
| **Reminders, Calendar & Undo** | *"Remind me at 6 AM to study"* · *"Schedule a meeting tomorrow at 3 PM"* · *"Undo that"* |
| **Memory & Study PDFs** | *"Remember that my Wi-Fi router resets every Sunday"* · *"Reindex my study docs"* · *"In my study docs, explain thrashing"* · *"Quiz me on virtual memory"* · *"Extract deadlines from syllabus.pdf"* |
| **Live Web Search** | *"What's the weather in Bangalore?"* · *"Search Google for latest news on..."* · *"Open Google for Python docs"* |
| **Creator Studio** | *"Write a reel script about..."* · *"Render reel 1"* · *"Upload reel 1 to YouTube as draft"* · *"YouTube analytics"* |
| **Diagnostics & Brain** | *"Run diagnostics"* · *"Cloud GPU status"* · *"Switch back to local model"* |

---

## Verification & Testing

Run the full automated unit test suite (macOS & Windows parity tests, all network/OS calls mocked):
```bash
# macOS
.venv/bin/python test_jarvis.py
# Windows
.venv\Scripts\python.exe test_jarvis.py
```

Run live server preflight checks (with `server.py` running on `127.0.0.1:4700`):
```bash
python preflight.py
```

---

## Security & Privacy Model

- **Localhost only**: `server.py` binds strictly to `127.0.0.1:4700` and serves static assets only from `viewer/`.
- **Hard HTTP 403 blocklist**: `config.json`, `contacts.json`, `aliases.json`, `style_profiles.json`, `profile.md`, `facts.md`, `jarvis_state.db`, `youtube_client_secret.json`, and `youtube_token.json` are blocked from static serving and excluded via `.gitignore`.
- **External Policy Engine**: External sends (WhatsApp, Email, YouTube uploads) are Tier 3 hard-stopped behind explicit raw-parameter confirmation and a 120-second auto-deny timeout; untrusted email/web snippets activate the Taint Wall to block prompt-injected inline sends.
