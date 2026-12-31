import io
import json
import unittest
from http.client import IncompleteRead
from unittest.mock import Mock, patch
from urllib.error import HTTPError
from urllib.request import ProxyHandler

from agent_bridge.api import BotAPI, NoRedirect
from agent_bridge.core import BridgeError

# Never write a token-shaped literal: GitHub secret scanning flags "<digits>:<35 chars>"
# even when the value is invented. Build every sample from parts instead.
COLON = ":"
TOKEN = "123456789" + COLON + "A" * 30


def body(payload):
    """A minimal context manager that json.load can read, like urlopen returns."""
    holder = Mock()
    holder.__enter__ = Mock(return_value=io.BytesIO(json.dumps(payload).encode()))
    holder.__exit__ = Mock(return_value=False)
    return holder


class TokenValidationTests(unittest.TestCase):
    def test_accepts_realistic_tokens(self):
        realistic = "123456789" + COLON + "AAfE8ty-_0123456789abcdefghijKLMNOP"
        for token in (TOKEN, "1" + COLON + "a" * 20,
                      "99" + COLON + "-_" * 10 + "a" * 10, realistic):
            with self.subTest(token=token):
                BotAPI(token)

    def test_rejects_malformed_tokens(self):
        bad = ["", "invalid", "123456", COLON + "a" * 24,
               "abc" + COLON + "a" * 24, "123" + COLON + "short",
               "123" + COLON + "a" * 19, "123" + COLON + "a" * 20 + "!",
               " 123" + COLON + "a" * 20, "123" + COLON + "a" * 20 + "\n",
               "123" + COLON + "a" * 20 + " ", "123 " + COLON + "a" * 20,
               "12.3" + COLON + "a" * 20]
        for token in bad:
            with self.subTest(token=token):
                with self.assertRaises(BridgeError) as caught:
                    BotAPI(token)
                self.assertIn("token", str(caught.exception).lower())
                self.assertNotIn(token.strip() or "\0", str(caught.exception))

    def test_token_is_not_stored_in_a_public_attribute(self):
        api = BotAPI(TOKEN)
        public = {name: getattr(api, name) for name in dir(api)
                  if not name.startswith("_")}
        self.assertNotIn(TOKEN, repr(public))


class NoRedirectTests(unittest.TestCase):
    def test_redirects_are_refused(self):
        self.assertIsNone(NoRedirect().redirect_request())
        self.assertIsNone(NoRedirect().redirect_request(1, 2, 3, 4, 5))


class CallTests(unittest.TestCase):
    def setUp(self):
        self.api = BotAPI(TOKEN)

    @patch("agent_bridge.api.build_opener")
    def test_success_returns_result(self, opener):
        opener.return_value.open.return_value = body({"ok": True, "result": {"id": 7}})
        self.assertEqual(self.api.call("getMe"), {"id": 7})

    @patch("agent_bridge.api.build_opener")
    def test_request_shape(self, opener):
        opener.return_value.open.return_value = body({"ok": True, "result": []})
        self.api.call("getUpdates", offset=4, allowed_updates=["message"])
        request = opener.return_value.open.call_args.args[0]
        self.assertEqual(request.full_url,
                         f"https://api.telegram.org/bot{TOKEN}/getUpdates")
        self.assertEqual(request.get_method(), "POST")
        self.assertEqual(request.get_header("Content-type"), "application/json")
        self.assertEqual(json.loads(request.data),
                         {"offset": 4, "allowed_updates": ["message"]})
        self.assertGreaterEqual(opener.return_value.open.call_args.kwargs["timeout"], 25)

    @patch("agent_bridge.api.build_opener")
    def test_proxies_and_redirects_are_disabled(self, opener):
        opener.return_value.open.return_value = body({"ok": True, "result": 1})
        self.api.call("getMe")
        handlers = opener.call_args.args
        self.assertTrue(any(isinstance(h, ProxyHandler) for h in handlers))
        self.assertTrue(any(isinstance(h, NoRedirect) for h in handlers))
        proxy = next(h for h in handlers if isinstance(h, ProxyHandler))
        self.assertEqual(proxy.proxies, {})

    @patch("agent_bridge.api.build_opener")
    def test_rejection_when_ok_is_false(self, opener):
        opener.return_value.open.return_value = body(
            {"ok": False, "description": "Bad Request: chat not found"})
        with self.assertRaisesRegex(BridgeError, "Telegram rejected getMe"):
            self.api.call("getMe")

    @patch("agent_bridge.api.build_opener")
    def test_truthy_but_non_true_ok_is_rejected(self, opener):
        opener.return_value.open.return_value = body({"ok": 1, "result": "x"})
        with self.assertRaisesRegex(BridgeError, "Telegram rejected"):
            self.api.call("getMe")

    @patch("agent_bridge.api.build_opener")
    def test_a_malformed_reply_is_rejected(self, opener):
        cases = [
            body({"result": 1}),
            body([1, 2, 3]),
            body({"ok": True}),
        ]
        for holder in cases:
            opener.return_value.open.return_value = holder
            with self.assertRaisesRegex(BridgeError, "Telegram rejected"):
                self.api.call("getMe")

    @patch("agent_bridge.api.build_opener")
    def test_invalid_json_body(self, opener):
        holder = Mock()
        holder.__enter__ = Mock(return_value=io.BytesIO(b"<html>nope</html>"))
        holder.__exit__ = Mock(return_value=False)
        opener.return_value.open.return_value = holder
        with self.assertRaisesRegex(BridgeError, "Check connectivity"):
            self.api.call("getMe")

    @patch("agent_bridge.api.build_opener")
    def test_network_failures_are_reported_generically(self, opener):
        for failure in (OSError("dns"), TimeoutError("slow"),
                        ConnectionResetError("reset"), IncompleteRead(b"")):
            opener.return_value.open.side_effect = failure
            with self.assertRaisesRegex(BridgeError, "getMe failed. Check connectivity"):
                self.api.call("getMe")

    @patch("agent_bridge.api.build_opener")
    def test_http_error_hints(self, opener):
        expected = {401: "Check your bot token.",
                    403: "Check group membership and send permissions.",
                    409: "Stop competing pollers or use a dedicated bot.",
                    429: "Rate limited. Wait before retrying.",
                    400: "Check bot settings.",
                    500: "Check bot settings."}
        for code, hint in expected.items():
            with self.subTest(code=code):
                opener.return_value.open.side_effect = HTTPError(
                    "https://api.telegram.org/bot" + TOKEN + "/getMe", code, "x", {}, None)
                with self.assertRaises(BridgeError) as caught:
                    self.api.call("getMe")
                text = str(caught.exception)
                self.assertIn(f"HTTP {code}", text)
                self.assertIn(hint, text)

    @patch("agent_bridge.api.build_opener")
    def test_error_redaction(self, opener):
        for code in (401, 403, 409, 429, 500):
            opener.return_value.open.side_effect = HTTPError(TOKEN, code, TOKEN, {}, None)
            with self.assertRaises(BridgeError) as caught:
                BotAPI(TOKEN).call("getMe")
            self.assertNotIn(TOKEN, str(caught.exception))

    @patch("agent_bridge.api.build_opener")
    def test_no_exception_chain_can_leak_the_url(self, opener):
        opener.return_value.open.side_effect = HTTPError(TOKEN, 401, TOKEN, {}, None)
        with self.assertRaises(BridgeError) as caught:
            self.api.call("getMe")
        self.assertIsNone(caught.exception.__cause__)
        self.assertTrue(caught.exception.__suppress_context__)

    @patch("agent_bridge.api.build_opener")
    def test_method_name_is_echoed_for_every_failure_path(self, opener):
        opener.return_value.open.side_effect = OSError()
        with self.assertRaisesRegex(BridgeError, "sendMessage failed"):
            self.api.call("sendMessage", chat_id=1, text="x")
