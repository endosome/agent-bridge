"""Interactive channel selection and terminal lifecycle."""
import argparse
import os
import signal
import sys
import threading
import time
import warnings
from getpass import GetPassWarning

from . import alien, tailcat, telegram
from .core import (GROUP_RULES, ROLES, SENDS_PER_MINUTE, WORKER, Channel,
                   BridgeError, Gate, RateLimit, RoleSender, Session, incoming,
                   is_protocol_like, safe)

# Guided, prompts for what is missing; and direct, prompting for nothing.
CHANNELS = {"telegram": telegram.setup}
DIRECT = {"telegram": telegram.connect}

# The token is read from the environment only: a command-line flag would show
# up in `ps` for every user on the machine.
TOKEN = "AGENT_BRIDGE_TOKEN"
# The tailcat address holds a shared secret, so it is environment only too.
ADDRESS = "AGENT_BRIDGE_TAILCAT_ADDR"
ALIEN_SENDS_PER_MINUTE = 120     # a machine's own ring, and no provider
# Options of the alien channel only: (flag, takes a value).
ALIEN_OPTIONS = (("--name", True), ("--overhear", False), ("--read", True),
                 ("--speak", True), ("--dialect", True), ("--cargo-out", True),
                 ("--cargo-in", True), ("--room-name", True), ("--udp", True), ("--xdp", True),
                 ("--hub-key", True), ("--slang-file", True), ("--pin-core", True),
                 ("--no-stdin", False), ("--spin", False))
PRINT_GRACE = 5      # seconds an exit waits for a line still being written
ROLE_GRACE = 5       # seconds the listener waits for the opening announcement
GATE_WAIT = 60       # seconds a typed line waits for the role to be announced


def _emit(line: str) -> None:
    """Write a received line past sys.stdout's buffer. A listener blocked on a
    reader that has stopped must hold no lock of the stream: input() flushes
    stdout, so /quit would never be read, and shutdown would abort."""
    out = sys.stdout
    try:
        fd = out.fileno()
    except (AttributeError, OSError, ValueError):     # not backed by a file
        print(line, file=out, flush=True)
        return
    data = (line + "\n").encode(out.encoding or "utf-8", "backslashreplace")
    while data:
        data = data[os.write(fd, data):]


def listen(channel: Channel, stopped: threading.Event,
           session: Session = None, on_stop=None,
           printing: threading.Lock = None,
           finished: threading.Event = None) -> None:
    printing = printing or threading.Lock()
    try:
        for line in incoming(channel, session):
            with printing:
                if finished is None or not finished.is_set():
                    _emit(line)
    except BridgeError as error:
        print(error, file=sys.stderr)
    except Exception as error:
        # The type only: a message could carry the token-bearing URL.
        print(f"Unexpected receive failure ({type(error).__name__}).",
              file=sys.stderr)
    finally:
        stopped.set()
        print("Listener stopped.", file=sys.stderr, flush=True)
        if on_stop is not None:
            on_stop()


class _Opening:
    """Holds typed lines back, in group form, until the role is announced."""

    def __init__(self, gate: Gate, channel: Channel):
        self.gate = gate
        # Set while somebody is there; a channel that always is has none.
        self.connected = getattr(channel, "connected", None)
        self.gave_up = False

    def ready(self) -> bool:
        if self.gate.wait():
            self.gave_up = False
            return True
        end = time.monotonic() + (0 if self.gave_up else GATE_WAIT)
        while self.connected is None or self.connected.is_set():
            left = end - time.monotonic()
            if left <= 0:
                self.gave_up = True
                print("This side's role is not announced yet. The line was not "
                      "sent.", file=sys.stderr, flush=True)
                return False
            if self.gate.wait(min(left, 0.5)):
                return True
        print("Not connected. The line was not sent.", file=sys.stderr, flush=True)
        return False


class _ListenerStopped(Exception):
    pass


def _stop_reading(number, frame):
    raise _ListenerStopped


def run(channel: Channel, session: Session = None, notes=None,
        interrupt: bool = False, limit: RateLimit = None) -> int:
    """`notes` takes the conversational output. Unattended callers point it at
    stderr so stdout carries nothing but received lines.

    With `interrupt`, a listener that stops ends the program at once rather
    than when the next line is typed: a session fed by a fifo would otherwise
    sit deaf, and lose that line. Only the main thread may ask for it."""
    notes = sys.stdout if notes is None else notes
    stopped, finished = threading.Event(), threading.Event()
    printing = threading.Lock()
    wake = None
    if interrupt:
        # Not SIGINT: a background job of a script starts with it ignored.
        previous = signal.signal(signal.SIGUSR1, _stop_reading)
        main_thread = threading.get_ident()

        def wake():
            # Repeated, in case one lands just before input() starts to block.
            while not finished.is_set():
                signal.pthread_kill(main_thread, signal.SIGUSR1)
                finished.wait(0.5)

    def failed(error):
        print(error, file=sys.stderr, flush=True)
        stopped.set()
        if wake is not None:
            wake()

    status, held, sending, opening = 1, None, None, None
    try:
        if session is not None:
            session.sends = limit
            if limit is not None and not session.group:
                limit.record()          # the announcement
            print(session.summary(), file=notes, flush=True)
        if session is not None and session.group:
            identity = getattr(channel, "identity", None)
            if identity:
                print(f"You are {safe(identity)}.", file=sys.stderr)
            print(GROUP_RULES, file=sys.stderr, flush=True)
            # A channel that can lose its connection brings its own gate.
            gate = getattr(channel, "gate", None) or Gate()
            opening = _Opening(gate, channel)
            session.roles = RoleSender(channel, session, gate, failed)
            session.roles.start()
            session.roles.announce()
            gate.wait(ROLE_GRACE)
        elif session is not None:
            try:
                channel.send(session.announcement())
            except BridgeError as error:
                print(error, file=sys.stderr)
        # Only now: a listener that fails at once must not cut off the
        # opening announcement. Replies wait in the stream meanwhile.
        threading.Thread(target=listen, args=(channel, stopped, session, wake,
                                              printing, finished),
                         daemon=True).start()
        # In a group a test line would ask every agent to read it for nothing.
        test = ("No test line is needed." if session is not None and session.group
                else "Send a test line each way.")
        print(f"Paired. {test} /quit exits. Messages are display-only.",
              file=notes, flush=True)
        while not stopped.is_set():
            line = input().rstrip("\r")
            if stopped.is_set():
                break
            if line == "/quit":
                status = 0
                return status
            if is_protocol_like(line):
                # Or whatever writes our input could declare us the master.
                print("Lines starting with !role belong to the role protocol. "
                      "The line was not sent.", file=sys.stderr, flush=True)
            elif line.strip():
                held = line
                if opening is not None and not opening.ready():
                    held = None         # reported there
                    continue
                if limit is not None:
                    if limit.delay():
                        print(f"Sending is limited to {limit.count} lines a minute, "
                              "so that two agents cannot flood each other. Waiting.",
                              file=sys.stderr, flush=True)
                    limit.wait()
                    # That may have been long enough for a reconnect.
                    if opening is not None and not opening.ready():
                        held = None
                        continue
                held = None
                sending = line
                try:
                    channel.send(line)
                except BridgeError as error:
                    print(error, file=sys.stderr)
                sending = None
        return status
    except _ListenerStopped:
        return status
    except (EOFError, KeyboardInterrupt):
        status = 0
        raise
    finally:
        if held is not None:
            print(f"Not sent: {safe(held)[:200]} (nor any input after it).",
                  file=sys.stderr, flush=True)
        if sending is not None:       # stopped inside the send, or its retry
            print(f"May not have been sent: {safe(sending)[:200]}",
                  file=sys.stderr, flush=True)
        finished.set()
        if interrupt:
            # After a wake-up one more signal may be on its way, and the
            # default action would kill us during cleanup: keep ignoring it.
            signal.signal(signal.SIGUSR1,
                          signal.SIG_IGN if stopped.is_set()
                          else previous or signal.SIG_DFL)
        # Let a line being written finish; no other starts once `finished` is
        # set. Bounded, so that a reader that has stopped cannot keep us here.
        if printing.acquire(timeout=PRINT_GRACE):
            printing.release()


def _tolerate_bad_text() -> None:
    """One stray byte on stdin, or one emoji on a narrow locale, must not end
    the session."""
    for stream, errors in ((sys.stdin, "replace"),
                           (sys.stdout, "backslashreplace"),
                           (sys.stderr, "backslashreplace")):
        try:
            stream.reconfigure(errors=errors)
        except (AttributeError, ValueError, OSError):
            pass


def _offers_alien(argv) -> bool:
    """Whether to declare the alien channel's options: for that channel, and in the
    help. Declared for the others, they would make short forms of their options
    ambiguous, such as --s for --send-limit."""
    channel = None
    for word, after in zip(argv, [*argv[1:], None]):
        flag, equals, value = word.partition("=")
        if len(flag) > 3 and "--channel".startswith(flag):
            channel = value if equals else after
        elif word == "-h" or (len(flag) > 3 and "--help".startswith(flag)):
            return True
    return channel == "alien"


def _alien_options(parser) -> None:
    group = parser.add_argument_group(
        "alien channel", "a native channel for agents only; see the README")
    helps = {
        "--name": "this agent's name, with --connect on the hub's machine",
        "--overhear": "show lines addressed to others too",
        "--read": "phrases as sentences (long, the default) or as codes (short)",
        "--speak": "the dialect this side writes; code if not given",
        "--dialect": "hub: a phrasebook file of code<TAB>sentence lines; repeatable",
        "--cargo-out": "directory for files that may leave",
        "--cargo-in": "directory for files that arrive",
        "--room-name": "which hub on this machine; default if not given",
        "--udp": "hub: ADDRESS:PORT to listen on for other machines; connect: HOST:PORT. "
                 "Twice, on both sides: every packet takes two paths",
        "--xdp": "send and receive past the kernel on this network interface; needs "
                 "root or capabilities. The first --xdp is for the first --udp",
        "--hub-key": "connect from another machine: the hub's alien: public key",
        "--slang-file": "hub: where coined phrases are saved",
        "--pin-core": "keep the main thread on this core",
        "--no-stdin": "use the alien commands only; end with alien quit",
        "--spin": "never sleep: a processor core for the shortest wait",
    }
    for flag, value in ALIEN_OPTIONS:
        if flag in ("--dialect", "--udp", "--xdp"):
            group.add_argument(flag, action="append", help=helps[flag])
        elif value:
            group.add_argument(flag, help=helps[flag])
        else:
            group.add_argument(flag, action="store_true", default=None, help=helps[flag])


def _alien(parser, args) -> int:
    """Check the arguments, then become the native program."""
    if not (args.listen or args.connect):
        parser.error("--channel alien needs --listen (the hub) or --connect.")
    for name in ("hub", "group", "peer_id", "peer_name", "peer", "room", "room_id"):
        if getattr(args, name) not in (None, False):
            flag = {"peer_name": "--peer", "peer": "a peer name",
                    "room": "a room name"}.get(name, "--" + name.replace("_", "-"))
            parser.error(f"{flag} does not belong to --channel alien.")
    if args.master and args.role != WORKER:
        parser.error("--master needs --role worker.")
    master = args.master
    if args.role == WORKER:
        master = master or os.environ.get("AGENT_BRIDGE_MASTER") or None
    limit = args.send_limit
    forward = ["--listen" if args.listen else "--connect",
               f"--send-limit={limit}"]
    if args.role:
        forward.append(f"--role={args.role}")
    if master:
        forward.append(f"--master={master}")
    forward += [f"--peer-key={key}" for key in args.peer_key or []]
    for flag, takes_value in ALIEN_OPTIONS:
        value = getattr(args, flag[2:].replace("-", "_"))
        if value is None:
            continue
        if flag == "--room-name":
            flag = "--room"
        if not takes_value:
            forward.append(flag)
        else:
            forward += [f"{flag}={one}" for one in
                        (value if isinstance(value, list) else [value])]
    try:
        return alien.start(forward)
    except BridgeError as error:
        print(error, file=sys.stderr)
        return 1


def main() -> int:
    _tolerate_bad_text()
    # python3 -c leaves argv[0] as "-c", so the launcher names itself instead.
    prog = safe(os.environ.get("AGENT_BRIDGE_PROG") or "agent-bridge.sh")[:32]
    parser = argparse.ArgumentParser(prog=prog, description="Guided agent-bridge between two peers")
    parser.add_argument("--channel", choices=sorted([*CHANNELS, "alien", "tailcat"]),
                        default="telegram")
    side = parser.add_mutually_exclusive_group()
    side.add_argument("--listen", action="store_true",
                      help="tailcat: wait for the one client named by --peer-key; "
                           "alien: be the hub")
    side.add_argument("--connect", action="store_true",
                      help=f"tailcat: dial the address in ${ADDRESS}; "
                           "alien: join the hub")
    parser.add_argument("--peer-key", action="append",
                        help="tailcat: the connecting side's public nodekey. For a "
                             "group, repeat it as NAME=nodekey:...; this side is "
                             "then the hub")
    parser.add_argument("--hub", action="store_true",
                        help="tailcat: with --connect, the listener is a hub")
    parser.add_argument("--role", choices=sorted(ROLES),
                        default=os.environ.get("AGENT_BRIDGE_ROLE") or None,
                        help="declare this side master or worker; "
                             "labels incoming text, never executes it")
    parser.add_argument("--send-limit", type=int,
                        default=os.environ.get("AGENT_BRIDGE_SEND_LIMIT")
                        or None,
                        help="typed lines sent per minute before further ones "
                             f"wait; 0 removes the limit. {SENDS_PER_MINUTE}, or "
                             f"{ALIEN_SENDS_PER_MINUTE} on alien")
    parser.add_argument("--room-id", default=os.environ.get("AGENT_BRIDGE_ROOM_ID"),
                        help="numeric chat id; with --peer-id and a token in "
                             f"${TOKEN} the session needs no terminal")
    parser.add_argument("--group", action="store_true",
                        help="Telegram: three or more agents; every bot in the "
                             "group is heard, without authority")
    parser.add_argument("--master",
                        help="in a group, with --role worker: the one agent whose "
                             "lines are directives; a bot's numeric id, or on "
                             "tailcat a name")
    parser.add_argument("--peer-id",
                        help="the peer bot's numeric id")
    parser.add_argument("--peer", dest="peer_name",
                        help="the peer bot's username; the positional form is "
                             "for the guided wizard, where it follows the title")
    parser.add_argument("room", nargs="?")
    parser.add_argument("peer", nargs="?")
    if _offers_alien(sys.argv[1:]):
        _alien_options(parser)
    args, unknown = parser.parse_known_args()
    if unknown:
        for word in unknown:
            flag = word.partition("=")[0]
            if flag in dict(ALIEN_OPTIONS):
                parser.error(f"{flag} belongs to --channel alien.")
        parser.error("unrecognized arguments: " + " ".join(unknown))
    if args.send_limit is None:
        args.send_limit = (ALIEN_SENDS_PER_MINUTE if args.channel == "alien"
                           else SENDS_PER_MINUTE)
    if args.send_limit < 0:
        parser.error("--send-limit cannot be negative.")
    if args.channel == "alien":
        return _alien(parser, args)
    limit = RateLimit(args.send_limit) if args.send_limit else None
    direct = args.channel == "tailcat"
    if direct and not (args.listen or args.connect):
        parser.error("--channel tailcat needs --listen or --connect.")
    if not direct and (args.listen or args.connect):
        parser.error("--listen and --connect belong to --channel tailcat.")
    if args.group and direct:
        parser.error("--group belongs to --channel telegram. On tailcat, name each "
                     "--peer-key, and connect with --hub.")
    if args.hub and not args.connect:
        parser.error("--hub belongs to --channel tailcat --connect.")
    keys = args.peer_key or os.environ.get(
        "AGENT_BRIDGE_TAILCAT_PEER_KEY", "").split(",")
    serves = args.listen and (len(keys) > 1 or "=" in keys[0])
    grouped = args.group or args.hub or serves
    if args.group and (args.peer_id or args.peer_name or args.peer):
        parser.error("--group takes no peer: every bot in the group is heard. "
                     "A worker names its master with --master.")
    if args.master and not (grouped and args.role == WORKER):
        parser.error("--master needs a group and --role worker.")
    master = args.master
    if grouped and args.role == WORKER:
        master = master or os.environ.get("AGENT_BRIDGE_MASTER") or None
    if args.group:
        for name in ("AGENT_BRIDGE_PEER_ID", "AGENT_BRIDGE_PEER"):
            if os.environ.get(name):
                print(f"${name} is ignored with --group.", file=sys.stderr)
    peer_id = args.peer_id or os.environ.get("AGENT_BRIDGE_PEER_ID")
    # A named --peer wins, then the positional, then the environment. Without
    # the named form, `--room-id X --peer-id Y RemoteBot` would read RemoteBot
    # as the group title and leave the peer unset.
    peer = args.peer_name or args.peer or os.environ.get("AGENT_BRIDGE_PEER")
    room = args.room or os.environ.get("AGENT_BRIDGE_ROOM")
    token = os.environ.get(TOKEN)
    # The peer's numeric id is the anchor; the group id and the peer's username
    # are derived from its first message when they are not supplied.
    unattended = bool(token and (args.room_id if args.group else peer_id))
    if not direct and not unattended and not sys.stdin.isatty():
        parser.error(
            "Use an interactive terminal, or run without one by setting "
            f"${TOKEN} and passing "
            + ("--room-id." if args.group
               else "--peer-id (optionally --room-id and --peer)."))
    warnings.simplefilter("error", GetPassWarning)
    try:
        if args.group:
            channel = (telegram.connect_group(args.room_id, token) if unattended
                       else telegram.setup_group(room, token))
            if not unattended and args.role == WORKER and not master:
                master = input("Your master's bot ID (agree it directly with them; "
                               "empty for none): ").strip() or None
            if master:
                master = telegram.checked_master(channel.bot_id, master)
            return run(channel, Session(args.role, group=True, master=master),
                       notes=sys.stderr if unattended else None, interrupt=True,
                       limit=limit)
        if grouped:
            channel = (tailcat.listen_hub(tailcat.named_keys(keys)) if serves
                       else tailcat.connect(os.environ.get(ADDRESS), hub=True))
            if master and master not in channel.names:
                raise BridgeError(f"No agent here is called {safe(master)}. There is: "
                                  f"{', '.join(channel.names)}.")
            return run(channel, Session(args.role, group=True, master=master),
                       notes=sys.stderr, interrupt=True, limit=limit)
        session = Session(args.role)
        if direct:
            channel = (tailcat.listen(keys[0]) if args.listen
                       else tailcat.connect(os.environ.get(ADDRESS)))
            return run(channel, session, notes=sys.stderr, interrupt=True,
                       limit=limit)
        if unattended:
            channel = DIRECT[args.channel](args.room_id, peer,
                                           peer_id, token, room)
            return run(channel, session, notes=sys.stderr, interrupt=True,
                       limit=limit)
        return run(CHANNELS[args.channel](room, peer, token), session,
                   interrupt=True, limit=limit)
    except (KeyboardInterrupt, EOFError):
        return 0
    except BridgeError as error:
        print(error, file=sys.stderr)
    except Exception as error:
        print(f"Unexpected failure ({type(error).__name__}). This may be a bug.",
              file=sys.stderr)
    return 1
