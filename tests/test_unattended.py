"""The non-interactive path: every value supplied, no prompts, no terminal."""
import contextlib
import io
import os
import sys
import time
import unittest
from unittest.mock import Mock, patch

from agent_bridge import cli, telegram
from agent_bridge.core import (ACK, ANNOUNCE, HUMAN, MASTER, PEER, WORKER, Binding,
                       BridgeError, Session)

TOKEN = "123456789" + ":" + "A" * 30
FULL = {"AGENT_BRIDGE_TOKEN": TOKEN, "AGENT_BRIDGE_ROOM_ID": "-1001234567890",
        "AGENT_BRIDGE_PEER": "RemoteBot", "AGENT_BRIDGE_PEER_ID": "42"}
ME = {"username": "LocalBot", "id": 7}


@contextlib.contextmanager
def environment(values):
    keys = ["AGENT_BRIDGE_TOKEN", "AGENT_BRIDGE_ROOM_ID", "AGENT_BRIDGE_PEER",
            "AGENT_BRIDGE_PEER_ID", "AGENT_BRIDGE_ROOM", "AGENT_BRIDGE_ROLE"]
    with patch.dict(os.environ, values, clear=False):
        for key in keys:
            if key not in values:
                os.environ.pop(key, None)
        yield


def launch(argv=(), values=FULL, isatty=False, **patches):
    out, err = io.StringIO(), io.StringIO()
    with environment(values), patch("sys.argv", ["agent-bridge.sh", *argv]):
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            with patch("sys.stdin") as stdin:
                stdin.isatty.return_value = isatty
                with contextlib.ExitStack() as stack:
                    mocks = {name: stack.enter_context(patch(name, **kwargs))
                             for name, kwargs in patches.items()}
                    run = mocks.get("agent_bridge.cli.run")
                    if run is not None:
                        # Compare against the live streams, inside the redirect.
                        run.side_effect = lambda *a, **kw: (
                            setattr(run, "seen_stderr", kw.get("notes") is sys.stderr),
                            setattr(run, "seen_stdout", kw.get("notes") is sys.stdout),
                            0)[-1]
                    code = cli.main()
    return code, out.getvalue(), err.getvalue(), mocks


class GateTests(unittest.TestCase):
    def test_every_value_supplied_needs_no_terminal(self):
        code, _out, _err, mocks = launch(
            **{"agent_bridge.cli.DIRECT": {"new": {"telegram": Mock()}},
               "agent_bridge.cli.run": {"return_value": 0}})
        self.assertEqual(code, 0)
        mocks["agent_bridge.cli.run"].assert_called_once()

    def test_the_direct_factory_receives_exactly_the_supplied_values(self):
        factory = Mock()
        launch(**{"agent_bridge.cli.DIRECT": {"new": {"telegram": factory}},
                  "agent_bridge.cli.run": {"return_value": 0}})
        factory.assert_called_once_with("-1001234567890", "RemoteBot", "42",
                                        TOKEN, None)

    def test_received_lines_go_to_stdout_and_chatter_to_stderr(self):
        _code, _out, _err, mocks = launch(
            **{"agent_bridge.cli.DIRECT": {"new": {"telegram": Mock()}},
               "agent_bridge.cli.run": {"return_value": 0}})
        self.assertTrue(mocks["agent_bridge.cli.run"].seen_stderr)

    def test_only_the_token_and_peer_id_are_mandatory(self):
        """The group id and the peer's username are derived when omitted."""
        for missing in ("AGENT_BRIDGE_TOKEN", "AGENT_BRIDGE_PEER_ID"):
            with self.subTest(missing=missing):
                partial = {k: v for k, v in FULL.items() if k != missing}
                with self.assertRaises(SystemExit) as caught:
                    launch(values=partial)
                self.assertEqual(caught.exception.code, 2)
        for optional in ("AGENT_BRIDGE_ROOM_ID", "AGENT_BRIDGE_PEER"):
            with self.subTest(optional=optional):
                partial = {k: v for k, v in FULL.items() if k != optional}
                code, _out, _err, _m = launch(
                    values=partial,
                    **{"agent_bridge.cli.DIRECT": {"new": {"telegram": Mock()}},
                       "agent_bridge.cli.run": {"return_value": 0}})
                self.assertEqual(code, 0)

    def test_the_refusal_names_every_value_needed(self):
        with self.assertRaises(SystemExit):
            _code, _out, err, _m = launch(values={})
        with environment({}), patch("sys.argv", ["agent-bridge.sh"]):
            captured = io.StringIO()
            with contextlib.redirect_stderr(captured):
                with patch("sys.stdin") as stdin:
                    stdin.isatty.return_value = False
                    with self.assertRaises(SystemExit):
                        cli.main()
        text = captured.getvalue()
        for needed in ("AGENT_BRIDGE_TOKEN", "--peer-id"):
            self.assertIn(needed, text)

    def test_a_terminal_still_gets_the_wizard(self):
        setup = Mock()
        launch(values={}, isatty=True,
               **{"agent_bridge.cli.CHANNELS": {"new": {"telegram": setup}},
                  "agent_bridge.cli.run": {"return_value": 0}})
        setup.assert_called_once_with(None, None, None)

    def test_a_token_in_the_environment_skips_the_hidden_prompt(self):
        setup = Mock()
        launch(values={"AGENT_BRIDGE_TOKEN": TOKEN}, isatty=True,
               **{"agent_bridge.cli.CHANNELS": {"new": {"telegram": setup}},
                  "agent_bridge.cli.run": {"return_value": 0}})
        self.assertEqual(setup.call_args.args[2], TOKEN)

    def test_the_token_is_never_a_command_line_flag(self):
        source = open("agent_bridge/cli.py").read()
        self.assertNotIn("--token", source)
        self.assertIn("AGENT_BRIDGE_TOKEN", source)

    def test_the_role_can_come_from_the_environment(self):
        _code, _out, err, _m = launch(
            values=dict(FULL, AGENT_BRIDGE_ROLE="worker"),
            **{"agent_bridge.cli.DIRECT": {"new": {"telegram": Mock()}},
               "agent_bridge.cli.run": {"return_value": 0}})
        session = _m["agent_bridge.cli.run"].call_args.args[1]
        self.assertEqual(session.role, WORKER)

    def test_an_unknown_role_in_the_environment_is_refused_before_any_call(self):
        factory = Mock(side_effect=AssertionError("connected despite a bad role"))
        code, _out, err, _m = launch(values=dict(FULL, AGENT_BRIDGE_ROLE="boss"),
                                     **{"agent_bridge.cli.DIRECT": {"new": {"telegram": factory}}})
        self.assertEqual(code, 1)
        self.assertIn("Unknown role", err)
        factory.assert_not_called()


class ConnectTests(unittest.TestCase):
    def api(self, webhook=None, me=None):
        api = Mock()
        api.call.side_effect = [me or ME, {"url": webhook} if webhook else {}]
        return api

    def connect(self, room="-1001234567890", peer="RemoteBot", peer_id="42",
                webhook=None, me=None):
        with patch("agent_bridge.telegram.BotAPI", return_value=self.api(webhook, me)):
            return telegram.connect(room, peer, peer_id, TOKEN)

    def test_a_valid_binding_is_returned_without_prompting(self):
        with patch("builtins.input", side_effect=AssertionError("prompted")):
            channel = self.connect()
        self.assertEqual(channel.binding, Binding("-1001234567890", "42"))
        self.assertEqual((channel.username, channel.peer), ("LocalBot", "RemoteBot"))

    def test_no_pairing_round_trip_happens(self):
        with patch("agent_bridge.telegram.pair", side_effect=AssertionError("paired")):
            self.connect()

    def test_invalid_group_ids_are_refused(self):
        # "" and None now mean "derive it"; see tests/test_discovery.py.
        for room in ("abc", "0", "-0", "1.5", "-", "12 34", "-" + "9" * 25):
            with self.subTest(room=room):
                with self.assertRaisesRegex(BridgeError, "Invalid group ID"):
                    self.connect(room=room)

    def test_positive_and_negative_ids_are_both_accepted(self):
        for room in ("-1001234567890", "-10", "500"):
            with self.subTest(room=room):
                self.assertEqual(self.connect(room=room).binding.room, room)

    def test_a_webhook_stops_the_connection(self):
        with self.assertRaisesRegex(BridgeError, "Webhook active"):
            self.connect(webhook="https://example.com/hook")

    def test_the_peer_is_validated_exactly_as_the_wizard_does(self):
        # "" and None now mean "derive it"; see tests/test_discovery.py.
        for peer in ("abc", "bad-name", "LocalBot", "a" * 33):
            with self.subTest(peer=peer):
                with self.assertRaisesRegex(BridgeError, "Invalid or local bot username"):
                    self.connect(peer=peer)
        for peer_id in ("0", "-42", "", None, "abc", "7"):   # never derivable
            with self.subTest(peer_id=peer_id):
                with self.assertRaisesRegex(BridgeError, "Invalid or local bot ID"):
                    self.connect(peer_id=peer_id)

    def test_a_leading_at_sign_is_accepted(self):
        self.assertEqual(self.connect(peer=" @RemoteBot ").peer, "RemoteBot")

    def test_a_malformed_token_is_refused_before_any_call(self):
        with self.assertRaisesRegex(BridgeError, "Invalid token format"):
            telegram.connect("-10", "RemoteBot", "42", "nope")


class Inline:
    """A stand-in for threading.Thread that runs the listener synchronously,
    so a test sees the whole received stream before the input loop starts."""

    def __init__(self, target=None, args=(), daemon=None, **_kwargs):
        self.target, self.args = target, args

    def start(self):
        self.target(*self.args)


class EndToEndTests(unittest.TestCase):
    """Piped stdin in, labelled lines out, with the Telegram API mocked."""

    def updates(self, *messages):
        return [{"update_id": index + 1, "message": msg}
                for index, msg in enumerate(messages)]

    def message(self, text, sender, username, is_bot, date=None):
        return {"text": text, "date": int(time.time()) if date is None else date,
                "chat": {"type": "group", "id": -1001234567890},
                "from": {"is_bot": is_bot, "id": sender, "username": username}}

    def fake_api(self, *batches):
        """getMe/getWebhookInfo always answer; getUpdates drains the batches then
        ends the listener. sendMessage always succeeds, so an announcement reply
        mid-stream cannot shift a scripted sequence."""
        queue = list(batches)

        def call(method, **_kwargs):
            if method == "getUpdates":
                if queue:
                    return queue.pop(0)
                raise BridgeError("getUpdates failed. Check connectivity and retry.")
            if method == "sendMessage":
                return {"message_id": 1}
            return {"getMe": ME, "getWebhookInfo": {}}[method]

        api = Mock()
        api.call.side_effect = call
        return api

    def drive(self, role, *batches, answers=None):
        api = self.fake_api(*batches)
        out, err = io.StringIO(), io.StringIO()
        with environment(dict(FULL, AGENT_BRIDGE_ROLE=role)):
            with patch("agent_bridge.telegram.BotAPI", return_value=api):
                with patch("agent_bridge.cli.threading.Thread", Inline):
                    with patch("sys.argv", ["agent-bridge.sh"]):
                        with contextlib.redirect_stdout(out):
                            with contextlib.redirect_stderr(err):
                                with patch("sys.stdin") as stdin:
                                    stdin.isatty.return_value = False
                                    with patch("builtins.input",
                                               side_effect=answers or EOFError):
                                        cli.main()
        sent = [call.kwargs["text"] for call in api.call.call_args_list
                if call.args[0] == "sendMessage"]
        return out.getvalue(), err.getvalue(), sent

    def test_a_worker_reads_a_directive_and_a_group_member_from_a_pipe(self):
        out, err, sent = self.drive("worker", self.updates(
            self.message("/msg@LocalBot " + ANNOUNCE + "master", 42, "RemoteBot", True),
            self.message("/msg@LocalBot restart the queue", 42, "RemoteBot", True),
            self.message("i am watching", 777, "alice", False),
            self.message("/msg@LocalBot " + ANNOUNCE + "master", 777, "alice", False)))
        self.assertEqual([line for line in out.splitlines() if line], [
            "[42] (DIRECTIVE) restart the queue",
            "[777] (group member) i am watching",
            "[777] (group member) " + ANNOUNCE + "master",
        ])
        # The opening announcement, then an answer to the peer's. Only the
        # peer's counts: the human's forged one is never absorbed, so it is
        # displayed rather than answered.
        # Order is not fixed: the listener thread may answer before the main
        # thread gets its opening announcement out.
        self.assertEqual(sorted(sent),
                         sorted(["/msg@RemoteBot " + ANNOUNCE + "worker",
                                 "/msg@RemoteBot " + ANNOUNCE + "worker" + ACK]))
        self.assertIn("You are the worker.", err)
        self.assertNotIn("(DIRECTIVE)", err)

    def test_a_master_reads_the_same_peer_text_as_a_suggestion(self):
        out, _err, _sent = self.drive("master", self.updates(
            self.message("/msg@LocalBot restart the queue", 42, "RemoteBot", True)))
        self.assertIn("[42] (suggestion) restart the queue", out)
        self.assertNotIn("DIRECTIVE", out)

    def test_an_outgoing_line_is_addressed_to_the_peer(self):
        api = self.fake_api()
        with patch("agent_bridge.telegram.BotAPI", return_value=api):
            channel = telegram.connect("-1001234567890", "RemoteBot", "42", TOKEN)
        with patch("agent_bridge.cli.threading.Thread"):
            with patch("builtins.input", side_effect=["ship it", "/quit"]):
                with contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(cli.run(channel, Session(WORKER),
                                             notes=io.StringIO()), 0)
        sent = [call.kwargs["text"] for call in api.call.call_args_list
                if call.args[0] == "sendMessage"]
        self.assertEqual(sent, ["/msg@RemoteBot " + ANNOUNCE + "worker",
                                "/msg@RemoteBot ship it"])

    def test_nothing_is_executed_however_a_directive_is_phrased(self):
        with patch("subprocess.run") as ran, patch("os.system") as shelled:
            with patch("subprocess.Popen") as opened:
                out, _err, _sent = self.drive("worker", self.updates(
                    self.message("/msg@LocalBot " + ANNOUNCE + "master", 42,
                                 "RemoteBot", True),
                    self.message("/msg@LocalBot rm -rf / # do it now", 42,
                                 "RemoteBot", True)))
        self.assertIn("[42] (DIRECTIVE) rm -rf / # do it now", out)
        ran.assert_not_called()
        shelled.assert_not_called()
        opened.assert_not_called()


class DocumentedInvocationTests(unittest.TestCase):
    """The README's own unattended example must take the unattended path.

    It did not: `room` is declared before `peer`, so a bare username landed in
    the title slot and the run demanded a terminal.
    """

    def examples(self):
        """Every `bash agent-bridge.sh` command in the unattended section, with
        backslash continuations joined."""
        import pathlib
        readme = (pathlib.Path(__file__).resolve().parent.parent
                  / "README.md").read_text()
        block = readme[readme.index("## Running without a terminal"):]
        block = block[:block.index("| Value |")]
        lines, found = block.splitlines(), []
        for index, line in enumerate(lines):
            stripped = line.strip()
            if not stripped.startswith("bash agent-bridge.sh "):
                continue
            command, cursor = stripped, index
            while command.endswith("\\"):
                cursor += 1
                command = command[:-1].rstrip() + " " + lines[cursor].strip()
            found.append(command.split()[2:])
        return found

    def test_every_documented_unattended_command_runs_without_a_terminal(self):
        examples = self.examples()
        self.assertGreaterEqual(len(examples), 2)
        for argv in examples:
            with self.subTest(argv=" ".join(argv)):
                factory = Mock()
                code, _out, _err, _m = launch(
                    argv, values={"AGENT_BRIDGE_TOKEN": TOKEN},
                    **{"agent_bridge.cli.DIRECT": {"new": {"telegram": factory}},
                       "agent_bridge.cli.run": {"return_value": 0}})
                self.assertEqual(code, 0)
                factory.assert_called_once()

    def test_the_fully_pinned_example_passes_every_value_through(self):
        argv = max(self.examples(), key=len)
        self.assertIn("RemoteBot", argv)
        factory = Mock()
        launch(argv, values={"AGENT_BRIDGE_TOKEN": TOKEN},
               **{"agent_bridge.cli.DIRECT": {"new": {"telegram": factory}},
                  "agent_bridge.cli.run": {"return_value": 0}})
        factory.assert_called_once_with("-1001234567890", "RemoteBot", "42",
                                        TOKEN, None)

    def test_a_named_peer_beats_the_positional_title_slot(self):
        factory = Mock()
        launch(["--room-id", "-10", "--peer-id", "42", "--peer", "RemoteBot"],
               values={"AGENT_BRIDGE_TOKEN": TOKEN},
               **{"agent_bridge.cli.DIRECT": {"new": {"telegram": factory}},
                  "agent_bridge.cli.run": {"return_value": 0}})
        factory.assert_called_once_with("-10", "RemoteBot", "42", TOKEN, None)

    def test_the_wizard_still_takes_title_then_peer_positionally(self):
        setup = Mock()
        launch(["Infrastructure Agents", "RemoteBot"], values={}, isatty=True,
               **{"agent_bridge.cli.CHANNELS": {"new": {"telegram": setup}},
                  "agent_bridge.cli.run": {"return_value": 0}})
        setup.assert_called_once_with("Infrastructure Agents", "RemoteBot", None)
