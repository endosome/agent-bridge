"""Telegram group pairing, polling and addressed bot messages."""
import re
import secrets
import sys
import time
from dataclasses import dataclass
from getpass import getpass
from itertools import chain
from typing import Iterator, Optional, Tuple

from .api import BotAPI
from .core import (ACK, ANNOUNCE, HUMAN, PEER, Binding, BridgeError, Message, RateLimited,
                   TransientError, safe)


# Telegram's own clock is used for staleness. The margin lets a side that is
# waiting to learn the group hear a peer that announced just before it started;
# a side that already knows its group needs only enough for rounding.
SKEW = 60
PINNED_SKEW = 5
MAX_BACKOFF = 30
RESENDS = 3          # after a 429, which means the message was not accepted
MAX_WAIT = 60        # longer than this and the line is reported instead


def clock_offset(api: BotAPI) -> float:
    ahead = getattr(api, "clock_offset", 0.0)
    return ahead if isinstance(ahead, float) else 0.0


def updates(api: BotAPI, started: Optional[int] = None,
            margin: int = SKEW) -> Iterator[dict]:
    """Group text messages, oldest first.

    Polling starts at offset 0 and Telegram keeps updates for 24 hours, so a
    restarted side would otherwise replay a day of queued traffic and print
    yesterday's orders as if they had just arrived. Anything older than this
    process, less the margin, is dropped; an undated message is too, since its
    age cannot be checked.

    A failure that may pass is retried here, so the offset survives it. A
    message that may have arrived is never re-sent: that could repeat an order.
    """
    born = time.time() if started is None else started
    floor, offset, delay = None, 0, 0
    while True:
        try:
            batch = api.call("getUpdates", offset=offset, timeout=25,
                             allowed_updates=["message"])
        except TransientError as error:
            delay = min(delay * 2 or 1, MAX_BACKOFF)
            print(f"{error} Retrying.", file=sys.stderr, flush=True)
            time.sleep(max(delay, error.retry_after))
            continue
        delay = 0
        if floor is None:
            # Telegram dates messages by its clock, which may not be ours.
            floor = int(born + clock_offset(api)) - margin
        stale = 0
        for update in batch:
            offset = update["update_id"] + 1
            msg = update.get("message", {})
            if msg.get("chat", {}).get("type") not in ("group", "supergroup"):
                continue
            if int(msg.get("date") or 0) < floor:
                stale += 1
                continue
            if "migrate_to_chat_id" in msg:
                # No text and maybe no usable sender, but receive() must see it.
                yield {**msg, "text": "", "from": msg.get("from", {})}
            elif "text" in msg and "sender_chat" not in msg and "from" in msg:
                yield msg
        if stale:
            print(f"Skipped {stale} group message(s) sent before this side "
                  "started.", file=sys.stderr, flush=True)


def pair(stream: Iterator[dict], title: str, name: str) -> str:
    nonce = secrets.token_hex(8)
    print(f"Add your bot at https://t.me/{safe(name)}?startgroup={nonce}")
    print("In the selected group, send this from your personal account if needed:")
    print(f"/pair@{safe(name)} {nonce}")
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
            raise BridgeError("Pairing cancelled.")
        return str(room["id"])
    raise BridgeError("Pairing ended before confirmation.")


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
            if "migrate_to_chat_id" in msg and room == self.binding.room:
                raise BridgeError(
                    "The group became a supergroup and has a new id: "
                    f"{int(msg['migrate_to_chat_id'])}. Restart with "
                    "--room-id set to it, on both sides.")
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
            raise BridgeError("Message exceeds the Telegram limit including the address.")
        # An answer to the peer's role is sent by the listener, which must not
        # sit waiting here; the peer announces again in any case.
        answer = text.startswith(ANNOUNCE) and text.endswith(ACK)
        resends = 0 if answer else RESENDS
        for attempt in range(resends + 1):
            try:
                self.api.call("sendMessage", chat_id=int(self.binding.room),
                              text=body, link_preview_options={"is_disabled": True})
                return
            except RateLimited as error:
                pause = error.retry_after or 1
                if attempt == resends or pause > MAX_WAIT:
                    raise
                print(f"{error} Sending again in {pause:g}s.",
                      file=sys.stderr, flush=True)
                time.sleep(pause)


def verified(api: BotAPI) -> dict:
    """Confirm the token and refuse a bot that a webhook is already draining."""
    me = api.call("getMe")
    if api.call("getWebhookInfo").get("url"):
        raise BridgeError("Webhook active. Use a dedicated bot. No webhook changed.")
    return me


def checked_name(me: dict, peer: str) -> str:
    peer = peer.strip().lstrip("@")
    if (not re.fullmatch(r"[A-Za-z0-9_]{5,32}", peer)
            or peer.lower() == me["username"].lower()):
        raise BridgeError("Invalid or local bot username.")
    return peer


def checked_id(me: dict, peer_id: str) -> str:
    peer_id = peer_id.strip()
    if not re.fullmatch(r"[1-9][0-9]{0,19}", peer_id) or peer_id == str(me["id"]):
        raise BridgeError("Invalid or local bot ID.")
    return peer_id


def adopt(stream: Iterator[dict], peer_id: str, username: str,
          room_id: Optional[str] = None, title: Optional[str] = None,
          started: Optional[int] = None) -> Tuple[str, str, dict]:
    """Learn the room and the peer's username from the peer bot's own message.

    Only fields Telegram sets are trusted: from.id, from.is_bot, chat.id,
    chat.title and date. Nothing is taken from message text, and a human can
    never choose the room: anyone able to add a bot to a same-titled group
    could otherwise capture the session.
    """
    prefix = f"/msg@{username} "
    floor = (int(time.time()) if started is None else started) - SKEW
    for msg in stream:
        sender = msg["from"]
        if sender.get("is_bot") is not True:
            continue
        if str(sender.get("id")) != peer_id:
            continue
        if int(msg.get("date") or 0) < floor:
            continue                    # queued from an earlier session
        if msg["text"][:len(prefix)].lower() != prefix.lower():
            continue                    # must address this bot
        room = msg.get("chat", {})
        if room_id is not None and str(room.get("id")) != room_id:
            continue
        if title and room.get("title") != title:
            raise BridgeError(
                "The peer bot spoke in a group with a different title. "
                "Check the title, or pass --room-id to pin the group.")
        return str(room["id"]), sender.get("username") or "", msg
    raise BridgeError("Stopped before the peer bot sent anything.")


def connect(room_id: Optional[str], peer: Optional[str], peer_id: str,
            token: str, title: Optional[str] = None) -> Telegram:
    """Bind without prompting and without a pairing step.

    The peer's numeric id and the token are required: the id is the anchor the
    rest is derived from. The group id and the peer's username may be omitted,
    and are then read from the first message that bot addresses to this one.
    """
    api = BotAPI(token)
    me = verified(api)
    peer_id = checked_id(me, peer_id or "")
    room_id = (room_id or "").strip() or None
    if room_id is not None and not re.fullmatch(r"-?[1-9][0-9]{0,19}", room_id):
        raise BridgeError("Invalid group ID. Use the numeric chat id, e.g. -1001234567890.")
    pinned = room_id is not None and bool(peer)
    stream = updates(api, margin=PINNED_SKEW if pinned else SKEW)
    if room_id is None or not peer:
        wanted = "the group id" if room_id is None else ""
        wanted = " and ".join(filter(None, [wanted, "" if peer else "its username"]))
        print(f"Waiting for bot {peer_id} to send the first "
              f"/msg@{safe(me['username'])} line, to learn {wanted}. Ctrl+C cancels.",
              file=sys.stderr, flush=True)
        found_room, found_name, first = adopt(
            stream, peer_id, me["username"], room_id, title,
            started=int(time.time() + clock_offset(api)))
        room_id = room_id or found_room
        peer = peer or found_name
        # Hand the binding message back, or the peer's first line is lost.
        stream = chain([first], stream)
        print(f"Bound to group {room_id} and @{peer} (bot {peer_id}). "
              f"Pin them with --room-id and --peer.", file=sys.stderr, flush=True)
    peer = checked_name(me, peer)
    return Telegram(api, Binding(room_id, peer_id), stream, me["username"], peer)


def setup(title: Optional[str], peer: Optional[str],
          token: Optional[str] = None) -> Telegram:
    print("1. Each person opens https://t.me/BotFather and creates a dedicated bot (/newbot).")
    print("2. Enable Bot-to-Bot Communication Mode for both bots in @BotFather.")
    print("3. Create one private group with both people. Each person adds their own bot.")
    print("Keep tokens private. Group members can read all messages. Never send secrets.")
    title = title or input("Exact group title: ").strip()
    if not title:
        raise BridgeError("Group title required.")
    api = BotAPI(token or getpass("Your bot token (hidden): ").strip())
    me = verified(api)
    name = me["username"]
    print(f"Authenticated as @{safe(name)}, ID {me['id']}. Share only these two values directly.")
    stream = updates(api)
    room = pair(stream, title, name)
    # Validate the username before asking for the ID, as the prompts imply.
    peer = checked_name(me, peer or input("Colleague's bot username: "))
    peer_id = checked_id(me, input("Colleague's bot ID (verify directly with them): "))
    return Telegram(api, Binding(room, peer_id), stream, name, peer)
