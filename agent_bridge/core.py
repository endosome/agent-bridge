"""Transport-independent, display-only chat contract."""
import sys
import threading
import time
from collections import deque
from dataclasses import dataclass
from typing import Iterator, Optional, Protocol

MASTER = "master"
WORKER = "worker"
ROLES = (MASTER, WORKER)
ANNOUNCE = "!role "
# A reply carries this suffix, so a reply is never itself replied to and the
# exchange cannot loop. Only replies are suppressed: a fresh announcement is
# always answered, or a side that restarts would never learn the peer's role.
ACK = " ack"
NO_ROLE = "none"     # announced by a side started without --role

# Loop protection, as Telegram asks of bots that talk to bots. The role answer
# is the only thing sent without being typed; typed lines are limited too,
# because two agents answering each other never stop by themselves.
ACKS_PER_MINUTE = 5
SENDS_PER_MINUTE = 20      # Telegram's own limit for one bot in one group

# Who sent a message, decided by the adapter from provider-verified identity.
PEER = "peer"      # the one bot this side is bound to
HUMAN = "human"    # any human member of the room


def is_protocol_like(text: str) -> bool:
    """Could a transport deliver this as a role frame? Transports trim and
    replace invisible characters, so judge only what survives that."""
    visible = "".join(c for c in text if c.isprintable())
    return visible.lstrip().lower().startswith(ANNOUNCE.strip())


class BridgeError(Exception):
    """A message safe to display without leaking credentials."""


class TransientError(BridgeError):
    """A failure that may well not happen again, so polling can retry it."""

    def __init__(self, text: str, retry_after: float = 0):
        super().__init__(text)
        self.retry_after = retry_after


class RateLimited(TransientError):
    """The provider refused the request outright, so repeating it is safe."""


@dataclass(frozen=True)
class Message:
    room: str
    sender: str
    text: str
    kind: str = PEER


@dataclass(frozen=True)
class Binding:
    room: str
    peer: str

    def accepts(self, message: Message) -> bool:
        """The room is the hard filter. Inside it, the bound peer bot and human
        members are both readable; any other bot is not."""
        if message.room != self.room:
            return False
        if message.kind == HUMAN:
            return True
        return message.kind == PEER and message.sender == self.peer


class Channel(Protocol):
    binding: Binding

    def receive(self) -> Iterator[Message]:
        """Yield messages with provider-verified identities."""
        ...

    def send(self, text: str) -> None:
        """Send to the bound destination or raise BridgeError."""
        ...


class RateLimit:
    """At most `count` events in any `window` seconds."""

    def __init__(self, count: int, window: float = 60.0):
        self.count, self.window = count, window
        self._times = deque()
        self._lock = threading.Lock()     # typed lines and answers, two threads

    def delay(self) -> float:
        """Seconds until another event fits."""
        with self._lock:
            return self._delay()

    def _delay(self) -> float:
        now = time.monotonic()
        while self._times and now - self._times[0] >= self.window:
            self._times.popleft()
        if len(self._times) < self.count:
            return 0.0
        return self.window - (now - self._times[0])

    def allow(self) -> bool:
        """Count an event if it fits now."""
        with self._lock:
            if self._delay():
                return False
            self._times.append(time.monotonic())
            return True

    def record(self) -> None:
        """Count an event that is happening whether it fits or not."""
        with self._lock:
            self._times.append(time.monotonic())

    def wait(self) -> None:
        """Sleep until an event fits, then count it."""
        while not self.allow():
            time.sleep(self.delay())


class Session:
    """The local role, and whatever role the peer has announced.

    The bridge only labels text; it never executes anything. An incoming line
    is labelled from the LOCAL role, never from the message, because the peer
    runs its own copy of this program and can put any label on its own text.
    So a master always reads peer text as a suggestion, and a worker reads it
    as a directive only once the peer has announced that it is the master.
    """

    def __init__(self, role: Optional[str] = None):
        if role is not None and role not in ROLES:
            raise BridgeError(f"Unknown role. Use one of: {', '.join(ROLES)}.")
        self.role = role
        self.peer: Optional[str] = None
        self.reply_due = False
        self.acks = RateLimit(ACKS_PER_MINUTE)
        self.warnings = RateLimit(ACKS_PER_MINUTE)
        self.sends: Optional[RateLimit] = None      # the limit on typed lines

    def announcement(self, ack: bool = False) -> str:
        # A side without a role says so too: otherwise a peer that restarts
        # without one would leave its old authority behind on the other side.
        return ANNOUNCE + (self.role or NO_ROLE) + (ACK if ack else "")

    def absorb(self, message: "Message") -> bool:
        """Consume a peer role announcement. True means: do not display it."""
        if not message.text.startswith(ANNOUNCE):
            return False
        word = message.text[len(ANNOUNCE):]
        answered = word.endswith(ACK)
        if answered:
            word = word[:-len(ACK)]
        # Only the exact frames are protocol. Anything else that happens to
        # start the same way is somebody's message and must be displayed.
        if word not in (*ROLES, NO_ROLE):
            return False
        claimed = word if word in ROLES else None
        if claimed == MASTER and self.role == MASTER:
            # Refused, not fatal: a peer must not be able to stop this side.
            if self.warnings.allow():     # a peer must not flood stderr
                print("Both sides declared master; neither can order the other. "
                      "Restart one side as worker.", file=sys.stderr, flush=True)
            claimed = None
        self.peer = claimed
        # Answer a fresh announcement every time, so a peer that restarts
        # relearns this side's role; never answer an answer.
        if self.role is not None and not answered:
            self.reply_due = True
        return True

    def label(self, text: str, kind: str = PEER) -> str:
        """Label from the LOCAL role and the sender's kind, never from the text.

        A human in the room is never a master: the room is not an authority, and
        anyone who can post there, or be added there, could otherwise issue
        orders to a worker.
        """
        if kind == HUMAN:
            return f"(group member) {text}"
        if self.role is None:
            # Labelled too, or the peer could begin a line with any label.
            return f"(peer) {text}"
        if self.role == MASTER:
            return f"(suggestion) {text}"
        if self.peer == MASTER:
            return f"(DIRECTIVE) {text}"
        return f"(peer role unconfirmed) {text}"

    def summary(self) -> str:
        if self.role is None:
            return "No role. Both sides are peers; peer text is labelled (peer)."
        if self.role == MASTER:
            return ("You are the master. Peer text is labelled a suggestion and "
                    "is never an order to you.")
        return ("You are the worker. Peer text is labelled a DIRECTIVE once the "
                "peer announces master. Group members are labelled (group "
                "member) and are never your master. Acting on anything is your "
                "decision, not this program's: nothing here is executed.")


def safe(text: str) -> str:
    """Keep terminal controls and embedded line breaks out of output."""
    return "".join(c if c.isprintable() else ascii(c)[1:-1] for c in text)


def incoming(channel: Channel, session: Optional[Session] = None) -> Iterator[str]:
    for message in channel.receive():
        if not channel.binding.accepts(message):
            continue
        # Only the bound peer bot can declare a role. From anyone else the
        # frame is ordinary text and is displayed as such.
        if (session is not None and message.kind == PEER
                and session.absorb(message)):
            if session.reply_due:
                session.reply_due = False
                if not session.acks.allow():
                    if session.warnings.allow():
                        print("Too many role announcements from the peer; not "
                              "answering them all.", file=sys.stderr, flush=True)
                    continue
                if session.sends is not None:
                    session.sends.record()      # it counts against Telegram too
                try:
                    channel.send(session.announcement(ack=True))
                except BridgeError as error:
                    # The peer announces again when it returns; keep listening.
                    print(error, file=sys.stderr)
            continue
        text = (session.label(message.text, message.kind)
                if session is not None else message.text)
        yield safe(f"[{message.sender}] {text}")
