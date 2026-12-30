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
    except Exception:
        print("Unexpected receive failure.", file=sys.stderr)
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
    parser.add_argument("room", nargs="?", default=os.environ.get("AGENT_BRIDGE_ROOM"))
    parser.add_argument("peer", nargs="?", default=os.environ.get("AGENT_BRIDGE_PEER"))
    args = parser.parse_args()
    token = os.environ.get(TOKEN)
    unattended = bool(token and args.room_id and args.peer_id and args.peer)
    if not unattended and not sys.stdin.isatty():
        parser.error(
            "Use an interactive terminal, or supply every value to run without "
            f"one: ${TOKEN}, --room-id, peer username and --peer-id.")
    warnings.simplefilter("error", GetPassWarning)
    try:
        session = Session(args.role)
        if unattended:
            channel = DIRECT[args.channel](args.room_id, args.peer,
                                           args.peer_id, token)
            return run(channel, session, notes=sys.stderr)
        return run(CHANNELS[args.channel](args.room, args.peer, token), session)
    except (KeyboardInterrupt, EOFError):
        return 0
    except ChatError as error:
        print(error, file=sys.stderr)
    except Exception:
        print("Setup failed. Check terminal, network and channel settings.", file=sys.stderr)
    return 1
