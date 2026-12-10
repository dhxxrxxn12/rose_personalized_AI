import os
import unittest
from unittest.mock import patch

import app
import screen_tools


class HeadlessModeTests(unittest.TestCase):
    def test_unset_mode_keeps_mac_tool_delegation(self):
        wrapper = app._mac_only(lambda: "Mac action ran.")
        with patch.dict(os.environ, {}, clear=True), patch.object(app.sys, "platform", "darwin"):
            self.assertEqual(wrapper(), "Mac action ran.")

    def test_mac_tools_are_stubs_and_prompt_matches_headless_capabilities(self):
        base_mac_names = {
            "list_apps", "open_app", "open_url", "search", "find_files",
        }
        mac_names = base_mac_names | {tool.__name__ for tool in app.mt.TOOLS}
        tools = {tool.__name__: tool for tool in app.TOOLS}

        with patch.dict(os.environ, {"ROSE_HEADLESS": "1"}):
            for name in mac_names:
                with self.subTest(tool=name):
                    self.assertEqual(tools[name](), "That needs the Mac.")

            prompt = app._build_system_prompt(headless=True, google_enabled=False)
            self.assertIn("That needs the Mac.", prompt)
            self.assertIn("Google email and calendar tools are disabled", prompt)
            self.assertNotIn("You have tools to open apps", prompt)
            self.assertNotIn("you can check the owner's inbox", prompt)
            self.assertEqual(app.WEB_HOST, "127.0.0.1")

    def test_headless_screen_trigger_returns_mac_message_without_capture(self):
        app._set_background_task_pending(False)
        with patch.dict(os.environ, {"ROSE_HEADLESS": "1"}), \
                patch.object(app.screen_tools, "look_at_screen") as capture, \
                patch.object(app.guard, "pick_model") as pick_model, \
                patch.object(app, "_after_turn"):
            result = app._process_message("look at my screen", "headless-screen")

        self.assertEqual(result["reply"], "That needs the Mac.")
        capture.assert_not_called()
        pick_model.assert_not_called()

    def test_telegram_stays_restricted_and_cannot_trigger_screen_capture(self):
        app._set_background_task_pending(False)
        with patch.dict(os.environ, {"ROSE_HEADLESS": "1"}):
            names = {
                tool.__name__ for tool in app._tools_for_source("telegram")
            }
            self.assertTrue(names.isdisjoint(app._TELEGRAM_BLOCKED_TOOLS))
            self.assertNotIn("find_files", names)
            self.assertNotIn("open_url", names)

            with patch.object(app.router, "fast_command", return_value="Telegram-safe reply"), \
                    patch.object(app.screen_tools, "look_at_screen") as capture, \
                    patch.object(app.guard, "pick_model") as pick_model, \
                    patch.object(app, "_after_turn"):
                result = app._process_message(
                    "look at my screen", "telegram-screen", source="telegram")

        self.assertEqual(result["reply"], "Telegram-safe reply")
        capture.assert_not_called()
        pick_model.assert_not_called()

    def test_headless_mac_http_routes_return_mac_message(self):
        app.app.config.update(TESTING=True)
        with patch.dict(os.environ, {"ROSE_HEADLESS": "1"}):
            response = app.app.test_client().post("/mac/screenshot")

        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.get_json()["error"], "That needs the Mac.")

    def test_screen_tool_direct_call_is_stubbed_in_headless_mode(self):
        with patch.dict(os.environ, {"ROSE_HEADLESS": "1"}):
            self.assertEqual(screen_tools.look_at_screen("screen"), "That needs the Mac.")


if __name__ == "__main__":
    unittest.main(verbosity=2)
