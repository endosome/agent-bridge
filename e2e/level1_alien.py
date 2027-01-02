"""Level 1, alien: real processes on this machine. Gear 1 is the real thing;
gear 2 runs over loopback.

The shared scenarios write free text, which alien's grammar refuses. So here a
side wraps every typed line as `* =t <text>` and takes that head off again in
what it shows. The grammar is not loosened for the tests."""
import atexit
import json
import os
import re
import select
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import harness                                              # noqa: E402
from harness import ROOT, until                             # noqa: E402
from scenarios import Shared, Three                         # noqa: E402

HEAD = "* =t "
SHOWN = re.compile(r"(?m)^(\[[^\]]+\] \([^)]*\) )\* =t ")
LIMIT = 4096


def binary():
    chosen = os.environ.get("AGENT_BRIDGE_ALIEN_BIN")
    if chosen:
        return Path(chosen).resolve()
    found = [ROOT / "alien/target" / name / "alien"
             for name in ("x86_64-unknown-linux-musl/release", "release")]
    found = [path for path in found if path.is_file()]
    return max(found, key=lambda p: p.stat().st_mtime, default=None)


BINARY = binary()
SCRATCH = Path(tempfile.mkdtemp(prefix="e2e-al-"))
atexit.register(shutil.rmtree, SCRATCH, True)


class Wrapped(harness.Bridge):
    """A side whose typed lines and received lines are free text."""

    def write(self, text):
        super().write("\n".join(line if line.startswith("/") or not line else HEAD + line
                                for line in text.split("\n")))

    @property
    def out(self):
        return SHOWN.sub(r"\1", super().out)


class Alien(harness.Scenario):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="al-", dir=SCRATCH))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.env = {k: v for k, v in os.environ.items()
                    if not k.startswith(("AGENT_BRIDGE_", "ALIEN_"))}
        self.env.update(
            AGENT_BRIDGE_ALIEN_BIN=str(BINARY),
            AGENT_BRIDGE_ALIEN_DIR=str(self.tmp / "run"),
            XDG_CACHE_HOME=str(self.tmp / "cache"),
            XDG_STATE_HOME=str(self.tmp / "state"),
            AGENT_BRIDGE_SEND_LIMIT="6000")

    def command(self, which, role, master=None, extra=()):
        args = ["--channel", "alien"]
        args += ["--listen"] if which == "a" else ["--connect", "--name", which]
        if role:
            args += ["--role", role]
        if master:
            args += ["--master", "hub" if master == "a" else master]
        return args + list(extra), self.env

    def start(self, which, role=None, master=None, extra=(), env=None, cls=harness.Bridge,
              curl=False):
        args, default = self.command(which, role, master, extra)
        bridge = cls(args, env or default, curl)
        self.addCleanup(bridge.destroy)
        self.addCleanup(self.only_received_lines, bridge)
        return bridge


class Both(Shared, Alien):
    TOO_LONG = "A message is one line of at most 4096 characters."

    def side(self, which, role, curl=False):
        master = "a" if which == "b" and role == "worker" else None
        return self.start(which, role, master, cls=Wrapped, curl=curl)

    def limit(self, sender):
        return LIMIT - len(HEAD)

    def break_receive(self, a, b):
        raise NotImplementedError

    def test_two_masters_both_warn(self):
        a, b = self.pair(b="master")
        self.probe(a, b, "(suggestion) ")
        self.probe(b, a, "(suggestion) ")
        for side in (a, b):
            side.expect("also declared itself master", "err")

    def test_fatal_receive_error_exits_1(self):
        # For good: another process takes the name.
        a, b = self.pair()
        self.handshake(a, b)
        self.start("b", "worker", "a", cls=Wrapped)
        self.assertEqual(b.wait(), 1, b.dump())
        self.assertIn("Another process took this name", b.err)
        self.assertIn("Listener stopped.", b.err)

    def test_end_of_input_exits_0(self):
        b = self.side("b", "worker")
        args, env = self.command("a", "master")
        done = subprocess.run(["bash", str(ROOT / "agent-bridge.sh"), *args], env=env,
                              input=HEAD + "only line\n", capture_output=True, text=True,
                              timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)
        b.expect("(DIRECTIVE) only line")


class Group(Three, Alien):
    def member(self, which, role, master=None):
        return self.start(which, role, master, cls=Wrapped)

    def shown(self, which):
        return "hub" if which == "a" else which

    def grow(self, names):
        pass

    def test_the_rules_and_the_own_name_are_printed(self):
        side = self.member("a", "master")
        side.expect("Every line is: <to> <verb><tag> <text>", "err")
        side.expect("You are hub.", "err")


class Commands(Alien):
    """Sides that are driven by the alien commands, as the README tells an agent."""

    def join(self, name, role=None, master=None, extra=(), env=None):
        which = "a" if name == "hub" else name
        side = self.start(which, role, master, ("--no-stdin", *extra), env)
        side.expect(" send 'LINE'", "err")
        return side

    def team(self, *extra_hub, extra=()):
        hub = self.join("hub", "master", extra=extra_hub)
        bob = self.join("bob", "worker", "hub", extra)
        carol = self.join("carol", "worker", "hub", extra)
        # The master's role frames have arrived once a line reads as a directive.
        self.cmd("hub", "send", "* ~hello welcome")
        self.cmd("hub", "send", "bob,carol ~hello2 hello")
        time.sleep(1.3)
        return hub, bob, carol

    def cmd(self, who, *arguments, code=0, env=None, input=None):
        done = subprocess.run([str(BINARY), arguments[0], "--as", who, *arguments[1:]],
                              env=env or self.env, capture_output=True, text=True,
                              timeout=30, input=input, stdin=None if input is not None
                              else subprocess.DEVNULL)
        if code is not None:
            self.assertEqual(done.returncode, code,
                             f"{who} {arguments}: {done.stdout}{done.stderr}")
        return done

    def recv(self, who, timeout=5, **kwargs):
        return self.cmd(who, "recv", "--timeout", str(timeout), **kwargs).stdout

    def drain(self, *names):
        """Take what is waiting, so that a later recv shows only what is new."""
        for name in names:
            self.cmd("bob" if name == "hub" else "hub", "send", f"{name} =drain x")
            until(lambda: "=drain" in self.recv(name, 2, code=None), what="the drain")

    def background(self, who, *arguments):
        process = subprocess.Popen(
            [str(BINARY), arguments[0], "--as", who, *arguments[1:]], env=self.env,
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True)
        self.addCleanup(process.kill)
        return process

    # ---- lines, verdicts, claims -------------------------------------------

    def test_the_command_a_side_prints_works_as_printed(self):
        sides = [self.join("hub"), self.join("bob"),
                 self.join("hub", extra=("--room-name", "other"))]
        for side in sides:
            line = re.search(r"(?m)^Commands: (.*?)  \(also", side.err)[1]
            done = subprocess.run(line.replace("send 'LINE'", "who"), shell=True,
                                  env=self.env, capture_output=True, text=True, timeout=30)
            self.assertEqual(done.returncode, 0, f"{line}: {done.stderr}")

    # ---- lines, verdicts, claims -------------------------------------------

    def test_a_task_from_ask_to_finished(self):
        self.team()
        self.drain("hub", "bob")
        self.assertEqual(self.cmd("hub", "send", "bob !lint run ruff on src").stdout, "sent\n")
        self.assertIn("[hub] (DIRECTIVE) !lint run ruff on src\n", self.recv("bob"))
        self.assertEqual(self.cmd("bob", "send", "hub #lint").stdout, "claim won\n")
        self.cmd("bob", "send", "hub +lint 0 errors")
        got = self.recv("hub")
        self.assertIn("[bob] (suggestion) #lint\n[bob] (suggestion) +lint 0 errors\n", got)
        self.cmd("hub", "send", "* .lint")
        self.assertIn("[hub] (DIRECTIVE) * .lint\n", self.recv("bob"))
        refused = self.cmd("bob", "send", "hub =lint thanks", code=1)
        self.assertIn("lint is finished", refused.stderr)

    def test_the_first_claim_wins_and_the_loser_is_told(self):
        self.team()
        self.cmd("hub", "send", "bob,carol !build build it")
        self.assertEqual(self.cmd("bob", "send", "hub #build").stdout, "claim won\n")
        lost = self.cmd("carol", "send", "hub #build", code=3)
        self.assertEqual(lost.stdout, "claim lost to bob\n")
        self.assertIn("[carol] (suggestion; claim lost to bob) #build\n",
                      self.recv("hub", 1, code=None) + self.after_a_waker("hub"))

    def after_a_waker(self, name):
        self.cmd("bob", "send", f"{name} =wake up")
        return self.recv(name)

    def test_only_the_asker_finishes(self):
        self.team()
        self.cmd("hub", "send", "bob !x do it")
        warned = self.cmd("bob", "send", "* .x")
        self.assertEqual(warned.stdout, "sent; it changes nothing\n")
        self.assertIn("Only hub can finish x", warned.stderr)
        self.assertIn("(suggestion; changes nothing) * .x\n", self.recv("hub"))

    def test_a_line_is_one_argument_or_standard_input(self):
        self.team()
        for arguments in (("bob", "?x", "y"), ("*", "a.txt", ".x"), ()):
            done = self.cmd("hub", "send", *arguments, code=1)
            self.assertNotIn("sent", done.stdout)
        self.assertIn("A line is:", self.cmd("hub", "send", "hub", code=1).stderr)
        for bad, why in (("bob ?x", "needs text"), ("!role master", "!role"),
                         ("bob ?x :nope", "Unknown code"), ("bob ?x :tp many", "a number"),
                         ("hub ?x to me", "to yourself"), ("bob ?x a\nb", "one line")):
            self.assertIn(why, self.cmd("hub", "send", bad, code=1).stderr, bad)
        self.assertEqual(self.cmd("hub", "send", input="bob ?x * and # are safe here\n").stdout,
                         "sent\n")
        self.assertIn("?x * and # are safe here\n", self.recv("bob"))

    # ---- chorus, deadlines, waking -----------------------------------------

    def test_ask_returns_once_with_every_answer(self):
        self.team()
        self.drain("hub", "bob", "carol")
        asking = self.background("hub", "ask", "--timeout", "20", "bob,carol ?ready can you")
        for name in ("bob", "carol"):
            self.assertIn("?ready can you", self.recv(name, 10))
        self.cmd("carol", "send", "hub =ready soon")
        time.sleep(0.5)
        self.assertIsNone(asking.poll(), "it returned before every answer was in")
        self.cmd("bob", "send", "hub =ready yes")
        out, err = asking.communicate(timeout=10)
        self.assertEqual(asking.returncode, 0, err)
        self.assertEqual(out, "[carol] (suggestion) =ready soon\n"
                              "[bob] (suggestion) =ready yes\n")

    def test_ask_says_who_has_not_answered(self):
        self.team()
        asked = self.cmd("hub", "ask", "bob,carol,dan ?ready/1 can you", code=2)
        self.assertIn("dan is not connected", asked.stderr)
        self.assertIn("no answer on ready from bob, carol", asked.stderr)
        nobody = self.cmd("hub", "ask", "dan ?more/30 and you", code=2)
        self.assertIn("dan is not connected", nobody.stderr)

    def test_urgent_wakes_a_waiting_ask(self):
        self.team()
        self.drain("hub")
        asking = self.background("hub", "ask", "--timeout", "20", "bob ?x well")
        self.recv("bob", 10)
        self.cmd("carol", "send", "hub !!fire the disk is full")
        out, err = asking.communicate(timeout=10)
        self.assertIn("!!fire the disk is full", out)
        self.assertIn("no answer on x from bob", err)

    def test_a_deadline_that_passes_is_told_to_the_asker(self):
        self.team()
        self.drain("hub")
        self.cmd("hub", "send", "bob ?port/1 which port")
        got = self.recv("hub", 10)
        self.assertIn("(side) Deadline passed: no answer on port from bob in 1 s.", got)
        # An answer in time says nothing.
        self.cmd("hub", "send", "bob ?host/2 which host")
        self.cmd("bob", "send", "hub =host db1")
        self.assertIn("=host db1", self.recv("hub"))
        self.assertEqual(self.recv("hub", 3, code=2), "")

    def test_quiet_lines_wait_for_one_that_wakes(self):
        self.team()
        self.drain("bob")
        self.cmd("hub", "send", "bob ~news the build moved")
        self.cmd("hub", "pin", "branch", "multi-agent")
        self.assertEqual(self.recv("bob", 1, code=2), "")
        self.cmd("hub", "send", "bob ?ok all well")
        self.assertEqual(self.recv("bob"),
                         "[hub] (DIRECTIVE) ~news the build moved\n"
                         "[hub] (pin) branch = multi-agent\n"
                         "[hub] (DIRECTIVE) ?ok all well\n")
        refused = self.cmd("bob", "send", "hub =news noted", code=1)
        self.assertIn("only fyi", refused.stderr)

    def test_a_side_sees_what_is_for_it(self):
        hub, bob, carol = self.team()
        self.drain("hub", "carol")
        self.cmd("bob", "send", "hub ?private only for the hub")
        self.cmd("bob", "send", "* ?public for all")
        got = self.recv("carol")
        self.assertNotIn("private", got)
        self.assertIn("[bob] (suggestion) * ?public for all\n", got)
        # The master sees all, with whom it was for.
        self.drain("hub")
        self.cmd("bob", "send", "carol ?side between workers")
        self.assertIn("[bob] (suggestion) carol ?side between workers\n", self.recv("hub"))
        self.join("dan", extra=("--overhear",))
        self.cmd("bob", "send", "carol ?more between workers")
        self.assertIn("carol ?more", self.recv("dan"))

    def test_too_long_on_one_tag_warns(self):
        self.team()
        self.cmd("hub", "send", "bob ?x well")
        warned = [self.cmd("bob", "send", f"hub =x try {n}").stderr for n in range(11)]
        self.assertIn("without + - or .", warned[-1])
        self.assertNotIn("without", warned[0])

    def test_a_send_stopped_while_it_waits_for_the_limit_is_not_sent(self):
        env = dict(self.env, AGENT_BRIDGE_SEND_LIMIT="3")
        self.join("hub", env=env)
        self.join("bob", env=env)
        self.cmd("bob", "send", "hub ~a one")
        self.cmd("bob", "send", "hub ~a two")  # and the role line: three
        fourth = self.background("bob", "send", "hub ~a fourth")
        time.sleep(2)
        self.assertIsNone(fourth.poll(), "the limit holds it back")
        fourth.kill()
        fourth.wait()
        time.sleep(61)                          # the minute passes
        self.cmd("bob", "send", "hub ?a five")
        got = self.recv("hub")
        self.assertIn("?a five", got)
        self.assertNotIn("fourth", got)

    def test_a_name_taken_over_leaves_the_new_side_working(self):
        self.join("hub")
        first = self.join("bob")
        second = self.join("bob")
        self.assertEqual(first.wait(), 1, first.dump())
        self.assertIn("Another process took this name", first.err)
        time.sleep(1)
        self.assertIsNone(second.status, second.dump())
        self.cmd("hub", "send", "bob ?x there")
        self.assertIn("?x there", self.recv("bob"))

    def test_a_line_that_may_have_gone_exits_4(self):
        hub = self.join("hub")
        self.join("bob")
        os.killpg(hub.pid, signal.SIGSTOP)
        try:
            sending = self.background("bob", "send", "hub ~a one")
            time.sleep(0.5)
            self.assertIsNone(sending.poll())
        finally:
            os.killpg(hub.pid, signal.SIGKILL)
        _, err = sending.communicate(timeout=30)
        self.assertEqual(sending.returncode, 4, err)
        self.assertIn("May not have been sent", err)

    # ---- who, board, shorthand, dialects ------------------------------------

    def test_who_says_listening_or_busy(self):
        self.team()
        waiting = self.background("bob", "recv", "--timeout", "10")
        until(lambda: "bob listening, carol busy" in self.cmd("hub", "who").stdout,
              what="bob to be listening")
        waiting.kill()
        self.cmd("carol", "quit")
        until(lambda: "carol not connected" in self.cmd("hub", "who").stdout,
              what="carol to be gone")

    def test_the_board_keeps_facts_for_late_joiners(self):
        self.team()
        self.assertEqual(self.cmd("bob", "pin", "branch", "multi-agent").stdout,
                         "pinned branch\n")
        refused = self.cmd("carol", "pin", "branch", "main", code=1)
        self.assertIn("only they replace it", refused.stderr)
        self.cmd("bob", "pin", "branch", "alien-speak")
        self.join("dan")
        self.assertEqual(self.cmd("dan", "board", "branch").stdout,
                         "branch = alien-speak  (pinned by bob)\n")
        self.cmd("dan", "board", "nothing", code=2)

    def test_phrases_dialects_slang_and_shorthand(self):
        dialect = self.tmp / "farm.tsv"
        dialect.write_text("# machines\nfrom code\nso\t{p} is so\n")
        hub, bob, carol = self.team("--dialect", str(dialect),
                                    "--slang-file", str(self.tmp / "slang.tsv"))
        eve = self.join("eve", "worker", "hub", ("--speak", "farm", "--read", "short"))
        bob.expect("farm\n  :so  {p} is so", "err")
        self.drain("hub", "eve")
        self.cmd("eve", "send", "hub +deploy :so db1 :lc")
        self.assertIn("+deploy db1 is so; lint is clean\n", self.recv("hub"))
        self.cmd("bob", "send", "eve +t :tp 41 :ci ab12cd")
        self.assertIn("(suggestion) +t :tp 41 :ci ab12cd\n", self.recv("eve"))
        # Slang: one meaning for a code, said who coined it, once.
        self.assertEqual(self.cmd("carol", "coin", "gg", "good to go with {n}").stdout,
                         "coined :gg\n")
        taken = self.cmd("bob", "coin", "gg", "something else", code=1)
        self.assertIn("keeps its first one", taken.stderr)
        self.cmd("bob", "coin", "tp", "no", code=1)
        self.cmd("carol", "send", "bob =q :gg 4")
        self.cmd("carol", "send", "bob =q :gg 5")
        got = self.recv("bob")
        self.assertIn("[carol] (coined) :gg = good to go with {n}\n", got)
        self.assertIn("[carol] (suggestion; phrase by carol) =q good to go with 4\n", got)
        self.assertIn("[carol] (suggestion) =q good to go with 5\n", got)
        self.assertEqual((self.tmp / "slang.tsv").read_text(),
                         "# by carol\ngg\tgood to go with {n}\n")
        # Private shorthand is expanded by the writer.
        self.cmd("bob", "def", "t1", "tests/test_tailcat.py")
        self.cmd("bob", "send", "carol ?look :tr :t1")
        self.assertIn("?look the tests in tests/test_tailcat.py pass\n", self.recv("carol"))
        self.assertIn("Unknown code", self.cmd("carol", "send", "bob ?x :t1", code=1).stderr)

    def test_one_speaks_of_machines_and_the_other_of_code(self):
        self.join("hub", "master")
        self.join("bob", "worker", "hub", ("--speak", "ops"))
        self.drain("hub", "bob")
        self.cmd("bob", "send", "hub +out :du web1 :cp ab12cd")
        self.assertIn("+out web1 is deployed, but I have not checked that it works; "
                      "committed and pushed as ab12cd\n", self.recv("hub"))
        # A code of a book that this side does not speak is refused, not guessed.
        self.assertIn("Unknown code", self.cmd("hub", "send", "bob ?x :du web1", code=1).stderr)

    # ---- cargo ---------------------------------------------------------------

    def boxes(self, name):
        out, inbox = self.tmp / f"{name}-out", self.tmp / f"{name}-in"
        out.mkdir()
        inbox.mkdir()
        return out, inbox, ("--cargo-out", str(out), "--cargo-in", str(inbox))

    def test_cargo_crosses_beside_its_line(self):
        hub_out, hub_in, hub_args = self.boxes("hub")
        bob_out, bob_in, bob_args = self.boxes("bob")
        carol_out, carol_in, carol_args = self.boxes("carol")
        self.join("hub", "master", extra=hub_args)
        self.join("bob", "worker", "hub", bob_args)
        self.join("carol", "worker", "hub", carol_args)
        self.join("dan")
        data = os.urandom(1 << 20)
        (bob_out / "log.txt").write_bytes(data)
        sent = self.cmd("bob", "send", "--cargo", "log.txt", "hub,dan +lint 0 errors")
        self.assertEqual(sent.stdout, "sent, with a file of 1.0 MB\n")
        got = self.recv("hub")
        note = re.search(r"cargo (\S+), 1\.0 MB, ([0-9a-f]{8})\) \S* ?\+lint 0 errors", got)
        self.assertTrue(note, got)
        self.assertEqual(note[1], "bob-lint-1")
        self.assertEqual((hub_in / note[1]).read_bytes(), data)
        # Only an addressee stores it; one without the directories cannot.
        self.assertEqual(list(carol_in.iterdir()), [])
        self.assertIn("cargo not accepted here, 1.0 MB", self.recv("dan"))
        self.cmd("bob", "send", "--cargo", "log.txt", "hub +lint again")
        self.assertIn("cargo bob-lint-2", self.recv("hub"))

    def test_cargo_takes_only_plain_files_from_its_directory(self):
        bob_out, _, bob_args = self.boxes("bob")
        self.join("hub")
        self.join("bob", extra=bob_args)
        secret = self.tmp / "secret"
        secret.write_text("no")
        (bob_out / "link").symlink_to(secret)
        os.link(secret, bob_out / "hard")
        (bob_out / "dir").mkdir()
        os.mkfifo(bob_out / "fifo")
        (bob_out / "big").write_bytes(b"x" * ((4 << 20) + 1))
        for name in ("link", "hard", "dir", "fifo", "big", "../secret", str(secret), "..", "none"):
            done = self.cmd("bob", "send", "--cargo", name, "hub ~x y", code=1)
            self.assertNotIn("sent", done.stdout, name)
        self.assertIn("Cargo is off", self.cmd("hub", "send", "--cargo", "x", "bob ~x y",
                                               code=1).stderr)

    # ---- restarts, kills, slow and hostile sides ----------------------------

    def test_a_restarted_hub_starts_a_new_session(self):
        hub, bob, carol = self.team()
        self.cmd("bob", "pin", "branch", "main")
        self.cmd("hub", "send", "bob,carol !build go")
        self.cmd("bob", "send", "hub #build")
        self.cmd("hub", "quit")
        hub.wait()
        bob.expect("No connection to the hub. Joining again.", "err")
        self.assertIn("Not connected", self.cmd("bob", "send", "hub ~x y", code=1).stderr)
        self.join("hub", "master")
        bob.expect("The hub restarted: numbers, claims, board and slang of before are void.",
                   "err")
        until(lambda: "carol" in self.cmd("bob", "who").stdout, what="carol again")
        self.cmd("bob", "board", "branch", code=2)
        self.cmd("hub", "send", "carol !build go")
        self.assertEqual(self.cmd("carol", "send", "hub #build").stdout, "claim won\n")
        self.assertIn("Lines may have been missed", self.recv("bob", 5, code=None)
                      + bob.err)

    def test_kill_9_of_a_side_and_of_the_hub(self):
        hub, bob, carol = self.team()
        os.killpg(carol.pid, signal.SIGKILL)
        until(lambda: "carol not connected" in self.cmd("hub", "who").stdout,
              what="carol to be gone")
        self.assertIn("is not connected", self.cmd("hub", "send", "carol ~x y").stderr)
        carol = self.join("carol", "worker", "hub")
        bob.expect("The connection of carol was replaced. Lines may have been missed.", "err")
        self.cmd("hub", "send", "carol ?back are you")
        self.assertIn("?back are you", self.recv("carol"))

        asking = self.background("bob", "ask", "carol ?x well")
        self.recv("carol")
        os.killpg(hub.pid, signal.SIGKILL)
        bob.expect("No connection to the hub. Joining again.", "err")
        self.join("hub", "master")
        bob.expect("The hub restarted", "err")
        until(lambda: "carol" in self.cmd("bob", "who").stdout, what="carol again")
        self.cmd("bob", "send", "carol ~y z")
        asking.kill()

    def test_a_killed_command_loses_no_line(self):
        self.team()
        self.drain("bob")
        waiting = self.background("bob", "recv", "--timeout", "30")
        time.sleep(0.3)
        waiting.kill()
        waiting.wait()
        self.cmd("hub", "send", "bob ?x still there")
        self.assertIn("?x still there", self.recv("bob"))

    def test_a_side_that_does_not_keep_up_is_cut_off(self):
        hub, bob, carol = self.team()
        self.drain("carol")
        os.killpg(carol.pid, signal.SIGSTOP)
        stopped = True
        try:
            long = "x" * 4000
            for number in range(700):
                done = self.cmd("bob", "send", f"hub ~flood {long}", code=None)
                if number % 50 == 0 and "carol does not keep up" in hub.err:
                    break
            hub.expect("carol does not keep up. Its connection is dropped.", "err")
            self.assertEqual(done.returncode, 0, "the others are not held up")
        finally:
            if stopped:
                os.killpg(carol.pid, signal.SIGCONT)
        carol.expect("This side did not keep up and was cut off. Joining again.", "err")
        carol.expect("Lines may have been missed", "err")
        until(lambda: "carol" in self.cmd("hub", "who").stdout, what="carol again")

    def hostile(self, name):
        """Joins the ring as a process of this user can, and gives its memory."""
        run = Path(self.env["AGENT_BRIDGE_ALIEN_DIR"]) / "default"
        token = (run / "token").read_text()
        link = socket.socket(socket.AF_UNIX)
        link.connect(str(run / "s"))
        link.sendall(f"alien 1\n{token}\n{name}\nabc\n0\n".encode())
        message, fds, _, _ = socket.recv_fds(link, 600, 4)
        self.assertTrue(message.startswith(b"ok\n"), message)
        self.addCleanup(link.close)
        for fd in fds:
            self.addCleanup(os.close, fd)
        return link, fds

    @unittest.skipUnless(hasattr(socket, "recv_fds"), "needs Python 3.9")
    def test_a_hostile_process_on_the_ring_harms_only_itself(self):
        import mmap
        import random
        hub, bob, carol = self.team()
        chance = random.Random(5)
        for attempt in range(8):
            link, fds = self.hostile(f"evil{attempt}")
            memory = mmap.mmap(fds[0], 0)
            with self.assertRaises(OSError):
                os.ftruncate(fds[0], 10)            # sealed: nobody shrinks it
            up = 640                                # the data of the ring to the hub
            for offset in range(0, 4096, 8):
                memory[up + offset:offset + up + 8] = chance.getrandbits(
                    64 if attempt % 2 else 8).to_bytes(8, "little")
            memory[0:8] = (chance.choice([8, 64, 4096, 1 << 40, 7])).to_bytes(8, "little")
            os.write(fds[2], (1).to_bytes(8, "little"))
            time.sleep(0.2)
            memory.close()
        self.cmd("hub", "send", "bob ?alive still")
        self.assertIn("?alive still", self.recv("bob"))

    def test_joining_needs_the_token_and_a_free_name(self):
        self.join("hub")
        wrong = self.start("bob", extra=("--no-stdin",),
                           env=dict(self.env, AGENT_BRIDGE_ALIEN_TOKEN="00"))
        self.assertEqual(wrong.wait(), 1)
        self.assertIn("Wrong token.", wrong.err)
        args, env = self.command("peer", None)
        done = subprocess.run(["bash", str(ROOT / "agent-bridge.sh"), *args], env=env,
                              capture_output=True, text=True, timeout=60,
                              stdin=subprocess.DEVNULL)
        self.assertNotEqual(done.returncode, 0)
        second = self.start("a", extra=("--no-stdin",))
        self.assertEqual(second.wait(), 1)
        self.assertIn("A hub already runs in this room", second.err)
        run = Path(self.env["AGENT_BRIDGE_ALIEN_DIR"])
        self.assertEqual(run.stat().st_mode & 0o777, 0o700)
        self.assertEqual((run / "default" / "token").stat().st_mode & 0o777, 0o600)

    # ---- the tool server, practice, measurements ----------------------------

    def server(self, name, *options):
        process = subprocess.Popen(
            [str(BINARY), "serve", "--as", name, *options], env=self.env, text=True,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        self.addCleanup(process.kill)
        counter = [0]

        def call(method, params=None):
            counter[0] += 1
            process.stdin.write(json.dumps({"jsonrpc": "2.0", "id": counter[0],
                                            "method": method, "params": params or {}}) + "\n")
            process.stdin.flush()
            answer = json.loads(process.stdout.readline())
            self.assertEqual(answer["id"], counter[0])
            return answer

        def tool(tool_name, **arguments):
            result = call("tools/call", {"name": tool_name, "arguments": arguments})["result"]
            return result["content"][0]["text"], result["isError"]

        call("initialize", {"protocolVersion": "2025-06-18"})
        process.stdin.write('{"jsonrpc":"2.0","method":"notifications/initialized"}\n')
        return call, tool

    def test_the_tool_server(self):
        self.team()
        self.drain("hub", "bob")
        call, hub = self.server("hub")
        _, bob = self.server("bob")
        names = [t["name"] for t in call("tools/list")["result"]["tools"]]
        self.assertTrue({"send", "ask", "recv", "who", "board", "pin", "coin", "def"}
                        <= set(names))
        self.assertEqual(call("nothing")["error"]["code"], -32601)
        self.assertEqual(hub("send", line="bob ?x well"), ("sent", False))
        self.assertEqual(bob("recv", timeout=5), ("[hub] (DIRECTIVE) ?x well", False))
        text, failed = bob("send", line="nonsense")
        self.assertTrue(failed)
        self.assertIn("A line is:", text)
        self.assertEqual(bob("quit")[1], True)          # not offered as a tool
        self.assertEqual(bob("recv", timeout=1), ("(side) nothing new.", False))
        self.assertIn("my lines", hub("lat")[0])

    def raw_server(self, name, *options):
        process = subprocess.Popen([str(BINARY), "serve", "--as", name, *options], env=self.env,
                                   text=True, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        self.addCleanup(process.stdin.close)
        self.addCleanup(process.stdout.close)
        self.addCleanup(process.wait)
        self.addCleanup(process.kill)

        def say(method, number=None, **params):
            message = {"jsonrpc": "2.0", "method": method, "params": params}
            if number is not None:
                message["id"] = number
            process.stdin.write(json.dumps(message) + "\n")
            process.stdin.flush()

        def recv(number, timeout=20):
            say("tools/call", number, name="recv", arguments={"timeout": timeout})

        def heard():
            answer = json.loads(process.stdout.readline())
            return answer["id"], answer["result"]["content"][0]["text"]

        return process, say, recv, heard

    def test_a_cancelled_call_loses_no_line(self):
        self.team()
        self.drain("bob")
        for number, options in ((1, ()), (11, ("--spin",))):
            _, say, recv, heard = self.raw_server("bob", *options)
            recv(number)
            until(lambda: "bob listening" in self.cmd("hub", "who").stdout, what="bob waits")
            say("notifications/cancelled", requestId=number)
            until(lambda: "bob busy" in self.cmd("hub", "who").stdout, what="bob waits no more")
            self.cmd("hub", "send", f"bob ?x{number} still there")
            recv(number + 1)
            # No answer to the cancelled call comes first.
            self.assertEqual(heard(), (number + 1, f"[hub] (DIRECTIVE) ?x{number} still there"))

    def test_a_line_that_meets_its_cancellation_is_not_lost(self):
        self.team()
        self.drain("bob")
        _, say, recv, heard = self.raw_server("bob")
        got = []
        for number in range(1, 41):
            recv(number)
            time.sleep(0.01)
            line = self.background("hub", "send", f"bob ?x{number} now")
            time.sleep((number % 10) / 1000)
            say("notifications/cancelled", requestId=number)
            self.assertEqual(line.wait(10), 0)
        recv(99, timeout=2)
        number = None
        while number != 99:
            number, text = heard()
            # A client may drop an answer that crossed its cancellation: such a line
            # was handed over, so it counts once here, and it must not come again.
            got += text.split("\n")
        recv(100, timeout=1)
        got += heard()[1].split("\n")
        for number in range(1, 41):
            self.assertEqual(sum(f"?x{number} now" in line for line in got), 1, (number, got))

    def test_a_cancellation_that_is_there_first_wins(self):
        self.team()
        self.drain("bob")
        process, say, recv, heard = self.raw_server("bob")
        for number in range(1, 13):
            recv(number)
            until(lambda: "bob listening" in self.cmd("hub", "who").stdout, what="bob waits")
            process.send_signal(signal.SIGSTOP)
            say("notifications/cancelled", requestId=number)
            self.cmd("hub", "send", f"bob ?x{number} now")
            process.send_signal(signal.SIGCONT)
            recv(number + 100, timeout=5)
            self.assertEqual(heard(), (number + 100, f"[hub] (DIRECTIVE) ?x{number} now"))

    def test_a_client_that_closes_its_end_takes_no_line_with_it(self):
        self.team()
        self.drain("bob")
        process, _, recv, _ = self.raw_server("bob")
        recv(1)
        until(lambda: "bob listening" in self.cmd("hub", "who").stdout, what="bob waits")
        process.stdin.close()
        self.assertEqual(process.wait(10), 0)
        self.cmd("hub", "send", "bob ?y still there")
        self.assertIn("?y still there", self.recv("bob"))

    def test_a_call_cancelled_before_it_began_and_a_client_that_goes(self):
        self.team()
        self.drain("bob")
        process, say, recv, heard = self.raw_server("bob")
        recv(1)
        recv(2)
        say("ping", 3)
        say("notifications/cancelled", requestId=2)
        say("notifications/cancelled", requestId=1)
        self.assertEqual(json.loads(process.stdout.readline())["id"], 3)
        recv(4)
        until(lambda: "bob listening" in self.cmd("hub", "who").stdout, what="bob waits")
        process.stdout.close()
        self.assertEqual(process.wait(10), 0)
        self.cmd("hub", "send", "bob ?y still there")
        self.assertIn("?y still there", self.recv("bob"))

    def test_sides_that_never_sleep(self):
        hub = self.join("hub", "master", extra=("--spin",))
        bob = self.join("bob", "worker", "hub", ("--spin",))
        _, asker = self.server("hub", "--spin")
        call, heard = self.server("bob", "--spin")
        self.assertEqual(asker("send", line="bob ?x well"), ("sent", False))
        self.assertIn("?x well", heard("recv", timeout=5)[0])
        # A request that the server has to hold and one already behind it.
        self.assertIn("my lines", asker("lat")[0])
        self.assertEqual(heard("recv", timeout=1), ("(side) nothing new.", False))
        self.cmd("bob", "quit")
        self.assertEqual(bob.wait(), 0, bob.dump())
        self.cmd("hub", "quit")
        self.assertEqual(hub.wait(), 0, hub.dump())

    def test_practice_needs_no_room(self):
        run = lambda *a: subprocess.run([str(BINARY), "practice", *a], env=self.env,
                                        capture_output=True, text=True, timeout=10)
        self.assertIn("Five situations", run().stdout)
        self.assertEqual(run("2", "hub #lint").returncode, 0)
        wrong = run("3", "hub =lint done")
        self.assertEqual(wrong.returncode, 1)
        self.assertIn("The verb for this is +", wrong.stdout)


def free_port():
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


class Relay:
    """One network path: passes datagrams on, in the directions that are open."""

    def __init__(self, port):
        self.hub, self.up, self.down = ("127.0.0.1", port), True, True
        self.near, self.far = (socket.socket(socket.AF_INET, socket.SOCK_DGRAM) for _ in "ab")
        for end in (self.near, self.far):
            end.bind(("127.0.0.1", 0))
        self.port, self.side = self.near.getsockname()[1], None
        threading.Thread(target=self.run, daemon=True).start()

    def run(self):
        while True:
            for end in select.select([self.near, self.far], [], [])[0]:
                try:
                    data, sender = end.recvfrom(2048)
                    if end is self.near:
                        self.side = sender
                        if self.up:
                            self.far.sendto(data, self.hub)
                    elif self.down and self.side:
                        self.near.sendto(data, self.side)
                except OSError:
                    pass            # nobody listens there yet


class Network(Commands):
    """Gear 2 over loopback: the remote side has its own socket directory and
    key, as a second machine would."""

    def setUp(self):
        super().setUp()
        self.port, self.ports = free_port(), None
        self.keys = {name: self.key(name) for name in ("hub", "rem", "far")}
        self.hub_args = ["--udp", f"127.0.0.1:{self.port}",
                         "--peer-key", f"rem={self.keys['rem'][1]}",
                         "--peer-key", f"far={self.keys['far'][1]}"]

    def key(self, name):
        path = self.tmp / f"{name}.key"
        env = dict(self.env, AGENT_BRIDGE_ALIEN_KEY=str(path))
        public = subprocess.run([str(BINARY), "genkey"], env=env, capture_output=True,
                                text=True, check=True, timeout=10).stdout.strip()
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        return path, public

    def machine(self, name, **extra):
        env = dict(self.env, AGENT_BRIDGE_ALIEN_KEY=str(self.keys[name][0]),
                   AGENT_BRIDGE_ALIEN_DIR=str(self.tmp / f"run-{name}"))
        env.update(extra)
        return env

    def hub(self, role="master", extra=(), **env):
        return self.join("hub", role, extra=(*self.hub_args, *extra),
                         env=dict(self.env, AGENT_BRIDGE_ALIEN_KEY=str(self.keys["hub"][0]), **env))

    def remote(self, name, role="worker", master="hub", extra=(), **env):
        args = ["--channel", "alien", "--connect", "--no-stdin",
                "--hub-key", self.keys["hub"][1], "--role", role]
        for port in self.ports or [self.port]:
            args += ["--udp", f"127.0.0.1:{port}"]
        if master:
            args += ["--master", master]
        side = self.spawn(args + list(extra), self.machine(name, **env))
        side.expect(" send 'LINE'", "err", seconds=30)
        return side

    def far_cmd(self, name, *arguments, **kwargs):
        return self.cmd(name, *arguments, env=self.machine(name), **kwargs)

    def far_recv(self, name, timeout=10, **kwargs):
        return self.far_cmd(name, "recv", "--timeout", str(timeout), **kwargs).stdout

    def exchange(self, loss="0"):
        self.hub(AGENT_BRIDGE_ALIEN_TEST_LOSS=loss)
        self.remote("rem", AGENT_BRIDGE_ALIEN_TEST_LOSS=loss)
        self.cmd("hub", "send", "rem ~hi hello")
        time.sleep(2)
        for number in range(30):
            self.cmd("hub", "send", f"rem ~n line {number}")
        self.cmd("hub", "send", "rem !go do it")
        got = self.far_recv("rem")
        self.assertIn("[hub] (DIRECTIVE) !go do it", got)
        self.assertEqual(re.findall(r"~n line (\d+)", got), [str(n) for n in range(30)])
        self.assertEqual(self.far_cmd("rem", "send", "hub #go").stdout, "claim won\n")
        self.far_cmd("rem", "send", "hub +go done")
        got = self.recv("hub", 10)
        self.assertIn("[rem] (suggestion) +go done", got)

    def test_labels_claims_and_order_between_machines(self):
        self.exchange()

    def test_the_same_with_a_fifth_of_the_packets_lost(self):
        self.exchange(loss="20")

    def cargo(self, loss):
        out = {name: self.tmp / f"{name}-out" for name in ("rem", "hub")}
        inbox = {name: self.tmp / f"{name}-in" for name in ("rem", "hub")}
        for path in (*out.values(), *inbox.values()):
            path.mkdir()
        boxes = lambda n: ("--cargo-out", str(out[n]), "--cargo-in", str(inbox[n]))
        self.hub(extra=boxes("hub"), AGENT_BRIDGE_ALIEN_TEST_LOSS=loss)
        self.remote("rem", extra=boxes("rem"), AGENT_BRIDGE_ALIEN_TEST_LOSS=loss)
        data = os.urandom(1 << 20)
        (out["rem"] / "up").write_bytes(data)
        (out["hub"] / "down").write_bytes(data[::-1])
        self.far_cmd("rem", "send", "--cargo", "up", "hub +up here")
        self.assertIn("cargo rem-up-1, 1.0 MB", self.recv("hub", 20))
        self.assertEqual((inbox["hub"] / "rem-up-1").read_bytes(), data)
        self.cmd("hub", "send", "--cargo", "down", "rem =down here")
        self.assertIn("cargo hub-down-1, 1.0 MB", self.far_recv("rem", 20))
        self.assertEqual((inbox["rem"] / "hub-down-1").read_bytes(), data[::-1])

    def test_cargo_between_machines(self):
        self.cargo("0")

    def test_cargo_between_machines_with_loss(self):
        self.cargo("5")

    def test_a_name_without_a_key_is_no_master_for_another_machine(self):
        self.hub(role="worker")
        self.join("boss", "master")
        rem = self.remote("rem", master="boss")
        rem.expect("It is not taken as your master", "err")
        self.cmd("boss", "send", "rem !x obey")
        got = self.far_recv("rem")
        self.assertIn("[boss] (suggestion) !x obey", got)
        self.assertNotIn("DIRECTIVE", got)

    def test_one_key_may_direct_another(self):
        self.hub(role="worker")
        self.remote("far", role="master", master=None)
        self.remote("rem", master="far")
        time.sleep(1.5)
        self.far_cmd("far", "send", "rem !x obey")
        self.assertIn("[far] (DIRECTIVE) !x obey", self.far_recv("rem"))

    def test_a_lost_hub_and_a_new_one(self):
        hub = self.hub()
        rem = self.remote("rem")
        self.cmd("hub", "quit")
        hub.wait()
        rem.expect("No connection to the hub. Joining again.", "err")
        self.hub()
        rem.expect("The hub restarted", "err", seconds=40)
        self.cmd("hub", "send", "rem ?x back")
        self.assertIn("?x back", self.far_recv("rem"))

    def test_a_remote_side_that_leaves_is_seen_to_leave(self):
        self.hub()
        rem = self.remote("rem")
        until(lambda: "rem busy" in self.cmd("hub", "who").stdout, what="rem")
        self.far_cmd("rem", "quit")
        self.assertEqual(rem.wait(), 0)
        # By its goodbye, not by twenty seconds of silence.
        until(lambda: "rem not connected" in self.cmd("hub", "who").stdout, 5, "rem gone")

    def test_a_second_process_with_one_key_stops_the_older(self):
        self.hub()
        first = self.remote("rem")
        second = self.remote("rem", AGENT_BRIDGE_ALIEN_DIR=str(self.tmp / "run-rem2"))
        self.assertEqual(first.wait(60), 1, first.dump())
        self.assertIn("Another process took this name", first.err)
        until(lambda: "rem busy" in self.cmd("hub", "who").stdout, what="rem")
        env = self.machine("rem", AGENT_BRIDGE_ALIEN_DIR=str(self.tmp / "run-rem2"))

        def heard():
            self.cmd("hub", "send", "rem ?x there")
            done = self.cmd("rem", "recv", "--timeout", "3", env=env, code=None)
            return "?x there" in done.stdout

        until(heard, 60, "the newer side to hear")
        self.assertIsNone(second.status, second.dump())

    def two_paths(self):
        """A second address at the hub, and a relay that can be cut on each path."""
        second = free_port()
        self.hub_args += ["--udp", f"127.0.0.1:{second}"]
        relays = [Relay(self.port), Relay(second)]
        self.ports = [relay.port for relay in relays]
        return relays

    def test_two_paths_and_one_of_them_dead_from_the_start(self):
        self.two_paths()
        self.exchange(loss="100,0")

    def test_two_paths_that_both_lose_packets(self):
        self.two_paths()
        self.exchange(loss="30,30")

    def test_a_first_path_that_works_only_towards_the_hub(self):
        # The hub's answer to the handshake is lost there: it must use the other.
        self.two_paths()[0].down = False
        self.exchange()

    def test_a_path_that_dies_and_comes_back(self):
        first, second = self.two_paths()
        hub, rem = self.hub(), self.remote("rem")
        for dead, number in ((first, 1), (second, 2)):
            time.sleep(1.5)             # both are known to both ends by now
            dead.up = dead.down = False
            began = time.monotonic()
            self.cmd("hub", "send", f"rem ?x{number} there")
            self.assertEqual(self.far_recv("rem"), f"[hub] (DIRECTIVE) ?x{number} there\n")
            self.far_cmd("rem", "send", f"hub =x{number} yes")
            self.assertEqual(self.recv("hub", 10), f"[rem] (suggestion) =x{number} yes\n")
            self.assertLess(time.monotonic() - began, 3, "a dead path delayed a line")
            hub.expect(f"Path {number} to rem is silent", "err")
            rem.expect(f"Path {number} to the hub is silent", "err")
            dead.up = dead.down = True
            hub.expect(f"Path {number} to rem is back", "err")
            rem.expect(f"Path {number} to the hub is back", "err")
        self.assertNotIn("Joining again", rem.err)

    def test_one_path_to_a_hub_with_two_is_not_called_a_failure(self):
        self.two_paths()
        self.ports = self.ports[:1]
        hub, _ = self.hub(), self.remote("rem")
        hub.expect("Path 2 to rem has carried nothing yet", "err")
        self.assertNotIn("is silent", hub.err)

    def test_a_side_that_comes_back_finds_both_paths_well(self):
        self.two_paths()
        hub, rem = self.hub(), self.remote("rem")
        time.sleep(1.5)
        self.far_cmd("rem", "quit")
        rem.wait()
        time.sleep(4)
        self.remote("rem")
        time.sleep(5)
        self.assertNotIn("Path ", hub.err)

    def test_at_most_two_paths(self):
        side = self.spawn(["--channel", "alien", "--connect", "--hub-key", self.keys["hub"][1],
                           *["--udp", "127.0.0.1:9"] * 3], self.machine("rem"))
        self.assertEqual(side.wait(), 1)
        self.assertIn("at most", side.err)

    def test_an_unlisted_key_reaches_nothing(self):
        self.hub()
        stranger = self.key("stranger")
        self.keys["stranger"] = stranger
        side = self.spawn(["--channel", "alien", "--connect", "--no-stdin",
                           "--udp", f"127.0.0.1:{self.port}",
                           "--hub-key", self.keys["hub"][1]], self.machine("stranger"))
        time.sleep(3)
        self.assertNotIn("You are", side.err)
        self.assertNotIn("stranger", self.cmd("hub", "who").stdout)


# The Network class inherits the helpers of Commands, not its scenarios.
for _name in [n for n in dir(Commands) if n.startswith("test_")]:
    if _name not in vars(Network):
        setattr(Network, _name, None)


def main():
    if BINARY is None or not BINARY.is_file():
        print("SKIPPED: every alien scenario. Build the program first: "
              "cargo build --release --manifest-path alien/Cargo.toml", file=sys.stderr)
        return 1 if os.environ.get("CI") else harness.NO_MATCH
    return harness.run(Both, Group, Commands, Network, workers=6)


if __name__ == "__main__":
    sys.exit(main())
