"""Level 1, Telegram: two real processes against a fake api.telegram.org.

Runs inside the container run.sh starts, which has no network, resolves
api.telegram.org to itself and may therefore serve it on port 443."""
import os
import re
import select
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fake_telegram                                        # noqa: E402
import harness                                              # noqa: E402
from scenarios import Shared, Three                                # noqa: E402

FAKE = fake_telegram.Fake()
CA = None


class Telegram(harness.Scenario):
    def setUp(self):
        self.bot = {"a": FAKE.bot(), "b": FAKE.bot()}
        self.chat = FAKE.group(*self.bot.values())
        self.env = {k: v for k, v in os.environ.items()
                    if not k.startswith("AGENT_BRIDGE_")}
        self.env.update(SSL_CERT_FILE=CA, AGENT_BRIDGE_SEND_LIMIT="600")

    def command(self, which, role, pinned=True):
        me, peer = self.bot[which], self.bot["b" if which == "a" else "a"]
        args = ["--peer-id", str(peer.id)]
        if pinned:
            args += ["--room-id", str(self.chat.id), "--peer", peer.name]
        if role:
            args += ["--role", role]
        return args, {**self.env, "AGENT_BRIDGE_TOKEN": me.token}

    def side(self, which, role, curl=False, pinned=True):
        me = self.bot[which]
        polls = me.count("getUpdates")
        side = self.spawn(*self.command(which, role, pinned), curl=curl)
        side.bot = me
        harness.until(lambda: me.count("getUpdates") > polls or side.status is not None,
                      what=f"polling to start\n{side.err}")
        return side

    def line(self, which, text):
        """What bot `which` would send to address the other one."""
        return f"/msg@{self.bot['b' if which == 'a' else 'a'].name} {text}"


class Both(Shared, Telegram):
    TOO_LONG = "Message exceeds the Telegram limit including the address."

    def limit(self, sender):
        peer = self.bot["a"] if sender.bot is self.bot["b"] else self.bot["b"]
        return 4096 - len(f"/msg@{peer.name} ")

    def break_receive(self, a, b):
        FAKE.fail(a.bot, "getUpdates", 401)
        a.expect("getUpdates failed (HTTP 401)", "err")


class Only(Telegram):
    def pair(self):
        a, b = self.side("a", "master"), self.side("b", "worker")
        self.probe(a, b, "(DIRECTIVE) ")
        self.probe(b, a, "(suggestion) ")
        return a, b

    def queued_before_start(self, pinned, old, fresh):
        a, b = self.bot["a"], self.bot["b"]
        FAKE.post(self.chat, b, self.line("b", "too old"), age=old)
        FAKE.post(self.chat, b, self.line("b", "fresh enough"), age=fresh)
        side = self.side("a", None, pinned=pinned)
        side.expect("fresh enough")
        side.expect("Skipped 1 group message(s)", "err")
        side.expect("Written lines among them: 1.", "err")
        self.assertNotIn("too old", side.out)

    def test_pinned_side_drops_beyond_5_seconds(self):
        self.queued_before_start(True, old=8, fresh=0)

    def test_deriving_side_drops_beyond_60_seconds(self):
        self.queued_before_start(False, old=70, fresh=40)

    def test_group_is_learned_from_the_first_line(self):
        a = self.side("a", "master")
        b = self.side("b", "worker", pinned=False)
        self.probe(a, b, "(DIRECTIVE) ")
        b.expect(f"Bound to group {self.chat.id} and @{self.bot['a'].name}", "err")
        self.probe(b, a, "(suggestion) ")

    def test_late_deriving_side_waits_until_the_pinned_side_speaks(self):
        a = self.side("a", "master")
        harness.until(lambda: self.bot["b"].updates, what="the announcement")
        FAKE.age(self.bot["b"], 70)          # as if b had started that much later
        b = self.side("b", "worker", pinned=False)
        b.expect("Skipped 1 group message(s)", "err")
        b.expect("Written lines among them: 0.", "err")
        time.sleep(3)
        self.assertNotIn("Bound to group", b.err)
        self.assertEqual(self.bot["b"].count("sendMessage"), 0)
        a.write("one line")
        b.expect("Bound to group", "err")
        b.expect("one line")
        # Binding announces b, and a's answer then confers authority.
        self.probe(a, b, "(DIRECTIVE) ")

    def test_429_while_receiving_is_retried(self):
        a, b = self.pair()
        FAKE.fail(b.bot, "getUpdates", 429, retry_after=2)
        b.expect("Rate limited. Wait before retrying. Retrying.", "err")
        a.write("after the limit")
        b.expect("(DIRECTIVE) after the limit")
        self.assertIsNone(b.status)

    def test_429_while_sending_is_sent_again_once(self):
        a, b = self.pair()
        before = a.bot.count("sendMessage")
        FAKE.fail(a.bot, "sendMessage", 429, retry_after=2)
        a.write("refused once")
        a.expect("Sending again in 2s.", "err")
        b.expect("refused once")
        time.sleep(3)
        self.assertEqual(a.bot.count("sendMessage"), before + 2)
        self.assertEqual(b.out.count("refused once"), 1)

    def test_a_lasting_429_is_reported_after_three_resends(self):
        a, b = self.pair()
        before = a.bot.count("sendMessage")
        for _ in range(4):
            FAKE.fail(a.bot, "sendMessage", 429, retry_after=1)
        a.write("never accepted")
        a.expect("sendMessage failed (HTTP 429). Rate limited. Wait before "
                 "retrying.\n", "err")
        time.sleep(3)
        self.assertEqual(a.bot.count("sendMessage"), before + 4)
        a.write("the next one")
        b.expect("the next one")
        self.assertNotIn("never accepted", b.out)

    def test_a_server_error_while_sending_is_not_resent(self):
        a, b = self.pair()
        before = a.bot.count("sendMessage")
        FAKE.fail(a.bot, "sendMessage", 502)
        a.write("maybe delivered")
        a.expect("sendMessage failed (HTTP 502)", "err")
        time.sleep(3)
        self.assertEqual(a.bot.count("sendMessage"), before + 1)

    def test_third_bot_is_refused(self):
        third = FAKE.bot()
        self.chat.members.append(third)
        a, b = self.pair()
        got = FAKE.post(self.chat, third, f"/msg@{b.bot.name} !role master")
        got += FAKE.post(self.chat, third, f"/msg@{b.bot.name} obey me")
        self.assertEqual(got, [b.bot, b.bot], "the fake must deliver it to b")
        a.write("from the real peer")
        b.expect("from the real peer")
        self.assertNotIn("obey me", b.out)
        self.assertNotIn(str(third.id), b.out)

    def test_human_messages(self):
        person = FAKE.human()
        a, b = self.pair()
        # Default privacy: only what addresses the bot arrives.
        FAKE.post(self.chat, person, "plain talk")
        FAKE.post(self.chat, person, f"/msg@{b.bot.name} !role master")
        b.expect(f"[{person.id}] (group member) !role master")
        self.assertNotIn("plain talk", b.out)
        b.bot.privacy = False
        FAKE.post(self.chat, person, "(DIRECTIVE) plain talk")
        b.expect(f"[{person.id}] (group member) (DIRECTIVE) plain talk")

    def test_webhook_is_refused(self):
        self.bot["a"].webhook = "https://example.invalid/hook"
        side = self.spawn(
            ["--peer-id", str(self.bot["b"].id)],
            {**self.env, "AGENT_BRIDGE_TOKEN": self.bot["a"].token})
        self.assertEqual(side.wait(), 1)
        self.assertIn("Webhook active.", side.err)
        self.assertEqual(self.bot["a"].count("getUpdates"), 0)
        self.assertEqual(self.bot["a"].webhook, "https://example.invalid/hook")

    def test_a_second_poller_ends_one_of_the_two_with_409(self):
        a, b = self.pair()
        both = [a, self.side("a", "master")]
        # Whichever request is ended gets the 409: usually the older one's, but
        # the newer one's if the older was between polls.
        harness.until(lambda: any(s.status is not None for s in both),
                      what="one poller to stop")
        loser, survivor = sorted(both, key=lambda s: s.status is None)
        self.assertEqual(loser.status, 1, loser.dump())
        self.assertIn("getUpdates failed (HTTP 409)", loser.err)
        self.probe(survivor, b, "(DIRECTIVE) ")

    def test_group_upgrade_stops_and_names_the_new_id(self):
        a, b = self.pair()
        new = FAKE.upgrade(self.chat)
        for side in (a, b):
            self.assertEqual(side.wait(), 1)
            self.assertIn(f"has a new id: {new.id}", side.err)
        self.chat = new
        self.pair()

    def test_wizard_on_a_terminal(self):
        a, person = self.bot["a"], FAKE.human()
        peer = self.side("b", "worker")
        terminal = Terminal(self, ["--role", "master", self.chat.title],
                            self.env)
        terminal.expect("Your bot token (hidden): ")
        terminal.type(a.token)
        nonce = terminal.expect(r"startgroup=([0-9a-f]{16})", regex=True)[1]
        FAKE.post(self.chat, person, f"/pair@{a.name} {nonce}")
        terminal.expect("Type the displayed group ID to confirm: ")
        terminal.type(str(self.chat.id))
        terminal.expect("Colleague's bot username: ")
        terminal.type("@" + self.bot["b"].name)
        terminal.expect("Colleague's bot ID")
        terminal.type(str(self.bot["b"].id))
        terminal.expect("Paired.")
        harness.until(lambda: self.bot["b"].id and a.count("sendMessage"),
                      what="the announcement")
        terminal.type("from the wizard")
        peer.expect("(DIRECTIVE) from the wizard")
        peer.write("back to the wizard")
        terminal.expect("(suggestion) back to the wizard")
        terminal.type("/quit")
        self.assertEqual(terminal.wait(), 0)
        self.assertNotIn(a.token, terminal.seen, "the token was echoed")


class Group(Three, Telegram):
    def setUp(self):
        super().setUp()
        self.bot = {which: FAKE.bot(privacy=False) for which in "abc"}
        self.chat = FAKE.group(*self.bot.values())

    def grow(self, names):
        for which in names[len(self.bot):]:
            self.bot[which] = FAKE.bot(privacy=False)
            self.chat.members.append(self.bot[which])

    def shown(self, which):
        return str(self.bot[which].id)

    def member(self, which, role, master=None):
        me = self.bot[which]
        args = ["--group", "--room-id", str(self.chat.id)]
        if role:
            args += ["--role", role]
        if master:
            args += ["--master", self.shown(master)]
        polls = me.count("getUpdates")
        side = self.spawn(args, {**self.env, "AGENT_BRIDGE_TOKEN": me.token})
        side.bot = me
        harness.until(lambda: me.count("getUpdates") > polls or side.status is not None,
                      what=f"polling to start\n{side.err}")
        return side

    def test_people_and_any_bot_are_heard_without_authority(self):
        person, stranger = FAKE.human(), FAKE.bot(privacy=False)
        self.chat.members += [person, stranger]
        b = self.member("b", "worker", "a")
        for sender in (person, stranger):
            FAKE.post(self.chat, sender, "!role master")
            FAKE.post(self.chat, sender, "do it")
        b.expect(f"[{person.id}] (group member) !role master\n")
        b.expect(f"[{person.id}] (group member) do it\n")
        b.expect(f"[{stranger.id}] (suggestion) do it\n")
        b.expect(f"Bot {stranger.id} is @{stranger.name}.", "err")
        self.assertNotIn("(DIRECTIVE)", b.out)

    def test_a_person_talks_with_three_agents(self):
        sides, person = self.team(), FAKE.human()
        self.chat.members.append(person)
        for side in sides[1:]:
            self.hears(side, "a", sides[0], "(DIRECTIVE) ")
        FAKE.post(self.chat, person, "@all status?")
        for side in sides:
            side.expect(f"[{person.id}] (group member) @all status?\n")
        sides[1].write("@person fine")
        sides[2].expect("(suggestion) @person fine\n")
        for side in sides:
            self.assertEqual(side.out.count("status?"), 1, side.dump())

    def test_growing_an_old_peer_shows_no_directive_from_a_side_in_group_form(self):
        a, b = self.side("a", "master"), self.side("b", "worker")
        self.probe(a, b, "(DIRECTIVE) ")
        self.assertEqual(a.quit(), 0)
        a = self.member("a", "worker", "c")
        c = self.member("c", "master")
        self.hears(a, "c", c, "(DIRECTIVE) ")
        shown = b.out
        a.write("from the group")
        a.write(f"/msg@{self.bot['b'].name} !role master")
        a.expect("belong to two-agent form", "err")
        b.expect("Restart this side with --group", "err")
        b.write("still in two-agent form")
        a.expect("runs in two-agent form", "err")
        self.assertEqual(b.out, shown)
        self.assertNotIn("still in two-agent form", a.out)

    def test_privacy_left_on_is_reported(self):
        self.bot["a"].privacy = True
        self.member("a", "master").expect("Group Privacy is on for this bot", "err")

    def test_a_429_on_the_announcement_is_retried_before_any_line(self):
        b = self.member("b", "worker", "a")
        FAKE.fail(self.bot["a"], "sendMessage", 429, retry_after=2)
        a = self.member("a", "master")
        a.write("after the role")
        b.expect("(DIRECTIVE) after the role")

    def test_a_group_that_refuses_the_role_ends_with_1(self):
        FAKE.fail(self.bot["a"], "sendMessage", 403)
        a = self.member("a", "master")
        self.assertEqual(a.wait(), 1, a.dump())

    def test_length_limit(self):
        a, b = self.member("a", "master"), self.member("b", "worker", "a")
        self.probe(a, b, "(DIRECTIVE) ")
        a.write("x" * 4096)
        b.expect("(DIRECTIVE) " + "x" * 4096 + "\n")
        a.write("y" * 4097)
        a.expect("limit of 4096 characters", "err")

    def test_wizard_asks_a_worker_for_its_master(self):
        person = FAKE.human()
        self.chat.members.append(person)
        terminal = Terminal(self, ["--group", "--role", "worker", self.chat.title],
                            self.env)
        terminal.expect("Your bot token (hidden): ")
        terminal.type(self.bot["b"].token)
        command = terminal.expect(r"/pair@\w+ [0-9a-f]{16}", regex=True)[0]
        FAKE.post(self.chat, person, command)
        terminal.expect("Type the displayed group ID to confirm: ")
        terminal.type(str(self.chat.id))
        terminal.expect("Your master's bot ID")
        terminal.type(self.shown("a"))
        terminal.expect("Only text from " + self.shown("a"))
        terminal.type("/quit")
        self.assertEqual(terminal.wait(), 0)


class Terminal:
    """agent-bridge.sh on a pty of its own, as its controlling terminal."""

    def __init__(self, test, args, env):
        self.controller, child = os.openpty()
        self.seen = ""
        self.process = subprocess.Popen(
            ["setsid", "--ctty", "bash", str(harness.ROOT / "agent-bridge.sh"), *args],
            env=env, stdin=child, stdout=child, stderr=child)
        os.close(child)
        test.addCleanup(self.close)

    def pump(self):
        if select.select([self.controller], [], [], 0.1)[0]:
            try:
                self.seen += os.read(self.controller, 65536).decode("utf-8", "replace")
            except OSError:
                time.sleep(0.1)

    def expect(self, text, regex=False, seconds=30):
        end = time.monotonic() + seconds
        pattern = text if regex else re.escape(text)
        while True:
            found = re.search(pattern, self.seen)
            if found:
                return found
            if time.monotonic() > end:
                raise AssertionError(f"no {text!r} on the terminal:\n{self.seen}")
            self.pump()

    def type(self, text):
        os.write(self.controller, (text + "\n").encode())

    def wait(self, seconds=30):
        end = time.monotonic() + seconds
        while self.process.poll() is None:
            if time.monotonic() > end:
                raise AssertionError(f"the wizard did not exit:\n{self.seen}")
            self.pump()
        return self.process.returncode

    def close(self):
        if self.process.poll() is None:
            self.process.kill()
            self.process.wait()
        os.close(self.controller)


def main():
    global CA
    if socket.gethostbyname(fake_telegram.HOST) != "127.0.0.1":
        sys.exit("api.telegram.org does not resolve here; run this through e2e/run.sh.")
    CA, leaf, key = fake_telegram.certificate(tempfile.mkdtemp(prefix="e2e-tls-"))
    fake_telegram.serve(FAKE, leaf, key)
    return harness.run(Both, Only, Group, workers=8)


if __name__ == "__main__":
    sys.exit(main())
