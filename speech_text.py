"""Small, conservative clean-up so text reads the way a person would say it.

This runs on the way to the voice engine, not to the model: replies stay as
written in the chat, but symbols and abbreviations are spoken naturally.
"""
import re

_URL = re.compile(r"https?://\S+", re.I)
_EMOJI = re.compile(
    "[" "\U0001F300-\U0001FAFF" "\U0001F1E6-\U0001F1FF"
    "\u2600-\u27BF" "\uFE0F" "\u200D" "]+")
_MARKDOWN = re.compile(r"[*_`]+")
_HEADING = re.compile(r"^\s{0,3}#{1,6}\s+", re.M)
_ABBREVIATIONS = [
    (re.compile(r"\be\.g\.,?\s*", re.I), "for example, "),
    (re.compile(r"\bi\.e\.,?\s*", re.I), "that is, "),
    (re.compile(r"\bvs\.?\b", re.I), "versus"),
    (re.compile(r"\betc\.\b", re.I), "et cetera"),
    (re.compile(r"\bDr\.\s*"), "Doctor "),
    (re.compile(r"\bMr\.\s*"), "Mister "),
    (re.compile(r"\bMrs\.\s*"), "Missus "),
    (re.compile(r"\bMs\.\s*"), "Miss "),
    (re.compile(r"\bProf\.\s*"), "Professor "),
]
_UNITS = [
    (re.compile(r"(\d)\s*°C\b"), r"\1 degrees Celsius"),
    (re.compile(r"(\d)\s*°F\b"), r"\1 degrees Fahrenheit"),
    (re.compile(r"(\d)\s*km\b"), r"\1 kilometers"),
    (re.compile(r"(\d)\s*kg\b"), r"\1 kilograms"),
    (re.compile(r"(\d)\s*cm\b"), r"\1 centimeters"),
    (re.compile(r"(\d)\s*mm\b"), r"\1 millimeters"),
    (re.compile(r"(\d)\s*ml\b"), r"\1 milliliters"),
]
_SYMBOLS = [
    (re.compile(r"\s*&\s*"), " and "),
    (re.compile(r"(\d)\s*%"), r"\1 percent"),
    (re.compile(r"(\d)\s*[–—]\s*(\d)"), r"\1 to \2"),
    (re.compile(r"\s*[—–]\s*"), ", "),
]


def normalize(text):
    """Return text that a TTS engine can read naturally."""
    value = str(text or "")
    if not value.strip():
        return ""
    value = _URL.sub("link", value)
    value = _EMOJI.sub("", value)
    value = _HEADING.sub("", value)
    value = _MARKDOWN.sub("", value)
    for pattern, replacement in _ABBREVIATIONS:
        value = pattern.sub(replacement, value)
    for pattern, replacement in _UNITS:
        value = pattern.sub(replacement, value)
    for pattern, replacement in _SYMBOLS:
        value = pattern.sub(replacement, value)
    value = re.sub(r"\.{3,}", "…", value)
    value = re.sub(r"\s+", " ", value)
    value = re.sub(r"\s+([,.;:!?])", r"\1", value)
    return value.strip()
