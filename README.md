# EDITH v1.0

**"Even Dead, I will guide you."**

EDITH is a voice-enabled personal AI companion and mentor that runs on a Windows laptop and an Android phone (as an installable web app, or PWA), sharing one backend.

| Part | Technology |
|---|---|
| Backend | FastAPI |
| Chat log | SQLite |
| Speech-to-text | Groq Whisper |
| Text-to-speech | Edge TTS |
| Language model | Gemini, Groq or OpenAI (swappable) |
| Frontend | Plain HTML, CSS and JavaScript PWA |

## Folder structure

```text
edith/
├── .gitignore
├── .env.example               # Safe template
├── .env                       # Your secrets (you create it, never commit it)
├── requirements.txt
├── README.md
├── config.py                  # Validated settings
├── main.py                    # Web server, PIN auth, API routes
├── personality/
│   └── instructions.txt       # EDITH's persona and voice style
├── ai/
│   ├── __init__.py
│   └── llm_client.py          # Gemini / Groq / OpenAI adapter
├── voice/
│   ├── __init__.py
│   ├── stt.py                 # Speech to text
│   └── tts.py                 # Text to speech
├── conversation/
│   ├── __init__.py
│   ├── context.py             # SQLite log and recent-message window
│   └── controller.py          # Joins persona, history and model
├── data/                      # Created automatically; holds edith.db
└── static/
    ├── manifest.json
    ├── index.html
    ├── style.css
    └── app.js
```

## What you need

- Windows with Python 3.11 or newer
- A [Gemini API key](https://aistudio.google.com/apikey) (default provider)
- A [Groq API key](https://console.groq.com/keys) for voice input
- Google Chrome and an internet connection

> **Privacy:** on Gemini's unpaid tier, Google may use your messages and EDITH's replies to improve its products, and human reviewers may read them. Google's [terms](https://ai.google.dev/gemini-api/terms) say not to submit sensitive or personal information to unpaid services. Check the current terms for every provider you use.

## Local setup (Windows)

Run these in PowerShell from inside the `edith` folder.

### 1. Create and activate a virtual environment

```powershell
python -m venv .venv
.venv\Scripts\activate
```

If PowerShell says running scripts is disabled, run this once, then activate again:

```powershell
Set-ExecutionPolicy -Scope CurrentUser RemoteSigned
```

### 2. Install dependencies

```powershell
pip install -r requirements.txt
```

This installs `fastapi`, `uvicorn[standard]`, `python-multipart`, `python-dotenv`, `pydantic-settings`, `edge-tts`, `google-genai`, `groq` and `openai`.

### 3. Create your `.env`

```powershell
Copy-Item .env.example .env
notepad .env
```

Set at least these:

```ini
LLM_PROVIDER=gemini
LLM_MODEL=gemini-3.5-flash-lite
GEMINI_API_KEY=your_real_key
GROQ_API_KEY=your_real_key
EDITH_ACCESS_PIN=your_own_pin
```

- Use a PIN of **8 or more digits**. The unlock screen shows a number keypad.
- `gemini-2.5-flash`, the value in the template, has been retired. Use the model above.
- To switch provider, change `LLM_PROVIDER`, set that provider's key, and set `LLM_MODEL` to one of its models (for Groq, for example `openai/gpt-oss-120b`).

> **Never commit `.env`.** It holds your keys and PIN. `.gitignore` already excludes it.

### 4. Run EDITH

```powershell
uvicorn main:app --reload
```

Open <http://localhost:8000> and enter your PIN. Press `Ctrl+C` to stop.

This command serves the laptop only. `python main.py` uses `HOST` and `PORT` from `.env`, which by default also lets devices on your Wi-Fi connect. Over plain `http://`, their microphones will not work.

## Deploy to Render (HTTPS and phone access)

Deploying gives you an `https://` address, which Android Chrome needs for the microphone, and lets your phone use EDITH while the laptop is off.

### Know the free tier's limits first

- The service **sleeps after 15 minutes without traffic** and takes about a minute to wake, so it is not instantly available. Your first message after a break just waits; if the app shows an error, send it again.
- Render's free disk is **wiped** whenever the service sleeps, restarts or redeploys, so EDITH must keep history somewhere else. This guide uses a free [Turso](https://turso.tech) database (5 GB, no card needed).

Details: [Render free tier](https://render.com/docs/free).

### 0. Create the Turso database

1. Sign up at <https://turso.tech> and create a database named `edith`.
2. Copy its **URL** (it starts with `libsql://`).
3. Create a **token** for that database and copy it. Treat it like a password.

Keep both values; you add them to Render in step 3. EDITH creates its table by itself on first start.

### 1. Push the code to a private GitHub repository

Create an empty **private** repository on GitHub. Then, inside `edith`:

```powershell
git init
git add .
git status
```

Check that `.env` and `data/` are **not** listed. Then:

```powershell
git commit -m "EDITH v1.0"
git branch -M main
git remote add origin https://github.com/YOUR_USERNAME/YOUR_REPO.git
git push -u origin main
```

### 2. Create the web service

In the [Render dashboard](https://dashboard.render.com), choose **New > Web Service**, connect the repository, and set:

| Setting | Value |
|---|---|
| Language | Python 3 |
| Build Command | `pip install -r requirements.txt` |
| Start Command | `uvicorn main:app --host 0.0.0.0 --port $PORT` |
| Instance type | Free (testing) |

### 3. Add your secrets

Under **Environment Variables**, add:

| Key | Value |
|---|---|
| `PYTHON_VERSION` | `3.13.5` |
| `LLM_PROVIDER` | `gemini` |
| `LLM_MODEL` | `gemini-3.5-flash-lite` |
| `GEMINI_API_KEY` | your key |
| `GROQ_API_KEY` | your key |
| `EDITH_ACCESS_PIN` | a long PIN, digits only |
| `TURSO_DATABASE_URL` | the `libsql://` URL from Turso |
| `TURSO_AUTH_TOKEN` | the Turso token |

Do not add `PORT`; Render provides it. Deploy, then open `https://YOUR-SERVICE.onrender.com/api/health`. It should show `"status":"ok"`.

### Local copy versus online copy

If `TURSO_DATABASE_URL` and `TURSO_AUTH_TOKEN` are empty in your laptop's `.env`, the laptop keeps its own separate history in `data/edith.db`. Put the same two values there to share the online history. Never fill in only one of them.

### Alternative: paid Render with a disk

A paid instance does not sleep. Attach a persistent disk with mount path `/var/data`, leave the Turso values empty, and add:

| Key | Value |
|---|---|
| `DATABASE_PATH` | `/var/data/edith.db` |

## Install on Android

1. Open your `https://` Render address in **Chrome** and enter your PIN.
2. Tap the **⋮** menu, then **Add to Home screen** or **Install app**.
3. Confirm **Install**.
4. Open EDITH from the new icon, tap the microphone and allow access.

Your laptop browser and phone share one conversation when both use the Render address. A local copy on your laptop has its own separate history.

## Security notes

- Anyone with your address and PIN can read your conversation and use your API quota.
- After 10 wrong PINs within 10 minutes, EDITH refuses **all** PIN checks, even the correct one, for 10 minutes. This makes guessing impractical, and it also means someone could lock you out for a while. Use a long, random PIN anyway.
- The PIN is saved in each browser. Use the lock button to remove it from a device.
- If a key leaks, revoke it with the provider and create a new one.

## Troubleshooting

| Problem | What to check |
|---|---|
| EDITH will not start | Read the terminal message; it names the missing or invalid setting |
| "Rejected the API key" | The key for your `LLM_PROVIDER`, with no extra spaces |
| "AI model was not found" | `LLM_MODEL` matches the provider |
| Voice input fails | `GROQ_API_KEY` is set |
| Microphone blocked | Use `https://` or `localhost`, and allow the mic in site settings |
| Text reply but no sound | Voice auto-play is on; if it is, Edge TTS may be unavailable. Try `pip install --upgrade edge-tts` |
| First phone message is very slow | The free Render service is waking up |
| "Online database" errors | `TURSO_DATABASE_URL` and `TURSO_AUTH_TOKEN` are both set and correct |
| "Too many wrong PIN attempts" | Wait 10 minutes, or restart the service |

## Roadmap

| Version | Focus | Adds |
|---|---|---|
| **1.0 (current)** | Voice and multi-device core | PWA, speech in and out, swappable model, PIN sync, raw chat log |
| 2.0 | Autonomous memory | Decides on its own what to ignore, keep briefly, keep long term, or tag as an idea |
| 3.0 | Filtering machine and datasets | Cleanup, daily summaries, idea datasets, local hybrid search |
| 4.0 | Expressive voice and hybrid brain | Emotional streaming voice, interruption, local plus cloud models |
| 5.0 | JARVIS | Tools (files, calendar, reminders, research), proactive care, permission gates |
