"""Compatibility entry point for Rose's Telegram bridge."""
import os

import requests

import telegram_tools


def send_to_owner(text):
    """Send a push message only to the configured Telegram owner."""
    if not telegram_tools.enabled():
        return False
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    bridge = telegram_tools._started
    owner_id = bridge.owner if bridge else telegram_tools.configured_owner_id()
    if not token or owner_id is None:
        return False

    url = f"{telegram_tools.API}/bot{token}/sendMessage"
    for part in telegram_tools.split_text(text):
        try:
            response = requests.post(
                url, json={"chat_id": owner_id, "text": part,
                           "disable_web_page_preview": True}, timeout=10)
        except requests.RequestException:
            return False
        if response.status_code >= 300:
            return False
        try:
            payload = response.json()
            if not isinstance(payload, dict) or not payload.get("ok", False):
                return False
        except ValueError:
            return False
    return True


def start():
    rose_url = os.getenv("ROSE_URL", f"http://127.0.0.1:{os.getenv('ROSE_PORT', '8765')}")
    return telegram_tools.start(rose_url=rose_url)
