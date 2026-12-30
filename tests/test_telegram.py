import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError

from chat.api import BotAPI
from chat.core import Binding, ChatError, incoming
from chat.telegram import Telegram, pair, setup, updates


def message(text="/msg@LocalBot hello", room=-10, sender=42, bot=True):
    return {"text": text, "chat": {"type": "group", "title": "Infra", "id": room},
            "from": {"is_bot": bot, "id": sender, "username": "RemoteBot"}}


class TelegramTests(unittest.TestCase):
    def setUp(self):
        self.api = Mock()
        self.channel = Telegram(self.api, Binding("-10", "42"), iter([]),
                                "LocalBot", "RemoteBot")

    def test_incoming_identity_and_address(self):
        self.channel.stream = iter([
            message(room=-20), message(sender=7), message(bot=False),
            message("/msg@OtherBot hello"), dict(message(), **{"from": {"id": 42,
                "username": "WrongBot", "is_bot": True}}), message()
        ])
        self.assertEqual(list(incoming(self.channel)), ["[42] hello"])

    def test_polling_advances_over_ignored_updates(self):
        self.api.call.side_effect = [
            [{"update_id": 1, "message": dict(message(), sender_chat={})},
             {"update_id": 2, "message": dict(message(), chat={"type": "private"})},
             {"update_id": 3, "edited_message": message()}],
            [{"update_id": 4, "message": message()}],
        ]
        self.assertEqual(next(updates(self.api)), message())
        self.assertEqual(self.api.call.call_args.kwargs["offset"], 4)

    def test_send(self):
        self.channel.send("hi")
        self.api.call.assert_called_once_with("sendMessage", chat_id=-10,
            text="/msg@RemoteBot hi", link_preview_options={"is_disabled": True})

    def test_length(self):
        self.channel.send("a" * (4096 - len("/msg@RemoteBot ")))
        with self.assertRaises(ChatError):
            self.channel.send("a" * 4096)
        self.assertEqual(self.api.call.call_count, 1)

    @patch("chat.telegram.secrets.token_hex", return_value="abc")
    @patch("builtins.input", return_value="-10")
    def test_pair_only_fresh_human_command_in_named_room(self, answer, _nonce):
        command = "/pair@LocalBot abc"
        wrong = message(command, bot=False)
        wrong["chat"]["title"] = "Other"
        stream = iter([wrong, message(command), message("/pair@LocalBot old", bot=False),
                       message(command, bot=False)])
        self.assertEqual(pair(stream, "Infra", "LocalBot"), "-10")
        self.assertEqual(list(stream), [])
        answer.assert_called_once()

    @patch("chat.telegram.secrets.token_hex", return_value="abc")
    @patch("builtins.input", return_value="-99")
    def test_pair_refuses_wrong_confirmation(self, *_):
        with self.assertRaises(ChatError):
            pair(iter([message("/start@LocalBot abc", bot=False)]), "Infra", "LocalBot")

    @patch("chat.telegram.getpass", return_value="fake")
    @patch("chat.telegram.BotAPI")
    def test_webhook_preserved(self, api, _secret):
        api.return_value.call.side_effect = [{}, {"url": "active"}]
        with self.assertRaisesRegex(ChatError, "Webhook"):
            setup("Infra", "RemoteBot")
        self.assertEqual(api.return_value.call.call_count, 2)

    @patch("chat.telegram.getpass", return_value="fake")
    @patch("chat.telegram.secrets.token_hex", return_value="abc")
    @patch("builtins.input", side_effect=["Infra", "-10", "@RemoteBot", "42"])
    @patch("chat.telegram.BotAPI")
    def test_wizard(self, api, *_):
        api.return_value.call.side_effect = [
            {"username": "LocalBot", "id": 1}, {},
            [{"update_id": 1, "message": message("/start@LocalBot abc", bot=False)},
             {"update_id": 2, "message": message()}],
        ]
        channel = setup(None, None)
        self.assertEqual(channel.binding, Binding("-10", "42"))
        self.assertEqual(next(incoming(channel)), "[42] hello")

    def test_bad_token(self):
        with self.assertRaises(ChatError):
            BotAPI("invalid")

    @patch("chat.api.build_opener")
    def test_error_redaction(self, opener):
        token = "123:" + "x" * 30
        for code in (401, 403, 409, 429, 500):
            opener.return_value.open.side_effect = HTTPError(token, code, token, {}, None)
            with self.assertRaises(ChatError) as caught:
                BotAPI(token).call("getMe")
            self.assertNotIn(token, str(caught.exception))
