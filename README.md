# J.A.R.V.I.S for macOS — Voice Assistant, 3D Knowledge Galaxy & Creator Studio

A privacy-first **macOS desktop AI assistant** combining an interactive **3D Knowledge Galaxy** (`Three.js` + `3d-force-graph`), **Hands-Free continuous multi-turn voice control**, **multi-provider Cloud APIs + Local Ollama + Colab Cloud GPU**, native **Apple Mail / Contacts / Reminders / Calendar / Finder / WhatsApp Desktop** automation, a **4-tier safety policy engine (strict No-Delete + `"undo that"`)**, **persistent SQLite memory**, a **citation-grounded PDF Study Workspace**, and a **$0 Local Viral Animation & Shorts Studio** (`Remotion` + `edge-tts`).

---

## Quick Start on macOS (Under 3 Minutes)

### Prerequisites
- **macOS 13+** (Apple Silicon or Intel)
- **Python 3.9+** (`python3 --version`)
- **Google Chrome** (used for the frameless desktop app window & microphone speech recognition)
- *(Optional — for 100% offline local LLM)* **[Ollama for macOS](https://ollama.com/download)**
- *(Optional — for Viral Shorts & Reels Studio)* **Node.js & `ffmpeg`**:
  ```bash
  brew install node ffmpeg
  ```

### Step 1 — Clone & Install Dependencies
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

*(Optional — enable the local Remotion Shorts & Reels renderer):*
```bash
cd remotion_studio && npm install && cd ..
```

### Step 2 — Install & Launch Native `/Applications/JARVIS.app` (Recommended)
```bash
.venv/bin/python scripts/build_jarvis_app.py
```
- The installer asks once for your **default Music App** (`Spotify`, `Apple Music`, `YouTube`, or `YouTube Music`) and installs **`JARVIS.app`** into `/Applications`.
- Open **JARVIS** anytime from **Spotlight** (`Cmd+Space` → `JARVIS`), **Launchpad**, or your **Dock**.
- *(Alternative — run directly from Terminal without building the `.app` bundle):*
  ```bash
  OLLAMA_MAX_LOADED_MODELS=1 .venv/bin/python server.py
  ```
  Then open `http://127.0.0.1:4700/` in Google Chrome.

### Step 3 — Connect Your AI Brain (1 Click in the App)
Click the top-right brain button (**`GPU: LOCAL`** or **`API: ...`**) inside JARVIS:
- **Fastest & Free (Recommended):** Select **Google Gemini (AI Studio)** (free tier, no credit card) or **Groq**, paste your API key, and click **Connect API**.
- **100% Offline Local LLM:** Install [Ollama](https://ollama.com/download), pull a model (`ollama pull qwen3.5:9b`), and click **Use Local Model**.
- All chat history & learned memories are persisted locally in SQLite (`jarvis_state.db`) regardless of which brain you choose, and Cloud API brains automatically fall back to local Ollama if you go offline.

### Step 4 — One-Time macOS Permissions
To let JARVIS control your Mac apps smoothly:
1. **Microphone:** Click **Allow** when Chrome/JARVIS asks for microphone access (verify under **System Settings → Privacy & Security → Microphone**).
2. **Accessibility (for WhatsApp auto-send & chat briefings):** Open **System Settings → Privacy & Security → Accessibility**, enable **`JARVIS`** (or `Terminal` if running from Terminal), and quit & reopen JARVIS.
3. **Automation:** Click **OK** when macOS prompts for Mail, Contacts, Reminders, Calendar, or Spotify/Music control.
4. *(Optional)* **Full Disk Access:** Grants read-only SQLite acceleration for Apple Mail (`Envelope Index`) and WhatsApp contacts. AppleScript Mail works out of the box even without it.
5. Say **"Run diagnostics"** inside JARVIS anytime to check every permission status live.

---

## Configuring Your AI Model (Cloud API, Local Ollama, or Colab GPU)

All brain settings live in your local, gitignored `config.json` and hot-reload live without restarting.

### Option 1 — 1-Click Cloud API Keys (HUD Drawer)
Click the top-right brain button in JARVIS, choose a provider, paste your key, and click **Connect API**:

| Provider | Where to Get a Key | Default Model | Notes |
|---|---|---|---|
| **Google Gemini (AI Studio)** | [aistudio.google.com/apikey](https://aistudio.google.com/apikey) | `gemini-3.5-flash-lite` | Free daily tier (no card) + native Interactions `v1` API |
| **Groq** | [console.groq.com/keys](https://console.groq.com/keys) | `openai/gpt-oss-120b` | Free tier (no card), ultra-fast `<0.5s` voice latency |
| **Anthropic Claude** | [console.anthropic.com](https://console.anthropic.com/) | `claude-sonnet-4-5` | Native Anthropic SDK (`claude-sonnet-4-5`, `claude-opus-4-6`, `claude-haiku-4-5`) |
| **OpenAI (ChatGPT)** | [platform.openai.com/api-keys](https://platform.openai.com/api-keys) | `gpt-4.1-mini` | Supports `gpt-4.1`, `gpt-4.1-mini`, `gpt-4o`, `o4-mini` |
| **xAI Grok** | [console.x.ai](https://console.x.ai/) | `grok-3-mini` | Supports `grok-3-mini`, `grok-3` |
| **DeepSeek** | [platform.deepseek.com](https://platform.deepseek.com/) | `deepseek-chat` | Supports `deepseek-chat`, `deepseek-reasoner` |
| **OpenRouter** | [openrouter.ai/keys](https://openrouter.ai/keys) | `openrouter/auto` | One key for 200+ models including `:free` models |
| **Custom** | Any OpenAI-compatible URL | Any model ID | Works with Together, Fireworks, Mistral, LM Studio, or vLLM |

### Option 2 — 100% Local Offline LLM via Ollama
```bash
ollama pull qwen3.5:9b
# lightweight fallback:
ollama pull dolphin3:8b
```
Keep `"boot_brain": "normal"` in `config.json` or click **Use Local Model** in the HUD.

### Option 3 — Free Google Colab Cloud GPU (`gemma4:26b` / `gemma4:31b`)
1. Upload `scripts/jarvis_colab_gpu.ipynb` to [colab.research.google.com](https://colab.research.google.com/).
2. Choose **Runtime → Change runtime type → T4** (`gemma4:12b`) or **L4** (`gemma4:26b`) and click **Run all**.
3. Copy the single `jarvis-gpu://https://...|token|model` string from Cell 3, open the top-right brain drawer in JARVIS, paste it, and click **Connect Cloud GPU**.

---

## Adding & Syncing Contacts (WhatsApp, Calls & Mail)

Contacts stay strictly local inside your gitignored `contacts.json` (plus optional nicknames in `aliases.json`).

- **Sync automatically from Apple Contacts & WhatsApp Desktop (Read-Only):**
  ```bash
  .venv/bin/python sync_contacts.py --all
  ```
- **Or import a Google Contacts `.csv` / Apple `.vcf` export:**
  ```bash
  .venv/bin/python sync_contacts.py ~/Downloads/contacts.csv --merge
  ```
- **Nicknames (`aliases.json`):** Map `"mom": "Full Contact Name"` and re-run `sync_contacts.py`.

---

## Optional Email Setup (Apple Mail + IMAP)

- **Apple Mail (Default on macOS):** Works automatically once your email account is signed into the macOS **Mail** app.
- **Direct Gmail / iCloud / Outlook IMAP (Optional):** Open the top-right brain drawer → **Email Inbox Connector** → enter your email and 16-character App Password (for Gmail, generate one at [myaccount.google.com/apppasswords](https://myaccount.google.com/apppasswords)).

---

## Viral Animation & Shorts Studio (Optional, $0 Local Video)

Open **`STUDIO`** in the top-right bar of JARVIS (requires `ffmpeg` and `cd remotion_studio && npm install`):
- **3 Built-In Styles:** `Pixar 3D Comedy Skit`, `Blocky Relatable Animation`, and `Roblox-Anime LitRPG Series (Part 1 + HUD)`.
- **1-Click Pipeline:** Type a topic (or click **5 Ideas**) → **Generate Storyboard** → **Render 9:16 MP4** — renders 1080×1920 vertical video locally with recurring characters (`Cast Bible`), multi-character neural voices (`edge-tts`), 30fps lip-sync, synthesized RPG/comedy soundtrack + mid-line SFX, and word-synced captions.
- **Part 2 Continuations:** Click **Generate Part 2** on any rendered episode to continue the story with the same cast and cliffhanger.
- **Optional YouTube Data API v3 Upload:** Create a free Desktop OAuth Client ID at [console.cloud.google.com](https://console.cloud.google.com/), save it as `youtube_client_secret.json` in the repo root, and click **`STUDIO` → `Connect YouTube`**. All uploads require explicit confirmation.

---

## What You Can Ask JARVIS (Voice & Text Reference)

> **Hands-Free Tip:** Turn on **`Hands-Free: ON`** and say `"Jarvis ..."` to start. After each answer, JARVIS keeps a **15-second continuous follow-up window** open so you can ask follow-up questions naturally without repeating `"Jarvis"`. Say `"thanks"` or `"stop"` anytime to return to standby.

| Topic | Example Commands |
|---|---|
| **Files & Folders (No-Delete + Undo)** | *"Find a file called report in my computer"* · *"Create a new folder called Projects on Desktop"* · *"Make a new folder called Archive and add that file in this"* · *"Find report.pdf in my computer and transfer it inside Projects"* · *"Show it in Finder"* · *"Rename it to ..."* · *"Organize my Downloads folder"* · *"Summarize lecture_notes.pdf"* · *"Undo that"* |
| **Browsers & Web Search** | *"Open Brave and search GTA 5 on it"* · *"Open Safari and go to github.com"* · *"Change my default browser to Brave"* · *"Open a new tab and search Python decorators"* · *"What's the weather in London?"* · *"Latest news on AI"* |
| **Music & Media** | *"Play Starboy"* (uses your default app) · *"Play Blinding Lights from YouTube"* (one-off override) · *"Change my music app from Spotify to Apple Music"* · *"Pause music"* · *"Next track"* |
| **Mac Pilot & Window Control** | *"Open VS Code"* · *"Close Spotify"* (confirmation required) · *"Put Chrome on the left half"* · *"Hide other apps"* · *"Set volume to 40%"* · *"Turn brightness down"* · *"Toggle dark mode"* · *"Take a screenshot"* · *"Battery and CPU status"* · *"What's my Wi-Fi?"* · *"Start a 25 minute timer"* · *"What's on my screen?"* · Multi-step chains work across **every** AI brain! |
| **Apple Mail** | *"Check my emails from the past 24 hours and tell me what is important"* · *"Read the complete message of Alex"* · *"Check my mail for Apple"* · *"Send an email to Alex saying..."* (confirmation required) |
| **WhatsApp & Voice Calls** | *"Send a WhatsApp message to Alex saying I'll be 10 minutes late"* → *"Confirm"* · *"Call Alex on WhatsApp"* · *"Check my WhatsApp"* · *"Summarize my WhatsApp groups"* |
| **Reminders, Calendar & Briefings** | *"Remind me at 6 AM to study"* · *"Schedule a meeting tomorrow at 3 PM"* · *"Give me my morning briefing"* · *"Prep me for my next meeting"* · *"What am I waiting on?"* · *"Undo that"* |
| **Memory, Notes & Study PDFs** | *"Remember that my router resets every Sunday"* · *"Reindex my study docs"* · *"In my study docs, explain thrashing"* · *"Quiz me on virtual memory"* · *"Extract deadlines from syllabus.pdf"* |
| **Creator Studio** | *"Brainstorm 5 YouTube Shorts ideas about Roblox"* · *"Write a reel script about..."* · *"Render reel 1"* · *"Show my characters"* · *"Upload reel 1 to YouTube as draft"* |
| **System & Brains** | *"Run diagnostics"* · *"Check for updates"* · *"Cloud GPU status"* · *"Switch back to local model"* |

---

## Updating JARVIS (1-Click Auto-Update)

- Whenever a new version is pushed to GitHub, JARVIS checks automatically in the background (~3 seconds after opening) and displays an **Update Available** pop-up with a **What's New** list.
- Click **`Update Now`** to pull the latest code, sync any changed dependencies, restart the local server in-place (preserving your macOS Accessibility permissions and all private files like `config.json`, `contacts.json`, and `jarvis_state.db`), and reload the HUD automatically.
- You can also trigger a manual check anytime by clicking **Check for Updates** inside the top-right drawer or saying **"Check for updates"**.

---

## Verification & Testing

Run the full automated unit test suite (all network and OS calls mocked):
```bash
.venv/bin/python test_jarvis.py
```

Run live server preflight checks (while JARVIS is running on `127.0.0.1:4700`):
```bash
python3 preflight.py
```

---

## Security & Privacy Model

- **Localhost only:** `server.py` binds strictly to `127.0.0.1:4700` and serves static assets only from `viewer/`.
- **Hard HTTP 403 blocklist & `.gitignore`:** `config.json`, `contacts.json`, `aliases.json`, `style_profiles.json`, `profile.md`, `facts.md`, `jarvis_state.db`, `youtube_client_secret.json`, and `youtube_token.json` are never served to the browser and never committed to Git.
- **Strict No-Delete & 4-Tier Policy Engine:** JARVIS refuses to delete user files or folders; destructive or external sends (WhatsApp, Email, closing apps, locking screen, YouTube uploads) require explicit confirmation with a 120-second auto-deny timeout; untrusted email/web content activates the Taint Wall to block prompt-injected inline sends.
