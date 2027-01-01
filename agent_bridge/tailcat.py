"""Two agents over tailcat (https://github.com/tailscale/tailcat), no chat service.

tailcat carries one byte stream between two machines. The listening side has it
forward to a Unix socket in a private directory, so no other local user can pose
as the peer, and allows exactly one client key. The connecting side runs it with
one end of a socket pair as stdin and stdout. Both then speak the same protocol:
one message per line, and an empty line as a heartbeat, because tailcat does not
report a peer that dies.

In group form the listening side is a hub. tailcat starts a small helper for each
connection and tells it the client's verified key, which the helper passes on. Lines
are then frames, `<from><TAB><text>`, and the hub sets <from> from that key. An empty
<from> marks a control frame, which no typed line can become.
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
from typing import Dict, Iterator, List, Optional

from .core import (ACK, ANNOUNCE, NO_ROLE, PEER, Binding, BridgeError, Gate,
                   Message, NotConnected, Reset, safe)

ROOM = "tailcat"
SENDER = "peer"      # there is only one possible peer
LIMIT = 4096         # characters per message, as on the other channel
BEAT = 5.0           # seconds between heartbeats
SILENCE = 20.0       # seconds without a byte before a connection is dead
RETRY = 2.0          # seconds before dialling again
QUICK = 10.0         # a tailcat that fails this soon will not succeed on retry
BACKLOG = 1000       # lines held for a slow reader before the peer has to wait
DRAIN = 1.0          # seconds tailcat gets to forward the last line before it stops

HUB = "hub"          # the listening side's name in group form
MAX_AGENTS = 8       # the hub included
VERSION = "1"        # of the group format below
# The first line makes a listener in two-agent form drop the role it remembers, or
# it would show the second one as a directive.
HELLO = f"{ANNOUNCE}{NO_ROLE}{ACK}\n\thello {VERSION}\n".encode()

# Run by tailcat for each connection in group form, with the connection as stdin
# and stdout. It names the client by the key tailcat verified, then only copies.
HELPER = """
import os, socket, sys, threading
s = socket.socket(socket.AF_UNIX)
s.connect(sys.argv[1])
s.sendall(os.environ["TAILCAT_PEER_KEY"].encode() + b"\\n")
def up():
    try:
        while True:
            data = os.read(0, 65536)
            if not data:
                break
            s.sendall(data)
        s.shutdown(socket.SHUT_WR)
    except OSError:
        pass
threading.Thread(target=up, daemon=True).start()
try:
    while True:
        data = s.recv(65536)
        if not data:
            break
        while data:
            data = data[os.write(1, data):]
except OSError:
    pass
os._exit(0)
"""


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
            yield (Message(ROOM, SENDER, item, PEER) if isinstance(item, str)
                   else item)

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


def _lines(sock: socket.socket) -> Iterator[str]:
    """Lines until the connection ends, or stops speaking this protocol."""
    buffered = b""
    while True:
        try:
            chunk = sock.recv(65536)
        except OSError:
            return
        if not chunk:
            return
        *lines, buffered = (buffered + chunk).split(b"\n")
        for line in lines:
            yield line.decode("utf-8", "replace")
        if len(buffered) > 4 * LIMIT + 64:      # the longest text and its header
            return


def _checked(text: str) -> str:
    if len(text) > LIMIT or "\n" in text:
        raise BridgeError(f"A message is one line of at most {LIMIT} characters.")
    return text


class Spoke(Tailcat):
    """A connecting side in group form. Whatever it knew about the others may be
    out of date after a reconnect, so it then forgets and announces again."""

    def __init__(self):
        super().__init__()
        self.binding = Binding(ROOM, None)
        self.gate = Gate()
        self.name, self.names = "", ()
        self.identity = ""
        self._met = False

    def attach(self, sock: socket.socket) -> bool:
        sock.settimeout(SILENCE)
        welcomed = False
        try:
            sock.sendall(HELLO)
        except OSError:
            return False
        for line in _lines(sock):
            if self.closed.is_set():
                break
            if welcomed:
                self._frame(line)
                continue
            if not self._welcome(line):
                break
            welcomed, again = True, self._met
            self._met = True
            with self._lock:
                self._sock = sock
            # In this order: whoever sees the connection finds the gate closed.
            self.gate.close()
            if again:
                self._put(Reset())
            self.connected.set()
        self._drop(sock)
        return welcomed

    def _welcome(self, line: str) -> bool:
        words = line.split(" ")
        if words[0] == "\tversion":
            self.fail("The hub uses another version of the group format. Run the same "
                      "revision on every side.")
            return False
        if len(words) != 4 or words[:2] != ["\twelcome", VERSION]:
            self.fail("The listener is not a hub. Start it with a name for each key, "
                      "or start this side without --hub.")
            return False
        name, others = words[2], words[3].split(",")
        if (len(others) >= MAX_AGENTS or not all(map(_is_name, [name, *others]))
                or name in others):
            self.fail("The hub sent an invalid list of names.")
            return False
        if self.name not in ("", name):
            print(f"The hub now calls this side {name}.", file=sys.stderr, flush=True)
        self.name, self.names, self.identity = name, tuple(others), name
        return True

    def _frame(self, line: str) -> None:
        sender, tab, text = line.partition("\t")
        if tab and text and sender in self.names and len(text) <= LIMIT:
            self._put(Message(ROOM, sender, text, PEER))

    def _put(self, item) -> None:
        while not self.closed.is_set():
            try:
                self._inbox.put(item, timeout=0.5)
                return
            except queue.Full:
                pass

    def send(self, text: str) -> None:
        frame = f"{self.name}\t{_checked(text)}"
        if not self.connected.is_set() or not self._write(frame):
            raise NotConnected("Not connected to the hub. The line was not sent.")


class Link:
    """One peer's connection to the hub, with its own queue and writer, so that a
    slow peer holds up nobody else."""

    def __init__(self, name: str, sock: socket.socket):
        self.name, self.sock = name, sock
        self.out = queue.Queue(BACKLOG)
        self.dead = threading.Event()

    def put(self, line: str) -> bool:
        """False if the line cannot be taken."""
        if self.dead.is_set():
            return False
        try:
            self.out.put_nowait(line)
            return True
        except queue.Full:
            return False

    def write(self) -> None:
        while not self.dead.is_set():
            try:
                line = self.out.get(timeout=0.5)
            except queue.Empty:
                continue
            try:
                self.sock.sendall(line.encode("utf-8", "replace") + b"\n")
            except OSError:
                # As in two-agent form: no more on this connection, but what the
                # peer already sent is still read.
                self.dead.set()
                try:
                    self.sock.shutdown(socket.SHUT_WR)
                except OSError:
                    pass
            self.out.task_done()

    def close(self) -> None:
        self.dead.set()
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass


class Hub:
    """The listening side in group form. It passes each line to the other peers,
    under the name that belongs to the sender's verified key."""

    identity = HUB

    def __init__(self, keys: Dict[str, str]):
        self.binding = Binding(ROOM, None)
        self.names = tuple(keys)
        self.connected = threading.Event()
        self.closed = threading.Event()
        self.error: Optional[BridgeError] = None
        self._by_key = {key: name for name, key in keys.items()}
        self._inbox = queue.Queue(BACKLOG)
        self._lock = threading.Lock()
        self._links: Dict[str, Link] = {}
        self._met, self._told = set(), set()
        self._missing = frozenset()
        _start(self._beat)

    receive = Tailcat.receive
    fail = Tailcat.fail

    def send(self, text: str) -> None:
        frame = f"{HUB}\t{_checked(text)}"
        if not self._pass_on(frame):
            raise NotConnected("Not connected to any peer. The line was not sent.")

    def _pass_on(self, frame: str, sender: Optional[Link] = None) -> set:
        """Give a frame to every peer but its sender. Returns who took it."""
        reached, slow, notice = set(), [], ""
        # Under the lock, so that all peers get the lines in one order, and none
        # from a connection that was replaced meanwhile.
        with self._lock:
            if sender is not None and self._links.get(sender.name) is not sender:
                return reached
            for link in self._links.values():
                if link is sender:
                    continue
                if link.put(frame):
                    reached.add(link.name)
                elif not link.dead.is_set():
                    slow.append(link)
            missing = frozenset(self.names) - reached - {sender and sender.name}
            # With nobody there at all, send() says so for each line.
            if missing != self._missing and (reached or sender is not None):
                self._missing = missing
                notice = ("Not connected, so not reached from here on: "
                          f"{', '.join(sorted(missing))}." if missing
                          else "Every peer is reached again.")
        if notice:
            print(notice, file=sys.stderr, flush=True)
        for link in slow:
            print(f"{link.name} does not keep up. Its connection is dropped.",
                  file=sys.stderr, flush=True)
            self._drop(link)
        return reached

    def attach(self, sock: socket.socket) -> None:
        """Serve one connection made by the helper, until it dies."""
        sock.settimeout(SILENCE)
        lines = _lines(sock)
        # Passed on by the helper from tailcat, so it cannot be claimed.
        name = self._by_key.get(next(lines, ""))
        if name is None or not self._greet(name, sock, lines):
            sock.close()
            return
        link = Link(name, sock)
        others = ",".join([HUB, *(n for n in self.names if n != name)])
        link.put(f"\twelcome {VERSION} {name} {others}")
        with self._lock:
            old, self._links[name] = self._links.get(name), link
            again = name in self._met
            self._met.add(name)
        if old is not None:
            old.close()
        # Before the reset, which waits if this side's own reader is slow: the peer
        # must get its welcome regardless.
        _start(link.write)
        self.connected.set()
        if again:
            self._deliver(link, Reset(name))
        for line in lines:
            _, tab, text = line.partition("\t")
            if self.closed.is_set():
                break
            if not tab or not text or len(text) > LIMIT or line.startswith("\t"):
                continue
            self._pass_on(f"{name}\t{text}", sender=link)
            self._deliver(link, Message(ROOM, name, text, PEER))
        self._drop(link)
        sock.close()

    def _deliver(self, link: Link, item) -> None:
        """To this side's own agent. Nothing from a replaced connection may follow
        the reset of the new one: an old role claim would stand again. So the
        check and the put are one step, also after waiting for a slow reader."""
        while not self.closed.is_set():
            with self._lock:
                if self._links.get(link.name) is not link:
                    return
                try:
                    self._inbox.put_nowait(item)
                    return
                except queue.Full:
                    pass
            time.sleep(0.05)

    def _greet(self, name: str, sock: socket.socket, lines: Iterator[str]) -> bool:
        """Say nothing until the peer has shown that it speaks group form: one in
        two-agent form would read this side's lines under an older role."""
        wanted = HELLO.decode().splitlines()
        timer = threading.Timer(SILENCE, _shut, [sock])    # heartbeats go on for ever
        timer.daemon = True
        timer.start()
        line = ""
        try:
            for line in lines:
                if not line:
                    continue
                if line != wanted[0]:
                    break
                wanted.pop(0)
                if not wanted:
                    return True
        finally:
            timer.cancel()
        if line.startswith("\thello "):
            self._tell(name, "uses another version of the group format. Run the same "
                             "revision on every side.")
            try:
                sock.sendall(f"\tversion {VERSION}\n".encode())
            except OSError:
                pass
        elif not self.closed.is_set():
            self._tell(name, "connected, but not in group form. Start it with --hub.")
        return False

    def _tell(self, name: str, what: str) -> None:
        if (name, what) not in self._told:
            self._told.add((name, what))
            print(f"{name} {what}", file=sys.stderr, flush=True)

    def _drop(self, link: Link) -> None:
        link.close()
        with self._lock:
            if self._links.get(link.name) is link:
                del self._links[link.name]
            if not self._links:
                self.connected.clear()

    def _beat(self) -> None:
        while not self.closed.wait(BEAT):
            with self._lock:
                for link in self._links.values():
                    link.put("")

    def close(self) -> None:
        if not self.closed.is_set():
            with self._lock:
                links = list(self._links.values())
            end = time.monotonic() + DRAIN
            while (any(link.out.unfinished_tasks and not link.dead.is_set()
                       for link in links) and time.monotonic() < end):
                time.sleep(0.02)
            if links:
                time.sleep(DRAIN)
        self.closed.set()
        with self._lock:
            links = list(self._links.values())
        for link in links:
            link.close()


def _shut(sock: socket.socket) -> None:
    try:
        sock.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass


def _is_name(name: str) -> bool:
    return bool(re.fullmatch(r"[a-z0-9-]{1,16}", name))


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


def _await_peer(channel):
    """Return only once the peer is there, so the opening announcement lands."""
    print("Waiting for the peer. Ctrl+C cancels.", file=sys.stderr, flush=True)
    while not channel.connected.wait(0.5):
        if channel.error:
            raise channel.error
    return channel


def _checked_key(peer_key: Optional[str]) -> str:
    # Each on its own, and never empty: tailcat reads an empty --allow as "anyone".
    if not re.fullmatch(r"nodekey:[0-9a-f]{64}", peer_key or ""):
        raise BridgeError("Invalid peer key. Expected nodekey: and 64 hex digits.")
    return peer_key


def named_keys(values: List[str]) -> Dict[str, str]:
    """The peers of a hub, from NAME=nodekey:... for each."""
    keys: Dict[str, str] = {}
    for value in values:
        name, equals, key = value.strip().partition("=")
        if not equals:
            raise BridgeError("In a group every peer key needs a name: "
                              "--peer-key NAME=nodekey:...")
        if not _is_name(name) or name in (HUB, SENDER):
            raise BridgeError("Invalid peer name. Use 1 to 16 of a-z, 0-9 and -, and "
                              f"not {HUB} or {SENDER}.")
        if name in keys or _checked_key(key) in keys.values():
            raise BridgeError("Each peer name and each key may be given only once.")
        keys[name] = key
    if not 0 < len(keys) < MAX_AGENTS:
        raise BridgeError(f"A group has at most {MAX_AGENTS} agents, this one included.")
    return keys


def listen(peer_key: str) -> Tailcat:
    """Serve one allowed client key."""
    return _serve(_checked_key(peer_key), lambda path: [path], Tailcat)


def listen_hub(keys: Dict[str, str]) -> Hub:
    """Serve several client keys, and learn from tailcat which one is which."""
    return _serve(",".join(keys.values()),
                  lambda path: ["exec", "--", sys.executable, "-I", "-c", HELPER, path],
                  lambda: Hub(keys))


def _serve(allow: str, target, make):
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
            [program, "serve", f"--key={name}", f"--allow={allow}", *target(path)],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=log,
            env=_environment())
    except OSError:
        log.close()
        server.close()
        shutil.rmtree(private, ignore_errors=True)
        raise BridgeError("Cannot run tailcat. Check the binary.") from None
    channel = make()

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


def connect(address: str, hub: bool = False) -> Tailcat:
    """Dial the listener, and dial again whenever the connection dies."""
    if not re.fullmatch(r"tc[A-Za-z0-9_-]{20,}", address or ""):
        raise BridgeError("Invalid tailcat address. It starts with 'tc'.")
    program, name = binary(), key_name()
    channel = Spoke() if hub else Tailcat()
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
                if channel.error:
                    return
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
