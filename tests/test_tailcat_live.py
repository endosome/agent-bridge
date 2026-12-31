"""The real tailcat binary, two processes, over the network. Off by default:
set AGENT_BRIDGE_LIVE_TAILCAT=1 with tailcat on PATH. Run it after upgrading
tailcat, which promises no stable command line."""
import os
import select
import shutil
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BINARY = shutil.which(os.environ.get("AGENT_BRIDGE_TAILCAT_BIN") or "tailcat")


@unittest.skipUnless(os.environ.get("AGENT_BRIDGE_LIVE_TAILCAT") and BINARY,
                     "needs tailcat, the network and AGENT_BRIDGE_LIVE_TAILCAT=1")
class LiveTailcatTests(unittest.TestCase):
    def home(self):
        path = tempfile.mkdtemp(prefix="tc-home-")
        self.addCleanup(shutil.rmtree, path, True)
        return dict(os.environ, HOME=path, XDG_CONFIG_HOME=path + "/.config",
                    AGENT_BRIDGE_TAILCAT_BIN=BINARY)

    def key(self, env, *flags):
        return subprocess.run(
            [BINARY, "genkey", *flags, "--key=agent-bridge"], env=env, check=True,
            capture_output=True, text=True, timeout=90).stdout.strip()

    def start(self, env, *args):
        process = subprocess.Popen(
            ["bash", str(ROOT / "agent-bridge.sh"), "--channel", "tailcat", *args],
            env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, bufsize=0)

        def stop():
            if process.poll() is None:
                process.communicate(b"/quit\n", timeout=30)
            for pipe in (process.stdin, process.stdout, process.stderr):
                pipe.close()

        self.addCleanup(stop)
        return process

    def expect(self, pipe, text, seconds=90):
        seen, end = b"", time.monotonic() + seconds
        while text.encode() not in seen:
            self.assertLess(time.monotonic(), end, f"no {text!r} in {seen!r}")
            if select.select([pipe], [], [], 1)[0]:
                chunk = os.read(pipe.fileno(), 65536)
                self.assertTrue(chunk, f"ended without {text!r}: {seen!r}")
                seen += chunk

    def test_roles_both_ways_and_the_last_line_before_quit(self):
        server, client = self.home(), self.home()
        client["AGENT_BRIDGE_TAILCAT_ADDR"] = self.key(server, "--fixed-region")
        allowed = self.key(client, "--client")
        master = self.start(server, "--listen", "--peer-key", allowed,
                            "--role", "master")
        worker = self.start(client, "--connect", "--role", "worker")
        for process in (master, worker):
            self.expect(process.stderr, "Paired")
        time.sleep(2)
        master.stdin.write(b"build it\n")
        self.expect(worker.stdout, "[peer] (DIRECTIVE) build it")
        worker.stdin.write(b"done\n/quit\n")
        self.expect(master.stdout, "[peer] (suggestion) done")


if __name__ == "__main__":
    unittest.main()
