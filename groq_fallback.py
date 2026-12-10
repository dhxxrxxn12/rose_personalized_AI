"""Groq cloud fallback for Rose.

Gemini stays the primary model. When Gemini is out of quota, rate-limited, or
temporarily unavailable, this module lets Rose answer through Groq instead of
failing. It uses Groq's OpenAI-compatible endpoint and supports Rose's normal
tool calls, so timers, notes, search, email and the rest keep working.

Configuration lives in .env:
    GROQ_API_KEY          required for the fallback
    GROQ_MODEL            one model, or a comma-separated ladder
    GROQ_BASE_URL         defaults to https://api.groq.com/openai/v1
    GROQ_MAX_TOOL_ROUNDS  how many tool rounds before Rose must answer
    GROQ_HISTORY_TURNS    how many earlier turns to send
    GROQ_ALLOW_SENSITIVE  false keeps email/calendar data away from Groq
    GROQ_TIMEOUT          request timeout in seconds
    GROQ_MAX_TOKENS       maximum reply tokens

No SDK dependency; only requests, which Rose already installs.
"""
from __future__ import annotations

import inspect
import json
import os
import re
import threading
import time
import types
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Union, get_args, get_origin, get_type_hints

import requests

DEFAULT_MODEL = "openai/gpt-oss-120b,qwen/qwen3.8-27b,openai/gpt-oss-20b"
DEFAULT_BASE_URL = "https://api.groq.com/openai/v1"

# Email/calendar content can be kept away from Groq unless the owner opts in.
SENSITIVE_TOOLS = {
    "check_email", "read_email", "draft_reply", "draft_email",
    "list_events", "create_event", "morning_briefing",
}

# These actions are irreversible, so the fallback never performs them.
IRREVERSIBLE_TOOLS = {"press_send", "instagram_message"}

SENSITIVE_REQUEST = re.compile(
    r"\b(e-?mails?|inbox|gmail|calendar|events?|meetings?|appointments?|"
    r"draft(?: a)? (?:reply|email)|briefing|brief me)\b", re.I)
MEMORY_REQUEST = re.compile(
    r"\b(remember(?:ed)?|forget|recall|past conversations?|earlier conversations?|"
    r"what did we (?:talk|discuss|decide|agree|mention)|"
    r"what have we (?:talked|discussed|decided|agreed|mentioned))\b", re.I)


class GroqError(RuntimeError):
    """A Groq failure with a plain-English message for the HUD."""

    def __init__(self, message, kind="other", retry_after=None, status=None,
                 model=None):
        super().__init__(message)
        self.kind = kind
        self.retry_after = retry_after
        self.status = status
        self.model = model


@dataclass
class GroqResult:
    reply: str
    model: str
    tools: list[str] = field(default_factory=list)
    usage: dict = field(default_factory=dict)


def _env_bool(name, default=False):
    value = os.getenv(name)
    if value is None or not value.strip():
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _env_int(name, default):
    try:
        return int(os.getenv(name, default))
    except (TypeError, ValueError):
        return default


def _env_float(name, default):
    try:
        return float(os.getenv(name, default))
    except (TypeError, ValueError):
        return default


def _utc_day(ts=None):
    return datetime.fromtimestamp(ts or time.time(), timezone.utc).strftime("%Y-%m-%d")


def _next_utc_midnight_local():
    now = datetime.now(timezone.utc)
    nxt = (now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    local = nxt.astimezone()
    return local.strftime("%I:%M %p").lstrip("0")


def _json_type(annotation):
    if annotation is inspect.Parameter.empty or annotation is Any:
        return {"type": "string"}
    if annotation is str:
        return {"type": "string"}
    if annotation is bool:
        return {"type": "boolean"}
    if annotation is int:
        return {"type": "integer"}
    if annotation is float:
        return {"type": "number"}
    if annotation is dict:
        return {"type": "object"}

    origin = get_origin(annotation)
    args = get_args(annotation)
    if origin is Union or origin is types.UnionType:
        choices = [a for a in args if a is not type(None)]
        return _json_type(choices[0]) if choices else {"type": "string"}
    if origin in (list, tuple, set):
        item = _json_type(args[0]) if args else {"type": "string"}
        return {"type": "array", "items": item}
    if origin is dict:
        return {"type": "object"}
    return {"type": "string"}


def tool_schema(fn):
    """Build the OpenAI/Groq function schema from a Python tool's signature."""
    signature = inspect.signature(fn)
    try:
        hints = get_type_hints(fn)
    except Exception:
        hints = {}

    properties = {}
    required = []
    for name, parameter in signature.parameters.items():
        if parameter.kind in (parameter.VAR_POSITIONAL, parameter.VAR_KEYWORD):
            continue
        annotation = hints.get(name, parameter.annotation)
        prop = _json_type(annotation)
        prop["description"] = name.replace("_", " ")
        properties[name] = prop
        if parameter.default is inspect.Parameter.empty:
            required.append(name)

    return {
        "type": "function",
        "function": {
            "name": fn.__name__,
            "description": inspect.getdoc(fn) or fn.__name__.replace("_", " "),
            "parameters": {
                "type": "object",
                "properties": properties,
                "required": required,
            },
        },
    }


def _model_list(value):
    if isinstance(value, (list, tuple)):
        models = [str(m).strip() for m in value if str(m).strip()]
    else:
        models = [m.strip() for m in (value or "").split(",") if m.strip()]
    return models or [m.strip() for m in DEFAULT_MODEL.split(",")]


class GroqFallback:
    def __init__(self, api_key=None, models=None, base_url=None, max_tool_rounds=2,
                 history_turns=6, allow_sensitive=False, timeout=60, max_tokens=1000,
                 temperature=0.6, post=None, post_stream=None, clock=time.time):
        self.api_key = (api_key or "").strip()
        self.models = _model_list(models)
        self.base_url = (base_url or DEFAULT_BASE_URL).rstrip("/")
        self.max_tool_rounds = max(0, min(int(max_tool_rounds or 0), 4))
        self.history_turns = max(0, int(history_turns or 0))
        self.allow_sensitive = bool(allow_sensitive)
        self.timeout = max(5, float(timeout or 60))
        self.max_tokens = max(64, int(max_tokens or 700))
        self.temperature = float(temperature if temperature is not None else 0.6)
        self._post = post or requests.post
        # Streaming needs a live connection; tests pass a fake here.
        self._post_stream = post_stream or (post if post is not None else requests.post)
        self.clock = clock
        self._lock = threading.RLock()
        self._exhausted = {}
        self._cooldowns = {}
        self._missing = set()

    @property
    def configured(self):
        return bool(self.api_key)

    def _ready(self, model, now=None):
        now = now or self.clock()
        if model in self._missing:
            return False
        if self._exhausted.get(model) == _utc_day(now):
            return False
        return self._cooldowns.get(model, 0) <= now

    def available(self):
        if not self.configured:
            return False
        with self._lock:
            return any(self._ready(model) for model in self.models)

    def status(self):
        with self._lock:
            return {
                "configured": self.configured,
                "available": self.available(),
                "allow_sensitive": self.allow_sensitive,
                "models": [m for m in self.models if self._ready(m)],
            }

    def _allowed_tools(self, tools, allow_sensitive=None):
        sensitive_ok = self.allow_sensitive if allow_sensitive is None else bool(allow_sensitive)
        allowed = []
        for tool in tools:
            name = getattr(tool, "__name__", "")
            if not name or name in IRREVERSIBLE_TOOLS:
                continue
            if not sensitive_ok and name in SENSITIVE_TOOLS:
                continue
            allowed.append(tool)
        return allowed

    def _history_messages(self, history, allow_sensitive=None):
        messages = []
        if not history or not self.history_turns:
            return messages

        sensitive_ok = self.allow_sensitive if allow_sensitive is None else bool(allow_sensitive)
        if sensitive_ok:
            rows = history[-2 * self.history_turns:]
        else:
            turns = []
            index = 0
            while index < len(history):
                row = history[index]
                if row.get("role") != "user":
                    index += 1
                    continue
                turn = [row]
                index += 1
                if index < len(history) and history[index].get("role") == "model":
                    turn.append(history[index])
                    index += 1
                content = "\n".join(str(item.get("text") or "") for item in turn)
                if not any(item.get("groq_sensitive") for item in turn) \
                        and not SENSITIVE_REQUEST.search(content) \
                        and not MEMORY_REQUEST.search(content):
                    turns.append(turn)
            rows = [row for turn in turns[-self.history_turns:] for row in turn]

        for row in rows:
            role = "assistant" if row.get("role") == "model" else "user"
            text = row.get("text")
            if text:
                messages.append({"role": role, "content": str(text)})
        return messages

    def chat(self, text, history, system_prompt, tools, allow_sensitive=None,
             on_chunk=None):
        """Ask Groq, running Rose's tools when the model requests them.

        When on_chunk is given, the final answer is streamed to it as text
        arrives. Tool rounds are still resolved before any spoken content.
        """
        if not self.configured:
            raise GroqError("Groq isn't configured. Add GROQ_API_KEY to .env.", "auth")

        allowed = self._allowed_tools(tools, allow_sensitive)
        tool_map = {fn.__name__: fn for fn in allowed}
        schemas = [tool_schema(fn) for fn in allowed]

        messages = [{"role": "system", "content": system_prompt}]
        messages.extend(self._history_messages(history, allow_sensitive))
        messages.append({"role": "user", "content": text})

        emitted = [False]
        sink = None
        if on_chunk is not None:
            def sink(piece):
                emitted[0] = True
                on_chunk(piece)

        last_error = None
        for model in self.models:
            with self._lock:
                ready = self._ready(model)
            if not ready:
                continue
            try:
                return self._run_model(model, messages, schemas, tool_map, sink)
            except GroqError as error:
                last_error = error
                self._remember_error(model, error)
                # Once words have been spoken we can't silently restart on
                # another model, or the owner would hear the reply twice.
                if emitted[0]:
                    raise
                if error.kind in {"quota", "minute", "missing_model"}:
                    continue
                raise

        if last_error:
            raise last_error
        delay = self._soonest_cooldown()
        if delay:
            raise GroqError(
                f"Groq is cooling down. Try again in about {max(1, int(delay))} seconds.",
                "minute", retry_after=delay)
        raise GroqError(
            f"Groq's free limit is used up. It resets at {_next_utc_midnight_local()}.",
            "quota")

    def _soonest_cooldown(self):
        with self._lock:
            now = self.clock()
            waits = [until - now for until in self._cooldowns.values() if until > now]
        return min(waits) if waits else None

    def _remember_error(self, model, error):
        with self._lock:
            if error.kind == "quota":
                self._exhausted[model] = _utc_day(self.clock())
            elif error.kind == "minute":
                self._cooldowns[model] = self.clock() + max(1, float(error.retry_after or 30))
            elif error.kind == "missing_model":
                self._missing.add(model)

    def _run_model(self, model, messages, schemas, tool_map, on_chunk=None):
        conversation = list(messages)
        tool_names = list(tool_map)
        usage = {}

        for round_number in range(self.max_tool_rounds + 1):
            payload = {
                "model": model,
                "messages": conversation,
                "temperature": self.temperature,
                "max_completion_tokens": self.max_tokens,
            }
            if schemas:
                payload["tools"] = schemas
                payload["tool_choice"] = "auto" if round_number < self.max_tool_rounds else "none"

            if on_chunk is not None:
                message, usage = self._stream_request(model, payload, on_chunk)
            else:
                data = self._request(model, payload)
                usage = data.get("usage") or usage
                choices = data.get("choices") or []
                if not choices:
                    raise GroqError("Groq returned an empty response.", "other")
                message = choices[0].get("message") or {}

            calls = message.get("tool_calls") or []

            if not calls:
                reply = (message.get("content") or "").strip()
                if not reply:
                    raise GroqError("Groq returned an empty reply.", "other")
                return GroqResult(reply=reply, model=model, tools=tool_names, usage=usage)

            conversation.append({
                "role": "assistant",
                "content": message.get("content"),
                "tool_calls": calls,
            })
            for index, call in enumerate(calls):
                call_id = call.get("id") or f"call_{round_number}_{index}"
                call.setdefault("id", call_id)
                function = call.get("function") or {}
                name = function.get("name") or ""
                result = self._run_tool(name, function.get("arguments"), tool_map)
                conversation.append({
                    "role": "tool",
                    "tool_call_id": call_id,
                    "name": name,
                    "content": result,
                })

        raise GroqError("Groq used too many tool rounds for that request.", "other")

    def _run_tool(self, name, arguments, tool_map):
        fn = tool_map.get(name)
        if not fn:
            return f"The tool {name or '(unnamed)'} is not available in Groq fallback mode."
        if isinstance(arguments, dict):
            args = arguments
        else:
            try:
                args = json.loads(arguments or "{}")
            except (TypeError, ValueError):
                return f"The tool {name} received invalid arguments."
        if not isinstance(args, dict):
            return f"The tool {name} needs an object of arguments."
        try:
            result = fn(**args)
        except Exception as error:
            return f"The tool {name} failed: {error}"
        result = str(result)
        if len(result) > 8000:
            result = result[:8000] + "\n[result truncated]"
        return result

    def _request(self, model, payload):
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        url = self.base_url + "/chat/completions"
        try:
            response = self._post(url, headers=headers, json=payload, timeout=self.timeout)
        except requests.RequestException as error:
            raise GroqError("Groq couldn't be reached. Try again shortly.", "unavailable") from error

        try:
            data = response.json()
        except ValueError:
            data = None

        if response.status_code == 200 and isinstance(data, dict):
            return data
        raise self._response_error(model, response, data)

    def _stream_request(self, model, payload, on_chunk):
        """Send a streaming completion and yield content as it arrives.

        Returns the assembled assistant message (content plus any tool calls)
        so the caller can decide whether another round is needed.
        """
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        url = self.base_url + "/chat/completions"
        body = dict(payload)
        body["stream"] = True
        body["stream_options"] = {"include_usage": True}
        try:
            response = self._post_stream(
                url, headers=headers, json=body, timeout=self.timeout, stream=True)
        except requests.RequestException as error:
            raise GroqError("Groq couldn't be reached. Try again shortly.", "unavailable") from error

        if getattr(response, "status_code", 0) != 200:
            try:
                data = response.json()
            except Exception:
                data = None
            raise self._response_error(model, response, data)

        content = []
        calls = {}
        usage = {}
        saw_calls = False

        try:
            for raw in response.iter_lines():
                if not raw:
                    continue
                line = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else str(raw)
                line = line.strip()
                if not line.startswith("data:"):
                    continue
                data_text = line[5:].strip()
                if data_text == "[DONE]":
                    break
                try:
                    event = json.loads(data_text)
                except ValueError:
                    continue
                if event.get("usage"):
                    usage = event["usage"]
                choices = event.get("choices") or []
                if not choices:
                    continue
                delta = choices[0].get("delta") or {}
                piece = delta.get("content")
                if piece:
                    content.append(piece)
                    # Content before a tool call is unusual; if a tool call
                    # follows, stop speaking and let the tool round take over.
                    if not saw_calls:
                        on_chunk(piece)
                for call in delta.get("tool_calls") or []:
                    saw_calls = True
                    index = call.get("index", 0)
                    slot = calls.setdefault(index, {
                        "id": "", "type": "function",
                        "function": {"name": "", "arguments": ""},
                    })
                    if call.get("id"):
                        slot["id"] = call["id"]
                    function = call.get("function") or {}
                    if function.get("name"):
                        slot["function"]["name"] += function["name"]
                    if function.get("arguments"):
                        slot["function"]["arguments"] += function["arguments"]
        except requests.RequestException as error:
            raise GroqError("The Groq stream was cut off.", "unavailable") from error

        ordered = [calls[index] for index in sorted(calls)]
        message = {
            "role": "assistant",
            "content": "".join(content) or None,
        }
        if ordered:
            message["tool_calls"] = ordered
        return message, usage

    def _response_error(self, model, response, data):
        status = getattr(response, "status_code", 0)
        body = ""
        if isinstance(data, dict):
            body = str((data.get("error") or {}).get("message") or data.get("message") or "")
        if not body:
            body = str(getattr(response, "text", "") or "")
        low = body.lower()

        if status in {401, 403}:
            return GroqError(
                "Groq rejected the API key. Check GROQ_API_KEY in .env.", "auth", status=status)

        if status == 429:
            retry = self._retry_after(response, body)
            if re.search(r"\b(per day|daily|tokens per day|requests per day|tpd|rpd)\b", low):
                return GroqError(
                    f"Groq's free daily limit is used up. It resets at {_next_utc_midnight_local()}.",
                    "quota", retry_after=retry, status=status)
            wait = max(1, int(retry or 20))
            return GroqError(
                f"Groq is rate-limited. Try again in about {wait} seconds.",
                "minute", retry_after=retry or 20, status=status)

        if status == 404 or "model_not_found" in low or "does not exist" in low:
            return GroqError(f"Groq model {model} is unavailable.", "missing_model", status=status)

        if status == 413 or "context_length" in low or "too large" in low or "too many tokens" in low:
            return GroqError(
                "Groq rejected that because the conversation is too long. Try a shorter question.",
                "too_large", status=status)

        if status >= 500:
            return GroqError("Groq is unavailable right now. Try again shortly.", "unavailable", status=status)

        detail = re.sub(r"\s+", " ", body).strip()[:220]
        return GroqError(
            f"Groq rejected the request{': ' + detail if detail else '.'}",
            "other", status=status)

    @staticmethod
    def _retry_after(response, body):
        header = getattr(response, "headers", {}) or {}
        value = header.get("retry-after") or header.get("Retry-After")
        if value:
            try:
                return float(value)
            except (TypeError, ValueError):
                pass
        match = re.search(
            r"(?:try again|retry) in\s+([\d.]+)\s*(ms|milliseconds?|s|secs?|seconds?|m|mins?|minutes?)",
            body, re.I)
        if not match:
            return None
        value = float(match.group(1))
        unit = match.group(2).lower()
        if unit.startswith("ms") or unit.startswith("millisecond"):
            value /= 1000
        elif unit.startswith("m"):
            value *= 60
        return value


def from_env():
    return GroqFallback(
        api_key=os.getenv("GROQ_API_KEY"),
        models=os.getenv("GROQ_MODEL"),
        base_url=os.getenv("GROQ_BASE_URL", DEFAULT_BASE_URL),
        max_tool_rounds=_env_int("GROQ_MAX_TOOL_ROUNDS", 2),
        history_turns=_env_int("GROQ_HISTORY_TURNS", 6),
        allow_sensitive=_env_bool("GROQ_ALLOW_SENSITIVE", False),
        timeout=_env_float("GROQ_TIMEOUT", 60),
        max_tokens=_env_int("GROQ_MAX_TOKENS", 1000),
        temperature=_env_float("GROQ_TEMPERATURE", 0.6),
    )
