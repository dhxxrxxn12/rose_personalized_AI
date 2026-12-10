import json
import os
import tempfile
import unittest
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import patch

import briefing_tools
import telegram_bridge
import telegram_tools


class ScheduledBriefingTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.state_path = os.path.join(self.temp.name, "briefing_state.json")
        self.state_patch = patch.object(briefing_tools, "STATE", self.state_path)
        self.state_patch.start()
        self.addCleanup(self.state_patch.stop)
        self.addCleanup(self.temp.cleanup)
        self.now = datetime(2026, 12, 9, 7, 30, tzinfo=briefing_tools.IST)

    def read_state(self):
        with open(self.state_path, encoding="utf-8") as state_file:
            return json.load(state_file)

    def test_sends_once_and_only_via_owner_push(self):
        with patch.object(briefing_tools, "_owner_push_ready", return_value=True), \
                patch.object(briefing_tools, "_chennai_weather", return_value="Chennai: Clear, 25°C"), \
                patch("briefing_google.collect", return_value={
                    "email": None, "calendar": None, "email_unavailable": True,
                    "calendar_unavailable": True,
                }), \
                patch.object(telegram_bridge, "send_to_owner", return_value=True) as send:
            self.assertEqual(
                briefing_tools.send_briefing(self.now),
                "Sent today's briefing to your Telegram.")
            self.assertEqual(
                briefing_tools.send_briefing(self.now),
                "Today's briefing has already been sent.")

        send.assert_called_once()
        self.assertIn("Wednesday, 09 December 2026", send.call_args.args[0])
        self.assertEqual(self.read_state()["last_sent"], "2026-12-09")

    def test_missed_schedule_sends_before_noon_but_skips_after_noon(self):
        before_noon = self.now.replace(hour=11, minute=45)
        with patch.object(briefing_tools, "_owner_push_ready", return_value=True), \
                patch.object(briefing_tools, "_chennai_weather", return_value="Weather"), \
                patch("briefing_google.collect", return_value={
                    "email": None, "calendar": None, "email_unavailable": True,
                    "calendar_unavailable": True,
                }), \
                patch.object(telegram_bridge, "send_to_owner", return_value=True) as send:
            self.assertFalse(briefing_tools.scheduler_tick(self.now.replace(minute=29)))
            self.assertTrue(briefing_tools.scheduler_tick(before_noon))
            self.assertFalse(briefing_tools.scheduler_tick(before_noon))
            self.assertFalse(briefing_tools.scheduler_tick(self.now.replace(hour=12)))
        send.assert_called_once()

    def test_sections_and_settings_are_persisted(self):
        self.assertIn("weather on", briefing_tools.handle_command("/briefing sections"))
        self.assertEqual(
            briefing_tools.handle_command("/briefing sections weather off"),
            "Briefing section weather is off.")
        self.assertEqual(
            briefing_tools.handle_command("/briefing time 08:15"),
            "Scheduled briefing time set to 08:15 IST.")
        self.assertEqual(
            briefing_tools.handle_command("/briefing off"),
            "Scheduled briefing is off.")
        state = self.read_state()
        self.assertFalse(state["enabled"])
        self.assertEqual(state["time"], "08:15")
        self.assertFalse(state["sections"]["weather"])
        self.assertFalse(briefing_tools.scheduler_tick(self.now.replace(hour=9)))

    def test_message_uses_pending_storage_and_omits_failed_weather(self):
        tasks = SimpleNamespace(open_items=lambda _limit: [{"title": "Finish proposal"}])
        reminders = SimpleNamespace(pending=lambda: [
            {"due": self.now.timestamp(), "message": "Call the dentist"},
            {"due": self.now.replace(day=10).timestamp(), "message": "Tomorrow"},
        ])
        jobs = SimpleNamespace(list_jobs=lambda _limit: [
            {"status": "queued", "title": "Quarterly report"},
            {"status": "done", "title": "Finished project"},
        ])
        with patch.object(briefing_tools, "tt", tasks), \
                patch.object(briefing_tools, "rt", reminders), \
                patch.dict("sys.modules", {"jobs": jobs}), \
                patch("briefing_google.collect", return_value={
                    "email": None, "calendar": None, "email_unavailable": True,
                    "calendar_unavailable": True,
                }), \
                patch.object(briefing_tools, "_chennai_weather",
                             side_effect=briefing_tools.requests.RequestException):
            message = briefing_tools.scheduled_message(self.now)

        self.assertIn("Pending tasks:\n- Finish proposal", message)
        self.assertIn("Active projects:\n- Quarterly report", message)
        self.assertIn("Reminders due today:\n- 7:30 AM: Call the dentist", message)
        self.assertIn("Email unavailable.", message)
        self.assertIn("Calendar unavailable.", message)
        self.assertNotIn("Chennai:", message)
        self.assertNotIn("Tomorrow", message)
        self.assertNotIn("Finished project", message)

    def test_briefing_command_is_owner_only_and_bypasses_model_routing(self):
        bridge = telegram_tools.Bridge("token", owner_id=12345, log=lambda _msg: None)
        update = {"message": {
            "chat": {"id": 67890, "type": "private"},
            "from": {"id": 67890},
            "date": int(self.now.timestamp()),
            "text": "/briefing off",
        }}
        with patch.object(briefing_tools, "handle_command") as command, \
                patch.object(bridge, "send") as send, \
                patch.object(bridge, "ask_rose") as ask:
            bridge.handle(update)
            self.assertFalse(command.called)
            self.assertFalse(send.called)
            update["message"]["chat"]["id"] = 12345
            update["message"]["from"]["id"] = 12345
            command.return_value = "Scheduled briefing is off."
            bridge.handle(update)

        command.assert_called_once_with("/briefing off")
        send.assert_called_once_with(12345, "Scheduled briefing is off.")
        ask.assert_not_called()

    def test_scheduler_is_not_a_telegram_model_tool_and_blocked_tools_remain_blocked(self):
        import app

        names = {tool.__name__ for tool in app._tools_for_source("telegram")}
        self.assertTrue(names.isdisjoint(app._TELEGRAM_BLOCKED_TOOLS))
        self.assertIn("morning_briefing", app._TELEGRAM_BLOCKED_TOOLS)
        self.assertIn("read_email", app._TELEGRAM_BLOCKED_TOOLS)
        self.assertNotIn("scheduled_message", names)
        self.assertNotIn("handle_command", names)


if __name__ == "__main__":
    unittest.main(verbosity=2)
