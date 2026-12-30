"""Interactive channel selection and terminal lifecycle."""
import argparse
import os
import sys
import threading
import warnings
from getpass import GetPassWarning

from . import telegram
from .core import ROLES, Channel, ChatError, Session, incoming, safe

# Guided, prompts for what is missing; and direct, prompting for nothing.
CHANNELS = {"telegram": telegram.setup}
DIRECT = {"telegram": telegram.connect}

# The token is read from the environment only: a command-line flag would show
# up in `ps` for every user on the machine.
TOKEN = "AGENT_BRIDGE_TOKEN"


def listen(channel: Channel, stopped: threading.Event,
           session: Session = None) -> None:
    try:
        for line in incoming(channel, session):
            print(line, flush=True)
    except ChatError as error:
        print(error, file=sys.stderr)
    except Exception as error:
        # The type only: a message could carry the token-bearing URL.
        print(f"Unexpected receive failure ({type(error).__name__}).",
              file=sys.stderr)
    finally:
        stopped.set()
        print("Listener stopped. Press Enter to exit.", file=sys.stderr)


def run(channel: Channel, session: Session = None, notes=None) -> int:
    """`notes` takes the conversational output. Unattended callers point it at
    stderr so stdout carries nothing but received lines."""
    notes = sys.stdout if notes is None else notes
    stopped = threading.Event()
    threading.Thread(target=listen, args=(channel, stopped, session),
                     daemon=True).start()
    if session is not None:
        print(session.summary(), file=notes, flush=True)
        if session.announcement() is not None:
            try:
                channel.send(session.announcement())
            except ChatError as error:
                print(error, file=sys.stderr)
    print("Paired. Send a test line each way. /quit exits. Messages are display-only.",
          file=notes, flush=True)
    while not stopped.is_set():
        line = input()
        if stopped.is_set():
            break
        if line == "/quit":
            return 0
        if line.strip():
            try:
                channel.send(line)
            except ChatError as error:
                print(error, file=sys.stderr)
    return 1


def main() -> int:
    # python3 -c leaves argv[0] as "-c", so the launcher names itself instead.
    prog = safe(os.environ.get("AGENT_BRIDGE_PROG") or "chat.sh")[:32]
    parser = argparse.ArgumentParser(prog=prog, description="Guided peer chat")
    parser.add_argument("--channel", choices=sorted(CHANNELS), default="telegram")
    parser.add_argument("--role", choices=sorted(ROLES),
                        default=os.environ.get("AGENT_BRIDGE_ROLE") or None,
                        help="declare this side master or worker; "
                             "labels incoming text, never executes it")
    parser.add_argument("--room-id", default=os.environ.get("AGENT_BRIDGE_ROOM_ID"),
                        help="numeric chat id; with --peer-id and a token in "
                             f"${TOKEN} the session needs no terminal")
    parser.add_argument("--peer-id", default=os.environ.get("AGENT_BRIDGE_PEER_ID"),
                        help="the peer bot's numeric id")
    parser.add_argument("--peer", dest="peer_name",
                        help="the peer bot's username; the positional form is "
                             "for the guided wizard, where it follows the title")
    parser.add_argument("room", nargs="?")
    parser.add_argument("peer", nargs="?")
    args = parser.parse_args()
    # A named --peer wins, then the positional, then the environment. Without
    # the named form, `--room-id X --peer-id Y RemoteBot` would read RemoteBot
    # as the group title and leave the peer unset.
    peer = args.peer_name or args.peer or os.environ.get("AGENT_BRIDGE_PEER")
    room = args.room or os.environ.get("AGENT_BRIDGE_ROOM")
    token = os.environ.get(TOKEN)
    # The peer's numeric id is the anchor; the group id and the peer's username
    # are derived from its first message when they are not supplied.
    unattended = bool(token and args.peer_id)
    if not unattended and not sys.stdin.isatty():
        parser.error(
            "Use an interactive terminal, or run without one by setting "
            f"${TOKEN} and passing --peer-id (optionally --room-id and --peer).")
    warnings.simplefilter("error", GetPassWarning)
    try:
        session = Session(args.role)
        if unattended:
            channel = DIRECT[args.channel](args.room_id, peer,
                                           args.peer_id, token, room)
            return run(channel, session, notes=sys.stderr)
        return run(CHANNELS[args.channel](room, peer, token), session)
    except (KeyboardInterrupt, EOFError):
        return 0
    except ChatError as error:
        print(error, file=sys.stderr)
    except Exception as error:
        print(f"Unexpected failure ({type(error).__name__}). This may be a bug.",
              file=sys.stderr)
    return 1
