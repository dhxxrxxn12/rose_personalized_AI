"""Talk to Rose from Telegram on your phone.

How it works: Rose's server polls Telegram for new messages (no public address or open port needed), sends
text and transcribed voice messages to Rose's own /chat endpoint, and sends the answer back. Photos go through
a separate tool-free Gemini vision call. Alerts from notify.py use the same bot.

Safety (read this):
  * Only YOUR Telegram account can use it. Everyone else is ignored. TELEGRAM_OWNER_ID is that account
    (TELEGRAM_CHAT_ID remains a backwards-compatible fallback).
  * Telegram bot chats are not end-to-end encrypted, and a stolen phone would control your Mac. So by default
    Rose refuses sensitive requests from Telegram: email, Instagram or other messaging, deleting things,
    money, and secrets. You can unlock some categories on purpose: TELEGRAM_UNLOCK=email,instagram,delete.
    "secrets" and "money" can never be unlocked.
  * /lock stops all Telegram control until Rose is restarted on your Mac. Use it if you lose your phone.
  * Messages sent while the Mac was off or asleep are skipped if older than TELEGRAM_MAX_AGE seconds (600),
    so an old "volume 100" never runs late.
  * Each message to Rose is sent with "source": "telegram" so Rose's server can also restrict tools.

Setup:
  1. In Telegram, message @BotFather, send /newbot, and follow the steps. Copy the token it gives you.
  2. Put TELEGRAM_BOT_TOKEN=<token> in .env, restart Rose, open your new bot and press Start.
  3. It replies with your chat id. Put TELEGRAM_OWNER_ID=<that number> in .env and restart Rose.
"""
import json
import os
import re
import subprocess
import tempfile
import threading
import time
from collections import deque
from pathlib import Path

import requests
from PIL import Image, ImageOps

API = os.getenv("TELEGRAM_API_BASE", "https://api.telegram.org")
HERE = os.path.dirname(os.path.abspath(__file__))
OFFSET_FILE = os.getenv("TELEGRAM_OFFSET_FILE", os.path.join(HERE, "telegram_offset.txt"))
MAX_IMAGE_BYTES = 10 * 1024 * 1024
MAX_PHOTOS_PER_HOUR = 10
PHOTO_WINDOW = 3600
MAX_VOICE_BYTES = 10 * 1024 * 1024
MAX_VOICE_DURATION = 60
MAX_VOICES_PER_HOUR = 20
VOICE_WINDOW = 3600
IMAGE_EXTENSIONS = {".jpg", ".png", ".webp"}
IMAGE_MIME_TYPES = {
    ".jpg": {"image/jpeg", "image/jpg"},
    ".png": {"image/png"},
    ".webp": {"image/webp"},
}
AUDIO_MIME_BY_EXTENSION = {
    ".aac": "audio/aac",
    ".flac": "audio/flac",
    ".m4a": "audio/mp4",
    ".mp3": "audio/mpeg",
    ".oga": "audio/ogg",
    ".ogg": "audio/ogg",
    ".opus": "audio/ogg",
    ".wav": "audio/wav",
    ".webm": "audio/webm",
}
AUDIO_MIME_ALIASES = {
    "audio/opus": "audio/ogg",
    "audio/x-opus+ogg": "audio/ogg",
    "audio/x-wav": "audio/wav",
}
DEFAULT_IMAGE_CAPTION = "Describe this and help me with it"
VOICE_DURATION_UNAVAILABLE = "I couldn't verify the audio duration. Send a voice note instead."


class _MediaTooLarge(Exception):
    pass


SENSITIVE = {
    "email": r"\b(e-?mail|emails|inbox|gmail|mailbox)\b",
    "instagram": r"\b(instagram|whatsapp|dm|dms|direct message|telegram message)\b",
    "send": r"\bsend\b.{0,40}\b(message|text|mail|email|dm)\b|\btext\b.{0,30}\b(to|saying)\b|\bmessage\b.{0,30}\b(saying|that says)\b",
    "delete": r"\b(delete|erase|wipe|remove all|format (?:the )?disk|empty (?:the )?trash)\b",
    "money": r"\b(payments?|pay (?:for|the|my|him|her|them)|transfer|purchase|checkout|buy now|bank)\b",
    "secrets": r"\b(password|passcode|api key|token|credentials?|\.env|private key|2fa|otp)\b",
}
NEVER_UNLOCK = {"money", "secrets"}


def split_text(text, limit=3900):
    """Telegram allows 4096 characters per message; split on paragraph or sentence breaks."""
    text = text.strip() or "(no reply)"
    out = []
    while len(text) > limit:
        cut = max(text.rfind("\n\n", 0, limit), text.rfind(". ", 0, limit), text.rfind("\n", 0, limit))
        cut = cut if cut > limit // 2 else limit
        out.append(text[:cut + 1].strip())
        text = text[cut + 1:].strip()
    return out + [text]


def configured_owner_id():
    """Return the configured owner ID, retaining support for older installations."""
    raw = (os.getenv("TELEGRAM_OWNER_ID") or os.getenv("TELEGRAM_CHAT_ID") or "").strip()
    return int(raw) if raw.lstrip("-").isdigit() else None


class Bridge:
    def __init__(self, token, owner_id=None, rose_url="http://127.0.0.1:5000", max_age=600, unlock=(),
                 per_minute=20, clock=time.time, log=print, offset_file=None,
                 max_image_bytes=MAX_IMAGE_BYTES, photos_per_hour=MAX_PHOTOS_PER_HOUR,
                 max_voice_bytes=MAX_VOICE_BYTES, max_voice_duration=MAX_VOICE_DURATION,
                 voices_per_hour=MAX_VOICES_PER_HOUR):
        self.token = token
        self.owner = int(owner_id) if str(owner_id or "").strip().lstrip("-").isdigit() else None
        self.rose_url = rose_url.rstrip("/")
        self.max_age = max_age
        self.unlock = {u.strip().lower() for u in unlock if u.strip()} - NEVER_UNLOCK
        self.per_minute = per_minute
        self.clock = clock
        self.log = log
        self.offset_file = offset_file
        self.offset = 0
        try:                                                  # remember where we stopped, so a restart never replays a message
            with open(offset_file, encoding="utf-8") as f:
                self.offset = int(f.read().strip())
        except (OSError, ValueError, TypeError):
            pass
        self.locked = False
        self.sent_times = deque()
        self.max_image_bytes = max_image_bytes
        self.photos_per_hour = photos_per_hour
        self.photo_times = deque()
        self.max_voice_bytes = max_voice_bytes
        self.max_voice_duration = max_voice_duration
        self.voices_per_hour = voices_per_hour
        self.voice_times = deque()

    # ---- Telegram
    def _api(self, method, http_timeout=40, **payload):
        r = requests.post(f"{API}/bot{self.token}/{method}", json=payload, timeout=http_timeout)
        try:
            return r.status_code, r.json()
        except ValueError:
            return r.status_code, {}

    def send(self, chat_id, text):
        for part in split_text(text):
            self._api("sendMessage", chat_id=chat_id, text=part, disable_web_page_preview=True)

    def send_document(self, chat_id, path, filename):
        with open(path, "rb") as document:
            response = requests.post(
                f"{API}/bot{self.token}/sendDocument",
                data={"chat_id": chat_id},
                files={"document": (filename, document, "text/markdown")},
                timeout=60,
            )
        response.raise_for_status()
        payload = response.json() if response.content else {}
        if not payload.get("ok"):
            raise RuntimeError("Telegram did not accept the study report.")

    # ---- Rose
    def ask_rose(self, text):
        body = {"message": text, "source": "telegram"}
        r = requests.post(f"{self.rose_url}/chat", json=body, timeout=180)
        if r.status_code in (404, 405):                       # newer Rose versions only offer the streaming endpoint
            reply = ""
            with requests.post(f"{self.rose_url}/chat_stream", json=body, timeout=180, stream=True) as s:
                for line in s.iter_lines():
                    if not line:
                        continue
                    ev = json.loads(line)
                    if ev.get("error"):
                        return "Rose had a problem: " + str(ev["error"])[:200]
                    reply = ev.get("reply") or reply + (ev.get("t") or "")
            return reply
        j = r.json() if r.content else {}
        return j.get("reply") or ("Rose had a problem: " + str(j.get("error", r.status_code))[:200])

    def ask_vision(self, image_path, caption):
        from app import describe_telegram_image
        return describe_telegram_image(image_path, caption)

    def transcribe_audio(self, audio_path, mime_type):
        from app import transcribe_telegram_audio
        return transcribe_telegram_audio(audio_path, mime_type)

    def _download_file(self, file_path, destination, max_bytes):
        url = f"{API}/file/bot{self.token}/{file_path}"
        response = requests.get(url, stream=True, timeout=30)
        try:
            response.raise_for_status()
            content_length = response.headers.get("Content-Length")
            if content_length and int(content_length) > max_bytes:
                raise _MediaTooLarge
            size = 0
            with open(destination, "wb") as output:
                for chunk in response.iter_content(chunk_size=64 * 1024):
                    if not chunk:
                        continue
                    size += len(chunk)
                    if size > max_bytes:
                        raise _MediaTooLarge
                    output.write(chunk)
        finally:
            response.close()

    @staticmethod
    def _resize_image(source, destination):
        with Image.open(source) as opened:
            image = ImageOps.exif_transpose(opened)
            image.thumbnail((1600, 1600), Image.Resampling.LANCZOS)
            if image.mode in {"RGBA", "LA"} or "transparency" in image.info:
                rgba = image.convert("RGBA")
                flattened = Image.new("RGB", rgba.size, "white")
                flattened.paste(rgba, mask=rgba.getchannel("A"))
                image = flattened
            else:
                image = image.convert("RGB")
            image.save(destination, format="JPEG", quality=90, optimize=True)

    def _handle_image(self, chat_id, msg):
        photo = msg.get("photo")
        document = msg.get("document")
        if photo:
            image = max(photo, key=lambda item: (
                int(item.get("file_size") or 0),
                int(item.get("width") or 0) * int(item.get("height") or 0),
            ))
            extension = ".jpg"
        elif document:
            extension = Path(document.get("file_name", "")).suffix.lower()
            mime_type = (document.get("mime_type") or "").lower()
            if (extension not in IMAGE_EXTENSIONS
                    or (mime_type and mime_type not in IMAGE_MIME_TYPES[extension])):
                self.send(chat_id, "I can read JPG, PNG, or WebP images.")
                return
            image = document
        else:
            return

        now = self.clock()
        while self.photo_times and now - self.photo_times[0] >= PHOTO_WINDOW:
            self.photo_times.popleft()
        if len(self.photo_times) >= self.photos_per_hour:
            self.send(chat_id, "Photo limit reached. Try again later.")
            return
        self.photo_times.append(now)

        if int(image.get("file_size") or 0) > self.max_image_bytes:
            self.send(chat_id, "That image is too large. The limit is 10 MB.")
            return

        caption = (msg.get("caption") or "").strip() or DEFAULT_IMAGE_CAPTION
        category = self.blocked_category(caption)
        if category:
            self.send(chat_id, f"I won't do that from Telegram ({category}).")
            return

        temp_paths = []
        try:
            status, payload = self._api("getFile", file_id=image["file_id"])
            file_info = payload.get("result") or {}
            if status >= 300 or not payload.get("ok") or not file_info.get("file_path"):
                raise RuntimeError("Telegram could not provide the image file")
            if int(file_info.get("file_size") or 0) > self.max_image_bytes:
                self.send(chat_id, "That image is too large. The limit is 10 MB.")
                return

            with tempfile.NamedTemporaryFile(prefix="rose-telegram-", suffix=extension,
                                             delete=False) as source_file:
                source_path = source_file.name
            temp_paths.append(source_path)
            with tempfile.NamedTemporaryFile(prefix="rose-telegram-", suffix=".jpg",
                                             delete=False) as resized_file:
                resized_path = resized_file.name
            temp_paths.append(resized_path)

            self._download_file(file_info["file_path"], source_path, self.max_image_bytes)
            self._resize_image(source_path, resized_path)
            self._api("sendChatAction", http_timeout=10, chat_id=chat_id, action="typing")
            self.send(chat_id, self.ask_vision(resized_path, caption))
        except _MediaTooLarge:
            self.send(chat_id, "That image is too large. The limit is 10 MB.")
        except (requests.RequestException, subprocess.SubprocessError, OSError,
                Image.DecompressionBombError, RuntimeError,
                ValueError, TypeError, ImportError, KeyError) as error:
            self.log(f"[telegram] could not process image ({type(error).__name__})")
            self.send(chat_id, "I couldn't process that image. Please try again.")
        finally:
            for path in temp_paths:
                try:
                    os.unlink(path)
                except FileNotFoundError:
                    pass
                except OSError as error:
                    self.log(f"[telegram] could not remove temporary image file ({type(error).__name__})")

    @staticmethod
    def _audio_attachment(msg):
        voice = msg.get("voice")
        if voice:
            return voice, "audio/ogg", ".ogg"

        audio = msg.get("audio")
        document = msg.get("document")
        media = audio
        if media is None and document:
            extension = Path(document.get("file_name", "")).suffix.lower()
            mime_type = (document.get("mime_type") or "").split(";", 1)[0].strip().lower()
            if not mime_type.startswith("audio/") and extension not in AUDIO_MIME_BY_EXTENSION:
                return None
            media = document
        if not media:
            return None

        extension = Path(media.get("file_name", "")).suffix.lower()
        mime_type = (media.get("mime_type") or "").split(";", 1)[0].strip().lower()
        mime_type = AUDIO_MIME_ALIASES.get(mime_type, mime_type)
        if mime_type not in AUDIO_MIME_BY_EXTENSION.values():
            mime_type = AUDIO_MIME_BY_EXTENSION.get(extension, "")
        suffix = extension if extension in AUDIO_MIME_BY_EXTENSION else ".ogg"
        return media, mime_type, suffix

    def _handle_voice(self, chat_id, msg):
        attachment = self._audio_attachment(msg)
        if not attachment:
            return
        audio, mime_type, suffix = attachment

        now = self.clock()
        while self.voice_times and now - self.voice_times[0] >= VOICE_WINDOW:
            self.voice_times.popleft()
        if len(self.voice_times) >= self.voices_per_hour:
            self.send(chat_id, "Voice limit reached. Try again later.")
            return
        self.voice_times.append(now)

        try:
            duration = int(audio.get("duration") or 0)
        except (TypeError, ValueError):
            duration = 0
        if not duration:
            self.send(chat_id, VOICE_DURATION_UNAVAILABLE)
            return
        if duration > self.max_voice_duration:
            self.send(chat_id, "That audio is too long. The limit is 60 seconds.")
            return
        if int(audio.get("file_size") or 0) > self.max_voice_bytes:
            self.send(chat_id, "That audio is too large. The limit is 10 MB.")
            return
        if not mime_type:
            self.send(chat_id, "I can only transcribe supported audio files.")
            return

        temp_paths = []
        try:
            status, payload = self._api("getFile", file_id=audio["file_id"])
            file_info = payload.get("result") or {}
            if status >= 300 or not payload.get("ok") or not file_info.get("file_path"):
                raise RuntimeError("Telegram could not provide the audio file")
            if int(file_info.get("file_size") or 0) > self.max_voice_bytes:
                self.send(chat_id, "That audio is too large. The limit is 10 MB.")
                return

            with tempfile.NamedTemporaryFile(prefix="rose-telegram-", suffix=suffix,
                                             delete=False) as audio_file:
                audio_path = audio_file.name
            temp_paths.append(audio_path)

            self._download_file(file_info["file_path"], audio_path, self.max_voice_bytes)
            self._api("sendChatAction", http_timeout=10, chat_id=chat_id, action="typing")
            transcript = self.transcribe_audio(audio_path, mime_type).strip()
            if not transcript:
                self.send(chat_id, "I couldn't transcribe that audio. Please try again.")
                return
            transcript = " ".join(transcript.splitlines())
            self._handle_text(chat_id, transcript, reply_prefix=f"Heard: {transcript}\n")
        except _MediaTooLarge:
            self.send(chat_id, "That audio is too large. The limit is 10 MB.")
        except (requests.RequestException, OSError, RuntimeError, ValueError, TypeError,
                ImportError, KeyError) as error:
            self.log(f"[telegram] could not process audio ({type(error).__name__})")
            self.send(chat_id, "I couldn't process that audio. Please try again.")
        finally:
            for path in temp_paths:
                try:
                    os.unlink(path)
                except FileNotFoundError:
                    pass
                except OSError as error:
                    self.log(f"[telegram] could not remove temporary audio file ({type(error).__name__})")

    def _handle_study_upload(self, chat_id, document):
        from study_mode import MAX_STUDY_FILE_BYTES, StudyError

        temp_path = None
        try:
            from app import study_library

            study_library.can_accept_upload()
            if int(document.get("file_size") or 0) > MAX_STUDY_FILE_BYTES:
                raise StudyError("That file is too large. The limit is 20 MB.")
            status, payload = self._api("getFile", file_id=document["file_id"])
            file_info = payload.get("result") or {}
            if status >= 300 or not payload.get("ok") or not file_info.get("file_path"):
                raise RuntimeError("Telegram could not provide the study file")
            if int(file_info.get("file_size") or 0) > MAX_STUDY_FILE_BYTES:
                raise StudyError("That file is too large. The limit is 20 MB.")
            suffix = Path(document.get("file_name", "")).suffix.lower()
            with tempfile.NamedTemporaryFile(
                prefix="rose-study-upload-", suffix=suffix, delete=False
            ) as study_file:
                temp_path = study_file.name
            self._download_file(file_info["file_path"], temp_path, MAX_STUDY_FILE_BYTES)
            material = study_library.ingest_upload(
                temp_path, document.get("file_name", "upload")
            )
            reply = (
                f"Added {material['filename']} ({material['page_count']} page(s)). "
                f"Gemini vision was used for {material['vision_pages_used']} scanned page(s)."
            )
            if material["vision_pages_skipped"]:
                reply += (
                    f" Vision was limited to {material['vision_pages_used']} pages; "
                    f"{material['vision_pages_skipped']} scanned page(s) were not processed."
                )
            reply += (
                "\nTag this upload with /tag syllabus, /tag notes, /tag textbook, "
                "or /tag past_paper YEAR EXAM_TYPE. Tags apply to the oldest untagged upload."
            )
            self.send(chat_id, reply)
        except StudyError as error:
            self.send(chat_id, str(error))
        except _MediaTooLarge:
            self.send(chat_id, "That file is too large. The limit is 20 MB.")
        except (requests.RequestException, OSError, RuntimeError, ValueError, TypeError,
                ImportError, KeyError) as error:
            self.log(f"[telegram] could not process study upload ({type(error).__name__})")
            self.send(chat_id, "I couldn't process that study file. Please try again.")
        finally:
            if temp_path:
                try:
                    os.unlink(temp_path)
                except FileNotFoundError:
                    pass
                except OSError as error:
                    self.log(f"[telegram] could not remove temporary study file ({type(error).__name__})")

    def _handle_study_command(self, chat_id, text):
        from study_mode import StudyError

        category = self.blocked_category(text)
        if category:
            self.send(chat_id, f"I won't do that from Telegram ({category}).")
            return

        try:
            from app import study_library

            match = re.match(r"^/course(?:@\w+)?(?:\s+(.*))?$", text, re.I | re.S)
            if match:
                arguments = (match.group(1) or "").strip()
                parts = arguments.split(maxsplit=1)
                action = parts[0].lower() if parts else ""
                name = parts[1].strip() if len(parts) > 1 else ""
                if action == "new":
                    course = study_library.create_course(name)
                    reply = f"Created and selected course: {course['name']}."
                elif action == "list":
                    courses = study_library.list_courses()
                    reply = "\n".join(
                        f"{'* ' if course['active'] else ''}{course['name']} — "
                        f"{course['materials']} file(s), {course['pending_tags']} awaiting tag"
                        for course in courses
                    ) or "No courses yet. Create one with /course new <name>."
                elif action == "use":
                    course = study_library.select_course(name)
                    reply = f"Selected course: {course['name']}."
                elif action == "delete":
                    deleted = study_library.delete_course(name)
                    reply = f"Deleted course: {deleted}."
                else:
                    reply = (
                        "Usage: /course new <name>, /course list, "
                        "/course use <name>, or /course delete <name>."
                    )
            else:
                match = re.match(r"^/tag(?:@\w+)?(?:\s+(.*))?$", text, re.I | re.S)
                if match:
                    parts = (match.group(1) or "").strip().split(maxsplit=2)
                    tag = parts[0].lower() if parts else ""
                    if tag in {"past_paper", "past-paper"}:
                        if len(parts) < 3:
                            raise StudyError(
                                "Use /tag past_paper <year> <exam type>."
                            )
                        material = study_library.tag_next(
                            "past_paper", parts[1], parts[2]
                        )
                    else:
                        material = study_library.tag_next(tag)
                    reply = f"Tagged {material['filename']} as {material['kind']}."
                    if material["kind"] == "past_paper":
                        reply += f" Year: {material['year']}; exam type: {material['exam_type']}."
                else:
                    match = re.match(
                        r"^/analyze(?:@\w+)?(?:\s+(.*))?$", text, re.I | re.S
                    )
                    if not match or not (match.group(1) or "").strip():
                        reply = "Usage: /analyze <course name>."
                    else:
                        course_name = (match.group(1) or "").strip()
                        report = study_library.analyze(course_name)
                        safe_name = re.sub(
                            r"[^A-Za-z0-9_-]+", "-", course_name
                        ).strip("-")[:60] or "course"
                        temp_path = None
                        try:
                            with tempfile.NamedTemporaryFile(
                                mode="w", encoding="utf-8",
                                prefix="rose-study-report-", suffix=".md",
                                delete=False,
                            ) as report_file:
                                temp_path = report_file.name
                                report_file.write(report)
                            os.chmod(temp_path, 0o600)
                            self.send_document(
                                chat_id, temp_path, f"exam-analysis-{safe_name}.md"
                            )
                        finally:
                            if temp_path:
                                try:
                                    os.unlink(temp_path)
                                except FileNotFoundError:
                                    pass
                        return
        except StudyError as error:
            reply = str(error)
        except Exception as error:
            self.log(f"[telegram] study command failed ({type(error).__name__})")
            reply = "I couldn't complete that study request. Try again later."
        self.send(chat_id, reply)

    def status_text(self):
        parts = ["Rose is online."]
        for path, fmt in (("/quota", lambda j: f"Gemini today: {j.get('used', j.get('total_used', '?'))}/{j.get('budget', '?')}."),
                          ("/jobs/digest", lambda j: f"Projects: {j.get('running', 0)} running, {j.get('attention', 0)} need you.")):
            try:
                r = requests.get(self.rose_url + path, timeout=5)
                if r.status_code == 200:
                    parts.append(fmt(r.json()))
            except Exception:
                pass
        return " ".join(parts)

    def ask_research(self, topic):
        response = requests.post(
            self.rose_url + "/research_stream",
            json={"topic": topic},
            timeout=180,
            stream=True,
        )
        with response:
            if response.status_code != 200:
                body = response.json() if response.content else {}
                return "Rose had a problem: " + str(body.get("error", response.status_code))[:200]
            summary = ""
            for line in response.iter_lines():
                if not line:
                    continue
                event = json.loads(line)
                if event.get("error"):
                    return "Rose had a problem: " + str(event["error"])[:200]
                if event.get("summary"):
                    summary = event["summary"]
            return summary or "Research finished, but Rose didn't return a summary."

    def _slash_command(self, text):
        match = re.match(r"^/(research|note|remind)(?:@\w+)?(?:\s+(.*))?$", text,
                         re.I | re.S)
        if not match:
            return None
        command, argument = match.group(1).lower(), (match.group(2) or "").strip()
        if not argument:
            return f"Usage: /{command} <{'topic' if command == 'research' else 'text'}>"
        if command == "research":
            return self.ask_research(argument)
        if command == "note":
            return self.ask_rose(f"Create a note titled Telegram note with this text: {argument}")
        prefix = "Remind " if re.match(r"^(?:me|my)\b", argument, re.I) else "Remind me "
        return self.ask_rose(prefix + argument)

    # ---- one incoming update
    def blocked_category(self, text):
        for cat, pattern in SENSITIVE.items():
            if re.search(pattern, text, re.I) and cat not in self.unlock:
                return cat
        return None

    def _handle_text(self, chat_id, text, reply_prefix=""):
        now = self.clock()
        while self.sent_times and now - self.sent_times[0] > 60:
            self.sent_times.popleft()
        if len(self.sent_times) >= self.per_minute:
            self.send(chat_id, reply_prefix + "Slow down a little. Too many messages in a minute.")
            return
        self.sent_times.append(now)

        low = text.lower()
        command = low.split("@", 1)[0]
        if command in ("/start", "/help"):
            reply = ("I'm Rose. Message me like you would on your Mac: ask questions, \"research ...\", "
                     "set timers and reminders, start background projects, or control music and volume.\n"
                     "/research <topic>, /note <text>, /remind <text>, and /status are available.\n"
                     "/lock stops Telegram control until Rose restarts.")
            self.send(chat_id, reply_prefix + reply)
            return
        if command == "/status":
            self.send(chat_id, reply_prefix + self.status_text())
            return
        category = self.blocked_category(text)
        if category:
            reply = (f"I won't do that from Telegram ({category}). Messages here aren't end-to-end private, and a "
                     f"stolen phone could control your Mac. Do it on your Mac"
                     f"{'' if category in NEVER_UNLOCK else ', or unlock it on purpose with TELEGRAM_UNLOCK=' + category + ' in .env'}.")
            self.send(chat_id, reply_prefix + reply)
            return
        if re.match(r"^/design(?:@\w+)?(?:\s|$)", text, re.I):
            try:
                import design_tools
                reply = design_tools.handle_command(
                    text, deliver=lambda summary, path, filename: (
                        self.send(chat_id, summary),
                        self.send_document(chat_id, path, filename),
                    ))
            except Exception as error:
                self.log(f"[telegram] design command failed ({type(error).__name__})")
                reply = "I couldn't complete that design request. Try again later."
            if reply:
                self.send(chat_id, reply_prefix + reply)
            return
        try:
            self._api("sendChatAction", http_timeout=10, chat_id=chat_id, action="typing")
            reply = self._slash_command(text)
            if reply is None:
                reply = self.ask_rose(text)
        except Exception as error:
            self.log(f"[telegram] could not reach Rose: {type(error).__name__}")
            reply = "I couldn't reach Rose on your Mac. It may be asleep or restarting."
        self.send(chat_id, reply_prefix + reply)

    def handle(self, update):
        msg = update.get("message")
        if not msg or (msg.get("chat") or {}).get("type") != "private":
            return
        chat_id, uid = msg["chat"]["id"], (msg.get("from") or {}).get("id")
        text = (msg.get("text") or "").strip()

        if self.owner is None:                                # pairing mode: only help you find your id
            if text.lower().startswith("/start"):
                self.send(chat_id, f"Hi! To connect me, add this line to Rose's .env file and restart Rose:\n\n"
                                   f"TELEGRAM_CHAT_ID={uid}")
            return
        if uid != self.owner:                                 # a stranger: say nothing at all
            self.log(f"[telegram] ignored a message from an unknown account ({uid})")
            return

        low = text.lower()
        if low in ("/lock", "lock rose"):
            self.locked = True
            self.send(chat_id, "Locked. I'll ignore Telegram until Rose is restarted on your Mac.")
            return
        if self.locked:
            return
        if re.match(r"^/briefing(?:@\w+)?(?:\s|$)", text, re.I):
            try:
                import briefing_tools
                reply = briefing_tools.handle_command(text)
            except Exception as error:
                self.log(f"[telegram] briefing command failed ({type(error).__name__})")
                reply = "I couldn't update or send the briefing. Try again later."
            self.send(chat_id, reply or "Usage: /briefing now | time HH:MM | on | off | sections")
            return
        document = msg.get("document") or {}
        document_extension = Path(document.get("file_name", "")).suffix.lower()
        document_mime = (document.get("mime_type") or "").split(";", 1)[0].strip().lower()
        image_mimes = {mime for mime_types in IMAGE_MIME_TYPES.values() for mime in mime_types}
        has_image = bool(msg.get("photo") or (
            document and (document_extension in IMAGE_EXTENSIONS or document_mime in image_mimes)
        ))
        has_voice = bool(
            msg.get("voice") or msg.get("audio")
            or (document and (
                document_mime.startswith("audio/")
                or document_extension in AUDIO_MIME_BY_EXTENSION
            ))
        )
        has_study_document = bool(
            document and document_extension in {".pdf", ".txt", ".md"}
            and not has_image and not has_voice
        )
        if not text and not has_image and not has_voice and not has_study_document:
            self.send(chat_id, "I can read text, photos, audio, and course PDF/TXT/Markdown files.")
            return
        if self.clock() - msg.get("date", self.clock()) > self.max_age:
            self.send(chat_id, "That was sent while I was offline, so I skipped it. Send it again if you still want it.")
            return
        if has_image:
            self._handle_image(chat_id, msg)
            return
        if has_voice:
            self._handle_voice(chat_id, msg)
            return
        if has_study_document:
            self._handle_study_upload(chat_id, document)
            return
        if re.match(r"^/(?:course|tag|analyze)(?:@\w+)?(?:\s|$)", text, re.I):
            self._handle_study_command(chat_id, text)
            return
        self._handle_text(chat_id, text)

    # ---- the polling loop
    def poll_once(self, timeout=25):
        status, data = self._api("getUpdates", http_timeout=timeout + 15, offset=self.offset,
                                 timeout=timeout, allowed_updates=["message"])
        if status == 409:
            self.log("[telegram] another copy of Rose is already polling this bot; waiting")
            time.sleep(5)
            return 0
        if status == 401:
            raise RuntimeError("Telegram rejected the bot token. Check TELEGRAM_BOT_TOKEN.")
        n = 0
        for u in data.get("result", []):
            self.offset = u["update_id"] + 1                  # move on first, so a crash never replays a message
            if self.offset_file:
                try:
                    with open(self.offset_file, "w", encoding="utf-8") as f:
                        f.write(str(self.offset))
                except OSError:
                    pass
            self.handle(u)
            n += 1
        return n

    def run(self):
        delay = 2
        while True:
            try:
                self.poll_once()
                delay = 2
            except RuntimeError as e:
                self.log(f"[telegram] {e}")
                return
            except Exception as e:
                self.log(f"[telegram] connection problem ({type(e).__name__}); retrying in {delay}s")
                time.sleep(delay)
                delay = min(delay * 2, 60)


_started = None

_OFF_VALUES = {"off", "0", "false", "no", "disabled"}


def enabled():
    """Whether the Telegram bridge and its push notifications may run here.

    ROSE_TELEGRAM=off turns Telegram off on this machine, which is how the Mac
    runs without a bridge. When ROSE_TELEGRAM is unset, the bridge follows the
    bot token: no token means off, so a machine without credentials stays quiet.
    """
    if os.getenv("ROSE_TELEGRAM", "").strip().lower() in _OFF_VALUES:
        return False
    return bool(os.getenv("TELEGRAM_BOT_TOKEN", "").strip())


def start(rose_url=None):
    """Starts the bridge in the background if Telegram is enabled. Safe to call once at startup."""
    global _started
    if not enabled():
        return _started
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    if _started or not token:
        return _started
    b = Bridge(token, configured_owner_id(), rose_url or os.getenv("ROSE_URL", "http://127.0.0.1:5000"),
               max_age=int(os.getenv("TELEGRAM_MAX_AGE", "600")), unlock=os.getenv("TELEGRAM_UNLOCK", "").split(","),
               offset_file=OFFSET_FILE)
    print("[telegram] connected in " + ("owner-only mode." if b.owner else "pairing mode: press Start in your bot to get your chat id."))
    threading.Thread(target=b.run, daemon=True).start()
    _started = b
    return b