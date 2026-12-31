import unittest
from unittest.mock import patch

from agent_bridge.cli import run
from agent_bridge.core import Binding, Channel, BridgeError, Message, incoming, safe


class FakeChannel:
    binding = Binding("room", "trusted")

    def __init__(self, messages=None):
        self.sent = []
        self.messages = messages

    def receive(self):
        if self.messages is None:
            yield Message("wrong", "trusted", "wrong room")
            yield Message("room", "unknown", "wrong peer")
            yield Message("room", "trusted", "/quit\n\x1b[31m")
        else:
            yield from self.messages

    def send(self, text):
        self.sent.append(text)


class SafeTests(unittest.TestCase):
    def test_printable_text_is_unchanged(self):
        for text in ("hello", "héllo wörld", "日本語", "a b\tc".replace("\t", " ")):
            self.assertEqual(safe(text), text)

    def test_control_characters_are_escaped_not_emitted(self):
        self.assertEqual(safe("a\nb"), "a\\nb")
        self.assertEqual(safe("a\rb"), "a\\rb")
        self.assertEqual(safe("a\tb"), "a\\tb")
        self.assertEqual(safe("\x00"), "\\x00")
        self.assertEqual(safe("\x1b[31mred"), "\\x1b[31mred")
        self.assertEqual(safe("\x07"), "\\x07")

    def test_no_raw_control_byte_survives(self):
        raw = "".join(chr(code) for code in range(0, 32)) + "\x7f"
        escaped = safe(raw)
        for char in raw:
            self.assertNotIn(char, escaped)
        self.assertTrue(escaped.isprintable())

    def test_bidi_and_separator_controls_are_escaped(self):
        for char in ("\u202e", "\u2028", "\u2029", "\u200b"):
            self.assertNotIn(char, safe(char))

    def test_quotes_and_backslashes_stay_readable(self):
        self.assertEqual(safe("it's \"quoted\" \\ok"), "it's \"quoted\" \\ok")

    def test_empty_string(self):
        self.assertEqual(safe(""), "")


class BindingTests(unittest.TestCase):
    def setUp(self):
        self.binding = Binding("room", "trusted")

    def test_accepts_only_exact_room_and_sender(self):
        cases = {
            ("room", "trusted"): True,
            ("room", "other"): False,
            ("other", "trusted"): False,
            ("other", "other"): False,
            ("Room", "trusted"): False,
            ("room", "Trusted"): False,
            ("room ", "trusted"): False,
            ("", ""): False,
        }
        for (room, sender), expected in cases.items():
            with self.subTest(room=room, sender=sender):
                message = Message(room, sender, "hi")
                self.assertIs(self.binding.accepts(message), expected)

    def test_text_never_influences_acceptance(self):
        for text in ("", "/quit", "\x1b[31m", "x" * 5000):
            self.assertTrue(self.binding.accepts(Message("room", "trusted", text)))

    def test_binding_is_frozen_and_comparable(self):
        self.assertEqual(Binding("room", "trusted"), self.binding)
        self.assertNotEqual(Binding("room", "x"), self.binding)
        with self.assertRaises(AttributeError):
            self.binding.room = "other"


class MessageTests(unittest.TestCase):
    def test_message_is_frozen_and_comparable(self):
        message = Message("r", "s", "t")
        self.assertEqual(message, Message("r", "s", "t"))
        self.assertNotEqual(message, Message("r", "s", "other"))
        with self.assertRaises(AttributeError):
            message.text = "other"


class IncomingTests(unittest.TestCase):
    def test_filter_and_escape_without_executing_commands(self):
        channel = FakeChannel()
        self.assertEqual(list(incoming(channel)), [r"[trusted] /quit\n\x1b[31m"])
        self.assertEqual(channel.sent, [])

    def test_empty_stream_yields_nothing(self):
        self.assertEqual(list(incoming(FakeChannel([]))), [])

    def test_sender_is_also_escaped(self):
        hostile = "peer\x1b[2J\n"
        channel = FakeChannel([Message("room", hostile, "hi")])
        channel.binding = Binding("room", hostile)
        self.assertEqual(list(incoming(channel)), [r"[peer\x1b[2J\n] hi"])

    def test_every_accepted_message_is_yielded_in_order(self):
        channel = FakeChannel([
            Message("room", "trusted", "one"),
            Message("room", "intruder", "dropped"),
            Message("room", "trusted", "two"),
        ])
        self.assertEqual(list(incoming(channel)),
                         ["[trusted] one", "[trusted] two"])

    def test_is_lazy(self):
        seen = []

        class Lazy(FakeChannel):
            def receive(inner):
                for index in range(3):
                    seen.append(index)
                    yield Message("room", "trusted", str(index))

        stream = incoming(Lazy())
        self.assertEqual(seen, [])
        self.assertEqual(next(stream), "[trusted] 0")
        self.assertEqual(seen, [0])


class ProtocolTests(unittest.TestCase):
    def test_fake_channel_satisfies_the_contract(self):
        self.assertTrue(hasattr(Channel, "receive"))
        self.assertTrue(hasattr(Channel, "send"))
        channel = FakeChannel([])
        self.assertIsInstance(channel.binding, Binding)
        channel.send("x")
        self.assertEqual(channel.sent, ["x"])

    def test_chat_error_is_an_exception_with_plain_text(self):
        error = BridgeError("no credentials here")
        self.assertIsInstance(error, Exception)
        self.assertEqual(str(error), "no credentials here")


class RunTests(unittest.TestCase):
    @patch("agent_bridge.cli.threading.Thread")
    @patch("builtins.input", side_effect=[" ", "hello", "/quit"])
    def test_send_and_quit(self, _input, _thread):
        channel = FakeChannel()
        self.assertEqual(run(channel), 0)
        self.assertEqual(channel.sent, ["hello"])
