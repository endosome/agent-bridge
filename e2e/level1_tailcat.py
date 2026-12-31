"""Level 1, tailcat: two real processes on this machine, a stand-in binary."""
import os
import shutil
import signal
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import harness                                              # noqa: E402
from scenarios import Shared                                # noqa: E402

KEY = "nodekey:" + "ab" * 32
ADDRESS = "tc" + "A" * 40
NOT_SENT = "Not connected to the peer. The line was not sent."


def alive(pid):
    try:
        state = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0]
    except FileNotFoundError:
        return False
    return state != "Z"


class Tailcat(harness.Scenario):
    def setUp(self):
        self.meet = Path(tempfile.mkdtemp(prefix="e2e-meet-"))
        self.addCleanup(shutil.rmtree, self.meet, True)
        self.addCleanup(self.kill_fakes)
        fake = Path(__file__).resolve().parent / "fake_tailcat.py"
        binary = self.meet / "tailcat"
        binary.write_text(f"#!/bin/sh\nexec {sys.executable} -I {fake} \"$@\"\n")
        binary.chmod(0o755)
        self.env = {k: v for k, v in os.environ.items()
                    if not k.startswith("AGENT_BRIDGE_")}
        self.env.update(AGENT_BRIDGE_TAILCAT_BIN=str(binary), FAKE_MEET=str(self.meet),
                        AGENT_BRIDGE_SEND_LIMIT="600",
                        AGENT_BRIDGE_TAILCAT_ADDR=ADDRESS)

    def calls(self):
        """(pid, arguments) of every tailcat started."""
        try:
            lines = (self.meet / "argv").read_text().splitlines()
        except FileNotFoundError:
            return []
        return [(int(line.split()[0]), line.split()[1:]) for line in lines]

    def kill_fakes(self):
        for pid, _ in self.calls():
            if alive(pid):
                os.kill(pid, signal.SIGKILL)

    def command(self, which, role):
        args = ["--channel", "tailcat"]
        args += ["--listen", "--peer-key", KEY] if which == "a" else ["--connect"]
        if role:
            args += ["--role", role]
        return args, self.env

    def side(self, which, role, curl=False):
        return self.spawn(*self.command(which, role), curl=curl)


class Both(Shared, Tailcat):
    TOO_LONG = "A message is one line of at most 4096 characters."

    def limit(self, sender):
        return 4096

    def break_receive(self, a, b):
        serve = [pid for pid, args in self.calls() if args[0] == "serve"]
        os.kill(serve[-1], signal.SIGKILL)
        a.expect("tailcat stopped:", "err")


class Only(Tailcat):
    def pair(self):
        a, b = self.side("a", "master"), self.side("b", "worker")
        self.probe(a, b, "(DIRECTIVE) ")
        self.probe(b, a, "(suggestion) ")
        return a, b

    def test_listener_first(self):
        a = self.side("a", "master")
        a.expect("Waiting for the peer", "err")
        time.sleep(2)
        self.assertNotIn("Paired", a.err)
        b = self.side("b", "worker")
        self.probe(a, b, "(DIRECTIVE) ")

    def test_connector_first_and_past_the_quick_failure_window(self):
        b = self.side("b", "worker")
        b.expect("Waiting for the peer", "err")
        time.sleep(12)
        a = self.side("a", "master")
        self.probe(a, b, "(DIRECTIVE) ")

    def test_listener_allows_exactly_one_key(self):
        self.pair()
        serve = [args for _, args in self.calls() if args[0] == "serve"]
        self.assertEqual(len(serve), 1)
        self.assertEqual([a for a in serve[0] if a.startswith("--allow")],
                         [f"--allow={KEY}"])

    def test_lines_while_the_peer_is_down_are_reported(self):
        a, b = self.pair()
        self.assertEqual(b.quit(), 0)
        time.sleep(2)
        a.write("into the void")
        a.expect(NOT_SENT, "err")
        b = self.side("b", "worker")
        self.probe(a, b, "(DIRECTIVE) ")
        self.assertNotIn("into the void", b.out)

    def test_redial_after_the_listener_restarts(self):
        a, b = self.pair()
        self.assertEqual(a.quit(), 0)
        b.expect("No connection to the peer. Dialling again.", "err")
        b.write("while you were gone")
        b.expect(NOT_SENT, "err")
        a = self.side("a", "master")
        self.probe(a, b, "(DIRECTIVE) ")
        self.probe(b, a, "(suggestion) ")
        self.assertNotIn("while you were gone", a.out)

    def test_an_idle_link_lasts_past_a_minute(self):
        a, b = self.pair()
        time.sleep(65)
        a.write("still here")
        b.expect("(DIRECTIVE) still here", seconds=5)
        self.assertNotIn("Dialling again", b.err)
        self.assertEqual(sum(args[0] != "serve" for _, args in self.calls()), 1)

    def test_silent_network_loss(self):
        a, b = self.pair()
        (self.meet / "silent").touch()
        began = time.monotonic()
        a.write("lost or late")          # the README allows this to vanish
        b.expect("Dialling again", "err", seconds=40)
        self.assertGreater(time.monotonic() - began, 14, "dropped too early")
        time.sleep(max(0, began + 27 - time.monotonic()))   # the listener too
        a.write("a is down")
        b.write("b is down")
        a.expect(NOT_SENT, "err")
        b.expect(NOT_SENT, "err")
        (self.meet / "silent").unlink()
        self.probe(a, b, "(DIRECTIVE) ")
        self.probe(b, a, "(suggestion) ")
        self.assertNotIn("a is down", b.out)
        self.assertNotIn("b is down", a.out)
        self.assertLessEqual(b.out.count("lost or late"), 1)

    def signal_the_group(self, number):
        a, b = self.pair()
        fakes = [pid for pid, _ in self.calls()]
        self.assertTrue(all(alive(pid) for pid in fakes[-2:]))
        for side in (a, b):
            os.killpg(side.pid, number)
        for side in (a, b):
            side.wait()
        harness.until(lambda: not any(alive(pid) for pid, _ in self.calls()), 10,
                      "every tailcat to be gone")

    def test_sigterm_to_the_group_leaves_no_tailcat(self):
        self.signal_the_group(signal.SIGTERM)

    def test_sighup_to_the_group_leaves_no_tailcat(self):
        self.signal_the_group(signal.SIGHUP)


if __name__ == "__main__":
    sys.exit(harness.run(Both, Only, workers=12))
