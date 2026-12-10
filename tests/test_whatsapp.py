import base64
import hashlib
import hmac
import os
import time
import unittest
from unittest.mock import patch

import whatsapp_tools as wa

ENV = {
    "TWILIO_ACCOUNT_SID": "ACtest",
    "TWILIO_AUTH_TOKEN": "token123",
    "TWILIO_WHATSAPP_FROM": "whatsapp:+14155238886",
    "ROSE_PUBLIC_URL": "https://rose.example.test",
    "ROSE_WHATSAPP_ALLOWED": "whatsapp:+919876543210",
}


class SignatureTests(unittest.TestCase):
    def setUp(self):
        patcher = patch.dict(os.environ, {"TWILIO_AUTH_TOKEN": "token123"}, clear=False)
        patcher.start()
        self.addCleanup(patcher.stop)

    def sig(self, url, params, token="token123"):
        data = url + "".join(f"{k}{params[k]}" for k in sorted(params))
        digest = hmac.new(token.encode(), data.encode(), hashlib.sha1).digest()
        return base64.b64encode(digest).decode()

    def test_accepts_twilio_signature(self):
        url = "https://rose.example.test/whatsapp"
        params = {"From": "whatsapp:+919876543210", "Body": "hello", "MessageSid": "SM1"}
        self.assertTrue(wa.valid_signature(url, params, self.sig(url, params)))

    def test_rejects_tampered_body(self):
        url = "https://rose.example.test/whatsapp"
        params = {"From": "whatsapp:+919876543210", "Body": "hello", "MessageSid": "SM1"}
        signature = self.sig(url, params)
        params["Body"] = "delete everything"
        self.assertFalse(wa.valid_signature(url, params, signature))

    def test_rejects_wrong_url(self):
        params = {"From": "x", "Body": "hi"}
        signature = self.sig("https://rose.example.test/whatsapp", params)
        self.assertFalse(wa.valid_signature("https://evil.example.test/whatsapp",
                                            params, signature))

    def test_rejects_empty_signature(self):
        self.assertFalse(wa.valid_signature("https://x/whatsapp", {"a": "b"}, ""))


class AllowlistTests(unittest.TestCase):
    def test_matches_owner_number(self):
        with patch.dict(os.environ, ENV, clear=False):
            self.assertTrue(wa.allowed_number("whatsapp:+919876543210"))
            self.assertTrue(wa.allowed_number("+91 98765 43210"))

    def test_denies_other_numbers(self):
        with patch.dict(os.environ, ENV, clear=False):
            self.assertFalse(wa.allowed_number("whatsapp:+919876543999"))
            self.assertFalse(wa.allowed_number(""))

    def test_denies_everyone_when_unset(self):
        env = {k: v for k, v in ENV.items() if k != "ROSE_WHATSAPP_ALLOWED"}
        with patch.dict(os.environ, env, clear=False):
            os.environ.pop("ROSE_WHATSAPP_ALLOWED", None)
            self.assertFalse(wa.allowed_number("whatsapp:+919876543210"))


class ConfigTests(unittest.TestCase):
    def test_public_url_appends_webhook_path(self):
        with patch.dict(os.environ, ENV, clear=False):
            self.assertEqual(wa.public_url(), "https://rose.example.test/whatsapp")

    def test_public_url_is_not_doubled(self):
        env = dict(ENV, ROSE_PUBLIC_URL="https://rose.example.test/whatsapp/")
        with patch.dict(os.environ, env, clear=False):
            self.assertEqual(wa.public_url(), "https://rose.example.test/whatsapp")

    def test_configured_needs_all_four_values(self):
        with patch.dict(os.environ, ENV, clear=False):
            self.assertTrue(wa.configured())
        with patch.dict(os.environ, dict(ENV, TWILIO_AUTH_TOKEN=""), clear=False):
            self.assertFalse(wa.configured())


class SplitTests(unittest.TestCase):
    def test_short_message_untouched(self):
        self.assertEqual(wa.split_message("hello"), ["hello"])

    def test_long_message_is_split_and_preserved(self):
        text = "\n".join(f"line {i} " + ("x" * 80) for i in range(60))
        parts = wa.split_message(text, limit=300)
        self.assertTrue(all(len(p) <= 300 for p in parts))
        self.assertEqual(" ".join(parts).split(), text.split())

    def test_empty_message(self):
        self.assertEqual(wa.split_message("   "), [])


class RetryTests(unittest.TestCase):
    def test_duplicate_delivery_is_ignored(self):
        wa._seen.clear()
        self.assertFalse(wa.seen_before("SM-duplicate"))
        self.assertTrue(wa.seen_before("SM-duplicate"))
        self.assertFalse(wa.seen_before("SM-other"))


class SendTests(unittest.TestCase):
    class Response:
        ok = True
        status_code = 201

    def test_sends_in_chunks(self):
        body = "y" * 4000
        with patch.dict(os.environ, ENV, clear=False), \
                patch.object(wa.requests, "post", return_value=self.Response()) as post:
            ok, error = wa.send_message("whatsapp:+919876543210", body)
        self.assertTrue(ok, error)
        self.assertGreaterEqual(post.call_count, 3)

    def test_reports_twilio_rejection(self):
        class Bad:
            ok = False
            status_code = 400
        with patch.dict(os.environ, ENV, clear=False), \
                patch.object(wa.requests, "post", return_value=Bad()):
            ok, error = wa.send_message("whatsapp:+919876543210", "hello")
        self.assertFalse(ok)
        self.assertIn("400", error)

    def test_missing_credentials(self):
        with patch.dict(os.environ, {"TWILIO_ACCOUNT_SID": "", "TWILIO_AUTH_TOKEN": "",
                                     "TWILIO_WHATSAPP_FROM": ""}, clear=False):
            ok, error = wa.send_message("whatsapp:+919876543210", "hello")
        self.assertFalse(ok)
        self.assertIn("Missing", error)


class TwiMLTests(unittest.TestCase):
    def test_escapes_xml_characters(self):
        xml = wa.twiml("a & b < c > d")
        self.assertIn("a &amp; b &lt; c &gt; d", xml)
        self.assertTrue(xml.startswith("<?xml"))

    def test_splits_long_replies(self):
        xml = wa.twiml("z" * 3200)
        self.assertEqual(xml.count("<Message>"), 3)

    def test_empty_reply_is_empty_response(self):
        self.assertEqual(wa.twiml(""), '<?xml version="1.0" encoding="UTF-8"?><Response></Response>')


class DeadlineTests(unittest.TestCase):
    def test_fast_reply_is_returned(self):
        result = wa.process_with_deadline(lambda text: {"reply": "hi"}, "x", "to", timeout=2)
        self.assertEqual(result, "hi")

    def test_blank_reply_gets_fallback(self):
        result = wa.process_with_deadline(lambda text: {"reply": ""}, "x", "to", timeout=2)
        self.assertIn("couldn't", result)

    def test_error_gets_fallback(self):
        def boom(text):
            raise RuntimeError("nope")
        result = wa.process_with_deadline(boom, "x", "to", timeout=2)
        self.assertIn("couldn't", result)

    def test_slow_reply_defers_to_api(self):
        sent = []

        def slow(text):
            time.sleep(0.3)
            return {"reply": "late answer"}

        with patch.object(wa, "send_message", lambda to, body: (sent.append(body), (True, ""))[1]):
            result = wa.process_with_deadline(slow, "x", "to", timeout=0.05)
            for _ in range(100):
                if sent:
                    break
                time.sleep(0.01)
        self.assertIsNone(result)
        self.assertEqual(sent, ["late answer"])


class ReplyTests(unittest.TestCase):
    def test_reply_uses_pipeline_output(self):
        sent = []
        with patch.object(wa, "send_message", lambda to, body: (sent.append(body), (True, ""))[1]):
            wa.reply_async("whatsapp:+919876543210", "hi",
                           lambda text: {"reply": "Hello from Rose."})
            for _ in range(100):
                if sent:
                    break
                time.sleep(0.01)
        self.assertEqual(sent, ["Hello from Rose."])

    def test_empty_reply_gets_fallback(self):
        sent = []
        with patch.object(wa, "send_message", lambda to, body: (sent.append(body), (True, ""))[1]):
            wa.reply_async("whatsapp:+919876543210", "hi", lambda text: {"reply": ""})
            for _ in range(100):
                if sent:
                    break
                time.sleep(0.01)
        self.assertIn("couldn't", sent[0])


if __name__ == "__main__":
    unittest.main()
