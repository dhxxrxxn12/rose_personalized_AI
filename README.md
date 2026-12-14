# Rose — Personalized Autonomous AI Assistant

[![Python](https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![Flask](https://img.shields.io/badge/Flask-3.1-000000?logo=flask&logoColor=white)](https://flask.palletsprojects.com/)
[![Gemini](https://img.shields.io/badge/Gemini-Google%20AI-4285F4?logo=google&logoColor=white)](https://ai.google.dev/)
[![Platform](https://img.shields.io/badge/macOS-local--first-lightgrey?logo=apple&logoColor=white)](#deployment)

Rose is a local-first personal AI assistant that lives on your Mac: a Flask
server drives a browser HUD (`index.html`), voice and chat tools, long-term
memory, and a background worker for scheduled/proactive jobs. She is built to
run unattended — daily briefings, calendar alerts, reminders, research and
page/design generation — while keeping data on the machine.

> Rose is the sister project of [NOVA](https://github.com/dhxxrxxn12/nova);
> the two are intentionally separate apps with separate memory and config.

## Highlights

- **Voice first** — Gemini-backed conversation with optional offline Kokoro
  text-to-speech (`kokoro_tts.py`, `setup_voice.py`) and Fish Audio support,
  plus Groq fallback (`groq_fallback.py`) and quota guarding
  (`quota_guard.py`: RPM / daily-budget / reserve controls)
- **Memory** — durable local memory store (`memory_store.py`) with a memory
  panel mindset: inspectable, deletable facts
- **Google tools (optional)** — Calendar and Gmail integration
  (`google_tools.py`, `connect_google.py`, `briefing_google.py`), agenda and
  briefing tools, calendar alerts
- **Proactive layer** — proactive checks, routines and background jobs
  (`proactive_tools.py`, `routine_tools.py`, `jobs.py`, `worker.py`) with
  ntfy push notifications (`notify.py`)
- **Research & generation** — research tools, webdev/design tools, ads tools
  and screen/macOS tools (`research_tools.py`, `webdev_tools.py`,
  `design_tools.py`, `ads_tools.py`, `screen_tools.py`, `mac_tools.py`)
- **Messaging bridges** — Telegram and WhatsApp tooling
  (`telegram_bridge.py`, `telegram_tools.py`, `whatsapp_tools.py`)
- **Study mode** — dedicated study workflows (`study_mode.py`)

## Architecture

| Piece | Role |
|---|---|
| `app.py` | Flask server + HUD hosting + tool routing (port `ROSE_PORT`, default 8765; preview server on 8766) |
| `index.html` | The Rose HUD web interface |
| `worker.py` / `jobs.py` | Background jobs and worker runtime |
| `router.py` | Request/tool routing helpers |
| `*_tools.py` | Tool modules (memory, research, agenda, reminders, screen, mac, ads, design, webdev, briefing) |
| `memory_store.py` | Local long-term memory persistence |
| `deploy/` | systemd units for the always-on deployment |

## Quick start (macOS)

```sh
git clone https://github.com/dhxxrxxn12/rose_personalized_AI.git
cd rose_personalized_AI
python3 -m venv venv
./venv/bin/python -m pip install -r requirements.txt

# .env keys (see Configuration below)
./venv/bin/python app.py        # http://127.0.0.1:8765
```

Optional Google Calendar/Gmail support: uncomment the Google API packages in
`requirements.txt`, install, and run the connect flow (`connect_google.py`).

## Configuration

Rose reads configuration from environment variables (via `.env`):

| Variable | Purpose |
|---|---|
| `GEMINI_API_KEY` | Google Gemini API key (primary model) |
| `GEMINI_RPM`, `GEMINI_DAILY_BUDGET`, `GEMINI_RESERVE` | Quota guardrails |
| `GROQ_API_KEY`, `GROQ_MODEL`, `GROQ_BASE_URL` | Groq fallback |
| `FISH_API_KEY`, `ROSE_FISH_MODEL` | Fish Audio TTS (optional) |
| `ROSE_PORT` / `ROSE_PREVIEW_PORT` | HUD server / preview ports (8765 / 8766) |
| `NTFY_TOPIC`, `NTFY_SERVER` | Push notifications via ntfy |
| `BRIEFING_START`, `BRIEFING_END`, `BRIEFING_AUTO` | Briefing window controls |
| `CALENDAR_POLL_SECONDS`, `CALENDAR_ALERT_MINUTES` | Calendar alerting cadence |

Never commit real keys — `.env` is expected to stay local.

## Deployment

`deploy.sh` syncs the source to the always-on host over rsync, installs
dependencies into `/opt/rose/venv`, and restarts the `rose.service` /
`rose-worker.service` systemd units (`deploy/`). `install_autostart.sh`
sets up local autostart on the Mac.

## Tests

```sh
./venv/bin/python -m unittest discover -s tests -q
```

## Privacy

Local-first by design: memory, files and tool actions stay on your machine;
only chat text sent to the configured model/TTS providers leaves it.

## Status & roadmap

Active development. Near-term roadmap: richer proactive routines, deeper
memory consolidation, and sharing the autonomous-mission patterns being
proven in NOVA (planner/runner with approval gates).

---

**Author:** [dhxxrxxn12](https://github.com/dhxxrxxn12)
**License:** not yet specified — all rights reserved by default.
