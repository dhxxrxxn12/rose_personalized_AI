import json
import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import memory_store


def temp_store(test):
    directory = tempfile.mkdtemp(prefix="rose-memory-")
    test.addCleanup(lambda: __import__("shutil").rmtree(directory, ignore_errors=True))
    return memory_store.Memory(
        os.path.join(directory, "memory.json"),
        os.path.join(directory, "memory_settings.json"))


class MemoryStorageTests(unittest.TestCase):
    def test_legacy_list_is_migrated(self):
        store = temp_store(self)
        with open(store.path, "w", encoding="utf-8") as handle:
            json.dump(["Owner's name is Dharun", {"fact": "Owner likes tea", "added": "2026-01-02"}], handle)

        migrated = memory_store.Memory(store.path, store.settings_path)

        self.assertEqual(migrated.count(), 2)
        first = migrated.all()[0]
        self.assertEqual(first["fact"], "Owner's name is Dharun")
        self.assertTrue(first["id"])
        self.assertEqual(first["source"], "manual")
        self.assertEqual(migrated.all()[1]["added"], "2026-01-02")

    def test_exact_duplicate_is_ignored(self):
        store = temp_store(self)
        store.add("Owner likes tea", source="manual")
        result = store.add("owner likes tea.", source="manual")

        self.assertEqual(result["action"], "duplicate")
        self.assertEqual(store.count(), 1)

    def test_near_duplicate_merges(self):
        store = temp_store(self)
        store.add("Owner's sister is Anu", source="auto")
        result = store.add("Owner's sister is Anu Kumar", source="auto")

        self.assertEqual(result["action"], "merged")
        self.assertEqual(store.count(), 1)
        self.assertEqual(store.all()[0]["fact"], "Owner's sister is Anu Kumar")

    def test_negated_fact_is_not_merged_into_its_opposite(self):
        store = temp_store(self)
        store.add("Owner eats meat", source="auto")
        result = store.add("Owner does not eat meat", source="auto")

        self.assertEqual(result["action"], "added")
        self.assertEqual(store.count(), 2)

    def test_auto_never_overwrites_a_manual_fact(self):
        store = temp_store(self)
        store.add("Owner likes tea", source="manual")
        result = store.add("Owner likes tea a lot", source="auto")

        self.assertEqual(result["action"], "duplicate")
        self.assertEqual(store.all()[0]["fact"], "Owner likes tea")

    def test_replaces_supersedes_the_named_fact(self):
        store = temp_store(self)
        store.add("Owner works at Acme", source="manual")
        result = store.add("Owner works at Globex", source="manual",
                           replaces="Owner works at Acme")

        self.assertEqual(result["action"], "replaced")
        self.assertEqual(store.count(), 1)
        self.assertEqual(store.all()[0]["fact"], "Owner works at Globex")

    def test_secrets_are_rejected(self):
        store = temp_store(self)
        for text in ("Owner's password is hunter2",
                     "Owner's card number is 4111 1111 1111 1111",
                     "Owner's email is dharun@example.com"):
            with self.subTest(text=text):
                result = store.add(text, source="manual")
                self.assertEqual(result["action"], "rejected")
        self.assertEqual(store.count(), 0)

    def test_sensitive_facts_are_flagged(self):
        store = temp_store(self)
        store.add("Owner takes medication for allergies")
        store.add("Owner's sister is Anu", category="person")

        facts = {fact["fact"]: fact for fact in store.all()}
        self.assertTrue(facts["Owner takes medication for allergies"]["sensitive"])
        self.assertFalse(facts["Owner's sister is Anu"]["sensitive"])

    def test_pin_and_delete(self):
        store = temp_store(self)
        fact = store.add("Owner is learning Spanish", source="manual")["fact"]

        self.assertTrue(store.set_pinned(fact["id"], True))
        self.assertTrue(store.get(fact["id"])["pinned"])
        self.assertTrue(store.delete(fact["id"]))
        self.assertEqual(store.count(), 0)

    def test_forget_matches_text(self):
        store = temp_store(self)
        store.add("Owner's sister is Anu", source="manual")
        store.add("Owner likes tea", source="manual")

        self.assertEqual(store.forget("sister"), 1)
        self.assertEqual(store.bullets(), ["Owner likes tea"])

    def test_capture_budget_is_capped(self):
        store = temp_store(self)
        with patch.object(memory_store, "CAPTURE_LIMIT", 1):
            self.assertTrue(store.capture_budget())
            store.record_capture()
            self.assertFalse(store.capture_budget())

        reopened = memory_store.Memory(store.path, store.settings_path)
        with patch.object(memory_store, "CAPTURE_LIMIT", 1):
            self.assertFalse(reopened.capture_budget())

    def test_auto_setting_persists(self):
        store = temp_store(self)
        self.assertTrue(store.auto_enabled)
        store.auto_enabled = False

        reopened = memory_store.Memory(store.path, store.settings_path)
        self.assertFalse(reopened.auto_enabled)


class MemoryRetrievalTests(unittest.TestCase):
    def setUp(self):
        self.store = temp_store(self)
        self.store.add("Owner's sister is Anu", category="person")
        self.store.add("Owner prefers window seats", category="preference")
        self.store.add("Owner takes medication for allergies", category="health")
        self.store.add("Owner works at Acme", category="work")

    def test_relevant_fact_comes_first(self):
        block = self.store.prompt_block("what is my sister's name")
        self.assertEqual(block.splitlines()[0], "- Owner's sister is Anu")

    def test_pinned_fact_always_leads(self):
        target = next(fact for fact in self.store.all() if "Acme" in fact["fact"])
        self.store.set_pinned(target["id"], True)

        block = self.store.prompt_block("what is my sister's name")
        self.assertEqual(block.splitlines()[0], "- Owner works at Acme")

    def test_sensitive_facts_can_be_withheld(self):
        block = self.store.prompt_block("anything", include_sensitive=False)
        self.assertNotIn("medication", block)
        self.assertIn("sister", block)

    def test_search_ranks_matching_facts(self):
        hits = self.store.search("window seat", limit=2)
        self.assertEqual(hits[0]["fact"], "Owner prefers window seats")

    def test_search_history_finds_earlier_turns(self):
        history = [
            {"role": "user", "text": "I'm thinking about buying a new laptop", "ts": 1},
            {"role": "model", "text": "What kind of laptop do you need?", "ts": 2},
            {"role": "user", "text": "What's the weather like?", "ts": 3},
        ]
        hits = self.store.search_history(history, "laptop")
        self.assertEqual(len(hits), 2)
        self.assertEqual(hits[0]["role"], "you")


class LearningGateTests(unittest.TestCase):
    def test_declarative_personal_statements_are_learned(self):
        for text in ("My sister's name is Anu",
                     "I prefer short replies in the morning",
                     "From now on call me Dharun"):
            with self.subTest(text=text):
                self.assertTrue(memory_store.should_learn(text))

    def test_questions_reminders_and_secrets_are_skipped(self):
        for text in ("What's my sister's name?",
                     "remind me to call mom at 5",
                     "My password is hunter2",
                     "open Spotify",
                     "Hello Rose"):
            with self.subTest(text=text):
                self.assertFalse(memory_store.should_learn(text))

    def test_parse_facts_filters_bad_items(self):
        payload = json.dumps({"facts": [
            {"text": "Owner's cat is Mochi", "category": "person", "sensitive": False},
            {"text": "Owner's password is hunter2", "category": "general"},
            {"text": "hi"},
            {"text": "Owner is training for a half marathon", "category": "made-up",
             "sensitive": False},
        ]})
        items = memory_store.parse_facts(payload)

        self.assertEqual([item["text"] for item in items],
                         ["Owner's cat is Mochi", "Owner is training for a half marathon"])
        self.assertEqual(items[1]["category"], "general")


class MemoryAppTests(unittest.TestCase):
    def setUp(self):
        import app
        self.app = app
        self.store = temp_store(self)
        patcher = patch.object(app, "mem", self.store)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.client = app.app.test_client()

    def test_memory_endpoints_round_trip(self):
        added = self.client.post("/memory/add",
                                 json={"text": "Owner's sister is Anu"})
        self.assertEqual(added.status_code, 200)
        payload = added.get_json()
        self.assertEqual(payload["count"], 1)
        self.assertEqual(payload["facts"][0]["fact"], "Owner's sister is Anu")

        fact_id = payload["facts"][0]["id"]
        pinned = self.client.post("/memory/pin", json={"id": fact_id, "pinned": True})
        self.assertTrue(pinned.get_json()["facts"][0]["pinned"])

        deleted = self.client.post("/memory/delete", json={"id": fact_id})
        self.assertEqual(deleted.get_json()["count"], 0)

    def test_rejected_memory_returns_an_error(self):
        response = self.client.post("/memory/add", json={"text": "My password is hunter2"})
        self.assertEqual(response.status_code, 400)
        self.assertIn("passwords", response.get_json()["error"])

    def test_auto_toggle(self):
        response = self.client.post("/memory/auto", json={"enabled": False})
        self.assertFalse(response.get_json()["auto"])

    def test_system_prompt_includes_relevant_memory(self):
        self.store.add("Owner's sister is Anu", category="person")
        prompt = self.app.system_prompt("what is my sister's name")
        self.assertIn("Owner's sister is Anu", prompt)

    def test_system_prompt_hides_private_facts_from_groq(self):
        self.store.add("Owner takes medication for allergies", category="health")
        prompt = self.app.system_prompt("anything", include_sensitive=False)
        self.assertNotIn("medication", prompt)


class FakeModels:
    def __init__(self, text, fail_first=0):
        self.text = text
        self.fail_first = fail_first
        self.calls = []

    def generate_content(self, **kwargs):
        self.calls.append(kwargs)
        if len(self.calls) <= self.fail_first:
            raise RuntimeError("503 UNAVAILABLE. model is experiencing high demand")
        return SimpleNamespace(text=self.text)


class FakeGuard:
    def __init__(self):
        self.recorded = []

    def usable(self, model, important=False):
        return True

    def pick_model(self, important=False):
        return "fake-model"

    def wait_seconds(self, model):
        return 0

    def record(self, model, n=1):
        self.recorded.append(model)

    def handle_error(self, model, error):
        return {"kind": "other", "retry_after": None}


class CaptureTests(unittest.TestCase):
    def setUp(self):
        import app
        self.app = app
        self.store = temp_store(self)
        self.models = FakeModels(json.dumps({"facts": [
            {"text": "Owner's sister is Anu", "category": "person", "sensitive": False},
            {"text": "Owner's password is hunter2", "category": "general"},
        ]}))
        self.guard = FakeGuard()
        for patcher in (patch.object(app, "mem", self.store),
                        patch.object(app, "client", SimpleNamespace(models=self.models)),
                        patch.object(app, "guard", self.guard)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_capture_saves_valid_facts_and_drops_secrets(self):
        self.app._capture_memory("My sister's name is Anu", "Nice, noted.")

        self.assertEqual(self.store.count(), 1)
        self.assertEqual(self.store.all()[0]["fact"], "Owner's sister is Anu")
        self.assertEqual(len(self.guard.recorded), 1)

    def test_capture_retries_the_ladder_after_a_503(self):
        self.models.fail_first = 1
        self.app._capture_memory("My sister's name is Anu", "Nice, noted.")

        self.assertEqual(self.store.count(), 1)
        self.assertEqual(len(self.models.calls), 2)
        self.assertEqual(len(self.guard.recorded), 1)

    def test_after_turn_keeps_recent_history_and_drops_the_oldest(self):
        hist = [{"role": "user", "text": "oldest", "ts": 1},
                {"role": "model", "text": "old reply", "ts": 2},
                {"role": "user", "text": "recent", "ts": 3},
                {"role": "model", "text": "recent reply", "ts": 4}]
        with patch.object(self.app, "HISTORY_KEEP_TURNS", 2), \
             patch.object(self.app, "history", hist), \
             patch.object(self.app, "_save"), \
             patch.object(self.app, "_schedule_memory_capture", lambda *a: None):
            self.app._after_turn("My sister's name is Anu", "Noted")

        texts = [row["text"] for row in hist]
        self.assertEqual(texts, ["recent", "recent reply",
                                 "My sister's name is Anu", "Noted"])

    def test_after_turn_marks_private_history_for_groq(self):
        hist = []
        with patch.object(self.app, "history", hist), \
             patch.object(self.app, "_actions", []), \
             patch.object(self.app, "_save"), \
             patch.object(self.app, "_schedule_memory_capture"):
            self.app._after_turn("Read my latest email", "Here is the update.", learn=False)

        self.assertTrue(all(row["groq_sensitive"] for row in hist))

    def test_after_turn_marks_memory_actions_private_for_groq(self):
        hist = []
        actions = ["Remembered: PRIVATE_FACT_MARKER"]
        with patch.object(self.app, "history", hist), \
             patch.object(self.app, "_actions", actions), \
             patch.object(self.app, "_save"), \
             patch.object(self.app, "_schedule_memory_capture"):
            self.app._after_turn("Thanks.", "You're welcome.", learn=False)

        self.assertTrue(all(row["groq_sensitive"] for row in hist))

    def test_scheduling_skips_when_budget_is_spent(self):
        with patch.object(memory_store, "CAPTURE_LIMIT", 1):
            self.store.record_capture()
            with patch.object(self.app, "_capture_memory") as capture:
                self.app._schedule_memory_capture("My sister's name is Anu", "Noted")
            capture.assert_not_called()

    def test_recall_tool_is_always_available(self):
        import quota_guard
        selected = quota_guard.select_tools(self.app.TOOLS, "explain gravity")
        self.assertIn("recall_conversation", [tool.__name__ for tool in selected])

    def test_after_turn_asks_for_capture_only_when_learning(self):
        with patch.object(self.app, "_save"), \
             patch.object(self.app, "history", []), \
             patch.object(self.app, "_schedule_memory_capture") as schedule:
            self.app._after_turn("My sister's name is Anu", "Noted")
            schedule.assert_called_once()

        with patch.object(self.app, "_save"), \
             patch.object(self.app, "history", []), \
             patch.object(self.app, "_schedule_memory_capture") as schedule:
            self.app._after_turn("open Spotify", "Opened Spotify.", learn=False)
            schedule.assert_not_called()


class PrivacyLoggingTests(unittest.TestCase):
    def setUp(self):
        import app
        self.app = app

    def test_chat_endpoints_do_not_log_message_text(self):
        secret = "PRIVATE_MESSAGE_LOG_MARKER"
        for endpoint in ("/chat", "/chat_stream"):
            with self.subTest(endpoint=endpoint):
                with patch.object(self.app, "_process_message",
                                  return_value={"reply": "ok", "provider": "instant"}), \
                     patch.object(self.app, "_background_task_is_pending", return_value=False), \
                     patch("builtins.print") as logged:
                    response = self.app.app.test_client().post(
                        endpoint,
                        json={"message": secret, "turn_id": "privacy-test"},
                        buffered=endpoint == "/chat_stream")

                self.assertEqual(response.status_code, 200)
                log_text = "\n".join(
                    " ".join(str(arg) for arg in call.args)
                    for call in logged.call_args_list
                )
                self.assertNotIn(secret, log_text)
                self.assertIn("event=received", log_text)
                self.assertIn(f"chars={len(secret)}", log_text)

    def test_remember_does_not_log_fact_text(self):
        fact = "PRIVATE_MEMORY_FACT_MARKER"
        action_log = []
        with patch.object(self.app, "_actions", action_log), \
             patch.object(self.app.mem, "add", return_value={"action": "added"}), \
             patch("builtins.print") as logged:
            self.app.remember(fact)

        log_text = "\n".join(str(call.args) for call in logged.call_args_list)
        self.assertNotIn(fact, log_text)
        self.assertIn("event=memory_remembered", log_text)
        self.assertIn(f"fact_chars={len(fact)}", log_text)
        self.assertIn(f"Remembered: {fact}", action_log)

    def test_conversation_recall_does_not_log_search_phrase(self):
        query = "PRIVATE_RECALL_QUERY_MARKER"
        hit_cases = ([], [{"role": "user", "text": "Earlier private answer"}])
        for hits in hit_cases:
            with self.subTest(hit_count=len(hits)):
                with patch.object(self.app, "_actions", []), \
                     patch.object(self.app, "history", []), \
                     patch.object(self.app.mem, "search_history", return_value=hits), \
                     patch("builtins.print") as logged:
                    self.app.recall_conversation(query)

                log_text = "\n".join(str(call.args) for call in logged.call_args_list)
                self.assertNotIn(query, log_text)
                self.assertIn("event=conversation_recall", log_text)
                self.assertIn(f"query_chars={len(query)}", log_text)
                self.assertIn(f"hits={len(hits)}", log_text)


if __name__ == "__main__":
    unittest.main()
