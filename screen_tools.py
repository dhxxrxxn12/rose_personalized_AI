"""Keyword-gated screen capture and visual question answering for Rose."""
import os
import re
import struct
import subprocess
import sys
import tempfile

from google.genai import types


SCREEN_TRIGGERS = [
    re.compile(r"\blook\s+at\s+my\s+screen\b", re.I),
    re.compile(r"\bsee\s+my\s+screen\b", re.I),
    re.compile(r"\bcheck\s+my\s+screen\b", re.I),
    re.compile(r"\bwhat(?:'|’)s\s+on\s+my\s+screen\b", re.I),
    re.compile(r"\bread\s+my\s+screen\b", re.I),
    re.compile(r"\bscreen\s+help\b", re.I),
    re.compile(r"\bscreen\b", re.I),
]

SCREEN_PERMISSION_MESSAGE = (
    "I couldn't read the screen. Grant Rose Screen Recording permission in "
    "System Settings > Privacy & Security > Screen Recording, then try again."
)
SCREEN_QUOTA_MESSAGE = "Gemini quota is used up, try again later"

_client = None
_model = ""
_generate_content = None


def configure(client, model, generate_content=None):
    global _client, _model, _generate_content
    _client = client
    _model = model
    _generate_content = generate_content


def matches_screen_trigger(text: str) -> bool:
    return any(trigger.search(str(text or "")) for trigger in SCREEN_TRIGGERS)


def _blank_bitmap(path):
    with open(path, "rb") as image:
        data = image.read()
    if len(data) < 54 or data[:2] != b"BM":
        raise ValueError("Invalid bitmap from sips.")
    offset = struct.unpack_from("<I", data, 10)[0]
    width, signed_height = struct.unpack_from("<ii", data, 18)
    bits_per_pixel = struct.unpack_from("<H", data, 28)[0]
    compression = struct.unpack_from("<I", data, 30)[0]
    height = abs(signed_height)
    if width < 1 or height < 1 or bits_per_pixel not in (24, 32) or compression != 0:
        raise ValueError("Unsupported bitmap from sips.")
    stride = ((width * bits_per_pixel + 31) // 32) * 4
    pixel_bytes = bits_per_pixel // 8
    pixels = []
    for row in range(height):
        y = row if signed_height < 0 else height - row - 1
        start = offset + y * stride
        for column in range(width):
            position = start + column * pixel_bytes
            pixels.append(data[position:position + 3])
    if not pixels:
        raise ValueError("Bitmap contains no pixels.")
    channels = zip(*pixels)
    return all(max(channel) - min(channel) <= 3 for channel in channels)


def _capture_is_blank(path):
    handle, bitmap_path = tempfile.mkstemp(prefix="rose-screen-check-", suffix=".bmp")
    os.close(handle)
    try:
        result = subprocess.run(
            ["sips", "-s", "format", "bmp", "-z", "16", "16", path, "--out", bitmap_path],
            capture_output=True, text=True, timeout=30,
        )
        if result.returncode != 0 or not os.path.exists(bitmap_path):
            raise RuntimeError("Could not check the captured screen.")
        return _blank_bitmap(bitmap_path)
    finally:
        try:
            os.remove(bitmap_path)
        except FileNotFoundError:
            pass


def look_at_screen(question: str) -> str:
    """Capture and inspect the screen for this request, without retaining its image."""
    if os.getenv("ROSE_HEADLESS", "").strip() == "1" or sys.platform != "darwin":
        return "That needs the Mac."
    if _client is None:
        return "Gemini is unavailable, so I couldn't inspect the screen."

    capture_handle, capture_path = tempfile.mkstemp(prefix="rose-screen-", suffix=".jpg")
    os.close(capture_handle)
    resized_path = None
    try:
        resized_handle, resized_path = tempfile.mkstemp(
            prefix="rose-screen-resized-", suffix=".jpg")
        os.close(resized_handle)
        try:
            captured = subprocess.run(
                ["screencapture", "-x", "-t", "jpg", capture_path],
                capture_output=True, text=True, timeout=30,
            )
        except (OSError, subprocess.SubprocessError):
            return SCREEN_PERMISSION_MESSAGE
        if (captured.returncode != 0 or not os.path.exists(capture_path)
                or os.path.getsize(capture_path) == 0):
            return SCREEN_PERMISSION_MESSAGE

        try:
            resized = subprocess.run(
                ["sips", "-Z", "1600", capture_path, "--out", resized_path],
                capture_output=True, text=True, timeout=30,
            )
        except (OSError, subprocess.SubprocessError):
            return SCREEN_PERMISSION_MESSAGE
        if (resized.returncode != 0 or not os.path.exists(resized_path)
                or os.path.getsize(resized_path) == 0):
            return SCREEN_PERMISSION_MESSAGE
        try:
            if _capture_is_blank(resized_path):
                return SCREEN_PERMISSION_MESSAGE
        except (OSError, subprocess.SubprocessError, RuntimeError, ValueError, struct.error):
            return SCREEN_PERMISSION_MESSAGE

        with open(resized_path, "rb") as image:
            image_part = types.Part.from_bytes(data=image.read(), mime_type="image/jpeg")
        generate_content = _generate_content or _client.models.generate_content
        response = generate_content(
            model=_model,
            contents=[question, image_part],
        )
        return (getattr(response, "text", None) or "").strip() or "I couldn't identify anything useful on the screen."
    finally:
        for path in (capture_path, resized_path):
            if path is None:
                continue
            try:
                os.remove(path)
            except FileNotFoundError:
                pass
