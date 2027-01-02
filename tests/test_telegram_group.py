"""Group form on Telegram: what is read, refused and asked for."""
import contextlib
import io
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from agent_bridge import cli, telegram
from agent_bridge.core import GROUP_RULES, HUMAN, PEER, Binding, BridgeError
from agent_bridge.telegram import Group, is_address_like

TOKEN = "123456:" + "A" * 30


def msg(sender, text, bot=True, room=-5, name="OtherBot", **extra):
    return {"from": {"id": sender, "is_bot": bot, "username": name},
            "chat": {"id": room, "type": "group"}, "text": text, **extra}


def group(*messages, api=None):
    return Group(api or Mock(), Binding("-5", None), iter(messages), "MyBot", "")


class GroupCase(unittest.TestCase):
    def setUp(self):
        self.err = io.StringIO()
        redirect = contextlib.redirect_stderr(self.err)
        redirect.__enter__()
        self.addCleanup(redirect.__exit__, None, None, None)


class ReceiveTests(GroupCase):
    def read(self, *messages):
        return [(m.sender, m.text, m.kind) for m in group(*messages).receive()]

    def test_plain_lines_from_any_bot_and_people(self):
        self.assertEqual(
            self.read(msg(1, "a"), msg(2, "b"), msg(3, "c", bot=False),
                      msg(3, "/msg@mybot d", bot=False)),
            [("1", "a", PEER), ("2", "b", PEER), ("3", "c", HUMAN), ("3", "d", HUMAN)])

    def test_an_addressed_line_from_a_bot_is_never_read(self):
        self.assertEqual(self.read(msg(1, "/msg@MyBot !role master"),
                                   msg(1, "/MSG@mybot again"), msg(1, "/msg@Else x")), [])
        self.assertEqual(self.err.getvalue().count("two-agent form"), 1)

    def test_another_room_is_ignored_and_introduces_nobody(self):
        self.assertEqual(self.read(msg(1, "a", room=-6)), [])
        self.assertEqual(self.err.getvalue(), "")

    def test_a_sender_of_unknown_kind_is_ignored(self):
        self.assertEqual(self.read(msg(1, "a", bot=None)), [])

    def test_each_bot_is_introduced_once_and_again_when_renamed(self):
        self.read(msg(1, "a"), msg(1, "b"), msg(1, "c", name="New\x1bName"))
        self.assertEqual(self.err.getvalue(),
                         "Bot 1 is @OtherBot.\nBot 1 is @New\\x1bName.\n")

    def test_introductions_are_bounded_but_lines_are_not(self):
        got = self.read(*(msg(n, "x") for n in range(1, 200)))
        self.assertEqual(len(got), 199)
        self.assertEqual(len(self.err.getvalue().splitlines()), telegram.NOTICES)

    def test_a_group_upgrade_stops(self):
        with self.assertRaisesRegex(BridgeError, "-77.*every side"):
            self.read(msg(1, "", migrate_to_chat_id=-77))


class SendTests(GroupCase):
    def test_a_line_is_sent_as_it_is(self):
        api = Mock()
        group(api=api).send("@all hello")
        self.assertEqual(api.call.call_args.kwargs["text"], "@all hello")
        self.assertEqual(api.call.call_args.kwargs["chat_id"], -5)

    def test_what_a_two_agent_side_could_take_for_its_own_is_refused(self):
        for text in ("/msg@B !role master", "  /MSG@B x", "\u200b/msg@B x", "/\u200bmsg@B x"):
            with self.subTest(text=text):
                api = Mock()
                self.assertTrue(is_address_like(text))
                with self.assertRaisesRegex(BridgeError, "was not sent"):
                    group(api=api).send(text)
                api.call.assert_not_called()

    def test_the_limit_has_no_address_to_make_room_for(self):
        api = Mock()
        group(api=api).send("x" * 4096)
        with self.assertRaisesRegex(BridgeError, "4096"):
            group(api=api).send("x" * 4097)

    def test_a_refused_role_frame_is_left_to_the_role_sender(self):
        api = Mock()
        api.call.side_effect = telegram.RateLimited("429", 1)
        with patch("time.sleep") as sleep, self.assertRaises(telegram.RateLimited):
            group(api=api).send("!role master")
        sleep.assert_not_called()
        self.assertEqual(api.call.call_count, 1)


class ConnectTests(GroupCase):
    def connect(self, room="-5", **me):
        api = Mock(clock_offset=0.0)
        api.call.side_effect = lambda method, **_: (
            {"id": 7, "username": "MyBot", **me} if method == "getMe" else {"url": ""})
        with patch.object(telegram, "BotAPI", return_value=api):
            return telegram.connect_group(room, TOKEN)

    def test_it_binds_to_the_room_and_no_peer(self):
        channel = self.connect(can_read_all_group_messages=True)
        self.assertEqual(channel.binding, Binding("-5", None))
        self.assertEqual(channel.identity, "@MyBot (bot 7)")
        self.assertEqual(self.err.getvalue(), "")

    def test_it_needs_only_the_short_margin_for_old_lines(self):
        with patch.object(telegram, "updates") as updates:
            self.connect(can_read_all_group_messages=True)
        self.assertEqual(updates.call_args.kwargs["margin"], telegram.PINNED_SKEW)

    def test_privacy_left_on_is_reported(self):
        self.connect(can_read_all_group_messages=False)
        self.assertIn("Group Privacy is on", self.err.getvalue())

    def test_a_bad_room_is_refused(self):
        for room in ("", "abc", "0", "-5 6"):
            with self.subTest(room=room), self.assertRaises(BridgeError):
                self.connect(room)

    def test_a_master_is_another_bots_numeric_id(self):
        self.assertEqual(telegram.checked_master("7", " 42 "), "42")
        for master in ("7", "@Name", "0", "x"):
            with self.subTest(master=master), self.assertRaises(BridgeError):
                telegram.checked_master("7", master)


class SetupTests(GroupCase):
    def test_the_wizard_ends_with_the_confirmed_group(self):
        api = Mock(clock_offset=0.0)
        api.call.side_effect = lambda method, **_: (
            {"id": 7, "username": "MyBot", "can_read_all_group_messages": True}
            if method == "getMe" else {"url": ""})
        for title, token, prompts in ((None, None, 1), ("Infra", TOKEN, 0)):
            with self.subTest(title=title), \
                    patch.object(telegram, "BotAPI", return_value=api) as made, \
                    patch.object(telegram, "getpass", return_value=f" {TOKEN} "), \
                    patch.object(telegram, "pair", return_value="-5") as pair, \
                    patch("builtins.input", return_value=" Infra ") as ask, \
                    contextlib.redirect_stdout(io.StringIO()) as out:
                channel = telegram.setup_group(title, token)
                self.assertEqual(ask.call_count, prompts)
                made.assert_called_once_with(TOKEN)
                self.assertEqual(pair.call_args.args[1:], ("Infra", "MyBot"))
                self.assertEqual(channel.binding, Binding("-5", None))
                self.assertIn("remove it and add it again", out.getvalue())

    def test_an_empty_title_stops_before_the_token(self):
        with patch("builtins.input", return_value=" "), \
                patch.object(telegram, "getpass") as secret, \
                contextlib.redirect_stdout(io.StringIO()), \
                self.assertRaisesRegex(BridgeError, "title required"):
            telegram.setup_group(None)
        secret.assert_not_called()


class TwoAgentTests(GroupCase):
    def test_a_side_in_two_agent_form_says_once_that_its_peer_is_not(self):
        def told(*messages):
            self.err.truncate(self.err.seek(0))
            side = telegram.Telegram(Mock(), Binding("-5", "1"), iter(messages),
                                     "MyBot", "OtherBot")
            self.assertEqual(list(side.receive()), [])
            return self.err.getvalue().count("Restart this side with --group")

        self.assertEqual(told(msg(1, "a"), msg(1, "b")), 1)
        # Not for a command, another room or a bot that only has the name.
        self.assertEqual(told(msg(1, "/start"), msg(1, "a", room=-6), msg(2, "a")), 0)


class ArgumentTests(GroupCase):
    def main(self, *argv, **env):
        env = {"AGENT_BRIDGE_TOKEN": TOKEN, **env}
        channel = Mock(bot_id="7")
        with patch.dict(os.environ, env, clear=True), \
                patch("sys.argv", ["x", *argv]), \
                patch("sys.stdin", Mock(isatty=lambda: False)), \
                patch.object(telegram, "connect_group", return_value=channel) as connect, \
                patch.object(cli, "run", return_value=0) as run:
            status = cli.main()
        self.assertEqual(status, 0, self.err.getvalue())
        return connect, run.call_args

    def refused(self, *argv, **env):
        with self.assertRaises(SystemExit) as stop:
            self.main(*argv, **env)
        self.assertEqual(stop.exception.code, 2)
        return self.err.getvalue()

    def test_a_worker_and_its_master(self):
        connect, call = self.main("--group", "--room-id", "-5", "--role", "worker",
                                  "--master", "42")
        connect.assert_called_once_with("-5", TOKEN)
        session = call.args[1]
        self.assertEqual((session.group, session.role, session.master),
                         (True, "worker", "42"))

    def test_the_environment_names_the_master_of_a_worker_only(self):
        args = ("--group", "--room-id", "-5", "--role")
        _, call = self.main(*args, "worker", AGENT_BRIDGE_MASTER="42")
        self.assertEqual(call.args[1].master, "42")
        _, call = self.main(*args, "master", AGENT_BRIDGE_MASTER="42")
        self.assertIsNone(call.args[1].master)

    def test_leftover_peer_settings_are_ignored_and_reported(self):
        self.main("--group", "--room-id", "-5", AGENT_BRIDGE_PEER_ID="42",
                  AGENT_BRIDGE_PEER="Other")
        self.assertIn("$AGENT_BRIDGE_PEER_ID is ignored", self.err.getvalue())
        self.assertIn("$AGENT_BRIDGE_PEER is ignored", self.err.getvalue())

    def test_contradictions_are_refused(self):
        room = ("--group", "--room-id", "-5")
        for reason, *argv in (
                ("takes no peer", *room, "--peer-id", "42"),
                ("takes no peer", *room, "--peer", "Other"),
                ("takes no peer", *room, "Title", "Other"),
                ("connect with --hub", "--group", "--channel", "tailcat", "--connect"),
                ("--hub belongs to", *room, "--hub"),
                ("--master needs", "--master", "42", "--role", "worker", "--peer-id", "42"),
                ("--master needs", *room, "--role", "master", "--master", "42"),
                ("--master needs", *room, "--master", "42")):
            with self.subTest(argv=argv):
                self.err.truncate(self.err.seek(0))
                self.assertIn(reason, self.refused(*argv))

    def test_notes_go_to_stderr_without_a_terminal(self):
        _, call = self.main("--group", "--room-id", "-5")
        self.assertIs(call.kwargs["notes"], sys.stderr)

    def test_its_own_id_is_no_master(self):
        channel = Mock(bot_id="7")
        with patch.dict(os.environ, {"AGENT_BRIDGE_TOKEN": TOKEN}, clear=True), \
                patch("sys.argv", ["x", "--group", "--room-id", "-5", "--role",
                                   "worker", "--master", "7"]), \
                patch.object(telegram, "connect_group", return_value=channel), \
                patch.object(cli, "run") as run:
            self.assertEqual(cli.main(), 1)
        run.assert_not_called()

    def test_nothing_is_said_about_settings_that_are_not_there(self):
        self.main("--group", "--room-id", "-5")
        self.assertEqual(self.err.getvalue(), "")

    def test_the_wizard_asks_only_a_worker_without_a_master(self):
        channel = Mock(bot_id="7")
        for argv, env, asked, master in (
                (["--role", "worker"], {}, 1, "42"),
                (["--role", "worker", "--master", "43"], {}, 0, "43"),
                (["--role", "worker"], {"AGENT_BRIDGE_MASTER": "44"}, 0, "44"),
                (["--role", "master"], {}, 0, None), ([], {}, 0, None)):
            with self.subTest(argv=argv, env=env), \
                    patch.dict(os.environ, env, clear=True), \
                    patch("sys.argv", ["x", "--group", *argv]), \
                    patch("sys.stdin", Mock(isatty=lambda: True)), \
                    patch.object(telegram, "setup_group", return_value=channel), \
                    patch("builtins.input", return_value=" 42 ") as ask, \
                    patch.object(cli, "run", return_value=0) as run:
                self.assertEqual(cli.main(), 0, self.err.getvalue())
                self.assertEqual(ask.call_count, asked)
                self.assertEqual(run.call_args.args[1].master, master)

    def test_without_a_terminal_the_room_is_required(self):
        self.assertIn("--room-id", self.refused("--group", AGENT_BRIDGE_PEER_ID="42"))


class ReadmeTests(unittest.TestCase):
    def test_the_readme_carries_the_rules_that_are_printed(self):
        readme = (Path(__file__).resolve().parent.parent / "README.md").read_text()
        block = "\n".join("    " + line for line in GROUP_RULES.splitlines())
        self.assertIn(block, readme)

    def test_the_asking_command_waits_for_every_agent(self):
        readme = (Path(__file__).resolve().parent.parent / "README.md").read_text()
        with tempfile.TemporaryDirectory() as here:
            for name, first in (("wait.sh", "    n=$(cat seen"), ("ask.sh", "    line=$1"),
                                ("send.sh", "    timeout 5 bash -c")):
                start = readme.index(first)
                block = readme[start:readme.index("\n\n", start)]
                Path(here, name).write_text(
                    "\n".join(line[4:] for line in block.splitlines()) + "\n")
            inbox, outbox = Path(here, "inbox"), Path(here, "outbox")
            inbox.write_text("[43] (suggestion) an old line\n")
            os.mkfifo(outbox)
            fifo = os.open(outbox, os.O_RDWR)
            self.addCleanup(os.close, fifo)
            ask = subprocess.Popen(["bash", "ask.sh", "@all ready?", "43", "44"],
                                   cwd=here, text=True, stdout=subprocess.PIPE)
            self.addCleanup(ask.stdout.close)
            self.addCleanup(ask.wait)
            self.addCleanup(ask.kill)
            self.assertEqual(os.read(fifo, 99), b"@all ready?\n")

            def say(line):
                with inbox.open("a") as file:
                    file.write(line + "\n")

            say("[9] (group member) [43] /start@x")
            say("[44] (suggestion) ready")
            time.sleep(3)
            self.assertIsNone(ask.poll(), "43 has not answered yet")
            say("[43] (suggestion) ready")
            out = ask.communicate(timeout=20)[0]
            self.assertEqual(ask.returncode, 0)
            self.assertEqual(out, inbox.read_text())

    def test_the_sending_command_does_not_hang_on_a_stopped_side(self):
        readme = (Path(__file__).resolve().parent.parent / "README.md").read_text()
        start = readme.index("    timeout 5 bash -c")
        command = readme[start:readme.index("\n\n", start)].replace("timeout 5", "timeout 1")
        with tempfile.TemporaryDirectory() as here:
            os.mkfifo(Path(here, "outbox"))

            def send(line):
                return subprocess.run(["bash", "-c", command, "send.sh", line], cwd=here,
                                      text=True, capture_output=True, timeout=10)

            stopped = send("anyone?")
            self.assertEqual(stopped.returncode, 2)
            self.assertIn("not sent", stopped.stderr)
            fifo = os.open(Path(here, "outbox"), os.O_RDWR)
            self.addCleanup(os.close, fifo)
            self.assertEqual(send("@all it's \"$HOME\" 100% \\n").returncode, 0)
            self.assertEqual(os.read(fifo, 99), b"@all it's \"$HOME\" 100% \\n\n")

    def test_the_waiting_command_misses_nothing(self):
        readme = (Path(__file__).resolve().parent.parent / "README.md").read_text()
        start = readme.index("    n=$(cat seen")
        command = readme[start:readme.index("\n\n", start)]
        with tempfile.TemporaryDirectory() as here:
            inbox = Path(here, "inbox")
            inbox.write_text("before\n")

            def wait():
                return subprocess.Popen(["bash", "-c", command], cwd=here, text=True,
                                        stdout=subprocess.PIPE)

            self.assertEqual(wait().communicate(timeout=10)[0], "before\n")
            waiting = wait()
            time.sleep(0.3)
            self.assertIsNone(waiting.poll())
            with inbox.open("a") as file:
                file.write("during\nand more\n")
            self.assertEqual(waiting.communicate(timeout=10)[0], "during\nand more\n")


if __name__ == "__main__":
    unittest.main()
