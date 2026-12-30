"""Transport-independent, display-only chat contract."""
from dataclasses import dataclass
from typing import Iterator, Protocol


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


def safe(text: str) -> str:
    """Keep terminal controls and embedded line breaks out of output."""
    return "".join(c if c.isprintable() else ascii(c)[1:-1] for c in text)


def incoming(channel: Channel) -> Iterator[str]:
    for message in channel.receive():
        if channel.binding.accepts(message):
            yield safe(f"[{message.sender}] {message.text}")
