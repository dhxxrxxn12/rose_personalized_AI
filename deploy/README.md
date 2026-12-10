# Headless Linux deployment

Rose's Telegram bridge uses outbound long polling, so the server does not need
a public web address. The Flask app binds to `127.0.0.1`; do not expose its port.

1. Install Python 3.11 and copy tracked source files only to `/opt/rose`. Do
   not copy `.env`, credentials, tokens, conversation/memory files, logs, or the
   Mac virtual environment. Create the service account and give it ownership
   of the source directory because Rose stores local state beside the app:

   ```sh
   sudo useradd --system --user-group --create-home --home-dir /opt/rose rose
   sudo chown -R rose:rose /opt/rose
   ```

2. Create a fresh virtual environment and install the pinned core dependencies:

   ```sh
   sudo -u rose python3.11 -m venv /opt/rose/venv
   sudo -u rose /opt/rose/venv/bin/pip install -r /opt/rose/requirements.txt
   ```

3. Create `/etc/rose/rose.env`, owned by `root:rose` with mode `0640`. Add the
   Gemini key, Telegram bot token, numeric `TELEGRAM_OWNER_ID`, and set
   `TELEGRAM_CHAT_ID` to the owner's chat for worker notifications. Keep
   owner-only configuration enabled. The service sets `ROSE_HEADLESS=1` itself.

   Gmail and Calendar are optional. To enable them, uncomment the Google
   dependencies in `requirements.txt`, install them, complete OAuth on a
   trusted machine with a browser, then securely provision the authorized
   `token.json` (and `credentials.json` if you need to repeat OAuth) beside
   the application. Without `token.json`, those tools and calendar alerts are
   disabled.

   The scheduled briefing uses a separate token restricted to
   `gmail.readonly` and `calendar.readonly`. On a trusted machine with the
   Google dependencies installed, run `python connect_google.py
   --briefing-readonly`, then securely provision the resulting
   `briefing_token.json` beside the application. The token is excluded from
   source control and deployment copies; without it, briefings still send
   their weather, tasks, projects, and reminders, and report Google data as
   unavailable.

4. Install and start the systemd units:

   ```sh
   sudo install -m 0644 /opt/rose/deploy/rose.service /etc/systemd/system/
   sudo install -m 0644 /opt/rose/deploy/rose-worker.service /etc/systemd/system/
   sudo systemctl daemon-reload
   sudo systemctl enable --now rose.service rose-worker.service
   sudo systemctl status rose.service rose-worker.service
   ```

   The worker shares Rose's `jobs.db`; run only one copy of each service. To
   migrate a Telegram bot, stop the Mac LaunchAgent before starting this
   service so only one Rose process polls the token.

5. To receive reminder and job notifications without a desktop, configure the
   Telegram chat for the owner or an `NTFY_TOPIC`. Reminder pushes use Rose's
   owner-only Telegram bridge. Keep logs, credentials, history, and local state
   private; `.gitignore` excludes these files.

## Telegram exam prep (Phase 1)

The owner-only `/briefing` commands control the scheduled 07:30 IST push:
`/briefing now`, `/briefing time HH:MM`, `/briefing on`, `/briefing off`, and
`/briefing sections`. Sections can be individually changed, for example
`/briefing sections reminders off`; email detail can be set to
`/briefing sections emails summary`, `/briefing sections emails senders`, or
`/briefing sections emails off`.

## Design assistant

The owner-only Telegram commands create and manage saved project designs:
`/design <description>`, `/design revise <change>`, `/design list`,
`/design show <id>`, and `/design delete <id>`. A new or revised design sends
a short chat summary and a full Markdown document. Component prices are
looked up from web results and include source URLs and the lookup date; prices
are estimates without shipping. Unknown prices are marked as not found.
Generated designs are limited to 1,000 description characters, five design
requests per hour, and 30 saved designs. The design file is excluded from
source control and deployment copies.

Create and select a course with `/course new <name>`. Send PDF, TXT, or Markdown
course material to the owner-only bot, then tag each upload in order with
`/tag syllabus`, `/tag notes`, `/tag textbook`, or
`/tag past_paper <year> <exam type>`. Use `/course list` to see courses and
pending tags, `/course use <name>` to switch courses, and `/analyze <name>` to
receive an evidence-based Markdown report. `/course delete <name>` remains
subject to Telegram's existing delete-category unlock.

Uploads are limited to 20 MB and 150 PDF pages, with at most 50 files per
course. Scanned PDFs use quota-accounted Gemini vision for at most 10 pages;
the bot reports how many pages were processed. Extracted text and question
classifications are stored locally in the gitignored `study_data.json`; source
PDFs and temporary uploads are not retained. All study analysis calls use the
normal Gemini quota guard and do not enable tools.
