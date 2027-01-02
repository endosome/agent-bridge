"""The tailcat hub and its connecting sides, over socket pairs."""
import contextlib
import io
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

from agent_bridge import cli, tailcat
from agent_bridge.core import Binding, BridgeError, Message, NotConnected, Reset
from agent_bridge.tailcat import HELLO, HELPER, LIMIT, Hub, Spoke, named_keys

KEY = {name: "nodekey:" + digit * 64 for name, digit in zip("bcd", "123")}


def until(condition, seconds=5):
    end = time.monotonic() + seconds
    while not condition():
        if time.monotonic() > end:
            raise AssertionError("timed out")
        time.sleep(0.005)


class Case(unittest.TestCase):
    def setUp(self):
        self.err = io.StringIO()
        redirect = contextlib.redirect_stderr(self.err)
        redirect.__enter__()
        self.addCleanup(redirect.__exit__, None, None, None)
        patch = mock.patch.object(tailcat, "DRAIN", 0.05)
        patch.start()
        self.addCleanup(patch.stop)

    def pair(self):
        ours, theirs = socket.socketpair()
        theirs.settimeout(5)
        self.addCleanup(ours.close)
        self.addCleanup(theirs.close)
        return ours, theirs

    def read(self, sock, count=1):
        """The next non-empty lines."""
        data = b""
        while sum(bool(line) for line in data.split(b"\n")[:-1]) < count:
            chunk = sock.recv(65536)
            if not chunk:
                raise AssertionError(f"closed after {data!r}")
            data += chunk
        return [line.decode() for line in data.split(b"\n") if line]

    def hub(self, names="bc"):
        hub = Hub({name: KEY[name] for name in names})
        self.addCleanup(hub.close)
        return hub

    def join(self, hub, name, hello=HELLO):
        ours, theirs = self.pair()
        threading.Thread(target=hub.attach, args=(ours,), daemon=True).start()
        theirs.sendall(KEY[name].encode() + b"\n" + hello)
        return theirs

    def joined(self, hub, name):
        sock = self.join(hub, name)
        self.welcome = self.read(sock)[0]
        return sock

    def inbox(self, channel):
        return channel._inbox.get(timeout=5)


class HubTests(Case):
    def test_each_peer_learns_its_name_and_the_others(self):
        hub = self.hub("bcd")
        self.joined(hub, "c")
        self.assertEqual(self.welcome, "\twelcome 1 c hub,b,d")

    def test_lines_go_to_the_others_under_the_verified_name(self):
        hub = self.hub("bcd")
        b, c, d = (self.joined(hub, name) for name in "bcd")
        b.sendall(b"c\tI claim to be c\nno tab\n\tcontrol\nx\t\n")
        for other in (c, d):
            self.assertEqual(self.read(other), ["b\tI claim to be c"])
        self.assertEqual(self.inbox(hub), Message("tailcat", "b", "I claim to be c"))
        hub.send("to all")
        self.assertEqual([self.read(s) for s in (b, c, d)], [["hub\tto all"]] * 3)

    def test_an_unlisted_key_is_cut_off_without_a_word(self):
        hub = self.hub()
        ours, theirs = self.pair()
        theirs.sendall(KEY["d"].encode() + b"\n" + HELLO)
        hub.attach(ours)
        self.assertEqual(theirs.recv(10), b"")
        self.assertFalse(hub.connected.is_set())

    def test_nothing_is_said_to_a_side_in_two_agent_form(self):
        hub = self.hub()
        for hello in (b"\n\nhello\n", b"!role worker\n", b"!role none ack\nhi\n"):
            with self.subTest(hello=hello):
                self.assertEqual(self.join(hub, "b", hello).recv(10), b"")
        self.assertIn("Start it with --hub", self.err.getvalue())
        self.assertEqual(self.err.getvalue().count("\n"), 1)

    def test_heartbeats_alone_do_not_keep_a_silent_side_waiting_for_ever(self):
        with mock.patch.object(tailcat, "SILENCE", 0.2):
            sock = self.join(self.hub(), "b", b"\n")
            end = time.monotonic() + 3
            with self.assertRaises(OSError):        # cut off while still beating
                while time.monotonic() < end:
                    sock.sendall(b"\n")
                    time.sleep(0.02)

    def test_a_peer_that_keeps_beating_stays(self):
        # The time allowed for the hello must not go on running after it.
        with mock.patch.object(tailcat, "SILENCE", 1.5):
            hub = self.hub()
            sock = self.joined(hub, "b")
            link = hub._links["b"]
            for _ in range(40):
                sock.sendall(b"\n")
                time.sleep(0.05)
            self.assertIs(hub._links.get("b"), link)

    def test_a_peer_that_goes_silent_is_dropped(self):
        with mock.patch.object(tailcat, "SILENCE", 1.0):
            hub = self.hub()
            sock = self.joined(hub, "b")
            self.assertEqual(sock.recv(10), b"")
            until(lambda: not hub.connected.is_set())
            with self.assertRaises(NotConnected):
                hub.send("x")

    def test_control_frames_and_empty_lines_are_not_lines(self):
        hub = self.hub()
        b, c = self.joined(hub, "b"), self.joined(hub, "c")
        b.sendall(b"\tcontrol\nb\t\nno tab\nc\t!role master\n")
        # The last one claims to be c: it still counts as b's.
        self.assertEqual(self.read(c), ["b\t!role master"])
        self.assertEqual(self.inbox(hub), Message("tailcat", "b", "!role master"))
        self.assertTrue(hub._inbox.empty())

    def test_another_version_is_told_and_refused(self):
        sock = self.join(self.hub(), "b", b"!role none ack\n\thello 2\n")
        self.assertEqual(self.read(sock), ["\tversion 1"])
        self.assertEqual(sock.recv(10), b"")
        self.assertIn("another version", self.err.getvalue())

    def test_a_replaced_connection_is_reported_before_its_lines(self):
        hub = self.hub()
        old = self.joined(hub, "b")
        new = self.joined(hub, "b")
        new.sendall(b"b\tback\n")
        self.assertEqual(self.inbox(hub), Reset("b"))
        self.assertEqual(self.inbox(hub).text, "back")
        self.assertEqual(old.recv(10), b"")
        self.assertTrue(hub.connected.is_set())

    def test_an_old_connections_role_cannot_follow_the_new_ones_reset(self):
        with mock.patch.object(tailcat, "BACKLOG", 2):
            hub = self.hub()
        old = self.joined(hub, "b")
        old.sendall(b"b\t1\nb\t2\n")
        until(hub._inbox.full)
        old.sendall(b"b\t!role master\n")          # its thread now waits for room
        time.sleep(0.1)
        new = self.joined(hub, "b")
        new.sendall(b"b\t!role none\n")
        time.sleep(0.1)
        got = [self.inbox(hub) for _ in range(4)]
        self.assertEqual([getattr(item, "text", "reset") for item in got],
                         ["1", "2", "reset", "!role none"])
        time.sleep(0.15)
        self.assertTrue(hub._inbox.empty())

    def test_a_replaced_connection_is_not_passed_on(self):
        hub = self.hub()
        self.joined(hub, "b")
        c = self.joined(hub, "c")
        stale = hub._links["b"]
        self.joined(hub, "b")
        self.assertEqual(hub._pass_on("b\tstale", sender=stale), set())
        hub.send("fresh")
        self.assertEqual(self.read(c), ["hub\tfresh"])

    def test_a_relayed_line_also_reports_who_is_missing(self):
        hub = self.hub("bcd")
        b, c = self.joined(hub, "b"), self.joined(hub, "c")
        b.sendall(b"b\tone\nb\ttwo\n")
        self.read(c, 2)
        c.sendall(b"c\tthree\n")
        self.read(b)
        self.assertEqual(self.err.getvalue().count("not reached from here on: d."), 1)
        self.assertEqual(self.err.getvalue().count("not reached"), 1)

    def test_heartbeats_reach_every_peer(self):
        with mock.patch.object(tailcat, "BEAT", 0.05):
            hub = self.hub()
            for name in "bc":
                self.assertEqual(self.joined(hub, name).recv(10)[:1], b"\n")

    def test_closing_leaves_tailcat_time_to_forward(self):
        hub = self.hub()
        self.joined(hub, "b")
        with mock.patch.object(tailcat, "DRAIN", 0.3):
            began = time.monotonic()
            hub.close()
        self.assertGreaterEqual(time.monotonic() - began, 0.3)

    def test_sending_reports_who_is_missing_when_that_changes(self):
        hub = self.hub()
        with self.assertRaises(NotConnected):
            hub.send("x")
        b = self.joined(hub, "b")
        hub.send("1")
        hub.send("2")
        self.assertEqual(self.err.getvalue().count("not reached from here on: c"), 1)
        self.joined(hub, "c")
        hub.send("3")
        self.assertIn("Every peer is reached again", self.err.getvalue())
        self.assertEqual(self.read(b, 3), ["hub\t1", "hub\t2", "hub\t3"])

    def test_a_slow_peer_is_dropped_and_holds_up_nobody(self):
        with mock.patch.object(tailcat, "BACKLOG", 5):
            hub = self.hub()
            self.joined(hub, "b")                        # never reads on
            c = self.joined(hub, "c")
            for number in range(200):
                hub.send("x" * LIMIT)
                self.read(c)
                if "b does not keep up" in self.err.getvalue():
                    break
            else:
                self.fail("the slow peer was never dropped")
            self.assertEqual(list(hub._links), ["c"])
            hub.send("still here")
            self.assertEqual(self.read(c)[-1], "hub\tstill here")

    def test_an_oversized_line_is_not_passed_on(self):
        hub = self.hub()
        b, c = self.joined(hub, "b"), self.joined(hub, "c")
        b.sendall(b"b\t" + b"x" * (LIMIT + 1) + b"\nb\tnext\n")
        self.assertEqual(self.read(c), ["b\tnext"])
        b.sendall(b"b\t" + "\U0001F600".encode() * LIMIT + b"\n")       # exactly the limit
        self.assertEqual(self.read(c), ["b\t" + "\U0001F600" * LIMIT])
        for text in ("x" * (LIMIT + 1), "two\nlines"):
            with self.assertRaisesRegex(BridgeError, "one line"):
                hub.send(text)

    def test_closing_sends_what_is_queued(self):
        hub = self.hub()
        b = self.joined(hub, "b")
        for number in range(50):
            hub.send(str(number))
        with mock.patch.object(tailcat, "DRAIN", 2.0):      # the writer may be slow
            hub.close()
        self.assertEqual(self.read(b, 50)[-1], "hub\t49")

    def test_the_last_peer_leaving_clears_connected(self):
        hub = self.hub()
        b, c = self.joined(hub, "b"), self.joined(hub, "c")
        b.close()
        until(lambda: "b" not in hub._links)
        self.assertTrue(hub.connected.is_set())
        c.close()
        until(lambda: not hub.connected.is_set())

    def test_closing_cuts_every_peer_off(self):
        hub = self.hub()
        peers = [self.joined(hub, name) for name in "bc"]
        hub.close()
        self.assertEqual([peer.recv(10) for peer in peers], [b"", b""])

    def test_a_reader_that_never_returns_does_not_hold_the_exit(self):
        with mock.patch.object(tailcat, "BACKLOG", 1):
            hub = self.hub()
            b = self.joined(hub, "b")
        b.sendall(b"b\t1\nb\t2\n")
        until(hub._inbox.full)
        serving = [t for t in threading.enumerate() if t._target == hub.attach]
        hub.close()
        for thread in serving:
            thread.join(2)
            self.assertFalse(thread.is_alive())


class SpokeTests(Case):
    def spoke(self):
        spoke = Spoke()
        self.addCleanup(spoke.close)
        return spoke

    def attach(self, spoke, *lines):
        ours, theirs = self.pair()
        thread = threading.Thread(target=spoke.attach, args=(ours,), daemon=True)
        thread.start()
        self.assertEqual(self.read(theirs, 2), ["!role none ack", "\thello 1"])
        for line in lines:
            theirs.sendall(line.encode() + b"\n")
        return theirs

    def test_it_reads_only_the_names_the_hub_gave(self):
        spoke = self.spoke()
        self.assertEqual(spoke.binding, Binding("tailcat", None))
        sock = self.attach(spoke, "\twelcome 1 b hub,c", "", "x\tno", "\tcontrol", "b\tme",
                           "c\tyes\ttab", "hub\t" + "\U0001F600" * LIMIT)
        self.assertEqual(self.inbox(spoke), Message("tailcat", "c", "yes\ttab"))
        self.assertEqual(self.inbox(spoke), Message("tailcat", "hub", "\U0001F600" * LIMIT))
        self.assertEqual((spoke.identity, spoke.names), ("b", ("hub", "c")))
        spoke.send("out")
        self.assertEqual(self.read(sock), ["b\tout"])

    def test_nothing_is_sent_before_the_welcome(self):
        spoke = self.spoke()
        self.attach(spoke)
        with self.assertRaises(NotConnected):
            spoke.send("x")

    def test_a_listener_that_is_no_hub_is_an_error(self):
        for line in ("", "!role master", "hello", "\twelcome 1 b", "\twelcome 2 b hub",
                     "\twelcome 1 b hub,b", "\twelcome 1 B hub",
                     "\twelcome 1 b " + ",".join(f"n{n}" for n in range(8))):
            with self.subTest(line=line):
                spoke = self.spoke()
                self.attach(spoke, line)
                until(lambda: spoke.error)
                self.assertFalse(spoke.connected.is_set())

    def test_another_version_is_named(self):
        spoke = self.spoke()
        self.attach(spoke, "\tversion 2")
        until(lambda: spoke.error)
        self.assertIn("another version", str(spoke.error))

    def test_a_hub_that_goes_silent_is_dropped(self):
        with mock.patch.object(tailcat, "SILENCE", 1.0):
            spoke = self.spoke()
            self.attach(spoke, "\twelcome 1 b hub")
            until(lambda: spoke._met and not spoke.connected.is_set())
            with self.assertRaises(NotConnected):
                spoke.send("x")
        self.assertIsNone(spoke.error)

    def test_a_new_name_from_the_hub_is_reported(self):
        spoke = self.spoke()
        self.attach(spoke, "\twelcome 1 b hub").close()
        until(lambda: spoke._met and not spoke.connected.is_set())
        self.assertEqual(self.err.getvalue(), "")
        self.attach(spoke, "\twelcome 1 c hub")
        until(spoke.connected.is_set)
        self.assertEqual(self.err.getvalue(), "The hub now calls this side c.\n")

    def test_silence_is_not_an_error(self):
        spoke = self.spoke()
        self.attach(spoke).close()
        time.sleep(0.05)
        self.assertIsNone(spoke.error)

    def test_a_reconnect_closes_the_gate_and_resets_before_any_line(self):
        spoke = self.spoke()
        self.attach(spoke, "\twelcome 1 b hub").close()
        until(lambda: spoke._met and not spoke.connected.is_set())
        self.assertTrue(spoke._inbox.empty())
        spoke.gate.open(spoke.gate.epoch)
        self.attach(spoke, "\twelcome 1 b hub", "hub\thi")
        self.assertEqual(self.inbox(spoke), Reset())
        self.assertEqual(self.inbox(spoke).text, "hi")
        self.assertFalse(spoke.gate.wait())


class HelperTests(Case):
    def test_it_names_the_client_and_copies_both_ways(self):
        with tempfile.TemporaryDirectory() as private:
            path = os.path.join(private, "s")
            server = socket.socket(socket.AF_UNIX)
            self.addCleanup(server.close)
            server.bind(path)
            server.listen()
            process = subprocess.Popen(
                [sys.executable, "-I", "-c", HELPER, path], stdin=subprocess.PIPE,
                stdout=subprocess.PIPE, env={"TAILCAT_PEER_KEY": KEY["b"]})
            self.addCleanup(process.stdout.close)
            conn, _ = server.accept()
            self.addCleanup(conn.close)
            conn.settimeout(5)
            process.stdin.write(b"in\n")
            process.stdin.flush()
            self.assertEqual(self.read(conn, 2), [KEY["b"], "in"])
            conn.sendall(b"out\n")
            self.assertEqual(process.stdout.readline(), b"out\n")
            process.stdin.close()
            self.assertEqual(conn.recv(10), b"")
            conn.close()
            self.assertEqual(process.wait(5), 0)


class ArgumentTests(Case):
    def test_named_keys(self):
        self.assertEqual(named_keys([f"b={KEY['b']}", f" c={KEY['c']} "]),
                         {"b": KEY["b"], "c": KEY["c"]})
        nine = [f"n{n}=nodekey:{n:064x}" for n in range(8)]
        for values in ([KEY["b"]], [f"hub={KEY['b']}"], [f"peer={KEY['b']}"],
                       [f"B={KEY['b']}"], ["b="], ["b=nodekey:12"], nine, [],
                       [f"b={KEY['b']}", f"b={KEY['c']}"], [f"b={KEY['b']}", f"c={KEY['b']}"]):
            with self.subTest(values=values), self.assertRaises(BridgeError):
                named_keys(values)
        self.assertEqual(len(named_keys(nine[:7])), 7)

    def main(self, *argv, names=("hub", "c"), **env):
        channel = mock.Mock(names=names)
        channel.names = names
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch("sys.argv", ["x", "--channel", "tailcat", *argv]), \
                mock.patch.object(tailcat, "listen_hub", return_value=channel) as hub, \
                mock.patch.object(tailcat, "connect", return_value=channel) as connect, \
                mock.patch.object(cli, "run", return_value=0) as run:
            return cli.main(), hub, connect, run

    def test_the_hub_from_flags_and_from_the_environment(self):
        keys = {name: KEY[name] for name in "bc"}
        listed = [f"{name}={key}" for name, key in keys.items()]
        for argv, env in ((("--peer-key", listed[0], "--peer-key", listed[1]), {}),
                          ((), {"AGENT_BRIDGE_TAILCAT_PEER_KEY": ",".join(listed)})):
            status, hub, _, run = self.main("--listen", *argv, **env)
            self.assertEqual(status, 0)
            hub.assert_called_once_with(keys)
            self.assertTrue(run.call_args.args[1].group)

    def test_a_connecting_side_names_a_master_that_exists(self):
        args = ("--connect", "--hub", "--role", "worker", "--master")
        status, _, connect, run = self.main(*args, "hub", AGENT_BRIDGE_TAILCAT_ADDR="tcX")
        self.assertEqual(status, 0)
        connect.assert_called_once_with("tcX", hub=True)
        self.assertEqual(run.call_args.args[1].master, "hub")
        status, _, _, run = self.main(*args, "nobody")
        self.assertEqual(status, 1)
        run.assert_not_called()
        self.assertIn("There is: hub, c.", self.err.getvalue())

    def test_hub_belongs_to_connect(self):
        with self.assertRaises(SystemExit):
            self.main("--listen", "--hub", "--peer-key", KEY["b"])
        self.assertIn("--hub belongs to", self.err.getvalue())

    def test_one_named_key_makes_a_hub_and_a_bare_one_does_not(self):
        _, hub, _, run = self.main("--listen", "--peer-key", f"b={KEY['b']}")
        hub.assert_called_once_with({"b": KEY["b"]})
        self.assertTrue(run.call_args.args[1].group)
        with mock.patch.object(tailcat, "listen") as listen:
            _, hub, _, run = self.main("--listen", "--peer-key", KEY["b"])
        hub.assert_not_called()
        listen.assert_called_once_with(KEY["b"])
        self.assertFalse(run.call_args.args[1].group)

    def test_a_key_without_a_name_in_a_group_is_explained(self):
        status, *_ = self.main("--listen", "--peer-key", f"b={KEY['b']}",
                               "--peer-key", KEY["c"])
        self.assertEqual(status, 1)
        self.assertIn("needs a name", self.err.getvalue())

    def test_the_environment_names_the_master(self):
        _, _, _, run = self.main("--connect", "--hub", "--role", "worker",
                                 AGENT_BRIDGE_MASTER="c")
        self.assertEqual(run.call_args.args[1].master, "c")

    def test_a_hub_that_cannot_run_tailcat_leaves_nothing_behind(self):
        with tempfile.TemporaryDirectory() as here, \
                mock.patch.object(tempfile, "tempdir", here), \
                mock.patch.object(tailcat, "binary", return_value="/nowhere/tailcat"):
            with self.assertRaisesRegex(BridgeError, "Cannot run tailcat"):
                tailcat.listen_hub({"b": KEY["b"]})
            self.assertEqual(os.listdir(here), [])


if __name__ == "__main__":
    unittest.main()
