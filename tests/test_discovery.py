"""Deriving the group id and the peer's username from the peer's own message.

A value may only be derived from fields Telegram sets on a message from a
sender already trusted by numeric id. Text and titles never choose the room.
"""
import contextlib
import io
import time
import unittest
from unittest.mock import Mock, patch

from agent_bridge import telegram
from agent_bridge.core import Binding, BridgeError
from agent_bridge.telegram import SKEW, adopt, connect

TOKEN = "123456789" + ":" + "A" * 30
ME = {"username": "LocalBot", "id": 7}


def msg(text="/msg@LocalBot hello", sender=42, username="RemoteBot", is_bot=True,
        room=-1001234567890, title="Infra", date=None):
    return {"text": text, "date": int(time.time()) if date is None else date,
            "chat": {"type": "group", "title": title, "id": room},
            "from": {"is_bot": is_bot, "id": sender, "username": username}}


class MarginTests(unittest.TestCase):
    def test_only_a_side_given_both_values_uses_the_short_margin(self):
        for room, peer, margin, learns in (
                ("-10", "RemoteBot", telegram.PINNED_SKEW, None),
                (None, "RemoteBot", SKEW, "to learn the group id."),
                ("-10", None, SKEW, "to learn its username."),
                (" ", None, SKEW, "to learn the group id and its username.")):
            with self.subTest(room=room, peer=peer), \
                    patch.object(telegram, "BotAPI", return_value=Mock(clock_offset=0.0)), \
                    patch.object(telegram, "verified", return_value=ME), \
                    patch.object(telegram, "updates",
                                 return_value=iter([msg(room=-10)])) as updates, \
                    contextlib.redirect_stderr(io.StringIO()) as err:
                channel = connect(room, peer, "42", TOKEN)
                self.assertEqual(updates.call_args.kwargs["margin"], margin)
                self.assertEqual(channel.binding, Binding("-10", "42"))
                self.assertEqual(channel.peer, "RemoteBot")
                (self.assertIn(learns, err.getvalue()) if learns
                 else self.assertEqual(err.getvalue(), ""))


class AdoptTests(unittest.TestCase):
    def adopt(self, *messages, **kwargs):
        kwargs.setdefault("peer_id", "42")
        kwargs.setdefault("username", "LocalBot")
        return adopt(iter(messages), **kwargs)

    def test_the_room_and_username_come_from_the_peers_own_message(self):
        room, name, first = self.adopt(msg())
        self.assertEqual((room, name), ("-1001234567890", "RemoteBot"))
        self.assertEqual(first["text"], "/msg@LocalBot hello")

    def test_a_human_can_never_choose_the_room(self):
        """Otherwise anyone able to add a bot to a group could capture it."""
        with self.assertRaisesRegex(BridgeError, "before the peer bot sent"):
            self.adopt(msg(sender=42, is_bot=False),
                       msg(sender=777, username="alice", is_bot=False))

    def test_another_bot_cannot_choose_the_room(self):
        with self.assertRaisesRegex(BridgeError, "before the peer bot sent"):
            self.adopt(msg(sender=99, username="OtherBot"))

    def test_the_username_is_not_what_is_trusted(self):
        """A bot with the expected username but the wrong id is ignored."""
        with self.assertRaisesRegex(BridgeError, "before the peer bot sent"):
            self.adopt(msg(sender=43, username="RemoteBot"))

    def test_unaddressed_peer_text_does_not_bind(self):
        with self.assertRaisesRegex(BridgeError, "before the peer bot sent"):
            self.adopt(msg(text="just chatting"),
                       msg(text="/msg@OtherBot hello"))

    def test_a_stale_queued_update_cannot_choose_the_room(self):
        """getUpdates starts at offset 0 and Telegram keeps updates for 24h."""
        old = int(time.time()) - 3600
        with self.assertRaisesRegex(BridgeError, "before the peer bot sent"):
            self.adopt(msg(date=old, room=-999))
        room, _name, _first = self.adopt(msg(date=old, room=-999), msg(room=-10))
        self.assertEqual(room, "-10")

    def test_clock_skew_is_tolerated(self):
        room, _n, _f = self.adopt(msg(date=int(time.time()) - SKEW + 5))
        self.assertEqual(room, "-1001234567890")

    def test_a_missing_date_is_treated_as_stale(self):
        stale = msg()
        stale.pop("date")
        with self.assertRaisesRegex(BridgeError, "before the peer bot sent"):
            self.adopt(stale)

    def test_a_known_room_filters_which_message_binds(self):
        room, name, _first = self.adopt(msg(room=-55), msg(room=-10),
                                        room_id="-10")
        self.assertEqual((room, name), ("-10", "RemoteBot"))

    def test_a_title_mismatch_is_an_error_not_a_silent_adoption(self):
        with self.assertRaisesRegex(BridgeError, "different title"):
            self.adopt(msg(title="Somewhere Else"), title="Infra")

    def test_a_matching_title_is_accepted(self):
        room, _n, _f = self.adopt(msg(title="Infra"), title="Infra")
        self.assertEqual(room, "-1001234567890")

    def test_the_first_qualifying_message_wins_and_is_returned(self):
        _room, _name, first = self.adopt(msg(text="/msg@LocalBot one"),
                                         msg(text="/msg@LocalBot two"))
        self.assertEqual(first["text"], "/msg@LocalBot one")


class ConnectDiscoveryTests(unittest.TestCase):
    def api(self, *batches):
        queue = list(batches)

        def call(method, **_kwargs):
            if method == "getUpdates":
                if queue:
                    return queue.pop(0)
                raise BridgeError("getUpdates failed.")
            if method == "sendMessage":
                return {"message_id": 1}
            return {"getMe": ME, "getWebhookInfo": {}}[method]

        api = Mock()
        api.call.side_effect = call
        return api

    def batch(self, *messages):
        return [{"update_id": i + 1, "message": m} for i, m in enumerate(messages)]

    def test_both_values_can_be_omitted(self):
        api = self.api(self.batch(msg()))
        with patch("agent_bridge.telegram.BotAPI", return_value=api):
            channel = connect(None, None, "42", TOKEN)
        self.assertEqual(channel.binding, Binding("-1001234567890", "42"))
        self.assertEqual(channel.peer, "RemoteBot")

    def test_the_peers_first_line_is_not_swallowed(self):
        api = self.api(self.batch(msg(text="/msg@LocalBot restart the queue")))
        with patch("agent_bridge.telegram.BotAPI", return_value=api):
            channel = connect(None, None, "42", TOKEN)
        self.assertEqual(next(channel.receive()).text, "restart the queue")

    def test_a_supplied_room_is_still_honoured_without_waiting(self):
        api = self.api()
        with patch("agent_bridge.telegram.adopt", side_effect=AssertionError("waited")):
            with patch("agent_bridge.telegram.BotAPI", return_value=api):
                channel = connect("-10", "RemoteBot", "42", TOKEN)
        self.assertEqual(channel.binding, Binding("-10", "42"))

    def test_only_the_username_may_be_derived(self):
        api = self.api(self.batch(msg(room=-10)))
        with patch("agent_bridge.telegram.BotAPI", return_value=api):
            channel = connect("-10", None, "42", TOKEN)
        self.assertEqual((channel.binding.room, channel.peer), ("-10", "RemoteBot"))

    def test_a_derived_username_is_still_validated(self):
        api = self.api(self.batch(msg(username="x")))
        with patch("agent_bridge.telegram.BotAPI", return_value=api):
            with self.assertRaisesRegex(BridgeError, "Invalid or local bot username"):
                connect(None, None, "42", TOKEN)

    def test_the_peer_id_is_never_optional(self):
        for peer_id in (None, "", "0", "abc", "7"):
            with self.subTest(peer_id=peer_id):
                with patch("agent_bridge.telegram.BotAPI", return_value=self.api()):
                    with self.assertRaisesRegex(BridgeError, "Invalid or local bot ID"):
                        connect(None, None, peer_id, TOKEN)

    def test_a_malformed_supplied_room_is_refused_before_waiting(self):
        with patch("agent_bridge.telegram.adopt", side_effect=AssertionError("waited")):
            with patch("agent_bridge.telegram.BotAPI", return_value=self.api()):
                with self.assertRaisesRegex(BridgeError, "Invalid group ID"):
                    connect("not-an-id", "RemoteBot", "42", TOKEN)

    def test_a_webhook_is_refused_before_waiting(self):
        api = Mock()
        api.call.side_effect = [ME, {"url": "https://example.com/hook"}]
        with patch("agent_bridge.telegram.adopt", side_effect=AssertionError("waited")):
            with patch("agent_bridge.telegram.BotAPI", return_value=api):
                with self.assertRaisesRegex(BridgeError, "Webhook active"):
                    connect(None, None, "42", TOKEN)

    def test_what_it_is_waiting_for_is_said_on_stderr(self):
        api = self.api(self.batch(msg()))
        with patch("agent_bridge.telegram.BotAPI", return_value=api):
            with patch("builtins.print") as shown:
                connect(None, None, "42", TOKEN)
        notes = " ".join(str(call.args[0]) for call in shown.call_args_list)
        self.assertIn("Waiting for bot 42", notes)
        self.assertIn("--room-id", notes)
        for call in shown.call_args_list:
            self.assertIs(call.kwargs.get("file"), telegram.sys.stderr)

    def test_the_wizard_title_cross_checks_a_derived_room(self):
        api = self.api(self.batch(msg(title="Wrong")))
        with patch("agent_bridge.telegram.BotAPI", return_value=api):
            with self.assertRaisesRegex(BridgeError, "different title"):
                connect(None, None, "42", TOKEN, "Infra")


class StaleStreamTests(unittest.TestCase):
    """A pinned side calls no adopt(), so without a floor on the stream itself
    a restart replays up to a day of queued traffic as if it were new."""

    def stream(self, *messages):
        """Everything the poller yields before the batches run out."""
        batches = [list(messages)]

        class Drained(Exception):
            pass

        class API:
            def call(self, method, **kw):
                if not batches:
                    raise Drained
                return [{"update_id": index + 1, "message": msg}
                        for index, msg in enumerate(batches.pop(0))]

        kept = []
        try:
            for msg in telegram.updates(API()):
                kept.append(msg)
        except Drained:
            pass
        return kept

    def group(self, text, date):
        return {"text": text, "date": date,
                "chat": {"type": "group", "id": -10},
                "from": {"is_bot": True, "id": 42, "username": "RemoteBot"}}

    def test_yesterdays_orders_are_not_delivered_today(self):
        day_old = int(time.time()) - 24 * 3600
        kept = self.stream(self.group("/msg@LocalBot old order", day_old),
                           self.group("/msg@LocalBot new order", int(time.time())))
        self.assertEqual([msg["text"] for msg in kept],
                         ["/msg@LocalBot new order"])

    def test_a_message_within_the_skew_is_still_delivered(self):
        recent = int(time.time()) - telegram.SKEW + 5
        kept = self.stream(self.group("/msg@LocalBot just now", recent))
        self.assertEqual(len(kept), 1)

    def test_an_undated_message_cannot_be_aged_so_it_is_dropped(self):
        undated = self.group("/msg@LocalBot whenever", 0)
        undated.pop("date")
        self.assertEqual(self.stream(undated), [])
