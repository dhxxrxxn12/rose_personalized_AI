"""WhatsApp bridge for Rose through Twilio.

Incoming messages are checked with Twilio's request signature, filtered to the
owner's allowlisted phone numbers, answered by Rose's normal brain, and sent
back with the Twilio Messages API.

Phone numbers and message text are handled in memory only: nothing here writes
them to disk or to Rose's memory store. Errors are reported without including
numbers or message bodies.
"""
import base64
import hashlib
import hmac
import os
import re
import threading
import time

import requests

note = lambda msg: None  # app.py replaces this so actions show on the dashboard

MAX_CHARS = 1500            # Twilio splits long bodies, but keep each send small
SEEN_TTL = 10 * 60          # ignore Twilio webhook retries for this long

_seen = {}
_seen_lock = threading.Lock()


def _config(name, default=""):
    return str(os.getenv(name) or default).strip()


def account_sid():
    return _config("TWILIO_ACCOUNT_SID")


def auth_token():
    return _config("TWILIO_AUTH_TOKEN")


def whatsapp_from():
    return _config("TWILIO_WHATSAPP_FROM")


def public_url():
    """The URL Twilio signs, e.g. https://abc.ngrok-free.app/whatsapp."""
    base = _config("ROSE_PUBLIC_URL").rstrip("/")
    if not base:
        return ""
    if base.endswith("/whatsapp"):
        return base
    return base + "/whatsapp"


def configured():
    return bool(account_sid() and auth_token() and whatsapp_from() and public_url())


def validation_required():
    return _config("ROSE_WHATSAPP_VALIDATE", "1") not in ("0", "false", "no", "off")


def normalize_number(value):
    return re.sub(r"\D", "", str(value or ""))


def allowed_number(sender):
    """True only for numbers the owner listed in ROSE_WHATSAPP_ALLOWED."""
    allow = _config("ROSE_WHATSAPP_ALLOWED")
    if not allow:
        return False
    sender = normalize_number(sender)
    if not sender:
        return False
    for entry in allow.split(","):
        candidate = normalize_number(entry)
        if candidate and (sender == candidate or sender.endswith(candidate)):
            return True
    return False


def valid_signature(url, params, signature, token=None):
    """Twilio's HMAC-SHA1 request signature."""
    token = token if token is not None else auth_token()
    signature = str(signature or "")
    if not token or not url or not signature:
        return False
    data = url + "".join(f"{key}{params[key]}" for key in sorted(params))
    digest = hmac.new(token.encode("utf-8"), data.encode("utf-8"),
                      hashlib.sha1).digest()
    expected = base64.b64encode(digest).decode("ascii")
    return hmac.compare_digest(expected, signature)


def seen_before(message_id, ttl=SEEN_TTL):
    """Mark a webhook delivery as handled; True if it is a retry."""
    if not message_id:
        return False
    now = time.time()
    with _seen_lock:
        for key, when in list(_seen.items()):
            if now - when > ttl:
                del _seen[key]
        if message_id in _seen:
            return True
        _seen[message_id] = now
        return False


def split_message(text, limit=MAX_CHARS):
    """Split a reply on paragraphs, then lines, then words."""
    text = str(text or "").strip()
    if not text:
        return []
    parts = []
    while len(text) > limit:
        window = text[:limit]
        cut = window.rfind("\n\n")
        if cut < limit // 2:
            cut = window.rfind("\n")
        if cut < limit // 2:
            cut = window.rfind(" ")
        if cut < limit // 3:
            cut = limit
        parts.append(text[:cut].strip())
        text = text[cut:].strip()
    if text:
        parts.append(text)
    return [p for p in parts if p]


def send_message(to, body, timeout=20):
    """Send one WhatsApp message (chunked). Returns (ok, error)."""
    sid, token, sender = account_sid(), auth_token(), whatsapp_from()
    if not (sid and token and sender):
        return False, "Missing Twilio account details."
    url = f"https://api.twilio.com/2010-04-01/Accounts/{sid}/Messages.json"
    for part in split_message(body):
        try:
            response = requests.post(
                url,
                auth=(sid, token),
                data={"From": sender, "To": to, "Body": part},
                timeout=timeout,
            )
        except requests.RequestException:
            return False, "Could not reach Twilio."
        if not response.ok:
            return False, f"Twilio rejected the message ({response.status_code})."
    return True, ""


def process_with_deadline(process, text, to, timeout=10):
    """Run Rose's brain, returning the reply if it finishes inside Twilio's window.

    Twilio waits about 15 seconds for a webhook. If the answer is ready in time
    the caller returns it as TwiML, which WhatsApp delivers inside the session
    (no templates). If it takes longer, the webhook returns at once and the
    answer is sent afterwards through the Messages API.
    """
    box = {"reply": ""}
    done = threading.Event()

    def work():
        try:
            payload = process(text)
            box["reply"] = str((payload or {}).get("reply") or "").strip()
        except Exception:
            box["reply"] = ""
        finally:
            done.set()

    threading.Thread(target=work, daemon=True).start()
    if done.wait(timeout):
        return box["reply"] or "I couldn't come up with a reply to that."

    def finish():
        done.wait()
        reply = box["reply"] or "I couldn't come up with a reply to that."
        if send_message(to, reply)[0]:
            note("Replied on WhatsApp")
        else:
            note("WhatsApp reply failed")

    threading.Thread(target=finish, daemon=True).start()
    return None


def twiml(reply, sender=None, recipient=None):
    """A TwiML response Twilio can send back on WhatsApp without a template.

    WhatsApp replies are most reliable when the <Message> names both the
    business number (`sender`, the inbound To) and the owner (`recipient`,
    the inbound From).
    """
    from xml.sax.saxutils import escape, quoteattr
    attrs = ""
    if sender:
        attrs += f" from={quoteattr(str(sender))}"
    if recipient:
        attrs += f" to={quoteattr(str(recipient))}"
    body = "".join(f"<Message{attrs}>{escape(part)}</Message>"
                   for part in split_message(reply))
    return ('<?xml version="1.0" encoding="UTF-8"?>'
            f"<Response>{body}</Response>")


def reply_async(to, text, process, failure_note=None):
    """Answer in a background thread so the webhook returns immediately.

    `process(text)` must return a payload dict with a "reply" key, exactly like
    Rose's normal chat pipeline. Nothing is logged about the sender or message.
    """
    def work():
        try:
            payload = process(text)
            reply = str((payload or {}).get("reply") or "").strip()
            if not reply:
                reply = "I couldn't come up with a reply to that."
            ok, _ = send_message(to, reply)
            if ok:
                note("Replied on WhatsApp")
            else:
                note("WhatsApp reply failed")
                if failure_note:
                    failure_note()
        except Exception:
            note("WhatsApp reply failed")
            if failure_note:
                failure_note()

    threading.Thread(target=work, daemon=True).start()
