"""Telegram group pairing, polling and addressed bot messages."""
import re
import secrets
from dataclasses import dataclass
from getpass import getpass
from typing import Iterator, Optional

from .api import BotAPI
from .core import HUMAN, PEER, Binding, ChatError, Message, safe


def updates(api: BotAPI) -> Iterator[dict]:
    offset = 0
    while True:
        batch = api.call("getUpdates", offset=offset, timeout=25,
                         allowed_updates=["message"])
        for update in batch:
            offset = update["update_id"] + 1
            msg = update.get("message", {})
            if msg.get("chat", {}).get("type") not in ("group", "supergroup"):
                continue
            if "text" in msg and "sender_chat" not in msg and "from" in msg:
                yield msg


def pair(stream: Iterator[dict], title: str, name: str) -> str:
    nonce = secrets.token_hex(8)
    print(f"Add your bot at https://t.me/{name}?startgroup={nonce}")
    print("In the selected group, send this from your personal account if needed:")
    print(f"/pair@{name} {nonce}")
    print("Waiting for the matching group. Ctrl+C cancels.")
    pattern = re.compile(r"/(?:start|pair)@" + re.escape(name) + " " + nonce, re.I)
    for msg in stream:
        if msg["from"].get("is_bot") is not False or not pattern.fullmatch(msg["text"]):
            continue
        room = msg["chat"]
        if room.get("title") != title:
            print("Title mismatch. Check spelling and restart if needed.")
            continue
        print(f"Check your pairing message in {safe(title)} (ID {room['id']}).")
        if input("Type the displayed group ID to confirm: ").strip() != str(room["id"]):
            raise ChatError("Pairing cancelled.")
        return str(room["id"])
    raise ChatError("Pairing ended before confirmation.")


@dataclass
class Telegram:
    api: BotAPI
    binding: Binding
    stream: Iterator[dict]
    username: str
    peer: str

    def receive(self) -> Iterator[Message]:
        prefix = f"/msg@{self.username} "
        for msg in self.stream:
            sender = msg["from"]
            room, text = str(msg["chat"]["id"]), msg["text"]
            addressed = text[:len(prefix)].lower() == prefix.lower()
            body = text[len(prefix):] if addressed else text
            if sender.get("is_bot") is True:
                # Exactly one peer bot, and it must address this bot explicitly.
                if sender.get("username", "").lower() != self.peer.lower():
                    continue
                if not addressed:
                    continue
                yield Message(room, str(sender["id"]), body, PEER)
            elif sender.get("is_bot") is False:
                # Human members are read whether or not they address this bot.
                # Telegram only delivers their plain text when group privacy is
                # off or the bot is an admin; see the README.
                yield Message(room, str(sender["id"]), body, HUMAN)

    def send(self, text: str) -> None:
        body = f"/msg@{self.peer} {text}"
        if len(body) > 4096:
            raise ChatError("Message exceeds the Telegram limit including the address.")
        self.api.call("sendMessage", chat_id=int(self.binding.room), text=body,
                      link_preview_options={"is_disabled": True})


def verified(api: BotAPI) -> dict:
    """Confirm the token and refuse a bot that a webhook is already draining."""
    me = api.call("getMe")
    if api.call("getWebhookInfo").get("url"):
        raise ChatError("Webhook active. Use a dedicated bot. No webhook changed.")
    return me


def checked_name(me: dict, peer: str) -> str:
    peer = peer.strip().lstrip("@")
    if (not re.fullmatch(r"[A-Za-z0-9_]{5,32}", peer)
            or peer.lower() == me["username"].lower()):
        raise ChatError("Invalid or local bot username.")
    return peer


def checked_id(me: dict, peer_id: str) -> str:
    peer_id = peer_id.strip()
    if not re.fullmatch(r"[1-9][0-9]{0,19}", peer_id) or peer_id == str(me["id"]):
        raise ChatError("Invalid or local bot ID.")
    return peer_id


def connect(room_id: str, peer: str, peer_id: str, token: str) -> Telegram:
    """Bind without prompting. Every value is supplied by the caller, so there
    is no pairing step and no terminal is required."""
    room_id = (room_id or "").strip()
    if not re.fullmatch(r"-?[1-9][0-9]{0,19}", room_id):
        raise ChatError("Invalid group ID. Use the numeric chat id, e.g. -1001234567890.")
    api = BotAPI(token)
    me = verified(api)
    peer = checked_name(me, peer or "")
    peer_id = checked_id(me, peer_id or "")
    return Telegram(api, Binding(room_id, peer_id), updates(api), me["username"], peer)


def setup(title: Optional[str], peer: Optional[str],
          token: Optional[str] = None) -> Telegram:
    print("1. Each person opens https://t.me/BotFather and creates a dedicated bot (/newbot).")
    print("2. Enable Bot-to-Bot Communication Mode for both bots in @BotFather.")
    print("3. Create one private group with both people. Each person adds their own bot.")
    print("Keep tokens private. Group members can read all messages. Never send secrets.")
    title = title or input("Exact group title: ").strip()
    if not title:
        raise ChatError("Group title required.")
    api = BotAPI(token or getpass("Your bot token (hidden): ").strip())
    me = verified(api)
    name = me["username"]
    print(f"Authenticated as @{name}, ID {me['id']}. Share only these two values directly.")
    stream = updates(api)
    room = pair(stream, title, name)
    # Validate the username before asking for the ID, as the prompts imply.
    peer = checked_name(me, peer or input("Colleague's bot username: "))
    peer_id = checked_id(me, input("Colleague's bot ID (verify directly with them): "))
    return Telegram(api, Binding(room, peer_id), stream, name, peer)
