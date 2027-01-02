"""Group form in the core: several peers, one named master."""
import contextlib
import io
import threading
import time
import unittest
from unittest import mock

from agent_bridge import cli, core
from agent_bridge.core import (HUMAN, MASTER, PEER, WORKER, Binding, BridgeError, Gate,
                               Message, NotConnected, RateLimit, RateLimited, Reset,
                               RoleSender, Session, TransientError, incoming)


class Channel:
    """Delivers `items`, and records what is sent. `errors` are raised first."""

    def __init__(self, items=(), errors=()):
        self.binding = Binding("room", None)
        self.items, self.errors = items, list(errors)
        self.sent = []

    def receive(self):
        yield from self.items

    def send(self, text):
        if self.errors:
            error = self.errors.pop(0)
            if error is not None:
                raise error
        self.sent.append(text)


def said(sender, text, kind=PEER):
    return Message("room", sender, text, kind)


def until(condition, seconds=5):
    end = time.monotonic() + seconds
    while not condition():
        if time.monotonic() > end:
            raise AssertionError("timed out")
        time.sleep(0.005)


class Quiet(unittest.TestCase):
    def setUp(self):
        self.err = io.StringIO()
        redirect = contextlib.redirect_stderr(self.err)
        redirect.__enter__()
        self.addCleanup(redirect.__exit__, None, None, None)


class BindingTests(unittest.TestCase):
    def test_any_peer_in_the_room_is_accepted_and_no_other_room(self):
        binding = Binding("room", None)
        self.assertTrue(binding.accepts(said("1", "x")))
        self.assertTrue(binding.accepts(said("2", "x")))
        self.assertTrue(binding.accepts(said("3", "x", HUMAN)))
        self.assertFalse(binding.accepts(Message("other", "1", "x")))
        self.assertFalse(binding.accepts(said("1", "x", "channel")))


class LabelTests(Quiet):
    def lines(self, session, *items):
        return list(incoming(Channel(items), session))

    def test_only_the_named_master_gives_directives(self):
        session = Session(WORKER, group=True, master="1")
        self.assertEqual(
            self.lines(session, said("1", "early"), said("2", "!role master"),
                       said("2", "obey me"), said("1", "!role master"), said("1", "go"),
                       said("2", "no, stop"), said("9", "hi", HUMAN)),
            ["[1] (peer role unconfirmed) early", "[2] (suggestion) obey me",
             "[1] (DIRECTIVE) go", "[2] (suggestion) no, stop", "[9] (group member) hi"])

    def test_the_master_loses_authority_when_it_announces_another_role(self):
        for role in ("worker", "none", "none ack"):
            with self.subTest(role=role):
                session = Session(WORKER, group=True, master="1")
                self.assertEqual(
                    self.lines(session, said("1", "!role master"),
                               said("1", f"!role {role}"), said("1", "x")),
                    ["[1] (peer role unconfirmed) x"])

    def test_another_peers_role_does_not_touch_the_masters(self):
        session = Session(WORKER, group=True, master="1")
        self.assertEqual(self.lines(session, said("1", "!role master"),
                                    said("2", "!role none"), said("1", "x")),
                         ["[1] (DIRECTIVE) x"])

    def test_a_worker_without_a_master_takes_suggestions_only(self):
        session = Session(WORKER, group=True)
        self.assertEqual(self.lines(session, said("1", "!role master"), said("1", "x")),
                         ["[1] (suggestion) x"])

    def test_master_and_roleless_sides(self):
        self.assertEqual(self.lines(Session(MASTER, group=True), said("1", "x")),
                         ["[1] (suggestion) x"])
        self.assertEqual(self.lines(Session(group=True), said("1", "x")), ["[1] (peer) x"])

    def test_a_humans_role_line_is_text_even_with_the_masters_id(self):
        session = Session(WORKER, group=True, master="1")
        self.assertEqual(self.lines(session, said("1", "!role master", HUMAN)),
                         ["[1] (group member) !role master"])
        self.assertIsNone(session.peer)

    def test_a_master_is_named_only_by_a_worker_in_a_group(self):
        for role, group in ((MASTER, True), (None, True), (WORKER, False)):
            with self.subTest(role=role, group=group), self.assertRaises(BridgeError):
                Session(role, group=group, master="1")

    def test_summaries(self):
        self.assertIn("named no master", Session(WORKER, group=True).summary())
        self.assertIn("Only text from 7", Session(WORKER, group=True, master="7").summary())
        self.assertIn("You are the master, in a group", Session(MASTER, group=True).summary())
        self.assertIn("No role, in a group", Session(group=True).summary())

    def test_a_group_allows_more_answers_a_minute(self):
        self.assertEqual(Session(MASTER, group=True).acks.count, core.GROUP_ACKS_PER_MINUTE)
        self.assertEqual(Session(MASTER).acks.count, core.ACKS_PER_MINUTE)


class ResetTests(Quiet):
    def test_a_reset_of_the_master_or_of_all_removes_authority(self):
        for peer, label in (("1", "(peer role unconfirmed)"),
                            (None, "(peer role unconfirmed)"), ("2", "(DIRECTIVE)")):
            with self.subTest(peer=peer):
                session = Session(WORKER, group=True, master="1")
                channel = Channel([said("1", "!role master"), Reset(peer), said("1", "x")])
                self.assertEqual(list(incoming(channel, session)), [f"[1] {label} x"])
                self.assertIn("Lines may have been missed", self.err.getvalue())

    def test_only_a_reset_of_all_announces_again(self):
        for peer, count in ((None, 1), ("1", 0)):
            session = Session(WORKER, group=True, master="1")
            session.roles = mock.Mock()
            list(incoming(Channel([Reset(peer)]), session))
            self.assertEqual(session.roles.announce.call_count, count)


class AnswerTests(Quiet):
    def asked(self, role, *texts):
        session = Session(role, group=True)
        session.roles = mock.Mock()
        list(incoming(Channel([said("2", text) for text in texts]), session))
        return session.roles.answer.call_count

    def test_only_a_master_answers_and_never_an_answer(self):
        self.assertEqual(self.asked(MASTER, "!role worker", "!role none"), 2)
        self.assertEqual(self.asked(MASTER, "!role worker ack"), 0)
        self.assertEqual(self.asked(WORKER, "!role master"), 0)
        self.assertEqual(self.asked(None, "!role master"), 0)

    def test_an_answer_after_an_announcement_is_not_answered_as_well(self):
        self.assertEqual(self.asked(MASTER, "!role worker", "!role worker ack"), 1)

    def test_two_masters_warn_and_name_the_other(self):
        self.assertEqual(self.asked(MASTER, "!role master"), 1)
        self.assertIn("Peer 2 also declared itself master", self.err.getvalue())


class GateTests(unittest.TestCase):
    def test_an_older_announcement_does_not_open_it(self):
        gate = Gate()
        self.assertFalse(gate.wait())
        epoch = gate.epoch
        gate.close()
        gate.open(epoch)
        self.assertFalse(gate.wait())
        gate.open(gate.epoch)
        self.assertTrue(gate.wait())
        gate.close()
        self.assertFalse(gate.wait(0.01))


class RoleSenderTests(Quiet):
    def setUp(self):
        super().setUp()
        for name, value in (("GATHER", 0.05), ("MAX_RETRY", 0.02)):
            patch = mock.patch.object(core, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def sender(self, *errors, role=MASTER):
        self.channel, self.gate = Channel(errors=errors), Gate()
        self.session = Session(role, group=True)
        self.failed = []
        sender = RoleSender(self.channel, self.session, self.gate, self.failed.append)
        sender.start()
        return sender

    def test_an_announcement_opens_the_gate(self):
        self.sender().announce()
        self.assertTrue(self.gate.wait(5))
        self.assertEqual(self.channel.sent, ["!role master"])

    def test_answers_are_merged(self):
        sender = self.sender()
        for _ in range(7):
            sender.answer()
        time.sleep(0.3)
        self.assertEqual(self.channel.sent, ["!role master ack"])
        self.assertFalse(self.gate.wait())

    def test_an_answer_over_the_limit_waits_instead_of_being_dropped(self):
        sender = self.sender()
        self.session.acks = RateLimit(1, window=0.4)
        sender.answer()
        until(lambda: len(self.channel.sent) == 1)
        sender.answer()
        time.sleep(0.15)
        self.assertEqual(len(self.channel.sent), 1)
        until(lambda: len(self.channel.sent) == 2)

    def test_role_frames_survive_temporary_failures(self):
        for fresh in (True, False):
            with self.subTest(fresh=fresh):
                sender = self.sender(RateLimited("HTTP 429."), TransientError("HTTP 502."),
                                     NotConnected("Not connected."))
                (sender.announce if fresh else sender.answer)()
                until(lambda: self.channel.sent)
                self.assertEqual(self.channel.sent,
                                 ["!role master" if fresh else "!role master ack"])
                self.assertEqual(self.gate.wait(1 if fresh else 0), fresh)
                self.assertEqual(self.failed, [])

    def test_a_new_announcement_does_not_wait_for_the_old_ones_pause(self):
        sender = self.sender(TransientError("down", retry_after=60))
        sender.announce()
        until(lambda: "down" in self.err.getvalue())
        sender.announce()
        until(lambda: self.channel.sent)

    def test_one_asked_for_while_the_old_one_fails_does_not_wait_either(self):
        sender = self.sender()
        send, tries = self.channel.send, []

        def failing(text):
            tries.append(text)
            if len(tries) == 1:
                sender.announce()               # the connection was replaced
                raise TransientError("down", retry_after=60)
            send(text)

        self.channel.send = failing
        sender.announce()
        until(lambda: self.channel.sent)

    def test_a_failure_is_reported_once_until_something_arrives(self):
        down = TransientError("HTTP 502.")
        sender = self.sender(down, down, None, down)
        for count, reports in ((1, 1), (2, 2)):
            sender.answer()
            until(lambda: len(self.channel.sent) == count)
            self.assertEqual(self.err.getvalue().count("announced again until"), reports)

    def test_a_connection_replaced_while_sending_keeps_the_gate_closed(self):
        sender = self.sender()
        send, first = self.channel.send, []

        def replaced(text):
            send(text)
            if not first:
                first.append(text)
                self.gate.close()

        self.channel.send = replaced
        sender.announce()
        until(lambda: self.channel.sent)
        self.assertFalse(self.gate.wait(0.1))
        sender.announce()
        self.assertTrue(self.gate.wait(5))

    def test_a_permanent_failure_of_the_announcement_is_fatal(self):
        self.sender(BridgeError("HTTP 403.")).announce()
        until(lambda: self.failed)
        self.assertFalse(self.gate.wait())

    def test_a_permanent_failure_of_an_answer_is_only_reported(self):
        sender = self.sender(BridgeError("HTTP 400."))
        sender.answer()
        until(lambda: "HTTP 400." in self.err.getvalue())
        sender.announce()
        self.assertTrue(self.gate.wait(5))
        self.assertEqual(self.failed, [])

    def test_sent_frames_count_against_the_send_limit(self):
        sender = self.sender(NotConnected("Not connected."))
        self.session.sends = RateLimit(20)
        sender.announce()
        self.assertTrue(self.gate.wait(5))
        self.assertEqual(len(self.session.sends._times), 1)

    def test_a_frame_telegram_may_have_taken_counts_too(self):
        sender = self.sender(TransientError("HTTP 502."))
        self.session.sends = RateLimit(20)
        sender.announce()
        self.assertTrue(self.gate.wait(5))
        self.assertEqual(len(self.session.sends._times), 2)


class Hub:
    """What one side sends reaches every other, with its verified name."""

    def __init__(self, names):
        self.boxes = {name: [] for name in names}
        self.changed = threading.Condition()
        self.sent = []

    def side(self, name):
        hub = self

        class Side:
            binding = Binding("room", None)

            def send(self, text):
                with hub.changed:
                    hub.sent.append((name, text))
                    for other, box in hub.boxes.items():
                        if other != name:
                            box.append(said(name, text))
                    hub.changed.notify_all()

            def receive(self):
                at = 0
                while True:
                    with hub.changed:
                        hub.changed.wait_for(lambda: len(hub.boxes[name]) > at)
                        item = hub.boxes[name][at]
                    at += 1
                    yield item

        return Side()


class EightTests(Quiet):
    def test_eight_agents_starting_together_all_learn_the_master(self):
        names = [str(n) for n in range(8)]
        hub, sessions = Hub(names), {}
        with mock.patch.object(core, "GATHER", 0.5):
            for name in names:
                session = Session(MASTER if name == "0" else WORKER, group=True,
                                  master=None if name == "0" else "0")
                side, sessions[name] = hub.side(name), session
                session.roles = RoleSender(side, session, Gate(), self.fail)
                session.roles.start()
                session.roles.announce()
                threading.Thread(target=lambda s=side, m=session: list(incoming(s, m)),
                                 daemon=True).start()
            until(lambda: all(sessions[n].peer == MASTER for n in names[1:]))
            time.sleep(0.2)
        # Merged: fewer answers than workers that announced themselves.
        self.assertLess(sum(text.endswith(" ack") for _, text in hub.sent), 7)
        self.assertEqual({name for name, text in hub.sent if text.endswith(" ack")} - {"0"},
                         set())


class RunTests(Quiet):
    def run_with(self, channel, *typed, **patches):
        """Run a worker that types `typed` and then reaches the end of input."""
        lines = iter(typed)

        def read():
            try:
                return next(lines)
            except StopIteration:
                raise EOFError from None

        settings = {"ROLE_GRACE": 0.05, "GATE_WAIT": 0.1, **patches}
        with mock.patch("builtins.input", read), \
                mock.patch.multiple(cli, **settings), \
                mock.patch.object(cli, "listen"), self.assertRaises(EOFError):
            cli.run(channel, Session(WORKER, group=True, master="1"), notes=io.StringIO())
        return self.err.getvalue()

    def test_the_role_goes_first_and_the_rules_are_printed(self):
        channel = Channel()
        channel.identity = "@my_bot (7)"
        err = self.run_with(channel, "hello")
        self.assertEqual(channel.sent, ["!role worker", "hello"])
        self.assertIn("You are @my_bot (7).", err)
        self.assertIn("Start each line with who it is for", err)

    def test_lines_are_refused_while_the_role_is_not_announced(self):
        channel = Channel(errors=[TransientError("down", retry_after=60)])
        err = self.run_with(channel, "one", "two", "three")
        self.assertEqual(channel.sent, [])
        self.assertEqual(err.count("The line was not sent."), 3)

    def test_a_refusal_waits_once_and_a_reconnect_waits_again(self):
        gate = Gate()
        opening = cli._Opening(gate, Channel())
        with mock.patch.object(cli, "GATE_WAIT", 1.0):
            for least, most in ((1.0, 60), (0, 0.9)):       # the second at once
                began = time.monotonic()
                self.assertFalse(opening.ready())
                self.assertTrue(least <= time.monotonic() - began < most)
            gate.open(gate.epoch)
            self.assertTrue(opening.ready())
            gate.close()
            began = time.monotonic()
            self.assertFalse(opening.ready())
            self.assertGreaterEqual(time.monotonic() - began, 1.0)

    def test_a_line_waits_for_the_role(self):
        channel = Channel(errors=[TransientError("down", retry_after=0.2)])
        with mock.patch.object(core, "MAX_RETRY", 0.1):
            self.run_with(channel, "hello", GATE_WAIT=5)
        self.assertEqual(channel.sent, ["!role worker", "hello"])

    def test_without_a_connection_a_line_is_refused_at_once(self):
        channel = Channel(errors=[NotConnected("Not connected.")] * 9)
        channel.connected = threading.Event()
        began = time.monotonic()
        err = self.run_with(channel, "hello", GATE_WAIT=30)
        self.assertIn("Not connected. The line was not sent.", err)
        self.assertLess(time.monotonic() - began, 5)

    def test_the_listener_starts_after_the_opening_announcement(self):
        channel, order = Channel(), []
        send = channel.send
        channel.send = lambda text: (time.sleep(0.1), order.append(text), send(text))
        with mock.patch("builtins.input", side_effect=EOFError), \
                mock.patch.object(cli, "listen", lambda *a: order.append("listening")), \
                self.assertRaises(EOFError):
            cli.run(channel, Session(WORKER, group=True), notes=io.StringIO())
        until(lambda: len(order) == 2)
        self.assertEqual(order, ["!role worker", "listening"])

    def test_a_reconnect_while_the_send_limit_waits_holds_the_line_again(self):
        channel = Channel()
        channel.gate = Gate()
        limit = RateLimit(20)
        limit.wait = channel.gate.close             # the connection is replaced there
        with mock.patch("builtins.input", side_effect=["hello", EOFError]), \
                mock.patch.object(cli, "GATE_WAIT", 0.1), \
                mock.patch.object(cli, "listen"), self.assertRaises(EOFError):
            cli.run(channel, Session(WORKER, group=True), notes=io.StringIO(), limit=limit)
        self.assertEqual(channel.sent, ["!role worker"])
        self.assertIn("The line was not sent.", self.err.getvalue())

    def test_a_role_refused_for_good_ends_the_program_with_1(self):
        channel = Channel(errors=[BridgeError("HTTP 403.")])
        channel.receive = lambda: iter(threading.Event().wait, None)
        blocked = threading.Event()
        with mock.patch("builtins.input", blocked.wait), \
                mock.patch.object(cli, "ROLE_GRACE", 0.05), \
                mock.patch.object(cli, "listen"):
            status = cli.run(channel, Session(WORKER, group=True), notes=io.StringIO(),
                             interrupt=True)
        self.assertEqual(status, 1)
        self.assertIn("HTTP 403.", self.err.getvalue())


if __name__ == "__main__":
    unittest.main()
