"""Tells you when something needs you, even if the Rose page is closed.

Channels (set any of these in .env; unset ones are skipped):
  * macOS notification         automatic on your Mac unless ROSE_HEADLESS=1
  * ntfy push to your phone    NTFY_TOPIC=<a long random name>   (install the free ntfy app and subscribe to it)
  * Telegram message           TELEGRAM_BOT_TOKEN=... and TELEGRAM_CHAT_ID=...
Messages are short on purpose (a project name and a status), never the content of your work.
"""
import os
import re
import subprocess
import sys

import requests


def _ascii(s):
    return re.sub(r"[^\x20-\x7e]", "", s) or "Rose"


def _telegram_enabled():
    """True only when Telegram alerts are allowed on this machine."""
    try:
        import telegram_tools
    except ImportError:
        return bool(os.getenv("TELEGRAM_BOT_TOKEN", "").strip())
    return telegram_tools.enabled()


def notify(title, message, level="info"):
    """level is 'info' or 'error'. Returns {channel: True/False} for the channels that were tried."""
    sent = {}
    if sys.platform == "darwin" and os.getenv("ROSE_HEADLESS", "").strip() != "1":
        try:
            script = 'on run argv\ndisplay notification (item 2 of argv) with title (item 1 of argv)\nend run'
            subprocess.run(["osascript", "-e", script, title, message], capture_output=True, timeout=10)
            sent["mac"] = True
        except Exception:
            sent["mac"] = False
    topic = os.getenv("NTFY_TOPIC", "").strip()
    if topic:
        try:
            r = requests.post(f"{os.getenv('NTFY_SERVER', 'https://ntfy.sh').rstrip('/')}/{topic}",
                              data=message.encode("utf-8"), timeout=10,
                              headers={"Title": _ascii(title), "Priority": "high" if level == "error" else "default",
                                       "Tags": "warning" if level == "error" else "white_check_mark"})
            sent["ntfy"] = r.status_code < 300
        except Exception:
            sent["ntfy"] = False
    token, chat = os.getenv("TELEGRAM_BOT_TOKEN", "").strip(), os.getenv("TELEGRAM_CHAT_ID", "").strip()
    if token and chat and _telegram_enabled():
        try:
            r = requests.post(f"https://api.telegram.org/bot{token}/sendMessage", timeout=10,
                              json={"chat_id": chat, "text": f"{title}\n{message}"})
            sent["telegram"] = r.status_code < 300
        except Exception:
            sent["telegram"] = False
    return sent