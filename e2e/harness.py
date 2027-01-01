"""Shared by the end-to-end drivers: run a side of the bridge the way the README
says an agent should, watch what it prints, and run scenarios in parallel.

Nothing here is named test*.py, so check.sh does not pick it up."""
import errno
import io
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import unittest
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
NO_MATCH = 3     # the filter may be meant for the other channel
RECEIVED = re.compile(r"^\[(peer|[0-9]+|[a-z0-9-]{1,16})\] ")

# The README's recipe, plus a record of the exit status.
FIFO = ('setsid bash "$@" 0<>outbox >>inbox 2>>log & echo $! >pid; '
        'wait $! 2>/dev/null; echo $? >status.new; mv status.new status')
# The same, with the launcher fetched by curl.
CURL = FIFO.replace('setsid bash "$@"',
                    'setsid bash <(curl -fsSL "$AGENT_BRIDGE_RAW/agent-bridge.sh") "$@"')


def until(condition, seconds=30.0, what="condition"):
    end = time.monotonic() + seconds
    while True:
        value = condition()
        if value:
            return value
        if time.monotonic() > end:
            raise AssertionError(f"timed out after {seconds:g}s waiting for {what}")
        time.sleep(0.05)


class Bridge:
    """One side, started through agent-bridge.sh and fed through a fifo."""

    def __init__(self, args, env, curl=False):
        self.dir = Path(tempfile.mkdtemp(prefix="e2e-side-"))
        os.mkfifo(self.dir / "outbox")
        command = [] if curl else [str(ROOT / "agent-bridge.sh")]
        self.shell = subprocess.Popen(
            ["bash", "-c", CURL if curl else FIFO, "recipe", *command, *args],
            cwd=self.dir, env=env, stdin=subprocess.DEVNULL)

    def _read(self, name):
        try:
            return (self.dir / name).read_text(encoding="utf-8", errors="replace")
        except FileNotFoundError:
            return ""

    @property
    def out(self):
        return self._read("inbox")

    @property
    def err(self):
        return self._read("log")

    @property
    def pid(self):
        return int(until(lambda: self._read("pid").strip(), what="the pid"))

    @property
    def status(self):
        text = self._read("status").strip()
        return int(text) if text else None

    def lines(self):
        return self.out.split("\n")[:-1]        # complete lines, blank ones too

    def write(self, text):
        """Like `echo text > outbox`: open, write, close."""
        def open_fifo():
            if self.status is not None:
                raise AssertionError(f"side exited {self.status}: {self.err}")
            try:
                return os.open(self.dir / "outbox", os.O_WRONLY | os.O_NONBLOCK)
            except OSError as error:
                if error.errno != errno.ENXIO:
                    raise
                return None

        fd = until(open_fifo, what="a reader on the fifo")
        os.set_blocking(fd, True)
        with os.fdopen(fd, "wb") as pipe:
            pipe.write(text.encode() + b"\n")

    def expect(self, text, stream="out", seconds=30.0, count=1):
        try:
            until(lambda: getattr(self, stream).count(text) >= count, seconds,
                  f"{text[:80]!r} on std{stream}")
        except AssertionError as error:
            raise AssertionError(f"{error}\n{self.dump()}") from None

    def wait(self, seconds=30.0):
        try:
            until(lambda: self.status is not None, seconds, "the exit")
        except AssertionError as error:
            raise AssertionError(f"{error}\n{self.dump()}") from None
        return self.status

    def quit(self):
        self.write("/quit")
        return self.wait()

    def dump(self):
        return (f"--- stdout (tail)\n{self.out[-2000:]}\n"
                f"--- stderr (tail)\n{self.err[-2000:]}\n--- status {self.status}")

    def destroy(self):
        if self.status is None:
            try:
                os.killpg(self.pid, signal.SIGTERM)
                self.shell.wait(10)
            except (ProcessLookupError, subprocess.TimeoutExpired, AssertionError):
                pass
        try:
            os.killpg(self.pid, signal.SIGKILL)     # anything left in the group
        except (ProcessLookupError, AssertionError):
            pass
        self.shell.kill()
        self.shell.wait()
        shutil.rmtree(self.dir, ignore_errors=True)


class Scenario(unittest.TestCase):
    """Sides started with `spawn` are stopped afterwards, and their stdout is
    checked to hold received lines only."""

    def spawn(self, args, env, curl=False):
        bridge = Bridge(args, env, curl)
        self.addCleanup(bridge.destroy)
        self.addCleanup(self.only_received_lines, bridge)
        return bridge

    def only_received_lines(self, bridge):
        for line in bridge.lines():
            self.assertRegex(line[:80], RECEIVED, "stdout holds received lines only")

    _probes = 0

    def probe(self, sender, receiver, label, seconds=45.0):
        """Nothing announces the handshake, so send until the label appears."""
        self._probes += 1
        tag = f"probe{self._probes}-"
        wanted = f"] {label}{tag}"
        end = time.monotonic() + seconds
        number = 0
        while wanted not in receiver.out:
            self.assertLess(time.monotonic(), end,
                            f"never saw {wanted!r}\nreceiver:\n{receiver.dump()}\n"
                            f"sender:\n{sender.dump()}")
            number += 1
            sender.write(f"{tag}{number}")
            stop = time.monotonic() + 1
            while wanted not in receiver.out and time.monotonic() < stop:
                time.sleep(0.05)


def run(*classes, workers=8):
    """Run every scenario, several at a time. Arguments filter by substring."""
    loader = unittest.TestLoader()
    tests = [test for cls in classes for test in loader.loadTestsFromTestCase(cls)]
    wanted = sys.argv[1:]
    if wanted:
        tests = [t for t in tests if any(word in t.id() for word in wanted)]
    if not tests:
        print("No scenario here matches.")
        return NO_MATCH
    lock = threading.Lock()

    def one(test):
        result = unittest.TestResult()
        began = time.monotonic()
        try:
            test.run(result)
        except Exception:
            result.errors.append((test, traceback.format_exc()))
        bad = result.failures + result.errors
        word = "FAIL" if bad else "skip" if result.skipped else "ok"
        with lock:
            print(f"{word:4} {test.id().split('.', 1)[1]} "
                  f"({time.monotonic() - began:.1f}s)", flush=True)
            for _, text in bad:
                print(text, flush=True)
        return not bad

    began = time.monotonic()
    with ThreadPoolExecutor(workers) as pool:
        passed = [job.result() for job in
                  as_completed([pool.submit(one, test) for test in tests])]
    print(f"Ran {len(passed)} scenarios in {time.monotonic() - began:.0f}s: "
          f"{passed.count(False)} failed.")
    return 0 if all(passed) else 1
