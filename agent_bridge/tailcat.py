"""Two agents over tailcat (https://github.com/tailscale/tailcat), no chat service.

tailcat carries one byte stream between two machines. The listening side has it
forward to a Unix socket in a private directory, so no other local user can pose
as the peer, and allows exactly one client key. The connecting side runs it with
one end of a socket pair as stdin and stdout. Both then speak the same protocol:
one message per line, and an empty line as a heartbeat, because tailcat does not
report a peer that dies.
"""
import atexit
import os
import queue
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
from typing import Iterator, Optional

from .core import PEER, Binding, BridgeError, Message, NotConnected, safe

ROOM = "tailcat"
SENDER = "peer"      # there is only one possible peer
LIMIT = 4096         # characters per message, as on the other channel
BEAT = 5.0           # seconds between heartbeats
SILENCE = 20.0       # seconds without a byte before a connection is dead
RETRY = 2.0          # seconds before dialling again
QUICK = 10.0         # a tailcat that fails this soon will not succeed on retry
BACKLOG = 1000       # lines held for a slow reader before the peer has to wait
DRAIN = 1.0          # seconds tailcat gets to forward the last line before it stops


class Tailcat:
    """The message side, independent of how a connection was obtained."""

    def __init__(self):
        self.binding = Binding(ROOM, SENDER)
        self.connected = threading.Event()
        self.closed = threading.Event()
        self.error: Optional[BridgeError] = None
        self._inbox = queue.Queue(BACKLOG)
        self._lock = threading.Lock()          # which socket is current
        self._writing = threading.Lock()       # one line on the wire at a time
        self._sock: Optional[socket.socket] = None
        threading.Thread(target=self._beat, daemon=True).start()

    def receive(self) -> Iterator[Message]:
        while True:
            try:
                item = self._inbox.get(timeout=0.5)
            except queue.Empty:
                if self.error:
                    raise self.error
                continue
            yield Message(ROOM, SENDER, item, PEER)

    def send(self, text: str) -> None:
        if len(text) > LIMIT or "\n" in text:
            raise BridgeError(f"A message is one line of at most {LIMIT} characters.")
        if not self.connected.is_set() or not self._write(text):
            raise NotConnected("Not connected to the peer. The line was not sent.")

    def fail(self, reason: str) -> None:
        self.error = BridgeError(reason)      # raised once the backlog is read

    def close(self) -> None:
        if not self.closed.is_set() and self.connected.is_set():
            time.sleep(DRAIN)
        self.closed.set()
        self._drop(self._sock)

    def attach(self, sock: socket.socket) -> bool:
        """Make `sock` the connection, replacing any older one, and read it
        until it dies. A restarted peer arrives while the old socket still looks
        healthy, so the newest always wins. True if the peer was heard on it."""
        sock.settimeout(SILENCE)
        with self._lock:
            old, self._sock = self._sock, sock
            self.connected.clear()
        self._drop(old)
        self._write("")
        heard, buffered = False, b""
        try:
            while not self.closed.is_set():
                chunk = sock.recv(65536)
                if not chunk:
                    break
                *lines, buffered = (buffered + chunk).split(b"\n")
                for line in lines:
                    heard = True
                    self._accept(sock, line)
                if len(buffered) > 4 * LIMIT:
                    break                       # not speaking this protocol
        except OSError:
            pass
        self._drop(sock)
        return heard

    def _accept(self, sock: socket.socket, line: bytes) -> None:
        with self._lock:
            if sock is not self._sock:
                return
            self.connected.set()                # the peer is really there
        text = line.decode("utf-8", "replace")
        if not text or len(text) > LIMIT:
            return
        # Not reading on makes the peer's sends wait, instead of this side
        # holding everything it is sent.
        while not self.closed.is_set() and sock is self._sock:
            try:
                self._inbox.put(text, timeout=0.5)
                return
            except queue.Full:
                pass

    def _drop(self, sock: Optional[socket.socket]) -> None:
        if sock is None:
            return
        with self._lock:
            if sock is self._sock:
                self._sock = None
                self.connected.clear()
        try:
            sock.shutdown(socket.SHUT_RDWR)     # wakes a blocked recv
        except OSError:
            pass
        sock.close()

    def _write(self, text: str) -> bool:
        data = text.encode("utf-8", "replace") + b"\n"
        # Never hold `_lock` here: the reader needs it, and two sides each
        # blocked sending while neither reads would deadlock.
        with self._writing:
            with self._lock:
                sock = self._sock
            if sock is None:
                return False
            try:
                sock.sendall(data)
            except OSError:
                # Part of the line may be out. Send nothing more on this
                # connection, so no later newline can turn the fragment into a
                # whole message. Keep reading: what the peer already sent,
                # perhaps its last words before leaving, must not be lost.
                try:
                    sock.shutdown(socket.SHUT_WR)
                except OSError:
                    pass
                return False
        return True

    def _beat(self) -> None:
        while not self.closed.wait(BEAT):
            self._write("")


def binary() -> str:
    found = shutil.which(os.environ.get("AGENT_BRIDGE_TAILCAT_BIN") or "tailcat")
    if not found:
        raise BridgeError("tailcat is not installed, or not on PATH. See the README.")
    return found


def key_name() -> str:
    name = os.environ.get("AGENT_BRIDGE_TAILCAT_KEY") or "agent-bridge"
    # "new" would make a throwaway key, so no address or allow-list would match.
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", name) or name == "new":
        raise BridgeError("Invalid tailcat key name.")
    return name


def _environment() -> dict:
    """tailcat needs neither of the bridge's secrets."""
    secret = ("AGENT_BRIDGE_TOKEN", "AGENT_BRIDGE_TAILCAT_ADDR")
    return {k: v for k, v in os.environ.items() if k not in secret}


def _start(target, *args) -> None:
    threading.Thread(target=target, args=args, daemon=True).start()


def _cleanup_on_exit(cleanup) -> None:
    """An orphaned `tailcat serve` would keep answering for this key."""
    atexit.register(cleanup)
    for number in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(number, lambda num, frame: sys.exit(128 + num))


def _await_peer(channel: Tailcat) -> Tailcat:
    """Return only once the peer is there, so the opening announcement lands."""
    print("Waiting for the peer. Ctrl+C cancels.", file=sys.stderr, flush=True)
    while not channel.connected.wait(0.5):
        if channel.error:
            raise channel.error
    return channel


def listen(peer_key: str) -> Tailcat:
    """Serve one allowed client key."""
    # Never empty and never a list: tailcat reads an empty --allow as "anyone".
    if not re.fullmatch(r"nodekey:[0-9a-f]{64}", peer_key or ""):
        raise BridgeError("Invalid peer key. Expected nodekey: and 64 hex digits.")
    program, name = binary(), key_name()
    private = tempfile.mkdtemp(prefix="bridge-")        # mode 0700
    path = os.path.join(private, "s")
    server = socket.socket(socket.AF_UNIX)
    try:
        server.bind(path)
    except OSError:
        shutil.rmtree(private, ignore_errors=True)
        raise BridgeError("Cannot create the local socket. Set a shorter TMPDIR.") from None
    server.listen()
    log = tempfile.TemporaryFile(dir=private)
    try:
        process = subprocess.Popen(
            [program, "serve", f"--key={name}", f"--allow={peer_key}", path],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=log,
            env=_environment())
    except OSError:
        log.close()
        server.close()
        shutil.rmtree(private, ignore_errors=True)
        raise BridgeError("Cannot run tailcat. Check the binary.") from None
    channel = Tailcat()

    def cleanup():
        channel.close()
        _terminate(process)
        try:
            server.shutdown(socket.SHUT_RDWR)   # close() alone leaves accept blocked
        except OSError:
            pass
        server.close()
        shutil.rmtree(private, ignore_errors=True)

    def accept():
        while True:
            try:
                conn, _ = server.accept()
            except OSError:
                return
            _start(channel.attach, conn)

    def watch():
        process.wait()
        if not channel.closed.is_set():
            channel.fail(f"tailcat stopped: {_last_line(log)}")

    _cleanup_on_exit(cleanup)
    _start(accept)
    _start(watch)
    return _await_peer(channel)


def connect(address: str) -> Tailcat:
    """Dial the listener, and dial again whenever the connection dies."""
    if not re.fullmatch(r"tc[A-Za-z0-9_-]{20,}", address or ""):
        raise BridgeError("Invalid tailcat address. It starts with 'tc'.")
    program, name = binary(), key_name()
    channel = Tailcat()
    running = []

    def cleanup():
        channel.close()
        for process in running:
            _terminate(process)

    def dial():
        reached = False
        while not channel.closed.is_set():
            ours, theirs = socket.socketpair()
            with tempfile.TemporaryFile() as log:
                try:
                    process = subprocess.Popen(
                        [program, f"--key={name}", address],
                        stdin=theirs, stdout=theirs, stderr=log,
                        env=_environment())
                except OSError:
                    ours.close()
                    channel.fail("Cannot run tailcat. Check the binary.")
                    return
                finally:
                    theirs.close()
                running[:] = [process]
                _start(_reap, process, ours)
                was = time.monotonic()
                heard = channel.attach(ours)
                reached = reached or heard
                status = _finish(process)
                # It quit by itself, at once, before ever reaching the peer: a
                # missing key or a bad address, which retrying will not fix.
                if (not reached and status > 0
                        and time.monotonic() - was < QUICK):
                    channel.fail(f"tailcat stopped: {_last_line(log)}")
                    return
            if not channel.closed.wait(RETRY):
                print("No connection to the peer. Dialling again.",
                      file=sys.stderr, flush=True)

    _cleanup_on_exit(cleanup)
    _start(dial)
    return _await_peer(channel)


def _terminate(process: subprocess.Popen) -> None:
    try:
        process.terminate()
    except ProcessLookupError:
        pass            # Python 3.8: another thread has just reaped it


def _finish(process: subprocess.Popen) -> int:
    """The exit status. The socket closes a moment before the process is gone,
    so give it time to exit by itself: terminating at once would hide why."""
    try:
        return process.wait(timeout=1)
    except subprocess.TimeoutExpired:
        _terminate(process)
        return process.wait()


def _reap(process: subprocess.Popen, sock: socket.socket) -> None:
    """A tailcat that exits leaves our end of the pair open; end the read."""
    process.wait()
    try:
        sock.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass


def _last_line(log) -> str:
    log.seek(0)
    lines = log.read().decode("utf-8", "replace").strip().splitlines()
    if not lines:
        return "no message"
    # tailcat prints the address, which holds a secret, among its status lines.
    return safe(re.sub(r"tc[A-Za-z0-9_-]{20,}", "<address>", lines[-1])[:200])
