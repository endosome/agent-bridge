"""Records runs of the role rules as `agent_bridge/core.py` plays them, for the
Rust copy in alien/src/rules.rs to replay. After a change to those rules:

    python3 -B -m tests.alien_runs > alien/tests/role_runs.json

The real code is driven: `incoming` for what arrives, `RoleSender` for what is
sent, with a clock that only moves when it waits."""
import contextlib
import io
import json
import random
from unittest.mock import patch

from agent_bridge import core

START = 1000.0
ACK = core.ACK
FRAMES = [core.ANNOUNCE + word + ack for word in ("master", "worker", "none")
          for ack in ("", ACK)]
NOT_FRAMES = [core.ANNOUNCE + "boss", core.ANNOUNCE + "master" + ACK + ACK,
              core.ANNOUNCE, "hello"]
SENDERS = ["hub", "bob", "carol"]


class Idle(Exception):
    pass


class Clock:
    def __init__(self):
        self.now = START
        self.limit = START

    def monotonic(self):
        return self.now


class Waiting:
    """Stands in for RoleSender's condition: waiting moves the clock."""

    def __init__(self, clock):
        self.clock = clock

    def __enter__(self):
        return self

    def __exit__(self, *error):
        return False

    def notify(self):
        pass

    def wait(self, timeout=None):
        if timeout is None or self.clock.now + timeout > self.clock.limit + 1e-6:
            raise Idle
        self.clock.now += timeout + 1e-7


class Channel:
    binding = core.Binding("room", None)

    def __init__(self, clock, outcome):
        self.clock, self.outcome, self.arriving = clock, outcome, []

    def send(self, text):
        self.outcome.append(["sent", milliseconds(self.clock.now), text])

    def receive(self):
        yield from self.arriving


def milliseconds(now):
    return int((now - START) * 1000 + 0.5)


def play(role, master, events):
    clock, outcome = Clock(), []
    with patch.object(core.time, "monotonic", clock.monotonic), \
            contextlib.redirect_stderr(io.StringIO()):
        session = core.Session(role, group=True, master=master)
        channel = Channel(clock, outcome)
        sender = core.RoleSender(channel, session, core.Gate(), failed=None)
        sender._changed = Waiting(clock)
        session.roles = sender

        def drain(until):
            clock.limit = until
            with contextlib.suppress(Idle):
                while sender._step():
                    pass
            clock.now = max(clock.now, until)

        for event in events:
            kind, at = event[0], START + event[1] / 1000
            drain(at)
            if kind == "announce":
                sender.announce()
            else:
                if kind == "reset":
                    channel.arriving = [core.Reset(event[2])]
                else:
                    text = event[3] if kind == "role" else "text"
                    channel.arriving = [core.Message("room", event[2], text, core.PEER)]
                shown = list(core.incoming(channel, session))
                if kind == "line":
                    label = shown[0].split("(", 1)[1].split(")", 1)[0]
                    outcome.append(["label", event[1], label])
                elif kind == "role" and shown:
                    outcome.append(["ignored", event[1]])
            drain(at)
        drain(clock.now + 200)
    return outcome


def events(chance):
    at, out = 0, [["announce", 0]]
    for _ in range(chance.randint(3, 40)):
        # Mostly quick, sometimes past the gathering second or the minute.
        at += chance.choice([0, 10, 100, 400, 999, 1000, 1001, 2500, 7000, 31000, 61000])
        pick = chance.random()
        if pick < 0.5:
            text = chance.choice(FRAMES if chance.random() < 0.85 else NOT_FRAMES)
            out.append(["role", at, chance.choice(SENDERS), text])
        elif pick < 0.8:
            out.append(["line", at, chance.choice(SENDERS)])
        elif pick < 0.95:
            out.append(["reset", at, chance.choice(SENDERS + [None])])
        else:
            out.append(["announce", at])
    return out


def crowd():
    """Many join one after another: answers are merged, and at most ten a minute."""
    out = [["announce", 0]]
    for number in range(30):
        out.append(["role", 1500 * number + 100, SENDERS[number % 3],
                    core.ANNOUNCE + "worker"])
    return out


def runs():
    chance = random.Random(2027)
    out = [{"role": "master", "master": None, "events": crowd()}]
    for _ in range(200):
        role = chance.choice(["master", "worker", "worker", None])
        master = chance.choice(["hub", "bob", None]) if role == "worker" else None
        out.append({"role": role, "master": master, "events": events(chance)})
    for run in out:
        run["outcome"] = play(run["role"], run["master"], run["events"])
    return out


def recorded():
    return "[\n" + ",\n".join(json.dumps(run, separators=(",", ":"))
                              for run in runs()) + "\n]\n"


if __name__ == "__main__":
    print(recorded(), end="")
