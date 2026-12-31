"""A side run through a pipe, for the live drivers: `docker exec` for tailcat,
the launcher itself for Telegram."""
import os
import signal
import subprocess
import threading
import time


class Piped:
    def __init__(self, command, env=None, pace=None):
        self.process = subprocess.Popen(
            command, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, start_new_session=True)
        self.pace = pace
        self._text = {"out": "", "err": ""}
        self._lock = threading.Lock()
        for name, pipe in (("out", self.process.stdout), ("err", self.process.stderr)):
            threading.Thread(target=self._read, args=(name, pipe), daemon=True).start()

    def _read(self, name, pipe):
        pending = b""
        for chunk in iter(lambda: os.read(pipe.fileno(), 65536), b""):
            # Decode whole lines only, so no character is cut in two.
            done, newline, pending = (pending + chunk).rpartition(b"\n")
            if newline:
                with self._lock:
                    self._text[name] += (done + newline).decode("utf-8", "replace")

    @property
    def out(self):
        with self._lock:
            return self._text["out"]

    @property
    def err(self):
        with self._lock:
            return self._text["err"]

    def write(self, text):
        if self.pace:
            self.pace()
        self.process.stdin.write(text.encode() + b"\n")
        self.process.stdin.flush()

    def expect(self, text, stream="out", seconds=90):
        end = time.monotonic() + seconds
        while text not in getattr(self, stream):
            ended = self.process.poll() is not None
            if ended:
                time.sleep(1)           # let the readers finish
            if time.monotonic() > end or ended and text not in getattr(self, stream):
                raise AssertionError(f"no {text[:80]!r} on std{stream}\n{self.dump()}")
            time.sleep(0.1)

    def quit(self, seconds=60):
        self.write("/quit")
        return self.process.wait(seconds)

    def dump(self):
        return (f"--- stdout (tail)\n{self.out[-2000:]}\n--- stderr (tail)\n"
                f"{self.err[-2000:]}\n--- status {self.process.poll()}")

    def destroy(self):
        try:
            # The whole group: killing only the launcher leaves the program polling.
            os.killpg(self.process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        self.process.wait()
        for pipe in (self.process.stdin, self.process.stdout, self.process.stderr):
            try:
                pipe.close()
            except OSError:
                pass
