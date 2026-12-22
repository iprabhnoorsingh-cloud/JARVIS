# J.A.R.V.I.S — Local macOS Voice Assistant, 3D Knowledge Galaxy & Creator Studio

A privacy-first, macOS-native AI desktop assistant combining an interactive **3D Knowledge Galaxy** (`Three.js` + `3d-force-graph`), voice & hands-free control, deep Apple ecosystem integration (**Mail**, **Calendar**, **Reminders**, **Contacts**, **WhatsApp Desktop**), a **4-tier safety policy engine with undo ledger**, **bi-temporal memory**, a **citation-grounded PDF/Syllabus Study Workspace**, **Google Colab Cloud GPU bridging**, and a **Zero-Video-Token Remotion YouTube Shorts & Reels Studio**.

---

## Key Features

- **Native macOS Desktop App (`/Applications/JARVIS.app`)**: Launches from Launchpad, Spotlight, or Dock with a Menu Bar controller, auto-starts Ollama and `server.py`, and opens a dedicated frameless desktop HUD preserving full Web Speech API voice + 60fps WebGL.
- **Flexible Brain Architecture** (zero lock-in — switch live in the HUD with automatic local Ollama fallback):
  - **1-Click Cloud API Key Connector**: Connect **Google Gemini (AI Studio)**, **Anthropic Claude**, **OpenAI (ChatGPT)**, **Groq (Free Ultra-Fast)**, **xAI Grok**, **DeepSeek**, **OpenRouter (`:free` models)**, or any custom OpenAI-compatible endpoint directly from the **`GPU / API`** panel (or `config.json`)
  - **100% Local LLM** via [Ollama](https://ollama.com/) (`qwen3.5:9b`, `dolphin3:8b`, `gemma4:12b`, etc.)
  - **Google Colab Cloud GPU Bridge** (`scripts/jarvis_colab_gpu.ipynb`) — run `gemma4:26b` (L4) or `gemma4:31b` (A100) over a Bearer-token-protected Cloudflare tunnel with **automatic local fallback** and a 20-minute idle auto-unassign guard
- **Apple Ecosystem & Messaging**:
  - Strictly read-only **Apple Mail** SQLite engine (`mail_store.py`) with AppleScript fallback for 24-hour priority email briefings and compound-name inbox search
  - Native **EventKit** (`eventkit_bridge.py`) + JXA fallback for Apple Calendar & Reminders
  - **WhatsApp Desktop** voice messaging, instant calls, sidebar chat briefings, and group chat compression
  - **Voice-Matched Style Profiles** (`style_profile.py`) learned from your sent messages + deterministic anti-cliché linter
- **4-Tier External Policy Engine, Taint Wall & Undo Ledger (`policy.py`)**:
  - **Tier 1 (Autopilot)**: Read/search operations (notes RAG, live weather/news/Google search, briefings)
  - **Tier 2 (Act + Undo)**: Local reversible writes (`/remember`, Reminders, Calendar) logged in SQLite `undo_ledger` — say *"undo that"* to reverse
  - **Tier 3 (Hard-Stop Approval + Taint Wall)**: External sends (WhatsApp, Apple Mail, YouTube uploads) display raw structured parameters with a 120s auto-deny timeout and block chained sends after reading untrusted external text
  - **Tier 4 (Prohibited)**: Hard-blocks destructive shell commands, SSH/Keychain exfiltration, and payment actions
- **Briefings, Commitments & Bi-Temporal Memory**:
  - Morning & pre-meeting briefings (`briefings.py`) with deterministic **Checked / Not Checked** source reporting
  - Bilateral **Waiting-On & Commitment Tracker** (`commitments.py`) tracking `owe_them` and `waiting_on_them`
  - 3-Layer **Bi-Temporal Knowledge Graph + Persistent Chat History** (`memory_graph.py`): editable `profile.md`, supersede-never-overwrite `memory_facts`, Markdown mirror, persistent SQLite `chat_history` across app restarts (with automatic personal-fact extraction from everyday conversations), and HUD Memory Inspector
- **Local Citation-Grounded Study Workspace (`study_rag.py`)**:
  - Indexes `.pdf`, `.md` (Obsidian), and `.bib` (Zotero) into SQLite FTS5 for cited Q&A (`[file.pdf, p. N]`), Socratic active-recall quizzing, Anki CSV export, and verified syllabus deadline extraction
- **Zero-Video-Token YouTube Shorts & Reels Studio (`creator_studio.py` + `remotion_studio/`)**:
  - Generates hooks, timed scenes, SEO captions, and `.srt` subtitles
  - Renders 1080×1920 MP4 Shorts **100% locally via React + Remotion + free Neural TTS (`edge-tts`)** with word-by-word synced kinetic captions (\$0 video tokens), or center-crops raw clips with `ffmpeg`
  - Free **YouTube Data API v3** OAuth integration for channel analytics and Tier 3 confirmation-gated draft uploads

---

## Prerequisites (macOS)

- **macOS 13+** (Apple Silicon recommended)
- **Python 3.9+** (`python3`)
- **Homebrew** (`/opt/homebrew/bin/brew`)
- **Google Chrome** (for frameless app-mode voice HUD & Remotion rendering)
- **Ollama** (for local offline LLM): [ollama.com/download](https://ollama.com/download)
- **Node.js 20+ & `ffmpeg`** (for the Remotion Shorts/Reels Studio):
  ```bash
  brew install node ffmpeg
  ```

---

## Step-by-Step Setup

### 1. Clone the Repository
```bash
git clone https://github.com/iprabhnoorsingh-cloud/JARVIS.git
cd JARVIS
```

### 2. Create the Python Virtual Environment & Install Dependencies
```bash
python3 -m venv .venv
.venv/bin/pip install --upgrade pip
.venv/bin/pip install -r requirements.txt
```

### 3. Create Your Local Private Config Files
Copy the safe example templates (all real config/contact/DB files are `.gitignore`d and strictly HTTP 403 blocked from the browser):
```bash
cp config.example.json config.json
cp contacts.example.json contacts.json
cp aliases.example.json aliases.json
cp profile.example.md profile.md
```
Edit `profile.md` with your name, city, and preferences (<800 tokens).

### 4. Build the 3D Knowledge Galaxy Index
```bash
.venv/bin/python build.py
```
*(Re-run `build.py` anytime you replace or add Markdown notes inside `./notes/`.)*

### 5. Install the Remotion Code-to-Video Studio (Optional — for YouTube Shorts/Reels)
```bash
cd remotion_studio
npm install
cd ..
```

### 6. Launch JARVIS (Either CLI or Native `/Applications/JARVIS.app`)

**Option A — Build & Install the Native macOS App (Recommended):**
```bash
.venv/bin/python scripts/build_jarvis_app.py
```
This compiles `app/JarvisLauncher.swift`, generates a 1024×1024 `AppIcon.icns`, codesigns `/Applications/JARVIS.app`, and registers it with Spotlight & Launchpad. Open **JARVIS** from Launchpad, Spotlight (`Cmd+Space` → `JARVIS`), or `/Applications`.

**Option B — Run Directly from Terminal:**
```bash
OLLAMA_MAX_LOADED_MODELS=1 .venv/bin/python server.py
```
Then open `http://127.0.0.1:4700/` in Google Chrome and allow Microphone access once.

---

## Configuring Your AI Model (Local LLM, Colab Cloud GPU, or API Key)

All brains live in `config.json` (reloaded dynamically — no restart needed after editing).

### Option 1: Local LLM via Ollama (100% Free & Offline)
1. Install [Ollama](https://ollama.com/download) and pull a model that fits your Mac's RAM:
   - **16 GB RAM (Recommended):**
     ```bash
     ollama pull qwen3.5:9b
     # or lightweight fallback:
     ollama pull dolphin3:8b
     ```
   - **24–32+ GB RAM:** `ollama pull gemma4:12b` or `ollama pull qwen3:14b`
2. Start Ollama with 16 GB RAM discipline:
   ```bash
   OLLAMA_MAX_LOADED_MODELS=1 ollama serve
   ```
3. In `config.json`, make sure `"boot_brain": "normal"` and `"preferred_models"` lists your pulled model first:
   ```json
   "normal": {
     "provider": "openai",
     "base_url": "http://localhost:11434/v1",
     "model": "qwen3.5:9b",
     "preferred_models": ["qwen3.5:9b", "dolphin3:8b"],
     "fallback_model": "dolphin3:8b",
     "api_key": "ollama",
     "extra_body": { "max_tokens": 250 }
   }
   ```

### Option 2: Google Colab Cloud GPU (`gemma4:26b` / `gemma4:31b`)
Run a much larger open-weight model on a Google Colab **L4 (24 GB)**, **T4 (16 GB)**, or **A100 (40–80 GB)** GPU with zero setup friction and automatic local fallback when Colab disconnects:

1. Go to [colab.research.google.com](https://colab.research.google.com/) → **File → Upload notebook** → upload `scripts/jarvis_colab_gpu.ipynb`.
2. Click **Runtime → Change runtime type** → choose **L4 GPU** (`gemma4:26b`, ~42–65 hrs per 200 units) or **T4 GPU** (`gemma4:12b`, ~125–165 hrs per 200 units) with **Standard RAM**.
3. Click **Runtime → Run all** (~1–2 minutes). Cell 3 starts a Bearer-token-protected proxy + free Cloudflare Quick Tunnel and prints a single connection string:
   ```text
   jarvis-gpu://https://<random>.trycloudflare.com|jarvis-colab-<token>|gemma4:26b
   ```
4. In `JARVIS.app`, click **`GPU: LOCAL`** in the top-right corner, paste that entire `jarvis-gpu://...` line, and click **Connect Cloud GPU**.
   - The badge turns green (`GPU: gemma4:26b`) immediately with no restart.
   - Cell 3 automatically calls `runtime.unassign()` after **20 idle minutes** to protect your monthly Compute Units.
   - Whenever Colab shuts down, JARVIS seamlessly falls back to your local Ollama brain (`normal`).

### Option 3: Cloud API Keys (Gemini, Claude, ChatGPT, Groq, Grok, DeepSeek, OpenRouter, Custom)
**Easiest way (zero JSON editing):** Click **`GPU: LOCAL`** in the top-right bar of `JARVIS.app`, pick your provider from the **Cloud API Key** dropdown, select or enter a model, paste your API key, and click **Connect API**. JARVIS verifies the key live, saves it exclusively into your local gitignored `config.json` (HTTP 403 blocked), enables persistent local SQLite chat memory across restarts, and automatically falls back to your local Ollama brain (`normal`) if you ever go offline or hit a rate limit.

Supported built-in providers:

| Provider | Where to Get a Key | Default Model | Notes |
|---|---|---|---|
| **Google Gemini (AI Studio)** | [aistudio.google.com/apikey](https://aistudio.google.com/apikey) | `gemini-4-hydrogen` | Free tier (no card) + \$10/mo credits with Google AI Pro; native Interactions `v1` API (`store: false`), 1M context |
| **Anthropic Claude** | [console.anthropic.com](https://console.anthropic.com/) | `claude-sonnet-4-5` | Native Anthropic SDK (`claude-sonnet-4-5`, `claude-opus-4-6`, `claude-haiku-4-5`) |
| **OpenAI (ChatGPT)** | [platform.openai.com/api-keys](https://platform.openai.com/api-keys) | `gpt-4.1-mini` | Supports `gpt-4.1`, `gpt-4.1-mini`, `gpt-4o`, `o4-mini` |
| **Groq** | [console.groq.com/keys](https://console.groq.com/keys) | `openai/gpt-oss-120b` | 100% free tier (no card), ultra-fast <0.5s voice latency |
| **xAI Grok** | [console.x.ai](https://console.x.ai/) | `grok-3-mini` | Supports `grok-3-mini`, `grok-3` |
| **DeepSeek** | [platform.deepseek.com](https://platform.deepseek.com/) | `deepseek-chat` | Supports `deepseek-chat`, `deepseek-reasoner` |
| **OpenRouter** | [openrouter.ai/keys](https://openrouter.ai/keys) | `openrouter/auto` | Single key for 200+ models including `:free` open models |
| **Custom** | Any OpenAI-compatible URL | Any model ID | Works with Together, Fireworks, Mistral, Perplexity, LM Studio, or vLLM |

Or configure any provider manually in `config.json` using the templates in `config.example.json`.

---

## Adding & Syncing Contacts (WhatsApp, Mail & Calls)

JARVIS reads contacts strictly from your local, gitignored `contacts.json` (plus optional nicknames in `aliases.json`). Never commit `contacts.json` to Git.

### Method 1: Sync Directly from macOS Contacts App
```bash
.venv/bin/python sync_contacts.py
```
Reads names, normalized phone numbers, and emails from Apple Contacts via JXA and injects nicknames from `aliases.json`.

### Method 2: Merge Saved Contacts from WhatsApp Desktop (Read-Only SQLite)
1. Grant **Full Disk Access** to **Terminal** in **System Settings → Privacy & Security → Full Disk Access**.
2. Run:
   ```bash
   .venv/bin/python sync_contacts.py --all
   ```
   This reads WhatsApp Desktop's `ContactsV2.sqlite` and `ChatStorage.sqlite` strictly read-only (`?mode=ro` + `PRAGMA query_only = ON`) and merges every saved contact and 1:1 number into `contacts.json` without losing existing entries.

### Method 3: Import a `.vcf` Export (Google Contacts / iPhone / iCloud)
1. Export your contacts as a `.vcf` file (e.g. from [contacts.google.com](https://contacts.google.com) → **Export → vCard for iOS**).
2. Run:
   ```bash
   .venv/bin/python sync_contacts.py path/to/contacts.vcf --merge
   ```

### Adding Nicknames (`aliases.json`)
Map spoken nicknames to contact names in `aliases.json`:
```json
{
  "mom": "Sunita Sharma",
  "dad": "Rajesh Sharma",
  "boss": "Alex Rivera"
}
```
Then re-run `.venv/bin/python sync_contacts.py`.

---

## YouTube Shorts & Reels Studio Setup (Optional, 100% Free)

1. **Zero-Video-Token Rendering** works immediately once `ffmpeg` and `remotion_studio` (`npm install`) are installed:
   - Open **`STUDIO`** in the top-right of `JARVIS.app` or say:
     - *"Brainstorm 5 YouTube Shorts ideas about local AI"*
     - *"Write a reel script about how I automated my Mac"*
     - *"Render reel 1"* (renders 1080×1920 MP4 with free Neural TTS `edge-tts` + word-synced captions into `creator_studio/renders/`)
   - Or drop raw `.mp4`/`.mov` footage into `creator_studio/raw/` and say *"Clip demo.mp4 into a short"*.
2. **Connect YouTube Data API v3 (Free, 2-minute one-time setup)** for analytics and confirmation-gated draft uploads:
   - Open [console.cloud.google.com](https://console.cloud.google.com/) → enable **YouTube Data API v3**.
   - Configure **OAuth consent screen** and add your Google account as a Test User.
   - Create **OAuth client ID → Desktop app** → download the JSON and save it as `youtube_client_secret.json` in the project root.
   - Click **`STUDIO` → `Connect YouTube`** in `JARVIS.app` to sign in once (`youtube_token.json` is stored locally and HTTP 403 blocked).

---

## Quick Voice Commands Reference

| Category | Example Commands |
|---|---|
| **WhatsApp & Calls** | *"Send a text to Alex telling him I'll be late"* · *"Message Mom saying I reached safely"* · *"Call Alex on WhatsApp"* · *"Check my WhatsApp"* · *"Summarize my WhatsApp groups"* |
| **Apple Mail** | *"What are the important mails I received in the past 24 hours?"* · *"Check my email if I received anything from CodeAstra"* · *"Read the first email"* · *"Send an email to Alex saying..."* |
| **Briefings & Commitments** | *"Give me my morning briefing"* · *"Prep me for my next meeting"* · *"What am I waiting on?"* · *"Check my commitments"* · *"Draft a follow-up for commitment 1"* |
| **Reminders & Undo** | *"Remind me at 6 AM to study"* · *"Undo that"* |
| **Memory & Study PDFs** | *"Remember that my Wi-Fi router resets every Sunday"* · *"Reindex my study docs"* · *"In my study docs, explain thrashing"* · *"Quiz me on virtual memory"* · *"Extract deadlines from syllabus.pdf"* |
| **Live Web Search** | *"What's the weather in Bangalore?"* · *"Search Google for latest news on..."* · *"Open Google for Python docs"* |
| **Creator Studio** | *"Write a reel script about..."* · *"Render reel 1"* · *"Upload reel 1 to YouTube as draft"* · *"YouTube analytics"* |
| **System & GPU** | *"Run diagnostics"* · *"Cloud GPU status"* · *"Switch back to local model"* |

---

## Verification & Testing

Run the full automated test suite (87 unit tests, all network/OS calls mocked):
```bash
.venv/bin/python test_jarvis.py
```

Run live server preflight checks (with `server.py` running on `127.0.0.1:4700`):
```bash
python3 preflight.py
```

---

## Security & Privacy Model

- **Localhost only**: `server.py` binds strictly to `127.0.0.1:4700` and serves static assets only from `viewer/`.
- **Hard HTTP 403 blocklist**: `config.json`, `contacts.json`, `aliases.json`, `style_profiles.json`, `profile.md`, `facts.md`, `jarvis_state.db`, `youtube_client_secret.json`, and `youtube_token.json` are blocked from static serving and excluded via `.gitignore`.
- **External Policy Engine**: Every external send (WhatsApp, Mail, YouTube upload) is Tier 3 hard-stopped behind explicit raw-parameter confirmation and a 120-second auto-deny timeout; untrusted email/web text activates the Taint Wall to block prompt-injected inline sends.
