"""Transport-independent, display-only chat contract."""
import sys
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

# Who sent a message, decided by the adapter from provider-verified identity.
PEER = "peer"      # the one bot this side is bound to
HUMAN = "human"    # any human member of the room


class ChatError(Exception):
    """A message safe to display without leaking credentials."""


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

    def announcement(self, ack: bool = False) -> Optional[str]:
        if self.role is None:
            return None
        return ANNOUNCE + self.role + (ACK if ack else "")

    def absorb(self, message: "Message") -> bool:
        """Consume a peer role announcement. True means: do not display it."""
        if not message.text.startswith(ANNOUNCE):
            return False
        words = message.text[len(ANNOUNCE):].lower().split()
        answered = len(words) == 2 and words[1] == ACK.strip()
        if not words or (len(words) > 1 and not answered):
            return True
        claimed = words[0]
        if claimed not in ROLES:
            return True
        if claimed == MASTER and self.role == MASTER:
            raise ChatError(
                "Both sides declared master. Exactly one master is allowed: "
                "restart one side as worker.")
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
                try:
                    channel.send(session.announcement(ack=True))
                except ChatError as error:
                    # The peer announces again when it returns; keep listening.
                    print(error, file=sys.stderr)
            continue
        text = (session.label(message.text, message.kind)
                if session is not None else message.text)
        yield safe(f"[{message.sender}] {text}")
