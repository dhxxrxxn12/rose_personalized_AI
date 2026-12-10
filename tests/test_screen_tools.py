import json
import os
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import quota_guard
import screen_tools


class ScreenTriggerTests(unittest.TestCase):
    def test_explicit_and_whole_word_triggers(self):
        requests = (
            "look at my screen",
            "see my screen",
            "check my screen",
            "what's on my screen",
            "read my screen",
            "screen help",
            "screen",
        )
        for request in requests:
            with self.subTest(request=request):
                self.assertTrue(screen_tools.matches_screen_trigger(request))

    def test_ordinary_messages_do_not_trigger(self):
        for message in ("hi", "research X", "screensaver"):
            with self.subTest(message=message):
                self.assertFalse(screen_tools.matches_screen_trigger(message))


@unittest.skipIf(sys.platform != "darwin", "Screen capture requires macOS.")
class ScreenCaptureTests(unittest.TestCase):
    def setUp(self):
        self.addCleanup(screen_tools.configure, None, "")
        self.client = SimpleNamespace(
            models=SimpleNamespace(generate_content=lambda **kwargs: SimpleNamespace(text="answer"))
        )
        screen_tools.configure(self.client, "test-model")

    def fake_capture_commands(self, commands):
        paths = []

        def run(args, **kwargs):
            commands.append(args)
            if args[0] == "screencapture":
                path = args[-1]
                paths.append(path)
                with open(path, "wb") as image:
                    image.write(b"captured screen")
            elif args[:3] == ["sips", "-Z", "1600"]:
                path = args[-1]
                paths.append(path)
                with open(path, "wb") as image:
                    image.write(b"resized screen")
            return SimpleNamespace(returncode=0)

        return paths, run

    def test_captures_resizes_sends_question_and_removes_files(self):
        commands = []
        paths, run = self.fake_capture_commands(commands)
        with patch.object(screen_tools.subprocess, "run", side_effect=run), \
                patch.object(screen_tools, "_capture_is_blank", return_value=False), \
                patch.object(self.client.models, "generate_content",
                             return_value=SimpleNamespace(text="I see a window.")) as generate:
            self.assertEqual(screen_tools.look_at_screen("What is open?"), "I see a window.")

        self.assertIn(["sips", "-Z", "1600", paths[0], "--out", paths[1]], commands)
        self.assertEqual(generate.call_args.kwargs["model"], "test-model")
        self.assertEqual(generate.call_args.kwargs["contents"][0], "What is open?")
        self.assertEqual(generate.call_args.kwargs["contents"][1].inline_data.data, b"resized screen")
        self.assertTrue(all(not os.path.exists(path) for path in paths))

    def test_blank_capture_reports_permission_and_removes_files(self):
        paths, run = self.fake_capture_commands([])
        with patch.object(screen_tools.subprocess, "run", side_effect=run), \
                patch.object(screen_tools, "_capture_is_blank", return_value=True), \
                patch.object(self.client.models, "generate_content") as generate:
            reply = screen_tools.look_at_screen("What is open?")

        self.assertIn("System Settings > Privacy & Security > Screen Recording", reply)
        generate.assert_not_called()
        self.assertTrue(all(not os.path.exists(path) for path in paths))

    def test_failed_capture_reports_permission_and_removes_file(self):
        paths = []

        def fail_capture(args, **kwargs):
            paths.append(args[-1])
            raise OSError("capture unavailable")

        with patch.object(screen_tools.subprocess, "run", side_effect=fail_capture):
            reply = screen_tools.look_at_screen("What is open?")

        self.assertIn("Screen Recording", reply)
        self.assertTrue(all(not os.path.exists(path) for path in paths))

    def test_screen_request_uses_quota_accounting(self):
        import app as app_module

        model = quota_guard.MODEL_LADDER[0]
        models = SimpleNamespace(
            generate_content=lambda **kwargs: SimpleNamespace(text="screen answer"))
        client = SimpleNamespace(models=models)
        _, run = self.fake_capture_commands([])
        with tempfile.TemporaryDirectory() as directory:
            guard = quota_guard.Guard(path=os.path.join(directory, "quota.json"))
            screen_tools.configure(client, model, app_module._screen_gemini_request)
            with patch.object(app_module, "client", client), \
                    patch.object(app_module, "guard", guard), \
                    patch.object(screen_tools.subprocess, "run", side_effect=run), \
                    patch.object(screen_tools, "_capture_is_blank", return_value=False):
                reply = screen_tools.look_at_screen("What is open?")

            self.assertEqual(reply, "screen answer")
            self.assertEqual(guard.used(), 1)

    def test_screen_rate_limit_retry_stays_within_ten_seconds(self):
        import app as app_module

        model = quota_guard.MODEL_LADDER[0]
        models = SimpleNamespace(generate_content=unittest.mock.Mock(side_effect=[
            RuntimeError("429 resource exhausted; retry in 7s"),
            SimpleNamespace(text="screen answer"),
        ]))
        client = SimpleNamespace(models=models)
        _, run = self.fake_capture_commands([])
        with tempfile.TemporaryDirectory() as directory:
            guard = quota_guard.Guard(path=os.path.join(directory, "quota.json"))
            screen_tools.configure(client, model, app_module._screen_gemini_request)
            with patch.object(app_module, "client", client), \
                    patch.object(app_module, "guard", guard), \
                    patch.object(guard, "wait_seconds", side_effect=[0, 7, 0]), \
                    patch.object(guard, "handle_error",
                                 return_value={"kind": "minute", "retry_after": 7}), \
                    patch.object(app_module.time, "sleep") as sleep, \
                    patch.object(screen_tools.subprocess, "run", side_effect=run), \
                    patch.object(screen_tools, "_capture_is_blank", return_value=False):
                reply = screen_tools.look_at_screen("What is open?")

            self.assertEqual(reply, "screen answer")
            self.assertEqual(models.generate_content.call_count, 2)
            sleep.assert_called_once_with(7)
            self.assertLessEqual(sleep.call_args.args[0], 10)

    def test_screen_rate_limit_does_not_wait_beyond_deadline(self):
        import app as app_module

        model = quota_guard.MODEL_LADDER[0]
        models = SimpleNamespace(
            generate_content=unittest.mock.Mock(
                side_effect=RuntimeError("429 resource exhausted; retry in 60s")))
        client = SimpleNamespace(models=models)
        with tempfile.TemporaryDirectory() as directory:
            guard = quota_guard.Guard(path=os.path.join(directory, "quota.json"))
            with patch.object(app_module, "client", client), \
                    patch.object(app_module, "guard", guard), \
                    patch.object(guard, "wait_seconds", side_effect=[0, 61]), \
                    patch.object(guard, "handle_error",
                                 return_value={"kind": "minute", "retry_after": 60}), \
                    patch.object(app_module.time, "sleep") as sleep:
                with self.assertRaises(app_module.GeminiRequestError):
                    app_module._screen_gemini_request(model=model, contents="screen")

            self.assertEqual(models.generate_content.call_count, 1)
            sleep.assert_not_called()


class ScreenRoutingTests(unittest.TestCase):
    @unittest.skipIf(sys.platform != "darwin", "Screen capture requires macOS.")
    def test_direct_screen_route_works_for_both_chat_endpoints(self):
        import app as app_module

        app_module.app.config.update(TESTING=True)
        app_module._set_background_task_pending(False)
        client = app_module.app.test_client()
        with patch.object(app_module.screen_tools, "look_at_screen",
                          return_value="I see a window.") as look, \
                patch.object(app_module.guard, "pick_model",
                             return_value=app_module.MODEL) as pick_model, \
                patch.object(app_module, "_after_turn"):
            direct = client.post("/chat", json={"message": "look at my screen"})
            streamed = client.post(
                "/chat_stream", json={"message": "look at my screen"}, buffered=True)

        self.assertEqual(direct.status_code, 200)
        self.assertEqual(direct.get_json()["reply"], "I see a window.")
        events = [line for line in streamed.data.decode().splitlines() if line.strip()]
        self.assertEqual(json.loads(events[-1])["reply"], "I see a window.")
        self.assertEqual(look.call_count, 2)
        self.assertEqual(pick_model.call_count, 2)

    @unittest.skipIf(sys.platform != "darwin", "Screen capture requires macOS.")
    def test_exhausted_quota_returns_without_capturing_screen(self):
        import app as app_module

        app_module.app.config.update(TESTING=True)
        app_module._set_background_task_pending(False)
        with patch.object(app_module.guard, "pick_model", return_value=None) as pick_model, \
                patch.object(app_module.screen_tools, "look_at_screen") as look, \
                patch.object(app_module, "_after_turn"):
            payload = app_module._process_message("look at my screen", "screen-quota")

        self.assertEqual(payload["reply"], screen_tools.SCREEN_QUOTA_MESSAGE)
        pick_model.assert_called_once_with(important=True)
        look.assert_not_called()

    def test_telegram_skips_screen_trigger(self):
        import app as app_module

        app_module.app.config.update(TESTING=True)
        app_module._set_background_task_pending(False)
        self.assertNotIn(screen_tools.look_at_screen, app_module.TOOLS)
        self.assertNotIn(
            "look_at_screen",
            {tool.__name__ for tool in app_module._tools_for_source("telegram")},
        )
        with patch.object(app_module.screen_tools, "look_at_screen") as look, \
                patch.object(app_module.guard, "pick_model") as pick_model, \
                patch.object(app_module.router, "fast_command", return_value="ordinary reply"), \
                patch.object(app_module, "_after_turn"):
            response = app_module.app.test_client().post(
                "/chat", json={"message": "look at my screen", "source": "telegram"})

        self.assertEqual(response.status_code, 200)
        look.assert_not_called()
        pick_model.assert_not_called()


if __name__ == "__main__":
    unittest.main(verbosity=2)
