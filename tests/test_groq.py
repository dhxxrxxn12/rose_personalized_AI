import json
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import groq_fallback


class FakeResponse:
    def __init__(self, status=200, payload=None, text="", headers=None):
        self.status_code = status
        self._payload = payload
        self.text = text or (json.dumps(payload) if payload is not None else "")
        self.headers = headers or {}

    def json(self):
        if self._payload is None:
            raise ValueError("no json")
        return self._payload


class FakePost:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def __call__(self, url, headers=None, json=None, timeout=None):
        self.calls.append({"url": url, "headers": headers, "json": json, "timeout": timeout})
        if not self.responses:
            raise AssertionError("unexpected extra Groq request")
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


class FakeStreamResponse:
    def __init__(self, lines, status=200):
        self.status_code = status
        self._lines = lines

    def iter_lines(self):
        for line in self._lines:
            yield line.encode("utf-8") if isinstance(line, str) else line

    def json(self):
        raise ValueError("no json")


class FakeStreamPost:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def __call__(self, url, headers=None, json=None, timeout=None, stream=False):
        self.calls.append({"url": url, "headers": headers, "json": json,
                           "timeout": timeout, "stream": stream})
        if not self.responses:
            raise AssertionError("unexpected extra streaming request")
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


def current_time():
    """Get the current local time."""
    return "Monday 07 December 2026, 10:20 PM (IST)"


def check_email():
    """Read the owner's inbox."""
    return "private email"


def press_send():
    """Send the prepared message."""
    return "sent"


class GroqFallbackTests(unittest.TestCase):
    def test_tool_schema_handles_optional_and_list_types(self):
        def sample(name: str, count: int = 1, tags: list[str] | None = None) -> str:
            """A sample tool."""
            return "ok"

        schema = groq_fallback.tool_schema(sample)["function"]
        self.assertEqual(schema["name"], "sample")
        self.assertEqual(schema["parameters"]["required"], ["name"])
        self.assertEqual(schema["parameters"]["properties"]["count"]["type"], "integer")
        self.assertEqual(schema["parameters"]["properties"]["tags"]["type"], "array")
        self.assertEqual(schema["parameters"]["properties"]["tags"]["items"]["type"], "string")

    def test_tool_round_executes_and_feeds_result_back(self):
        first = FakeResponse(payload={
            "choices": [{"message": {"role": "assistant", "content": None, "tool_calls": [
                {"id": "call_1", "type": "function",
                 "function": {"name": "current_time", "arguments": "{}"}}
            ]}}],
            "usage": {"total_tokens": 10},
        })
        second = FakeResponse(payload={
            "choices": [{"message": {"role": "assistant", "content": "It's 10:20 PM."}}],
            "usage": {"total_tokens": 20},
        })
        post = FakePost([first, second])
        provider = groq_fallback.GroqFallback(
            api_key="test", models=["test-model"], post=post,
            max_tool_rounds=2, history_turns=2, allow_sensitive=False)

        result = provider.chat("What time is it?", [], "You are Rose.", [current_time])

        self.assertEqual(result.reply, "It's 10:20 PM.")
        self.assertEqual(result.model, "test-model")
        self.assertIn("current_time", result.tools)
        self.assertEqual(post.calls[0]["json"]["tool_choice"], "auto")
        tool_messages = [m for m in post.calls[1]["json"]["messages"] if m["role"] == "tool"]
        self.assertEqual(len(tool_messages), 1)
        self.assertIn("10:20 PM", tool_messages[0]["content"])

    def test_sensitive_tools_are_removed_when_disabled(self):
        provider = groq_fallback.GroqFallback(
            api_key="test", models=["test-model"], allow_sensitive=False)
        allowed = provider._allowed_tools([current_time, check_email, press_send])
        self.assertEqual([fn.__name__ for fn in allowed], ["current_time"])

    def test_sensitive_prior_history_is_excluded_when_disabled(self):
        post = FakePost([FakeResponse(payload={
            "choices": [{"message": {"role": "assistant", "content": "Here is an explanation."}}],
            "usage": {},
        })])
        provider = groq_fallback.GroqFallback(
            api_key="test", models=["test-model"], post=post,
            history_turns=3, allow_sensitive=False)
        history = [
            {"role": "user", "text": "Explain the tides."},
            {"role": "model", "text": "The moon's gravity moves ocean water."},
            {"role": "user", "text": "Read the latest email from Alex."},
            {"role": "model", "text": "PRIVATE_EMAIL_CONTENT"},
            {"role": "user", "text": "A personal note.", "groq_sensitive": True},
            {"role": "model", "text": "PRIVATE_MEMORY_CONTENT", "groq_sensitive": True},
            {"role": "user", "text": "Why is the sky blue?"},
            {"role": "model", "text": "Sunlight scatters in the atmosphere."},
        ]

        provider.chat("Explain the color of sunsets.", history, "system", [])

        messages = post.calls[0]["json"]["messages"]
        contents = [message["content"] for message in messages]
        self.assertIn("The moon's gravity moves ocean water.", contents)
        self.assertIn("Sunlight scatters in the atmosphere.", contents)
        self.assertFalse(any("PRIVATE_EMAIL_CONTENT" in text for text in contents))
        self.assertFalse(any("PRIVATE_MEMORY_CONTENT" in text for text in contents))

    def test_sensitive_prior_history_remains_when_enabled(self):
        provider = groq_fallback.GroqFallback(
            api_key="test", models=["test-model"], allow_sensitive=True)
        history = [
            {"role": "user", "text": "Read my email."},
            {"role": "model", "text": "PRIVATE_EMAIL_CONTENT", "groq_sensitive": True},
        ]

        messages = provider._history_messages(history)

        self.assertEqual([message["content"] for message in messages],
                         ["Read my email.", "PRIVATE_EMAIL_CONTENT"])

    def test_irreversible_tools_are_always_removed(self):
        provider = groq_fallback.GroqFallback(
            api_key="test", models=["test-model"], allow_sensitive=True)
        allowed = provider._allowed_tools([current_time, check_email, press_send])
        self.assertEqual([fn.__name__ for fn in allowed], ["current_time", "check_email"])

    def test_daily_limit_moves_to_next_model(self):
        limited = FakeResponse(
            status=429,
            payload={"error": {"message": "Rate limit reached: tokens per day exceeded"}},
            headers={"retry-after": "60"})
        ok = FakeResponse(payload={
            "choices": [{"message": {"role": "assistant", "content": "hello"}}],
            "usage": {},
        })
        post = FakePost([limited, ok])
        provider = groq_fallback.GroqFallback(
            api_key="test", models=["first", "second"], post=post, allow_sensitive=False)

        result = provider.chat("hi", [], "system", [])

        self.assertEqual(result.reply, "hello")
        self.assertEqual(result.model, "second")
        self.assertEqual(provider._exhausted["first"], groq_fallback._utc_day())

    def test_no_key_is_not_available(self):
        provider = groq_fallback.GroqFallback(api_key="", models=["test-model"])
        self.assertFalse(provider.configured)
        self.assertFalse(provider.available())
        with self.assertRaises(groq_fallback.GroqError) as raised:
            provider.chat("hi", [], "system", [])
        self.assertEqual(raised.exception.kind, "auth")

    def test_empty_reply_is_an_error(self):
        provider = groq_fallback.GroqFallback(
            api_key="test", models=["test-model"],
            post=FakePost([FakeResponse(payload={
                "choices": [{"message": {"role": "assistant", "content": ""}}],
            })]))
        with self.assertRaises(groq_fallback.GroqError):
            provider.chat("hi", [], "system", [])

    def test_streaming_forwards_text_as_it_arrives(self):
        stream = FakeStreamPost([FakeStreamResponse([
            'data: {"choices":[{"delta":{"content":"Hello"}}]}',
            '',
            'data: {"choices":[{"delta":{"content":" there."}}]}',
            'data: [DONE]',
        ])])
        provider = groq_fallback.GroqFallback(
            api_key="test", models=["test-model"], post=FakePost([]),
            post_stream=stream, allow_sensitive=False)

        chunks = []
        result = provider.chat("hi", [], "system", [], on_chunk=chunks.append)

        self.assertEqual(result.reply, "Hello there.")
        self.assertEqual(chunks, ["Hello", " there."])
        self.assertTrue(stream.calls[0]["json"]["stream"])

    def test_streaming_reassembles_tool_calls_before_the_answer(self):
        tool_round = FakeStreamResponse([
            'data: {"choices":[{"delta":{"tool_calls":[{"index":0,"id":"call_1",'
            '"type":"function","function":{"name":"current_time","arguments":""}}]}}]}',
            'data: {"choices":[{"delta":{"tool_calls":[{"index":0,'
            '"function":{"arguments":"{}"}}]}}]}',
            'data: [DONE]',
        ])
        answer_round = FakeStreamResponse([
            'data: {"choices":[{"delta":{"content":"It\'s 10:20 PM."}}]}',
            'data: [DONE]',
        ])
        stream = FakeStreamPost([tool_round, answer_round])
        provider = groq_fallback.GroqFallback(
            api_key="test", models=["test-model"], post=FakePost([]),
            post_stream=stream, max_tool_rounds=2, allow_sensitive=False)

        chunks = []
        result = provider.chat("What time is it?", [], "system", [current_time],
                               on_chunk=chunks.append)

        self.assertEqual(result.reply, "It's 10:20 PM.")
        self.assertEqual(chunks, ["It's 10:20 PM."])
        tool_messages = [m for m in stream.calls[1]["json"]["messages"] if m["role"] == "tool"]
        self.assertEqual(len(tool_messages), 1)
        self.assertIn("10:20 PM", tool_messages[0]["content"])



class NoGeminiGuard:
    def pick_model(self, important=False):
        return None

    def status(self):
        return {"day": "2026-12-07", "used": 200, "budget": 200, "pct": 100,
                "total_used": 200, "resets": "1:30 PM tomorrow", "all_used_up": True}


class AvailableGeminiGuard:
    def pick_model(self, important=False):
        return "fake-gemini"

    def status(self):
        return {"day": "2026-12-07", "used": 10, "budget": 200, "pct": 5,
                "total_used": 10, "resets": "1:30 PM tomorrow", "all_used_up": False}


class FakeGroq:
    configured = True
    allow_sensitive = False
    history_turns = 6

    def __init__(self, error=None, reply="Because of Rayleigh scattering."):
        self.calls = []
        self.error = error
        self.reply = reply

    def chat(self, text, history, system_prompt, tools, on_chunk=None):
        self.calls.append({"text": text, "tools": [fn.__name__ for fn in tools],
                           "streamed": on_chunk is not None})
        if self.error:
            raise self.error
        if on_chunk is not None:
            # Split the reply the way a real provider streams it.
            words = self.reply.split(" ")
            for index, word in enumerate(words):
                piece = word if index == 0 else " " + word
                on_chunk(piece)
        return groq_fallback.GroqResult(
            reply=self.reply, model="fake-groq", tools=["current_time"])


class FakeSession:
    def send_message(self, text):
        return SimpleNamespace(text="Gemini answer")


class AppRoutingTests(unittest.TestCase):
    def setUp(self):
        import app
        # Each test starts with an empty reply cache so a Gemini answer from an
        # earlier test can't satisfy a later Groq-primary request.
        app.reply_cache.data.clear()

    def test_normal_chat_uses_groq_without_calling_gemini(self):
        import app

        fake = FakeGroq()
        with patch.object(app, "groq", fake), \
             patch.object(app, "client", object()), \
             patch.object(app, "new_gemini_chat", side_effect=AssertionError("Gemini should not run")), \
             patch.object(app, "_after_turn"):
            payload = app._process_message("Explain why the sky is blue", "groq-primary")

        self.assertEqual(payload["provider"], "groq")
        self.assertEqual(payload["groq_route"], "primary")
        self.assertEqual(payload["reply"], "Because of Rayleigh scattering.")
        self.assertEqual(fake.calls[0]["text"], "Explain why the sky is blue")

    def test_groq_failure_falls_through_to_gemini(self):
        import app

        fake = FakeGroq(error=groq_fallback.GroqError("Groq is down", "unavailable"))
        with patch.object(app, "guard", AvailableGeminiGuard()), \
             patch.object(app, "groq", fake), \
             patch.object(app, "client", object()), \
             patch.object(app, "new_gemini_chat", return_value=(FakeSession(), [])), \
             patch.object(app, "_after_turn"):
            payload = app._process_message("Explain why the sky is blue", "groq-failed")

        self.assertEqual(payload["provider"], "gemini")
        self.assertEqual(payload["reply"], "Gemini answer")
        self.assertEqual(len(fake.calls), 1)

    def test_sensitive_request_uses_gemini_not_groq(self):
        import app

        fake = FakeGroq()
        with patch.object(app, "guard", AvailableGeminiGuard()), \
             patch.object(app, "groq", fake), \
             patch.object(app, "client", object()), \
             patch.object(app, "new_gemini_chat", return_value=(FakeSession(), [])), \
             patch.object(app, "_after_turn"):
            payload = app._process_message("Check my email", "sensitive-gemini")

        self.assertEqual(payload["provider"], "gemini")
        self.assertEqual(payload["reply"], "Gemini answer")
        self.assertFalse(fake.calls)

    def test_private_or_research_turns_stay_on_gemini(self):
        import app

        self.assertFalse(app._groq_primary_allowed("research the latest iPhone reviews"))
        self.assertFalse(app._groq_primary_allowed("What's on my schedule today?"))
        self.assertFalse(app._groq_primary_allowed("Check my email"))
        self.assertTrue(app._groq_primary_allowed("Explain why the sky is blue"))
        self.assertTrue(app._groq_primary_allowed("remind me in 10 minutes to stretch"))

    def test_background_job_never_reaches_groq(self):
        import app

        fake = FakeGroq()
        job = {"id": "job-1", "title": "Compare laptops", "status": "queued"}
        with patch.object(app, "groq", fake), \
             patch.object(app, "job_store") as store, \
             patch.object(app, "_after_turn"):
            store.create_job.return_value = job
            payload = app._process_message(
                "Research laptops and keep working on it in the background", "bg-groq")

        self.assertEqual(payload["provider"], "instant")
        self.assertEqual(payload["job"]["id"], "job-1")
        self.assertFalse(fake.calls)

    def test_sensitive_request_without_gemini_does_not_reach_groq(self):
        import app

        fake = FakeGroq()
        with patch.object(app, "guard", NoGeminiGuard()), \
             patch.object(app, "groq", fake), \
             patch.object(app, "client", None), \
             patch.object(app, "_after_turn"):
            payload = app._process_message("Check my email", "fallback-sensitive")

        self.assertEqual(payload["provider"], "instant")
        self.assertFalse(fake.calls)
        self.assertIn("GROQ_ALLOW_SENSITIVE=true", payload["reply"])


class StreamingRouteTests(unittest.TestCase):
    def setUp(self):
        import app
        self.app = app
        app.reply_cache.data.clear()

    def test_chat_stream_sends_incremental_pieces(self):
        import app

        fake = FakeGroq(reply="Because of Rayleigh scattering.")
        with patch.object(app, "groq", fake), \
             patch.object(app, "client", object()), \
             patch.object(app, "_after_turn"):
            response = app.app.test_client().post(
                "/chat_stream", json={"message": "Explain why the sky is blue",
                                      "turn_id": "stream-1"})

        messages = [json.loads(line) for line in response.data.decode().splitlines() if line.strip()]
        pieces = [m["t"] for m in messages if "t" in m]
        done = messages[-1]

        self.assertGreater(len(pieces), 1)
        self.assertEqual("".join(pieces), "Because of Rayleigh scattering.")
        self.assertTrue(done["done"])
        self.assertEqual(done["provider"], "groq")
        self.assertTrue(fake.calls[0]["streamed"])

    def test_instant_reply_still_arrives_as_one_piece(self):
        import app

        fake = FakeGroq()
        with patch.object(app, "groq", fake), \
             patch.object(app, "client", object()), \
             patch.object(app, "_after_turn"):
            # A cached reply takes the instant path and never reaches Groq.
            app.reply_cache.put("hello rose", "Cached hello.")
            response = app.app.test_client().post(
                "/chat_stream", json={"message": "hello rose", "turn_id": "stream-2"})

        messages = [json.loads(line) for line in response.data.decode().splitlines() if line.strip()]
        pieces = [m["t"] for m in messages if "t" in m]

        self.assertEqual(pieces, ["Cached hello."])
        self.assertTrue(messages[-1]["done"])
        self.assertFalse(fake.calls)


if __name__ == "__main__":
    unittest.main()
