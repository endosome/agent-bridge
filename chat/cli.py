"""Interactive channel selection and terminal lifecycle."""
import argparse
import os
import sys
import threading
import warnings
from getpass import GetPassWarning

from . import telegram
from .core import ROLES, Channel, ChatError, Session, incoming, safe

CHANNELS = {"telegram": telegram.setup}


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


def run(channel: Channel, session: Session = None) -> int:
    stopped = threading.Event()
    threading.Thread(target=listen, args=(channel, stopped, session),
                     daemon=True).start()
    if session is not None:
        print(session.summary())
        if session.announcement() is not None:
            try:
                channel.send(session.announcement())
            except ChatError as error:
                print(error, file=sys.stderr)
    print("Paired. Send a test line each way. /quit exits. Messages are display-only.")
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
    parser.add_argument("--role", choices=sorted(ROLES), default=None,
                        help="declare this side master or worker; "
                             "labels incoming text, never executes it")
    parser.add_argument("room", nargs="?")
    parser.add_argument("peer", nargs="?")
    args = parser.parse_args()
    if not sys.stdin.isatty():
        parser.error("Use an interactive terminal.")
    warnings.simplefilter("error", GetPassWarning)
    try:
        session = Session(args.role)
        return run(CHANNELS[args.channel](args.room, args.peer), session)
    except (KeyboardInterrupt, EOFError):
        return 0
    except ChatError as error:
        print(error, file=sys.stderr)
    except Exception:
        print("Setup failed. Check terminal, network and channel settings.", file=sys.stderr)
    return 1
