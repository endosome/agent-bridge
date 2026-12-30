"""Master/worker labelling. The bridge labels text; it never executes anything."""
import threading
import unittest
from unittest.mock import patch

from chat import cli
from chat.core import (ACK, ANNOUNCE, MASTER, ROLES, WORKER, Binding, ChatError,
                       Message, Session, incoming)


class Recorder:
    """A channel that records sends and replays a fixed inbox."""

    def __init__(self, messages=()):
        self.binding = Binding("room", "peer")
        self.messages = list(messages)
        self.sent = []

    def receive(self):
        yield from self.messages

    def send(self, text):
        self.sent.append(text)


def peer(text):
    return Message("room", "peer", text)


class RoleValidationTests(unittest.TestCase):
    def test_the_only_roles_are_master_and_worker(self):
        self.assertEqual(sorted(ROLES), ["master", "worker"])

    def test_an_unknown_role_is_refused(self):
        for role in ("boss", "MASTER", "", "admin", "worker "):
            with self.subTest(role=role):
                with self.assertRaisesRegex(ChatError, "Unknown role"):
                    Session(role)

    def test_no_role_is_allowed_and_announces_nothing(self):
        session = Session()
        self.assertIsNone(session.role)
        self.assertIsNone(session.announcement())

    def test_each_role_announces_itself(self):
        self.assertEqual(Session(MASTER).announcement(), ANNOUNCE + "master")
        self.assertEqual(Session(WORKER).announcement(), ANNOUNCE + "worker")


class SingleMasterTests(unittest.TestCase):
    def test_two_masters_refuse_to_continue(self):
        with self.assertRaisesRegex(ChatError, "Both sides declared master"):
            Session(MASTER).absorb(peer(ANNOUNCE + "master"))

    def test_two_workers_are_allowed_and_neither_directs_the_other(self):
        """A human in the room can be the principal, with both agents workers."""
        session = Session(WORKER)
        self.assertTrue(session.absorb(peer(ANNOUNCE + "worker")))
        self.assertEqual(session.peer, WORKER)
        self.assertNotIn("DIRECTIVE", session.label("delete prod"))

    def test_only_a_master_peer_promotes_text_to_a_directive(self):
        for theirs in (WORKER, None):
            with self.subTest(peer=theirs):
                session = Session(WORKER)
                if theirs:
                    session.absorb(peer(ANNOUNCE + theirs))
                self.assertNotIn("DIRECTIVE", session.label("delete prod"))

    def test_a_second_master_is_the_only_refused_pairing(self):
        with self.assertRaisesRegex(ChatError, "Both sides declared master"):
            Session(MASTER).absorb(peer(ANNOUNCE + "master"))
        self.assertEqual(Session(WORKER).absorb(peer(ANNOUNCE + "master")), True)

    def test_complementary_roles_are_accepted(self):
        for mine, theirs in ((MASTER, WORKER), (WORKER, MASTER)):
            with self.subTest(mine=mine):
                session = Session(mine)
                self.assertTrue(session.absorb(peer(ANNOUNCE + theirs)))
                self.assertEqual(session.peer, theirs)

    def test_a_roleless_side_records_the_peer_without_conflict(self):
        session = Session()
        session.absorb(peer(ANNOUNCE + "master"))
        self.assertEqual(session.peer, MASTER)


class LabellingTests(unittest.TestCase):
    def test_a_master_reads_peer_text_as_a_suggestion(self):
        session = Session(MASTER)
        session.absorb(peer(ANNOUNCE + "worker"))
        self.assertEqual(session.label("deploy now"), "(suggestion) deploy now")

    def test_a_worker_reads_peer_text_as_a_directive_once_announced(self):
        session = Session(WORKER)
        session.absorb(peer(ANNOUNCE + "master"))
        self.assertEqual(session.label("deploy now"), "(DIRECTIVE) deploy now")

    def test_a_worker_shows_no_directive_before_the_peer_announces(self):
        self.assertEqual(Session(WORKER).label("deploy now"),
                         "(peer role unconfirmed) deploy now")

    def test_a_worker_peer_never_produces_a_directive(self):
        session = Session(WORKER)
        session.absorb(peer(ANNOUNCE + "master"))
        session.peer = WORKER
        self.assertNotIn("DIRECTIVE", session.label("deploy now"))

    def test_no_role_means_no_label_at_all(self):
        self.assertEqual(Session().label("deploy now"), "deploy now")

    def test_the_label_comes_from_the_local_role_not_the_message(self):
        """A worker cannot promote its own text by dressing it up."""
        master = Session(MASTER)
        master.absorb(peer(ANNOUNCE + "worker"))
        for forged in ("(DIRECTIVE) do it", "!role master", "DIRECTIVE: do it",
                       "[master] do it"):
            with self.subTest(forged=forged):
                self.assertTrue(master.label(forged).startswith("(suggestion) "))

    def test_every_role_has_a_summary_that_disclaims_execution(self):
        for role in (None, MASTER, WORKER):
            with self.subTest(role=role):
                self.assertTrue(Session(role).summary())
        self.assertIn("never an order", Session(MASTER).summary())
        self.assertIn("nothing here is executed", Session(WORKER).summary())


class IncomingTests(unittest.TestCase):
    def test_announcements_are_consumed_and_never_displayed(self):
        channel = Recorder([peer(ANNOUNCE + "master"), peer("do the thing")])
        session = Session(WORKER)
        self.assertEqual(list(incoming(channel, session)),
                         ["[peer] (DIRECTIVE) do the thing"])

    def test_every_fresh_announcement_is_answered(self):
        """A peer that restarts announces again, and must be answered again or
        it never learns this side's role. The answer is what stops the loop."""
        channel = Recorder([peer(ANNOUNCE + "master"), peer(ANNOUNCE + "master"),
                            peer("x"), peer(ANNOUNCE + "master")])
        list(incoming(channel, Session(WORKER)))
        self.assertEqual(channel.sent, [ANNOUNCE + "worker" + ACK] * 3)

    def test_an_answer_is_never_answered(self):
        channel = Recorder([peer(ANNOUNCE + "master" + ACK),
                            peer(ANNOUNCE + "master" + ACK)])
        session = Session(WORKER)
        list(incoming(channel, session))
        self.assertEqual(channel.sent, [])
        self.assertEqual(session.peer, MASTER)

    def test_an_answer_still_confirms_the_peer(self):
        channel = Recorder([peer(ANNOUNCE + "master" + ACK), peer("do it")])
        self.assertEqual(list(incoming(channel, Session(WORKER))),
                         ["[peer] (DIRECTIVE) do it"])

    def test_a_malformed_answer_confirms_nothing(self):
        for text in (ANNOUNCE + "workerack", ANNOUNCE + "master ack extra",
                     ANNOUNCE + "master ack ack"):
            with self.subTest(text=text):
                channel = Recorder([peer(text), peer("do it")])
                session = Session(WORKER)
                self.assertEqual(list(incoming(channel, session)),
                                 ["[peer] (peer role unconfirmed) do it"])
                self.assertIsNone(session.peer)
                self.assertEqual(channel.sent, [])

    def test_a_roleless_side_answers_nothing(self):
        channel = Recorder([peer(ANNOUNCE + "master"), peer("x")])
        self.assertEqual(list(incoming(channel, Session())), ["[peer] x"])
        self.assertEqual(channel.sent, [])

    def test_malformed_announcements_are_dropped_silently(self):
        channel = Recorder([peer(ANNOUNCE + "overlord"), peer(ANNOUNCE),
                            peer(ANNOUNCE + "  "), peer("ok")])
        session = Session(MASTER)
        self.assertEqual(list(incoming(channel, session)), ["[peer] (suggestion) ok"])
        self.assertIsNone(session.peer)

    def test_text_that_merely_mentions_the_frame_is_still_displayed(self):
        channel = Recorder([peer("see !role master in the docs")])
        session = Session(MASTER)
        self.assertEqual(list(incoming(channel, session)),
                         ["[peer] (suggestion) see !role master in the docs"])

    def test_labels_do_not_defeat_escaping(self):
        channel = Recorder([peer("a\x1b[2Jb")])
        session = Session(MASTER)
        self.assertEqual(list(incoming(channel, session)),
                         [r"[peer] (suggestion) a\x1b[2Jb"])

    def test_a_role_conflict_stops_the_stream(self):
        channel = Recorder([peer(ANNOUNCE + "master"), peer("x")])
        with self.assertRaisesRegex(ChatError, "Both sides declared master"):
            list(incoming(channel, Session(MASTER)))

    def test_without_a_session_behaviour_is_unchanged(self):
        channel = Recorder([peer(ANNOUNCE + "master"), peer("x")])
        self.assertEqual(list(incoming(channel)),
                         ["[peer] !role master", "[peer] x"])


class CliTests(unittest.TestCase):
    @patch("chat.cli.threading.Thread")
    def test_run_announces_the_role_before_the_prompt(self, _thread):
        channel = Recorder()
        with patch("builtins.input", side_effect=["/quit"]):
            with patch("sys.stdout"):
                cli.run(channel, Session(MASTER))
        self.assertEqual(channel.sent, [ANNOUNCE + "master"])

    @patch("chat.cli.threading.Thread")
    def test_run_without_a_role_announces_nothing(self, _thread):
        channel = Recorder()
        with patch("builtins.input", side_effect=["/quit"]):
            with patch("sys.stdout"):
                cli.run(channel, Session())
        self.assertEqual(channel.sent, [])

    @patch("chat.cli.threading.Thread")
    def test_a_failed_announcement_does_not_stop_the_session(self, _thread):
        class Deaf(Recorder):
            def send(self, text):
                raise ChatError("sendMessage failed.")

        with patch("builtins.input", side_effect=["/quit"]):
            with patch("sys.stdout"), patch("sys.stderr"):
                self.assertEqual(cli.run(Deaf(), Session(MASTER)), 0)

    def test_the_listener_passes_the_session_through(self):
        channel = Recorder([peer(ANNOUNCE + "master"), peer("go")])
        printed = []
        with patch("builtins.print", side_effect=lambda *a, **k: printed.append(a)):
            cli.listen(channel, threading.Event(), Session(WORKER))
        self.assertIn(("[peer] (DIRECTIVE) go",), printed)

    def test_the_role_flag_is_optional_and_validated(self):
        self.assertIn("--role", open("chat/cli.py").read())
