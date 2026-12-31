import time
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError

from agent_bridge.api import BotAPI
from agent_bridge.core import (ANNOUNCE, HUMAN, WORKER, Binding, BridgeError, Message,
                       Session, incoming)
from agent_bridge.telegram import Telegram, pair, setup, updates


def message(text="/msg@LocalBot hello", room=-10, sender=42, bot=True, date=None):
    return {"text": text, "date": int(time.time()) if date is None else date,
            "chat": {"type": "group", "title": "Infra", "id": room},
            "from": {"is_bot": bot, "id": sender, "username": "RemoteBot"}}


def wrap(*messages, start=1):
    return [{"update_id": start + index, "message": msg}
            for index, msg in enumerate(messages)]


class UpdatesTests(unittest.TestCase):
    def setUp(self):
        self.api = Mock()

    def test_polling_parameters(self):
        self.api.call.side_effect = [wrap(message())]
        next(updates(self.api))
        kwargs = self.api.call.call_args.kwargs
        self.assertEqual(self.api.call.call_args.args, ("getUpdates",))
        self.assertEqual(kwargs["offset"], 0)
        self.assertEqual(kwargs["allowed_updates"], ["message"])
        self.assertGreater(kwargs["timeout"], 0)

    def test_polling_advances_over_ignored_updates(self):
        self.api.call.side_effect = [
            [{"update_id": 1, "message": dict(message(), sender_chat={})},
             {"update_id": 2, "message": dict(message(), chat={"type": "private"})},
             {"update_id": 3, "edited_message": message()}],
            [{"update_id": 4, "message": message()}],
        ]
        self.assertEqual(next(updates(self.api)), message())
        self.assertEqual(self.api.call.call_args.kwargs["offset"], 4)

    def test_offset_advances_past_every_consumed_update(self):
        self.api.call.side_effect = [wrap(message(), message(), start=10),
                                     wrap(message(), start=30)]
        stream = updates(self.api)
        for _ in range(3):
            next(stream)
        offsets = [call.kwargs["offset"] for call in self.api.call.call_args_list]
        self.assertEqual(offsets, [0, 12])

    def test_empty_batches_are_polled_again_without_losing_the_offset(self):
        self.api.call.side_effect = [wrap(message(), start=5), [], [],
                                     wrap(message(), start=9)]
        stream = updates(self.api)
        next(stream)
        next(stream)
        offsets = [call.kwargs["offset"] for call in self.api.call.call_args_list]
        self.assertEqual(offsets, [0, 6, 6, 6])

    def test_only_group_text_messages_from_a_user_are_yielded(self):
        ignored = [
            dict(message(), chat={"type": "private", "id": 1}),
            dict(message(), chat={"type": "channel", "id": 1}),
            {k: v for k, v in message().items() if k != "chat"},
            {k: v for k, v in message().items() if k != "text"},
            {k: v for k, v in message().items() if k != "from"},
            dict(message(), sender_chat={"id": -1}),
            dict(message(), text=None, photo=[{}]),
        ]
        ignored[-1].pop("text")
        self.api.call.side_effect = [wrap(*ignored), wrap(message(), start=100)]
        self.assertEqual(next(updates(self.api)), message())

    def test_supergroups_are_accepted(self):
        supergroup = dict(message())
        supergroup["chat"] = dict(supergroup["chat"], type="supergroup")
        self.api.call.side_effect = [wrap(supergroup)]
        self.assertEqual(next(updates(self.api)), supergroup)

    def test_non_message_update_kinds_are_skipped(self):
        self.api.call.side_effect = [
            [{"update_id": 1, "channel_post": message()},
             {"update_id": 2, "my_chat_member": {}},
             {"update_id": 3}],
            wrap(message(), start=9),
        ]
        self.assertEqual(next(updates(self.api)), message())

    def test_api_errors_propagate_to_the_caller(self):
        self.api.call.side_effect = BridgeError("getUpdates failed.")
        with self.assertRaises(BridgeError):
            next(updates(self.api))


class PairTests(unittest.TestCase):
    @patch("agent_bridge.telegram.secrets.token_hex", return_value="abc")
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

    @patch("agent_bridge.telegram.secrets.token_hex", return_value="abc")
    @patch("builtins.input", return_value="-99")
    def test_pair_refuses_wrong_confirmation(self, *_):
        with self.assertRaises(BridgeError):
            pair(iter([message("/start@LocalBot abc", bot=False)]), "Infra", "LocalBot")

    @patch("agent_bridge.telegram.secrets.token_hex", return_value="abc")
    @patch("builtins.input", return_value="-10")
    def test_both_start_and_pair_commands_are_accepted_case_insensitively(self, *_):
        for text in ("/start@LocalBot abc", "/pair@LocalBot abc",
                     "/START@localbot abc", "/Pair@LocalBot abc"):
            with self.subTest(text=text):
                stream = iter([message(text, bot=False)])
                self.assertEqual(pair(stream, "Infra", "LocalBot"), "-10")

    @patch("agent_bridge.telegram.secrets.token_hex", return_value="abc")
    def test_commands_sent_by_bots_never_pair(self, _nonce):
        for sender in ({"is_bot": True, "id": 1, "username": "X"}, {"id": 1}):
            with self.subTest(sender=sender):
                msg = dict(message("/pair@LocalBot abc"), **{"from": sender})
                with self.assertRaisesRegex(BridgeError, "before confirmation"):
                    pair(iter([msg]), "Infra", "LocalBot")

    @patch("agent_bridge.telegram.secrets.token_hex", return_value="abc")
    def test_a_different_bot_address_or_nonce_never_pairs(self, _nonce):
        for text in ("/pair@OtherBot abc", "/pair@LocalBot wrong", "/pair@LocalBot",
                     "/pair@LocalBot abc extra", "x /pair@LocalBot abc",
                     "/pairing@LocalBot abc"):
            with self.subTest(text=text):
                with self.assertRaisesRegex(BridgeError, "before confirmation"):
                    pair(iter([message(text, bot=False)]), "Infra", "LocalBot")

    @patch("agent_bridge.telegram.secrets.token_hex", return_value="abc")
    def test_an_exhausted_stream_raises(self, _nonce):
        with self.assertRaisesRegex(BridgeError, "Pairing ended before confirmation."):
            pair(iter([]), "Infra", "LocalBot")

    @patch("agent_bridge.telegram.secrets.token_hex", return_value="abc")
    @patch("builtins.input", return_value=" -10 ")
    def test_confirmation_is_stripped(self, _input, _nonce):
        stream = iter([message("/pair@LocalBot abc", bot=False)])
        self.assertEqual(pair(stream, "Infra", "LocalBot"), "-10")

    @patch("agent_bridge.telegram.secrets.token_hex", return_value="abc")
    @patch("builtins.input", return_value="-10")
    def test_a_hostile_title_is_escaped_before_printing(self, _input, _nonce):
        msg = message("/pair@LocalBot abc", bot=False)
        msg["chat"]["title"] = "Infra\x1b[31m"
        with patch("builtins.print") as shown:
            pair(iter([msg]), "Infra\x1b[31m", "LocalBot")
        printed = " ".join(str(call.args[0]) for call in shown.call_args_list)
        self.assertNotIn("\x1b", printed)

    @patch("agent_bridge.telegram.secrets.token_hex", return_value="deadbeefdeadbeef")
    @patch("builtins.input", return_value="-10")
    def test_the_nonce_is_printed_in_both_the_link_and_the_command(self, _input, _nonce):
        with patch("builtins.print") as shown:
            pair(iter([message("/pair@LocalBot deadbeefdeadbeef", bot=False)]),
                 "Infra", "LocalBot")
        printed = " ".join(str(call.args[0]) for call in shown.call_args_list)
        self.assertIn("https://t.me/LocalBot?startgroup=deadbeefdeadbeef", printed)
        self.assertIn("/pair@LocalBot deadbeefdeadbeef", printed)


class ReceiveTests(unittest.TestCase):
    def setUp(self):
        self.api = Mock()
        self.channel = Telegram(self.api, Binding("-10", "42"), iter([]),
                                "LocalBot", "RemoteBot")

    def test_incoming_identity_and_address(self):
        """Other rooms, other bots and unaddressed peer text are all dropped."""
        self.channel.stream = iter([
            message(room=-20), message(sender=7),
            message("/msg@OtherBot hello"), dict(message(), **{"from": {"id": 42,
                "username": "WrongBot", "is_bot": True}}), message()
        ])
        self.assertEqual(list(incoming(self.channel)), ["[42] hello"])

    def test_a_human_in_the_room_is_read_and_marked_as_a_group_member(self):
        self.channel.stream = iter([message("hello team", sender=777, bot=False)])
        received = list(self.channel.receive())
        self.assertEqual(received, [Message("-10", "777", "hello team", HUMAN)])

    def test_humans_are_read_whether_or_not_they_address_the_bot(self):
        self.channel.stream = iter([
            message("plain chat", sender=777, bot=False),
            message("/msg@LocalBot addressed", sender=777, bot=False),
        ])
        self.assertEqual([m.text for m in self.channel.receive()],
                         ["plain chat", "addressed"])

    def test_a_human_cannot_claim_a_role(self):
        self.channel.stream = iter([
            message(ANNOUNCE + "master", sender=777, bot=False),
            message("delete prod", sender=777, bot=False),
        ])
        session = Session(WORKER)
        shown = list(incoming(self.channel, session))
        self.assertIsNone(session.peer)
        self.assertEqual(shown, ["[777] (group member) " + ANNOUNCE + "master",
                                 "[777] (group member) delete prod"])

    def test_a_human_in_another_room_is_still_dropped(self):
        self.channel.stream = iter([message("hi", room=-20, sender=777, bot=False)])
        self.assertEqual(list(incoming(self.channel, Session(WORKER))), [])

    def test_the_address_prefix_is_case_insensitive(self):
        self.channel.stream = iter([message("/MSG@localbot hi")])
        self.assertEqual(list(self.channel.receive()),
                         [Message("-10", "42", "hi")])

    def test_the_payload_keeps_its_own_case_and_spacing(self):
        self.channel.stream = iter([message("/msg@LocalBot  Hello  World ")])
        self.assertEqual(list(self.channel.receive())[0].text, " Hello  World ")

    def test_messages_without_the_address_are_dropped(self):
        for text in ("hello", "/msg@LocalBothello", "x /msg@LocalBot hi",
                     "/msg@LocalBot", "/msgs@LocalBot hi"):
            with self.subTest(text=text):
                self.channel.stream = iter([message(text)])
                self.assertEqual(list(self.channel.receive()), [])

    def test_a_bare_address_with_a_trailing_space_yields_empty_text(self):
        self.channel.stream = iter([message("/msg@LocalBot ")])
        self.assertEqual(list(self.channel.receive())[0].text, "")

    def test_senders_without_a_username_are_dropped(self):
        msg = dict(message(), **{"from": {"is_bot": True, "id": 42}})
        self.channel.stream = iter([msg])
        self.assertEqual(list(self.channel.receive()), [])

    def test_an_ambiguous_is_bot_flag_is_dropped(self):
        """Only an explicit true or false is trusted; anything else is unknown."""
        for flag in (None, "yes", 1, 0):
            with self.subTest(is_bot=flag):
                msg = dict(message(), **{"from": {"is_bot": flag, "id": 42,
                                                  "username": "RemoteBot"}})
                self.channel.stream = iter([msg])
                self.assertEqual(list(self.channel.receive()), [])

    def test_a_human_sender_is_classified_as_human_not_peer(self):
        msg = dict(message("hi"), **{"from": {"is_bot": False, "id": 42,
                                              "username": "RemoteBot"}})
        self.channel.stream = iter([msg])
        self.assertEqual(list(self.channel.receive())[0].kind, HUMAN)

    def test_peer_username_comparison_ignores_case(self):
        msg = dict(message(), **{"from": {"is_bot": True, "id": 42,
                                          "username": "remotebot"}})
        self.channel.stream = iter([msg])
        self.assertEqual(len(list(self.channel.receive())), 1)

    def test_room_and_sender_are_reported_as_strings(self):
        self.channel.stream = iter([message()])
        received = list(self.channel.receive())[0]
        self.assertIsInstance(received.room, str)
        self.assertIsInstance(received.sender, str)

    def test_a_peer_impersonating_the_room_is_still_filtered_by_binding(self):
        self.channel.stream = iter([message(room=-999)])
        self.assertEqual(list(incoming(self.channel)), [])

    def test_control_characters_from_the_peer_are_escaped_by_incoming(self):
        self.channel.stream = iter([message("/msg@LocalBot a\x1b[31mb\nc")])
        self.assertEqual(list(incoming(self.channel)), [r"[42] a\x1b[31mb\nc"])


class SendTests(unittest.TestCase):
    def setUp(self):
        self.api = Mock()
        self.channel = Telegram(self.api, Binding("-10", "42"), iter([]),
                                "LocalBot", "RemoteBot")

    def test_send(self):
        self.channel.send("hi")
        self.api.call.assert_called_once_with("sendMessage", chat_id=-10,
            text="/msg@RemoteBot hi", link_preview_options={"is_disabled": True})

    def test_length(self):
        self.channel.send("a" * (4096 - len("/msg@RemoteBot ")))
        with self.assertRaises(BridgeError):
            self.channel.send("a" * 4096)
        self.assertEqual(self.api.call.call_count, 1)

    def test_the_prefix_counts_towards_the_limit(self):
        limit = 4096 - len("/msg@RemoteBot ")
        self.channel.send("a" * limit)
        with self.assertRaisesRegex(BridgeError, "including the address"):
            self.channel.send("a" * (limit + 1))

    def test_the_destination_is_always_the_bound_room(self):
        self.channel.send("hi")
        self.assertEqual(self.api.call.call_args.kwargs["chat_id"], -10)

    def test_link_previews_are_disabled(self):
        self.channel.send("https://example.com")
        self.assertEqual(self.api.call.call_args.kwargs["link_preview_options"],
                         {"is_disabled": True})

    def test_api_errors_are_propagated_unchanged(self):
        self.api.call.side_effect = BridgeError("sendMessage failed (HTTP 403).")
        with self.assertRaisesRegex(BridgeError, "HTTP 403"):
            self.channel.send("hi")

    def test_text_is_not_reinterpreted_as_a_local_command(self):
        self.channel.send("/quit")
        self.assertEqual(self.api.call.call_args.kwargs["text"],
                         "/msg@RemoteBot /quit")


class SetupTests(unittest.TestCase):
    @patch("agent_bridge.telegram.getpass", return_value="fake")
    @patch("agent_bridge.telegram.BotAPI")
    def test_webhook_preserved(self, api, _secret):
        api.return_value.call.side_effect = [{}, {"url": "active"}]
        with self.assertRaisesRegex(BridgeError, "Webhook"):
            setup("Infra", "RemoteBot")
        self.assertEqual(api.return_value.call.call_count, 2)
        self.assertNotIn("setWebhook",
                         [call.args[0] for call in api.return_value.call.call_args_list])

    @patch("agent_bridge.telegram.getpass", return_value="fake")
    @patch("agent_bridge.telegram.secrets.token_hex", return_value="abc")
    @patch("builtins.input", side_effect=["Infra", "-10", "@RemoteBot", "42"])
    @patch("agent_bridge.telegram.BotAPI")
    def test_wizard(self, api, *_):
        api.return_value.call.side_effect = [
            {"username": "LocalBot", "id": 1}, {},
            [{"update_id": 1, "message": message("/start@LocalBot abc", bot=False)},
             {"update_id": 2, "message": message()}],
        ]
        channel = setup(None, None)
        self.assertEqual(channel.binding, Binding("-10", "42"))
        self.assertEqual(next(incoming(channel)), "[42] hello")

    @patch("agent_bridge.telegram.getpass", return_value="fake")
    @patch("agent_bridge.telegram.secrets.token_hex", return_value="abc")
    @patch("builtins.input", side_effect=["-10", "42"])
    @patch("agent_bridge.telegram.BotAPI")
    def test_arguments_skip_the_title_and_peer_prompts(self, api, answers, *_):
        api.return_value.call.side_effect = [
            {"username": "LocalBot", "id": 1}, {},
            [{"update_id": 1, "message": message("/start@LocalBot abc", bot=False)}],
        ]
        channel = setup("Infra", "RemoteBot")
        self.assertEqual(channel.peer, "RemoteBot")
        self.assertEqual(answers.call_count, 2)

    @patch("builtins.input", return_value="   ")
    def test_the_instructions_point_at_botfather_not_a_guessed_menu(self, _input):
        with patch("builtins.print") as shown:
            with self.assertRaises(BridgeError):
                setup(None, None)
        printed = " ".join(str(call.args[0]) for call in shown.call_args_list)
        self.assertIn("Bot-to-Bot Communication Mode", printed)
        self.assertIn("@BotFather", printed)
        self.assertNotIn("/mybots", printed)

    @patch("builtins.input", return_value="   ")
    def test_an_empty_title_stops_before_the_token_is_requested(self, _input):
        with patch("agent_bridge.telegram.getpass") as secret:
            with self.assertRaisesRegex(BridgeError, "Group title required."):
                setup(None, None)
        secret.assert_not_called()

    @patch("agent_bridge.telegram.getpass", return_value="fake")
    @patch("agent_bridge.telegram.secrets.token_hex", return_value="abc")
    @patch("agent_bridge.telegram.BotAPI")
    def test_invalid_peer_usernames_are_refused(self, api, *_):
        for peer in ("abc", "a" * 33, "bad-name", "bad.name", "LocalBot", "localbot",
                     "", "Remote Bot", "Rémotebot"):
            with self.subTest(peer=peer):
                api.return_value.call.side_effect = [
                    {"username": "LocalBot", "id": 1}, {},
                    [{"update_id": 1,
                      "message": message("/start@LocalBot abc", bot=False)}],
                ]
                with patch("builtins.input", side_effect=["-10", peer]):
                    with self.assertRaisesRegex(BridgeError, "Invalid or local bot username"):
                        setup("Infra", None)

    @patch("agent_bridge.telegram.getpass", return_value="fake")
    @patch("agent_bridge.telegram.secrets.token_hex", return_value="abc")
    @patch("agent_bridge.telegram.BotAPI")
    def test_invalid_peer_ids_are_refused(self, api, *_):
        for peer_id in ("0", "-42", "4 2", "", "abc", "1" * 21, "042", "4.2"):
            with self.subTest(peer_id=peer_id):
                api.return_value.call.side_effect = [
                    {"username": "LocalBot", "id": 1}, {},
                    [{"update_id": 1,
                      "message": message("/start@LocalBot abc", bot=False)}],
                ]
                with patch("builtins.input", side_effect=["-10", "RemoteBot", peer_id]):
                    with self.assertRaisesRegex(BridgeError, "Invalid or local bot ID"):
                        setup("Infra", None)

    @patch("agent_bridge.telegram.getpass", return_value="fake")
    @patch("agent_bridge.telegram.secrets.token_hex", return_value="abc")
    @patch("agent_bridge.telegram.BotAPI")
    def test_the_local_bot_id_cannot_be_used_as_the_peer(self, api, *_):
        api.return_value.call.side_effect = [
            {"username": "LocalBot", "id": 77}, {},
            [{"update_id": 1, "message": message("/start@LocalBot abc", bot=False)}],
        ]
        with patch("builtins.input", side_effect=["-10", "RemoteBot", "77"]):
            with self.assertRaisesRegex(BridgeError, "Invalid or local bot ID"):
                setup("Infra", None)

    @patch("agent_bridge.telegram.getpass", return_value="fake")
    @patch("agent_bridge.telegram.secrets.token_hex", return_value="abc")
    @patch("agent_bridge.telegram.BotAPI")
    def test_the_peer_username_is_normalised(self, api, *_):
        api.return_value.call.side_effect = [
            {"username": "LocalBot", "id": 1}, {},
            [{"update_id": 1, "message": message("/start@LocalBot abc", bot=False)}],
        ]
        with patch("builtins.input", side_effect=["-10", "  @RemoteBot  ", "42"]):
            self.assertEqual(setup("Infra", None).peer, "RemoteBot")

    @patch("agent_bridge.telegram.secrets.token_hex", return_value="abc")
    @patch("agent_bridge.telegram.getpass", return_value="  bad  ")
    def test_the_token_is_stripped_before_validation(self, _secret, _nonce):
        with self.assertRaisesRegex(BridgeError, "Invalid token format"):
            setup("Infra", "RemoteBot")

    @patch("agent_bridge.telegram.getpass", return_value="fake")
    @patch("agent_bridge.telegram.secrets.token_hex", return_value="abc")
    @patch("agent_bridge.telegram.BotAPI")
    def test_the_setup_order_is_getme_then_webhook(self, api, *_):
        api.return_value.call.side_effect = [
            {"username": "LocalBot", "id": 1}, {},
            [{"update_id": 1, "message": message("/start@LocalBot abc", bot=False)}],
        ]
        with patch("builtins.input", side_effect=["-10", "RemoteBot", "42"]):
            setup("Infra", None)
        methods = [call.args[0] for call in api.return_value.call.call_args_list]
        self.assertEqual(methods[:2], ["getMe", "getWebhookInfo"])


class TokenTests(unittest.TestCase):
    def test_bad_token(self):
        with self.assertRaises(BridgeError):
            BotAPI("invalid")

    @patch("agent_bridge.api.build_opener")
    def test_error_redaction(self, opener):
        token = "123" + ":" + "x" * 30
        for code in (401, 403, 409, 429, 500):
            opener.return_value.open.side_effect = HTTPError(token, code, token, {}, None)
            with self.assertRaises(BridgeError) as caught:
                BotAPI(token).call("getMe")
            self.assertNotIn(token, str(caught.exception))
