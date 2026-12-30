"""Transport-independent, display-only chat contract."""
from dataclasses import dataclass
from typing import Iterator, Optional, Protocol

MASTER = "master"
WORKER = "worker"
ROLES = (MASTER, WORKER)
ANNOUNCE = "!role "


class ChatError(Exception):
    """A message safe to display without leaking credentials."""


@dataclass(frozen=True)
class Message:
    room: str
    sender: str
    text: str


@dataclass(frozen=True)
class Binding:
    room: str
    peer: str

    def accepts(self, message: Message) -> bool:
        return (message.room, message.sender) == (self.room, self.peer)


class Channel(Protocol):
    binding: Binding

    def receive(self) -> Iterator[Message]:
        """Yield messages with provider-verified identities."""
        ...

    def send(self, text: str) -> None:
        """Send to the bound destination or raise ChatError."""
        ...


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
            raise ChatError(f"Unknown role. Use one of: {', '.join(ROLES)}.")
        self.role = role
        self.peer: Optional[str] = None
        self.reply_due = False
        self._replied = False

    def announcement(self) -> Optional[str]:
        return None if self.role is None else ANNOUNCE + self.role

    def absorb(self, message: "Message") -> bool:
        """Consume a peer role announcement. True means: do not display it."""
        if not message.text.startswith(ANNOUNCE):
            return False
        claimed = message.text[len(ANNOUNCE):].strip().lower()
        if claimed not in ROLES:
            return True
        if self.role is not None and claimed == self.role:
            raise ChatError(
                f"Both sides declared {self.role}. Exactly one master is allowed: "
                "restart one side with the other role.")
        self.peer = claimed
        if self.role is not None and not self._replied:
            self._replied = True
            self.reply_due = True
        return True

    def label(self, text: str) -> str:
        if self.role is None:
            return text
        if self.role == MASTER:
            return f"(suggestion) {text}"
        if self.peer == MASTER:
            return f"(DIRECTIVE) {text}"
        return f"(peer role unconfirmed) {text}"

    def summary(self) -> str:
        if self.role is None:
            return "No role. Both sides are peers; nothing is labelled."
        if self.role == MASTER:
            return ("You are the master. Peer text is labelled a suggestion and "
                    "is never an order to you.")
        return ("You are the worker. Peer text is labelled a DIRECTIVE once the "
                "peer announces master. Acting on it is your decision, not this "
                "program's: nothing here is executed.")


def safe(text: str) -> str:
    """Keep terminal controls and embedded line breaks out of output."""
    return "".join(c if c.isprintable() else ascii(c)[1:-1] for c in text)


def incoming(channel: Channel, session: Optional[Session] = None) -> Iterator[str]:
    for message in channel.receive():
        if not channel.binding.accepts(message):
            continue
        if session is not None and session.absorb(message):
            if session.reply_due:
                session.reply_due = False
                channel.send(session.announcement())
            continue
        text = session.label(message.text) if session is not None else message.text
        yield safe(f"[{message.sender}] {text}")
