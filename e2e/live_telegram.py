"""Level 2, Telegram: two dedicated bots in one real group. See README.md for
the settings. Runs the preflight first, which names the cause of a failure."""
import os
import secrets
import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from agent_bridge.api import BotAPI                                 # noqa: E402
from agent_bridge.core import BridgeError                             # noqa: E402
from live import Piped                                      # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
PER_MINUTE = 14      # of Telegram's 20 a minute per bot in one group
NAMES = ["E2E_TG_TOKEN_A", "E2E_TG_TOKEN_B", "E2E_TG_GROUP_ID"]
CONFIG = {}


class Preflight(Exception):
    pass


class Pacer:
    def __init__(self):
        self.sent = []

    def __call__(self, count=1):
        while True:
            now = time.monotonic()
            self.sent = [t for t in self.sent if now - t < 60]
            if len(self.sent) + count <= PER_MINUTE:
                self.sent += [now] * count
                return
            time.sleep(1)


def settings():
    """From the environment, or from a private file named by E2E_TG_FILE."""
    found = {k: v for k, v in os.environ.items() if k.startswith("E2E_TG_") and v}
    path = found.get("E2E_TG_FILE")
    if path:
        if os.stat(path).st_mode & 0o077:
            raise Preflight("E2E_TG_FILE holds tokens: chmod 600 it first.")
        for line in Path(path).read_text().splitlines():
            name, equals, value = line.strip().partition("=")
            if equals and name.startswith("E2E_TG_"):
                found.setdefault(name, value.strip())
    missing = [name for name in NAMES if not found.get(name)]
    if missing:
        raise Preflight(f"Not set: {', '.join(missing)}. See e2e/README.md.")
    return found


def call(label, api, method, **params):
    try:
        return api.call(method, **params)
    except BridgeError as error:
        raise Preflight(f"Bot {label}: {error}") from None


def receive(label, api, offset, wanted, seconds=30):
    """Poll until `wanted` arrives. Returns (found, next offset)."""
    end = time.monotonic() + seconds
    while True:
        batch = call(label, api, "getUpdates", offset=offset, timeout=5,
                     allowed_updates=["message"])
        for update in batch:
            offset = update["update_id"] + 1
            if update.get("message", {}).get("text") == wanted:
                return True, offset
        if time.monotonic() > end:
            return False, offset


def preflight():
    found = settings()
    group = found["E2E_TG_GROUP_ID"]
    bots, offsets = {}, {}
    for label in "AB":
        token = found[f"E2E_TG_TOKEN_{label}"]
        try:
            api = BotAPI(token)
        except BridgeError as error:
            raise Preflight(f"Bot {label}: {error}") from None
        me = call(label, api, "getMe")
        if call(label, api, "getWebhookInfo").get("url"):
            raise Preflight(f"Bot {label} has a webhook. Use a dedicated bot.")
        for name, actual in (("BOT_ID", str(me["id"])), ("USERNAME", me["username"])):
            given = found.get(f"E2E_TG_{name}_{label}")
            if given and given != actual:
                raise Preflight(f"E2E_TG_{name}_{label} does not match the token. "
                                "Logs would not be masked.")
        bots[label] = {"token": token, "id": str(me["id"]),
                       "name": me["username"], "api": api}
        offsets[label] = 0
    if bots["A"]["id"] == bots["B"]["id"]:
        raise Preflight("Both tokens belong to one bot. Two bots are needed.")
    for sender, receiver in ("AB", "BA"):
        text = f"/msg@{bots[receiver]['name']} preflight {secrets.token_hex(4)}"
        call(sender, bots[sender]["api"], "sendMessage",
             chat_id=int(group), text=text)
        arrived, offsets[receiver] = receive(
            receiver, bots[receiver]["api"], offsets[receiver], text)
        if not arrived:
            raise Preflight(
                f"Bot {receiver} never received bot {sender}'s line. Enable Bot-to-Bot "
                "Communication Mode for both bots (@BotFather, /setbot2bot), check that both are "
                "in the group, and that nothing else is polling them.")
    # Confirm what was read, so no side of the tests starts on it.
    for label in "AB":
        call(label, bots[label]["api"], "getUpdates",
             offset=offsets[label], timeout=0)
    return group, bots


class LiveTelegram(unittest.TestCase):
    pace = {"a": Pacer(), "b": Pacer()}

    def setUp(self):
        self.tag = secrets.token_hex(3)
        self.probes = 0

    def side(self, which, role, pinned=True):
        bots = CONFIG["bots"]
        me, peer = bots[which.upper()], bots["B" if which == "a" else "A"]
        args = ["--peer-id", peer["id"]]
        if pinned:
            args += ["--room-id", CONFIG["group"], "--peer", peer["name"]]
        if role:
            args += ["--role", role]
        env = {k: v for k, v in os.environ.items()
               if not k.startswith(("AGENT_BRIDGE_", "E2E_TG_"))}
        env["AGENT_BRIDGE_TOKEN"] = me["token"]
        self.pace[which](2)                 # its announcement and one answer
        side = Piped(["bash", str(ROOT / "agent-bridge.sh"), *args], env, self.pace[which])
        side.peer = peer["name"]
        self.addCleanup(side.destroy)
        if pinned:
            side.expect("Paired", "err")
        return side

    def probe(self, sender, receiver, label):
        self.probes += 1
        wanted = f"] {label}{self.tag}-{self.probes}"
        end = time.monotonic() + 150
        while wanted not in receiver.out:
            self.assertLess(time.monotonic(), end,
                            f"{receiver.dump()}\n{sender.dump()}")
            sender.write(f"{self.tag}-{self.probes}")
            stop = time.monotonic() + 6
            while wanted not in receiver.out and time.monotonic() < stop:
                time.sleep(0.2)

    def pair(self, b_role="worker"):
        a, b = self.side("a", "master"), self.side("b", b_role)
        return a, b

    def test_roles_and_restarts(self):
        a, b = self.pair()
        self.probe(a, b, "(DIRECTIVE) ")
        self.probe(b, a, "(suggestion) ")
        self.assertEqual(b.quit(), 0)
        b = self.side("b", "worker")
        self.probe(a, b, "(DIRECTIVE) ")
        self.assertEqual(a.quit(), 0)
        a = self.side("a", None)
        self.probe(a, b, "(peer role unconfirmed) ")

    def test_two_masters_both_warn(self):
        a, b = self.pair("master")
        self.probe(a, b, "(suggestion) ")
        self.probe(b, a, "(suggestion) ")
        for side in (a, b):
            side.expect("Both sides declared master", "err")

    def test_the_group_is_learned_from_the_first_line(self):
        b = self.side("b", "worker", pinned=False)
        b.expect("Waiting for bot", "err")
        a = self.side("a", "master")
        self.probe(a, b, "(DIRECTIVE) ")
        b.expect(f"Bound to group {CONFIG['group']}", "err")

    def test_limit_in_characters_with_emoji_and_escapes(self):
        a, b = self.pair()
        self.probe(a, b, "(DIRECTIVE) ")
        limit = 4096 - len(f"/msg@{a.peer} ")
        # Settles the claim that Telegram counts code points, as we do.
        longest = "\U0001F600" * limit
        a.write(longest)
        b.expect(f"(DIRECTIVE) {longest}\n")
        a.write("y" * (limit + 1))
        a.expect("exceeds the Telegram limit", "err")
        a.write(f"{self.tag} tab \t bell \x07 café back\\slash <b>&amp;")
        # Telegram itself turns the tab and the bell into spaces.
        b.expect(f"(DIRECTIVE) {self.tag} tab   bell   café back\\slash <b>&amp;\n")
        self.assertNotIn("HTTP 4", a.err)

    def test_burst_last_line_and_end_of_input(self):
        a, b = self.pair()
        self.probe(a, b, "(DIRECTIVE) ")
        self.pace["a"](5)
        a.process.stdin.write("".join(f"{self.tag} burst {n}\n" for n in range(5)).encode())
        a.process.stdin.flush()
        b.expect(f"{self.tag} burst 4")
        got = [line[-1] for line in b.out.split("\n") if f"{self.tag} burst " in line]
        self.assertEqual(got, list("01234"))
        a.write(f"{self.tag} the last word\n/quit")
        self.assertEqual(a.process.wait(60), 0)
        b.expect(f"{self.tag} the last word")
        b.process.stdin.close()
        self.assertEqual(b.process.wait(60), 0)

    def test_second_poller_is_a_fatal_receive_error(self):
        both = [self.side("a", "master")]
        time.sleep(5)
        both.append(self.side("a", "master"))
        # Either may be the one whose request Telegram ends.
        end = time.monotonic() + 90
        while all(side.process.poll() is None for side in both):
            self.assertLess(time.monotonic(), end, both[0].dump())
            time.sleep(0.2)
        loser = next(side for side in both if side.process.poll() is not None)
        self.assertEqual(loser.process.wait(), 1, loser.dump())
        loser.expect("HTTP 409", "err", seconds=5)


def main():
    try:
        group, bots = preflight()
    except Preflight as error:
        print(f"Preflight failed. {error}", file=sys.stderr)
        return 1
    print("Preflight passed: both tokens, no webhook, one line each way.", flush=True)
    CONFIG.update(group=group, bots=bots)
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(LiveTelegram)
    return 0 if unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful() else 1


if __name__ == "__main__":
    sys.exit(main())
