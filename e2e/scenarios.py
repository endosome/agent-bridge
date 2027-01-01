"""What both channels must do. A driver mixes this into harness.Scenario and
provides:

    side(which, role, curl=False)  start side "a" or "b", paired with the other
    command(which, role)           the (arguments, environment) that side uses
    limit(sender)                  longest line that side may send
    TOO_LONG                       what it says about a longer one
    break_receive(a, b)            make a's receiving fail for good"""
import functools
import http.server
import re
import subprocess
import threading
import time

from harness import RECEIVED, ROOT


class Shared:
    def pair(self, a="master", b="worker", curl=False):
        first = self.side("a", a, curl=curl)
        return first, self.side("b", b)

    def handshake(self, a, b):
        self.probe(a, b, "(DIRECTIVE) ")
        self.probe(b, a, "(suggestion) ")

    def test_role_handshake(self):
        self.handshake(*self.pair())

    def test_restart_with_the_role_is_relearned(self):
        a, b = self.pair()
        self.handshake(a, b)
        self.assertEqual(b.quit(), 0)
        b = self.side("b", "worker")            # must learn "master" again
        self.probe(a, b, "(DIRECTIVE) ")
        self.assertEqual(a.quit(), 0)
        a = self.side("a", "master")
        self.handshake(a, b)

    def test_restart_without_the_role_loses_authority(self):
        a, b = self.pair()
        self.handshake(a, b)
        self.assertEqual(a.quit(), 0)
        a = self.side("a", None)
        self.probe(a, b, "(peer role unconfirmed) ")

    def test_two_masters_both_warn(self):
        a, b = self.pair(b="master")
        self.probe(a, b, "(suggestion) ")
        self.probe(b, a, "(suggestion) ")
        for side in (a, b):
            side.expect("Both sides declared master", "err")

    def test_length_limit(self):
        a, b = self.pair()
        self.handshake(a, b)
        longest = "x" * self.limit(a)
        a.write(longest)
        b.expect(f"(DIRECTIVE) {longest}\n")
        a.write("y" * (self.limit(a) + 1))
        a.expect(self.TOO_LONG, "err")
        a.write("after the refusal")
        b.expect("(DIRECTIVE) after the refusal")
        self.assertNotIn("yyyy", b.out)

    def test_emoji_at_the_limit_and_escaped_characters(self):
        a, b = self.pair()
        self.handshake(a, b)
        longest = "\U0001F600" * self.limit(a)
        a.write(longest)
        b.expect(f"(DIRECTIVE) {longest}\n")
        a.write("red \x1b[31m tab \t bell \x07 sep \u2028 café back\\slash")
        b.expect("(DIRECTIVE) red \\x1b[31m tab \\t bell \\x07 "
                 "sep \\u2028 café back\\slash\n")
        self.assertNotIn("\x1b", b.out)

    def test_short_burst_arrives_in_order(self):
        a, b = self.pair()
        self.handshake(a, b)
        a.write("\n".join(f"burst {n:02}" for n in range(20)))
        b.expect("burst 19")
        got = [line.split("burst ")[1] for line in b.lines() if "burst " in line]
        self.assertEqual(got, [f"{n:02}" for n in range(20)])

    def test_last_line_before_quit_arrives(self):
        a, b = self.pair()
        self.handshake(a, b)
        a.write("the last word\n/quit")
        self.assertEqual(a.wait(), 0)
        b.expect("(DIRECTIVE) the last word")

    def test_end_of_input_exits_0(self):
        b = self.side("b", "worker")
        args, env = self.command("a", "master")
        done = subprocess.run(["bash", str(ROOT / "agent-bridge.sh"), *args], env=env,
                              input="only line\n", capture_output=True, text=True,
                              timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)
        for line in done.stdout.splitlines():
            self.assertRegex(line, RECEIVED)
        # The role announcement precedes the line, so authority is in place.
        b.expect("(DIRECTIVE) only line")

    def test_lines_over_the_send_limit_wait_and_all_arrive(self):
        b = self.side("b", "worker")
        self.env["AGENT_BRIDGE_SEND_LIMIT"] = "4"
        a = self.side("a", "master")
        a.write("\n".join(f"limited {n}" for n in range(5)))
        a.expect("Sending is limited to 4 lines a minute", "err")
        b.expect("limited 0")
        time.sleep(3)
        self.assertNotIn("limited 4", b.out)
        b.expect("limited 4", seconds=90)
        got = [line[-1] for line in b.lines() if "limited " in line]
        self.assertEqual(got, list("01234"))

    def test_fatal_receive_error_exits_1(self):
        a, b = self.pair()
        self.handshake(a, b)
        self.break_receive(a, b)
        self.assertEqual(a.wait(), 1, a.dump())
        self.assertIn("Listener stopped.", a.err)

    def test_fetched_by_curl_with_the_same_fifo(self):
        handler = functools.partial(Quiet, directory=str(ROOT))
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.env["AGENT_BRIDGE_RAW"] = f"http://127.0.0.1:{server.server_port}"
        a, b = self.pair(curl=True)
        self.handshake(a, b)
        self.assertEqual(a.quit(), 0)


class Three:
    """Three agents in one channel. A driver also provides:

    member(which, role, master=None)  start side "a", "b" or "c" in group form
    shown(which)                      how the others see that side
    grow(names)                       make room for more sides than these"""

    def team(self):
        a = self.member("a", "master")
        return a, self.member("b", "worker", "a"), self.member("c", "worker", "a")

    def hears(self, receiver, which, sender, label):
        self.probe(sender, receiver, label)
        self.assertRegex(receiver.out, rf"(?m)^\[{re.escape(self.shown(which))}\] "
                                       rf"{re.escape(label)}")

    def test_every_line_reaches_both_others_once_with_its_sender(self):
        a, b, c = sides = self.team()
        self.hears(b, "a", a, "(DIRECTIVE) ")
        self.hears(c, "a", a, "(DIRECTIVE) ")
        for which, side in zip("abc", sides):
            side.write(f"once from {which}")
        for which, side in zip("abc", sides):
            for other in "abc".replace(which, ""):
                label = "(DIRECTIVE)" if other == "a" else "(suggestion)"
                side.expect(f"[{self.shown(other)}] {label} once from {other}\n")
            self.assertNotIn(f"once from {which}", side.out)
        time.sleep(1)
        for side in sides:
            self.assertEqual(side.out.count("once from"), 2, side.dump())
            self.assertNotIn("!role", side.out)

    def test_eight_agents_hear_each_other_once(self):
        names = "abcdefgh"
        self.grow(names)
        sides = {"a": self.member("a", "master")}
        sides.update((which, self.member(which, "worker", "a")) for which in names[1:])
        for which in names[1:]:
            self.hears(sides[which], "a", sides["a"], "(DIRECTIVE) ")
        for which, side in sides.items():
            side.write(f"once from {which}")
        for which, side in sides.items():
            for other in names.replace(which, ""):
                label = "(DIRECTIVE)" if other == "a" else "(suggestion)"
                side.expect(f"[{self.shown(other)}] {label} once from {other}\n")
        time.sleep(1)
        for side in sides.values():
            self.assertEqual(side.out.count("once from"), 7, side.dump())
            self.assertNotIn("!role", side.out)

    def test_a_late_third_agent_learns_the_master(self):
        a, b = self.member("a", "master"), self.member("b", "worker", "a")
        self.hears(b, "a", a, "(DIRECTIVE) ")
        c = self.member("c", "worker", "a")
        self.hears(c, "a", a, "(DIRECTIVE) ")
        self.hears(c, "b", b, "(suggestion) ")
        self.hears(b, "c", c, "(suggestion) ")

    def test_a_restarted_worker_learns_the_master_again(self):
        a, b, c = self.team()
        self.hears(c, "a", a, "(DIRECTIVE) ")
        self.assertEqual(c.quit(), 0)
        self.hears(b, "a", a, "(DIRECTIVE) ")       # the others go on
        c = self.member("c", "worker", "a")
        self.hears(c, "a", a, "(DIRECTIVE) ")

    def test_a_master_restarted_without_its_role_loses_authority(self):
        a, b, c = self.team()
        self.hears(b, "a", a, "(DIRECTIVE) ")
        self.hears(c, "a", a, "(DIRECTIVE) ")
        self.assertEqual(a.quit(), 0)
        a = self.member("a", None)
        self.hears(b, "a", a, "(peer role unconfirmed) ")
        self.hears(c, "a", a, "(peer role unconfirmed) ")

    def test_only_the_named_one_of_two_masters_has_authority(self):
        a, b = self.member("a", "master"), self.member("b", "master")
        c = self.member("c", "worker", "b")
        self.hears(c, "b", b, "(DIRECTIVE) ")
        self.hears(c, "a", a, "(suggestion) ")
        for side in (a, b):
            side.expect("also declared itself master", "err")

    def test_a_worker_that_names_no_master_takes_suggestions(self):
        a, b = self.member("a", "master"), self.member("b", "worker")
        self.hears(b, "a", a, "(suggestion) ")
        b.expect("named no master", "err")
        self.assertNotIn("(DIRECTIVE)", b.out)

    def test_the_rules_and_the_own_name_are_printed(self):
        side = self.member("a", "master")
        side.expect("Start each line with who it is for", "err")
        side.expect("You are ", "err")


class Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass
