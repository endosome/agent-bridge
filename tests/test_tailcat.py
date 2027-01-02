"""The tailcat channel, offline: a stand-in binary relays to the listener's
Unix socket, which is what tailcat itself does across machines."""
import contextlib
import io
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from agent_bridge import cli, tailcat
from agent_bridge.core import BridgeError, Session, incoming

KEY = "nodekey:" + "ab" * 32
ADDRESS = "tc" + "A" * 40

FAKE = '''#!{python}
import os, socket, sys, threading, time
meet = os.environ["FAKE_MEET"]
mode = os.environ.get("FAKE_MODE", "")
if mode == "broken":
    sys.exit("no such key for " + sys.argv[-1])
if sys.argv[1] == "serve":
    with open(meet, "w") as f:
        f.write(sys.argv[-1])
    time.sleep(0.3 if mode == "serve-dies" else 60)
    sys.exit("serve gave up, was tc" + "B" * 40)
while not os.path.exists(meet) or not open(meet).read():
    time.sleep(0.01)
s = socket.socket(socket.AF_UNIX)
s.connect(open(meet).read())
def up():
    while True:
        data = os.read(0, 4096)
        if not data:
            break
        s.sendall(data)
threading.Thread(target=up, daemon=True).start()
while True:
    data = s.recv(4096)
    if not data:
        break
    os.write(1, data)
'''


def until(condition, seconds=10):
    end = time.monotonic() + seconds
    while not condition():
        if time.monotonic() > end:
            raise AssertionError("timed out")
        time.sleep(0.01)


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="tc-test-")
        self.addCleanup(shutil.rmtree, self.dir, True)
        fake = Path(self.dir, "tailcat")
        fake.write_text(FAKE.format(python=sys.executable))
        fake.chmod(0o755)
        self.cleanups = []
        env = patch.dict(os.environ, {"AGENT_BRIDGE_TAILCAT_BIN": str(fake),
                                      "FAKE_MEET": os.path.join(self.dir, "meet")})
        for item in (env,
                     patch.object(tailcat, "BEAT", 0.05),
                     # Long: on a busy machine a heartbeat can be seconds late.
                     patch.object(tailcat, "SILENCE", 15.0),
                     patch.object(tailcat, "RETRY", 0.05),
                     patch.object(tailcat, "DRAIN", 0.05),
                     patch.object(tailcat, "QUICK", 30.0),
                     patch.object(tailcat, "_cleanup_on_exit", self.cleanups.append)):
            item.start()
            self.addCleanup(item.stop)
        self.addCleanup(lambda: [cleanup() for cleanup in self.cleanups])
        err = contextlib.redirect_stderr(io.StringIO())
        self.err = err.__enter__()
        self.addCleanup(err.__exit__, None, None, None)

    def pair(self):
        found = {}
        thread = threading.Thread(
            target=lambda: found.update(server=tailcat.listen(KEY)), daemon=True)
        thread.start()
        client = tailcat.connect(ADDRESS)
        thread.join(10)
        return found["server"], client


class LinkTests(Base):
    def test_lines_travel_both_ways(self):
        server, client = self.pair()
        client.send("up é")
        server.send("down")
        self.assertEqual(next(server.receive()).text, "up é")
        self.assertEqual(next(client.receive()).text, "down")

    def test_the_role_protocol_runs_over_it(self):
        server, client = self.pair()
        master, worker = Session("master"), Session("worker")
        client.send(worker.announcement())
        server.send(master.announcement())
        server.send("build it")
        self.assertEqual(next(incoming(client, worker)), "[peer] (DIRECTIVE) build it")

    def test_the_listener_keeps_waiting_until_the_peer_arrives(self):
        found = []
        thread = threading.Thread(
            target=lambda: found.append(tailcat.listen(KEY)), daemon=True)
        thread.start()
        time.sleep(0.8)
        self.assertEqual(found, [])
        tailcat.connect(ADDRESS)
        thread.join(10)
        self.assertEqual(len(found), 1)

    def test_a_dropped_connection_is_dialled_again(self):
        server, client = self.pair()
        server._drop(server._sock)
        until(lambda: "Dialling again" in self.err.getvalue())
        until(lambda: server.connected.is_set() and client.connected.is_set())
        client.send("back")
        self.assertEqual(next(server.receive()).text, "back")

    def test_cleanup_removes_the_private_socket(self):
        self.pair()
        path = Path(self.dir, "meet").read_text()
        self.assertEqual(os.stat(os.path.dirname(path)).st_mode & 0o777, 0o700)
        for cleanup in self.cleanups:      # one per side, in either order
            cleanup()
        self.assertFalse(os.path.exists(os.path.dirname(path)))
        for cleanup in self.cleanups:       # running it twice is harmless
            cleanup()


class ChannelTests(Base):
    def linked(self):
        channel = tailcat.Tailcat()
        self.addCleanup(channel.close)
        ours, theirs = socket.socketpair()
        self.addCleanup(theirs.close)
        result = []
        thread = threading.Thread(
            target=lambda: result.append(channel.attach(ours)), daemon=True)
        thread.start()
        theirs.sendall(b"\n")
        until(channel.connected.is_set)
        return channel, theirs, thread, result

    def test_oversized_and_blank_lines_are_not_delivered(self):
        channel, theirs, thread, result = self.linked()
        theirs.sendall(b"x" * 4097 + b"\n\n\xff ok\n")
        self.assertEqual(next(channel.receive()).text, "\ufffd ok")

    def test_a_line_that_never_ends_drops_the_connection(self):
        channel, theirs, thread, result = self.linked()
        theirs.sendall(b"x" * 20000)
        thread.join(5)
        self.assertEqual(result, [True])
        with self.assertRaisesRegex(BridgeError, "Not connected"):
            channel.send("late")

    def test_closing_the_peer_ends_the_read(self):
        channel, theirs, thread, result = self.linked()
        theirs.close()
        thread.join(5)
        self.assertFalse(channel.connected.is_set())

    def test_a_newer_connection_replaces_the_old(self):
        channel, theirs, thread, result = self.linked()
        stale = channel._sock
        ours, other = socket.socketpair()
        self.addCleanup(other.close)
        threading.Thread(target=channel.attach, args=(ours,), daemon=True).start()
        thread.join(5)
        channel._accept(stale, b"from the old one")
        other.sendall(b"new\n")
        self.assertEqual(next(channel.receive()).text, "new")

    def test_the_replaced_connection_is_closed(self):
        channel, theirs, thread, result = self.linked()
        ours, other = socket.socketpair()
        self.addCleanup(other.close)
        threading.Thread(target=channel.attach, args=(ours,), daemon=True).start()
        theirs.settimeout(5)
        while theirs.recv(100):             # heartbeats, then the end
            pass
        thread.join(5)
        self.assertFalse(thread.is_alive())

    def test_heartbeats_go_out_and_silence_ends_the_connection(self):
        with patch.object(tailcat, "SILENCE", 1.0):
            channel, theirs, thread, result = self.linked()
            theirs.settimeout(5)
            beats = b""
            while len(beats) < 4:           # more than the one sent on connecting
                beats += theirs.recv(1)
            self.assertEqual(beats, b"\n" * 4)
            thread.join(10)
            self.assertFalse(thread.is_alive())
            self.assertFalse(channel.connected.is_set())

    def test_an_unsendable_line_is_refused(self):
        channel = self.linked()[0]
        for text in ("a\nb", "x" * 4097):
            with self.assertRaisesRegex(BridgeError, "one line"):
                channel.send(text)

    def test_a_closed_channel_reads_nothing_more(self):
        channel = tailcat.Tailcat()
        channel.close()
        ours, theirs = socket.socketpair()
        self.addCleanup(theirs.close)
        self.assertFalse(channel.attach(ours))

    def test_a_failure_reaches_whoever_is_receiving(self):
        channel = tailcat.Tailcat()
        self.addCleanup(channel.close)
        channel.fail("tailcat stopped: gone")
        with self.assertRaisesRegex(BridgeError, "gone"):
            next(channel.receive())

    def test_a_failing_socket_reports_not_sent(self):
        channel = tailcat.Tailcat()
        self.addCleanup(channel.close)
        channel._sock = Mock(sendall=Mock(side_effect=OSError))
        channel.connected.set()
        with self.assertRaisesRegex(BridgeError, "not sent"):
            channel.send("hi")


class FailureTests(Base):
    def test_bad_inputs_start_nothing(self):
        with patch("subprocess.Popen") as popen:
            for key in (None, "", "none", KEY + "," + KEY, "nodekey:xyz"):
                with self.assertRaisesRegex(BridgeError, "peer key"):
                    tailcat.listen(key)
            for address in (None, "", "tc", "--help"):
                with self.assertRaisesRegex(BridgeError, "address"):
                    tailcat.connect(address)
            for name in ("new", "a/b", "-" * 65):
                with patch.dict(os.environ, {"AGENT_BRIDGE_TAILCAT_KEY": name}):
                    with self.assertRaisesRegex(BridgeError, "key name"):
                        tailcat.listen(KEY)
            popen.assert_not_called()

    def test_a_missing_binary_is_named(self):
        with patch.dict(os.environ, {"AGENT_BRIDGE_TAILCAT_BIN": "/nonexistent"}):
            with self.assertRaisesRegex(BridgeError, "not installed"):
                tailcat.connect(ADDRESS)

    def test_an_unusable_socket_path_is_reported(self):
        with patch("socket.socket") as factory:
            factory.return_value.bind.side_effect = OSError
            with self.assertRaisesRegex(BridgeError, "TMPDIR"):
                tailcat.listen(KEY)

    def test_a_dying_server_ends_the_wait(self):
        with patch.dict(os.environ, {"FAKE_MODE": "serve-dies"}):
            with self.assertRaisesRegex(BridgeError, "tailcat stopped: serve gave up, was <address>"):
                tailcat.listen(KEY)

    def test_a_client_that_cannot_start_says_why_without_the_address(self):
        with patch.dict(os.environ, {"FAKE_MODE": "broken"}):
            with self.assertRaises(BridgeError) as caught:
                tailcat.connect(ADDRESS)
        self.assertIn("no such key for <address>", str(caught.exception))
        self.assertNotIn(ADDRESS, str(caught.exception))

    def test_no_output_has_a_placeholder(self):
        self.assertEqual(tailcat._last_line(io.BytesIO()), "no message")

    def test_reaping_a_closed_socket_is_harmless(self):
        sock = socket.socket(socket.AF_UNIX)
        sock.close()
        tailcat._reap(Mock(), sock)


class ProcessTests(unittest.TestCase):
    def test_a_process_reaped_meanwhile_is_not_an_error(self):
        tailcat._terminate(Mock(terminate=Mock(side_effect=ProcessLookupError)))

    def test_a_tailcat_that_will_not_exit_is_terminated(self):
        process = Mock(wait=Mock(side_effect=[
            subprocess.TimeoutExpired("tailcat", 1), -15]))
        self.assertEqual(tailcat._finish(process), -15)
        process.terminate.assert_called_once_with()


class ExitTests(unittest.TestCase):
    def test_signals_become_a_normal_exit_so_cleanup_runs(self):
        with patch("atexit.register") as register, patch("signal.signal") as hook:
            tailcat._cleanup_on_exit(print)
        register.assert_called_once_with(print)
        handler = dict(call.args for call in hook.call_args_list)[signal.SIGTERM]
        with self.assertRaises(SystemExit):
            handler(signal.SIGTERM, None)


class CliTests(unittest.TestCase):
    def main(self, *args, env=None):
        err = io.StringIO()
        with patch.object(sys, "argv", ["agent-bridge", *args]), \
                patch.dict(os.environ, env or {}, clear=True), \
                patch.object(sys, "stdin", io.StringIO()), \
                contextlib.redirect_stderr(err):
            try:
                return cli.main(), err.getvalue()
            except SystemExit as stop:
                return stop.code, err.getvalue()

    def test_neither_a_token_nor_a_terminal_is_needed(self):
        with patch.object(cli, "run", return_value=0) as run, \
                patch.object(tailcat, "listen") as listen, \
                patch.object(tailcat, "connect") as connect:
            self.main("--channel", "tailcat", "--listen", "--peer-key", KEY)
            self.main("--channel", "tailcat", "--connect",
                      env={"AGENT_BRIDGE_TAILCAT_ADDR": ADDRESS})
        listen.assert_called_once_with(KEY)
        connect.assert_called_once_with(ADDRESS)
        self.assertIs(run.call_args.kwargs["notes"].__class__, io.StringIO)

    def test_the_side_must_be_named_and_belongs_to_tailcat(self):
        for args, reason in ((["--channel", "tailcat"], "needs --listen"),
                             (["--listen"], "belong to --channel tailcat")):
            status, err = self.main(*args)
            self.assertEqual(status, 2)
            self.assertIn(reason, err)


class FailedAckTests(unittest.TestCase):
    def test_an_unsendable_ack_does_not_stop_the_listener(self):
        server = tailcat.Tailcat()
        self.addCleanup(server.close)
        server._inbox.put("!role master")
        server._inbox.put("still listening")
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertEqual(next(incoming(server, Session("worker"))),
                             "[peer] (DIRECTIVE) still listening")
        self.assertIn("Not connected", err.getvalue())
