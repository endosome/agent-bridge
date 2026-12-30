import unittest
from unittest.mock import patch

from chat.cli import run
from chat.core import Binding, Message, incoming


class FakeChannel:
    binding = Binding("room", "trusted")

    def __init__(self):
        self.sent = []

    def receive(self):
        yield Message("wrong", "trusted", "wrong room")
        yield Message("room", "unknown", "wrong peer")
        yield Message("room", "trusted", "/quit\n\x1b[31m")

    def send(self, text):
        self.sent.append(text)


class CoreTests(unittest.TestCase):
    def test_filter_and_escape_without_executing_commands(self):
        channel = FakeChannel()
        self.assertEqual(list(incoming(channel)), [r"[trusted] /quit\n\x1b[31m"])
        self.assertEqual(channel.sent, [])

    @patch("chat.cli.threading.Thread")
    @patch("builtins.input", side_effect=[" ", "hello", "/quit"])
    def test_send_and_quit(self, _input, _thread):
        channel = FakeChannel()
        self.assertEqual(run(channel), 0)
        self.assertEqual(channel.sent, ["hello"])
