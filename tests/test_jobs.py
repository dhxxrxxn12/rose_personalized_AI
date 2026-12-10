import importlib
import json
import multiprocessing
import os
import tempfile
import unittest
from unittest.mock import patch

import jobs
from worker import Worker, _tools_for_request


class RecordingNotifier:
    def __init__(self):
        self.calls = []

    def __call__(self, title, message, level="info"):
        self.calls.append((title, message, level))


def _killable_worker(db_path, entered):
    class BlockingFake:
        def __call__(self, job_id, request, prompt):
            jobs.record_gemini_request(job_id, db_path)
            entered.set()
            import time
            time.sleep(30)
            return "unexpected"

    job = jobs.get_job(_KILL_TEST_ID, db_path)
    Worker(db_path=db_path, generate=BlockingFake())._run_claimed(job)


_KILL_TEST_ID = None


class JobsWorkerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db = os.path.join(self.temp.name, "jobs.db")
        jobs.init_db(self.db)
        self.notifier = RecordingNotifier()

    def tearDown(self):
        self.temp.cleanup()

    def create(self, request="write a short project summary"):
        return jobs.create_job(request[:80], request, self.db)

    def fake_model(self, callback):
        """Count fake model calls at the same point as the live Gemini hook."""
        def call(job_id, request, prompt):
            jobs.ensure_request_available(job_id, self.db)
            jobs.record_gemini_request(job_id, self.db)
            return callback(job_id, request, prompt)
        return call

    def test_success_persists_steps_and_notifies(self):
        job = self.create()

        def fake(job_id, request, prompt):
            if prompt.startswith("[PLAN]"):
                return json.dumps({"steps": [
                    {"title": "Collect points", "instructions": "List key points"},
                    {"title": "Summarize", "instructions": "Write a concise summary"},
                ]})
            return "Completed: " + prompt.split("Current step: ", 1)[1].splitlines()[0]

        worker = Worker(self.db, generate=self.fake_model(fake), notifier=self.notifier, retry_delays=(0, 0, 0))
        self.assertEqual(worker.run_once(), "done")
        saved = jobs.get_job(job["id"], self.db)
        self.assertEqual(saved["status"], "done")
        self.assertEqual([s["status"] for s in saved["steps_json"]], ["done", "done"])
        self.assertIn("Collect points", saved["result"])
        self.assertEqual(saved["gemini_requests"], 3)
        self.assertEqual(self.notifier.calls[-1][2], "info")

    def test_two_failures_then_success(self):
        job = self.create()
        attempts = {"n": 0}

        def fake(job_id, request, prompt):
            if prompt.startswith("[PLAN]"):
                attempts["n"] += 1
                if attempts["n"] <= 2:
                    raise RuntimeError("temporary model error")
                return '{"steps":[{"title":"Finish","instructions":"Finish it"}]}'
            return "Finished successfully."

        worker = Worker(self.db, generate=self.fake_model(fake), notifier=self.notifier, retry_delays=(0, 0, 0))
        self.assertEqual(worker.run_once(), "retry")
        self.assertEqual(worker.run_once(), "retry")
        self.assertEqual(worker.run_once(), "done")
        saved = jobs.get_job(job["id"], self.db)
        self.assertEqual(saved["attempts"], 3)
        self.assertEqual(saved["status"], "done")
        self.assertEqual(self.notifier.calls[-1][2], "info")
        self.assertEqual(Worker(self.db).retry_delays, (30, 120, 600))

    def test_always_failing_job_notifies_after_three_retries(self):
        job = self.create()

        def fake(*args):
            raise RuntimeError("persistent test failure")

        worker = Worker(self.db, generate=self.fake_model(fake), notifier=self.notifier, retry_delays=(0, 0, 0))
        self.assertEqual([worker.run_once() for _ in range(4)],
                         ["retry", "retry", "retry", "failed"])
        saved = jobs.get_job(job["id"], self.db)
        self.assertEqual(saved["status"], "failed")
        self.assertIn("persistent test failure", saved["error"])
        self.assertEqual(self.notifier.calls[-1][2], "error")
        self.assertEqual(saved["gemini_requests"], 4)

    def test_killed_worker_restart_resumes_after_saved_step(self):
        global _KILL_TEST_ID
        job = self.create("finish two steps")
        _KILL_TEST_ID = job["id"]
        running = jobs.claim_next(self.db)
        steps = [
            {"title": "First", "instructions": "first", "status": "done", "result": "Saved first result"},
            {"title": "Second", "instructions": "second", "status": "running", "result": ""},
        ]
        jobs.save_progress(job["id"], steps, "First: Saved first result", self.db)

        ctx = multiprocessing.get_context("fork")
        entered = ctx.Event()
        process = ctx.Process(target=_killable_worker, args=(self.db, entered))
        process.start()
        self.assertTrue(entered.wait(5), "worker did not reach the in-flight second step")
        process.terminate()
        process.join(5)
        self.assertFalse(process.is_alive())

        self.assertEqual(Worker(self.db, generate=lambda prompt: "Second step resumed",
                                notifier=self.notifier).startup(), 1)
        resumed_calls = []

        def resume_fake(job_id, request, prompt):
            resumed_calls.append(prompt)
            return "Second step resumed"

        worker = Worker(self.db, generate=self.fake_model(resume_fake), notifier=self.notifier)
        self.assertEqual(worker.run_once(), "done")
        saved = jobs.get_job(job["id"], self.db)
        self.assertEqual(saved["status"], "done")
        self.assertEqual(len(resumed_calls), 1)
        self.assertIn("Saved first result", saved["result"])
        self.assertIn("Second step resumed", saved["result"])

    def test_communication_job_saves_draft_and_waits_for_user(self):
        job = self.create("send an Instagram DM to Alex saying I will be late")
        called_prompts = []

        def fake(job_id, request, prompt):
            called_prompts.append(prompt)
            return "Hi Alex, I’m running late. I’ll update you soon."

        worker = Worker(self.db, generate=self.fake_model(fake), notifier=self.notifier)
        self.assertEqual(worker.run_once(), "needs_you")
        saved = jobs.get_job(job["id"], self.db)
        self.assertEqual(saved["status"], "needs_you")
        self.assertIn("I’m running late", saved["result"])
        self.assertTrue(called_prompts[0].startswith("[DRAFT ONLY]"))
        self.assertIn("Review it and send it yourself", saved["error"])
        self.assertEqual(self.notifier.calls[-1][2], "info")
        retried = jobs.retry(job["id"], self.db)
        self.assertEqual(retried["status"], "queued")
        self.assertEqual(retried["steps_json"][0]["status"], "pending")

    def test_per_job_request_cap_fails_clearly(self):
        job = self.create()
        running = jobs.claim_next(self.db)
        jobs.update_job(job["id"], self.db, gemini_requests=jobs.MAX_GEMINI_REQUESTS)
        worker = Worker(self.db, generate=lambda prompt: "should not run",
                        notifier=self.notifier, retry_delays=(0, 0, 0))
        # Put the claimed running job back in the queue so the worker claims it normally.
        jobs.update_job(job["id"], self.db, status="queued")
        self.assertEqual(worker.run_once(), "failed")
        saved = jobs.get_job(job["id"], self.db)
        self.assertEqual(saved["status"], "failed")
        self.assertIn("limit of 30 Gemini requests", saved["error"])
        self.assertEqual(self.notifier.calls[-1][2], "error")

    def test_routes_and_background_chat_phrase(self):
        original_path = jobs.DB_PATH
        jobs.DB_PATH = self.db
        try:
            app_module = importlib.import_module("app")
            app_module.app.config.update(TESTING=True)
            client = app_module.app.test_client()
            page = client.get("/")
            self.assertIn(b'<script src="/research_ui.js"></script>', page.get_data())
            page.close()
            response = client.post("/jobs", json={"request": "write a plan"})
            self.assertEqual(response.status_code, 202)
            job_id = response.get_json()["job"]["id"]
            self.assertEqual(client.get("/jobs").status_code, 200)
            self.assertEqual(client.get(f"/jobs/{job_id}").status_code, 200)
            safe_names = {tool.__name__ for tool in _tools_for_request(
                app_module, importlib.import_module("quota_guard"),
                "send an email and Instagram DM")}
            self.assertTrue(safe_names.isdisjoint({"press_send", "instagram_message", "draft_email", "draft_reply"}))
            telegram_names = {
                tool.__name__ for tool in app_module._tools_for_source("telegram")
            }
            self.assertTrue(telegram_names.isdisjoint(app_module._TELEGRAM_BLOCKED_TOOLS))
            self.assertTrue({
                "take_note", "music_control", "set_volume", "set_timer",
                "set_reminder", "add_task",
            }.issubset(telegram_names))
            for endpoint in ("/chat", "/chat_stream"):
                response = client.post(endpoint, json={"message": "research VR headsets"})
                self.assertEqual(response.status_code, 400)
                self.assertEqual(
                    response.get_json()["error"],
                    "Research requests must use /research_stream.",
                )
            with patch.object(app_module, "_process_message", return_value={"reply": "ok"}) as process:
                self.assertEqual(client.post(
                    "/chat", json={"message": "hello", "source": "telegram"}
                ).status_code, 200)
                self.assertEqual(process.call_args.kwargs["source"], "telegram")
                response = client.post(
                    "/chat_stream",
                    json={"message": "research VR headsets in the background",
                          "source": "telegram"},
                )
                self.assertEqual(response.status_code, 200)
                response.get_data(as_text=True)
                self.assertEqual(process.call_args.kwargs["source"], "telegram")
                response = client.post(
                    "/chat_stream", json={"message": "hello", "source": "telegram"}
                )
                self.assertEqual(response.status_code, 200)
                response.get_data(as_text=True)
                self.assertEqual(process.call_args.kwargs["source"], "telegram")
            phrase = "hey rose can you do a research on VR headsets in the background"
            self.assertEqual(app_module._background_request(phrase), "research on VR headsets")
            self.assertEqual(app_module._background_request(
                "do this in the background: organize my launch notes before Friday"),
                "organize my launch notes before Friday")
            self.assertEqual(app_module._background_request(
                "work on the WW1 summary while I'm away"), "the WW1 summary")
            self.assertEqual(app_module._background_request(
                "research high end VR headsets in back ground"), "research high end VR headsets")
            self.assertEqual(app_module._background_request("research VR headsets in background"), None)
            self.assertEqual(app_module._background_request("go ahead and work on my report"), None)
            self.assertEqual(app_module._background_request(
                "run this later: research electric cars and charging costs"),
                "research electric cars and charging costs")
            self.assertIsNone(app_module._background_request("can you run this later"))
            self.assertFalse(app_module._background_ability_question("can you run this later"))
            ability = "hello can you run background"
            self.assertIsNone(app_module._background_request(ability))
            self.assertTrue(app_module._background_ability_question(ability))
            spoken_ability = "you can run in the background right even if I close you?"
            self.assertIsNone(app_module._background_request(spoken_ability))
            self.assertTrue(app_module._background_ability_question(spoken_ability))
            self.assertTrue(app_module._background_ability_question("do you work in the background"))
            self.assertTrue(app_module._background_ability_question("can you work effectively in the background"))
            self.assertTrue(app_module._background_ability_question("can you work if I close you"))
            self.assertIn("You CAN run tasks in the background", app_module.SYSTEM)
            exact_reply = "Yes. Give me the task and I'll run it in the background."
            app_module._set_background_task_pending(False)
            with patch.object(app_module, "_after_turn", lambda *args, **kwargs: None):
                reply = app_module._process_message(phrase, "test-background-job")
            self.assertEqual(reply["reply"], "Started. I'll notify you when it's done.")
            self.assertEqual(reply["job"]["status"], "queued")
            with patch.object(app_module, "_after_turn", lambda *args, **kwargs: None):
                ability_reply = app_module._process_message(ability, "test-background-ability")
            self.assertEqual(ability_reply["reply"], exact_reply)
            self.assertNotIn("job", ability_reply)
            with patch.object(app_module, "_after_turn", lambda *args, **kwargs: None):
                followup = app_module._process_message("write a concise project summary", "test-background-followup")
            self.assertEqual(followup["job"]["title"], "write a concise project summary")
            while_away = "work on the WW1 summary while I'm away"
            with patch.object(app_module, "_after_turn", lambda *args, **kwargs: None):
                away_reply = app_module._process_message(while_away, "test-background-away")
            self.assertEqual(away_reply["job"]["status"], "queued")
            self.assertEqual(away_reply["job"]["title"], "the WW1 summary")

            app_module._set_background_task_pending(False)
            with patch.object(app_module.router, "decide", side_effect=AssertionError("Gemini path called")), \
                    patch.object(app_module, "_after_turn", lambda *args, **kwargs: None):
                prompt = app_module._process_message("background", "test-background-prompt")
                self.assertEqual(prompt["reply"], "What should I work on in the background?")
                task = app_module._process_message("research VR headset comfort and price", "test-background-prompt-followup")
                self.assertEqual(task["job"]["title"], "research VR headset comfort and price")

            # Both HTTP chat endpoints use the same deterministic route before Gemini.
            with patch.object(app_module.router, "decide", side_effect=AssertionError("Gemini path called")), \
                    patch.object(app_module, "_after_turn", lambda *args, **kwargs: None):
                direct = client.post("/chat", json={"message": ability})
                self.assertEqual(direct.status_code, 200)
                self.assertEqual(direct.get_json()["reply"], exact_reply)
                app_module._set_background_task_pending(False)

                streamed = client.post("/chat_stream", json={"message": ability}, buffered=True)
                chunks = [json.loads(line) for line in streamed.data.decode().splitlines() if line.strip()]
                self.assertEqual(chunks[-1]["reply"], exact_reply)
                self.assertTrue(chunks[-1]["background_pending"])

                streamed_job = client.post("/chat_stream", json={"message": phrase}, buffered=True)
                job_chunks = [json.loads(line) for line in streamed_job.data.decode().splitlines() if line.strip()]
                self.assertEqual(job_chunks[-1]["reply"], "Started. I'll notify you when it's done.")
                self.assertEqual(job_chunks[-1]["job"]["status"], "queued")
                self.assertFalse(job_chunks[-1]["background_pending"])

                direct_job = client.post("/chat", json={"message": while_away})
                self.assertEqual(direct_job.status_code, 200)
                self.assertEqual(direct_job.get_json()["job"]["title"], "the WW1 summary")

            self.assertEqual(client.post(f"/jobs/{job_id}/cancel").status_code, 200)
            retryable = client.post("/jobs", json={"request": "retry route"}).get_json()["job"]["id"]
            client.post(f"/jobs/{retryable}/cancel")
            # Retry is intentionally limited to terminal failed/needs-you jobs.
            jobs.update_job(retryable, self.db, status="failed", error="test failure")
            self.assertEqual(client.post(f"/jobs/{retryable}/retry").status_code, 202)
        finally:
            jobs.DB_PATH = original_path


if __name__ == "__main__":
    unittest.main(verbosity=2)
