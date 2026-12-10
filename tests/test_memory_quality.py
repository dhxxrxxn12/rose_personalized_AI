import json
import os
import shutil
import tempfile
import unittest

import memory_store


def temp_store(test):
    directory = tempfile.mkdtemp(prefix="rose-memory-quality-")
    test.addCleanup(lambda: shutil.rmtree(directory, ignore_errors=True))
    return memory_store.Memory(
        os.path.join(directory, "memory.json"),
        os.path.join(directory, "memory_settings.json"))


def seeded_store(test, rows):
    directory = tempfile.mkdtemp(prefix="rose-memory-quality-")
    test.addCleanup(lambda: shutil.rmtree(directory, ignore_errors=True))
    path = os.path.join(directory, "memory.json")
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(rows, handle)
    return memory_store.Memory(path, os.path.join(directory, "memory_settings.json"))


class TransientFilterTests(unittest.TestCase):
    def test_status_for_today_is_transient(self):
        self.assertTrue(memory_store._transient(
            "Dharun doesn't have any unfinished tasks for today."))

    def test_message_just_seen_is_transient(self):
        self.assertTrue(memory_store._transient(
            "Dharun saw a LinkedIn message about Content Writer jobs."))

    def test_empty_task_list_is_transient(self):
        self.assertTrue(memory_store._transient(
            "Owner has no pending tasks."))

    def test_durable_negative_is_not_transient(self):
        self.assertFalse(memory_store._transient("Owner doesn't eat meat."))

    def test_birthday_with_today_is_kept(self):
        self.assertFalse(memory_store._transient("Owner's birthday is today."))

    def test_add_rejects_transient_fact(self):
        store = temp_store(self)
        result = store.add("Dharun doesn't have any unfinished tasks for today.")
        self.assertEqual(result["action"], "rejected")
        self.assertEqual(store.count(), 0)

    def test_should_learn_skips_transient(self):
        self.assertFalse(memory_store.should_learn(
            "I don't have any unfinished tasks for today."))
        self.assertTrue(memory_store.should_learn("I don't eat meat"))


class CategoryInferenceTests(unittest.TestCase):
    def test_name_becomes_person(self):
        store = temp_store(self)
        fact = store.add("Owner's name is Dharun")["fact"]
        self.assertEqual(fact["category"], "person")

    def test_likes_become_preference(self):
        store = temp_store(self)
        fact = store.add("Dharun likes One Piece")["fact"]
        self.assertEqual(fact["category"], "preference")

    def test_address_preference(self):
        store = temp_store(self)
        fact = store.add("Owner wants to be addressed as Sir")["fact"]
        self.assertEqual(fact["category"], "preference")

    def test_parse_facts_infers_generic_category(self):
        items = memory_store.parse_facts(
            {"facts": [{"text": "Owner works at Google", "category": "general"}]})
        self.assertEqual(items[0]["category"], "work")

    def test_parse_facts_drops_transient(self):
        items = memory_store.parse_facts(
            {"facts": [{"text": "Owner read an email from the bank."}]})
        self.assertEqual(items, [])

    def test_model_category_is_respected(self):
        store = temp_store(self)
        fact = store.add("Owner's sister is Anu", category="person")["fact"]
        self.assertEqual(fact["category"], "person")


class TidyTests(unittest.TestCase):
    def test_tidy_prunes_and_retags(self):
        store = seeded_store(self, [
            {"fact": "Owner's name is Dharun", "category": "general"},
            {"fact": "Dharun doesn't have any unfinished tasks for today.",
             "category": "general"},
            {"fact": "Owner likes tea", "category": "general"},
        ])

        result = store.tidy()

        self.assertEqual([row["fact"] for row in result["removed"]],
                         ["Dharun doesn't have any unfinished tasks for today."])
        self.assertEqual(result["retagged"], 2)
        self.assertEqual(store.count(), 2)
        by_text = {fact["fact"]: fact for fact in store.all()}
        self.assertEqual(by_text["Owner's name is Dharun"]["category"], "person")
        self.assertEqual(by_text["Owner likes tea"]["category"], "preference")

    def test_tidy_never_removes_pinned(self):
        store = seeded_store(self, [
            {"fact": "Dharun doesn't have any unfinished tasks for today.",
             "category": "general", "pinned": True},
        ])

        result = store.tidy()

        self.assertEqual(result["removed"], [])
        self.assertEqual(store.count(), 1)

    def test_tidy_marks_inferred_sensitive_categories(self):
        store = seeded_store(self, [
            {"fact": "Owner has asthma", "category": "general", "sensitive": False},
        ])

        store.tidy()

        fact = store.all()[0]
        self.assertEqual(fact["category"], "health")
        self.assertTrue(fact["sensitive"])


if __name__ == "__main__":
    unittest.main()
