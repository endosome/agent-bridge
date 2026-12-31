import contextlib
import io
import os
import threading
import unittest
import warnings
from getpass import GetPassWarning
from unittest.mock import Mock, patch

from agent_bridge import cli
from agent_bridge.core import Binding, BridgeError, Message


class StubChannel:
    def __init__(self, messages=(), error=None, send_error=None):
        self.binding = Binding("room", "peer")
        self.messages = list(messages)
        self.error = error
        self.send_error = send_error
        self.sent = []

    def receive(self):
        yield from self.messages
        if self.error is not None:
            raise self.error

    def send(self, text):
        if self.send_error is not None:
            raise self.send_error
        self.sent.append(text)


@contextlib.contextmanager
def captured():
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        yield out, err


class ListenTests(unittest.TestCase):
    def test_prints_accepted_messages_then_stops(self):
        channel = StubChannel([Message("room", "peer", "hello"),
                               Message("room", "intruder", "dropped"),
                               Message("room", "peer", "bye\n")])
        stopped = threading.Event()
        with captured() as (out, err):
            cli.listen(channel, stopped)
        self.assertEqual(out.getvalue().splitlines(),
                         ["[peer] hello", r"[peer] bye\n"])
        self.assertIn("Listener stopped", err.getvalue())
        self.assertTrue(stopped.is_set())

    def test_chat_error_is_shown_verbatim(self):
        channel = StubChannel(error=BridgeError("getUpdates failed. Check connectivity."))
        stopped = threading.Event()
        with captured() as (out, err):
            cli.listen(channel, stopped)
        self.assertIn("getUpdates failed. Check connectivity.", err.getvalue())
        self.assertEqual(out.getvalue(), "")
        self.assertTrue(stopped.is_set())

    def test_unexpected_errors_are_not_leaked(self):
        channel = StubChannel(error=RuntimeError("token=123:secret"))
        stopped = threading.Event()
        with captured() as (_out, err):
            cli.listen(channel, stopped)
        self.assertIn("Unexpected receive failure (RuntimeError).", err.getvalue())
        self.assertNotIn("secret", err.getvalue())
        self.assertTrue(stopped.is_set())

    def test_stopped_is_always_set_even_on_keyboard_interrupt(self):
        channel = StubChannel(error=KeyboardInterrupt())
        stopped = threading.Event()
        with captured():
            with self.assertRaises(KeyboardInterrupt):
                cli.listen(channel, stopped)
        self.assertTrue(stopped.is_set())


class RunTests(unittest.TestCase):
    @patch("agent_bridge.cli.threading.Thread")
    def test_starts_a_daemon_listener_thread(self, thread):
        with patch("builtins.input", side_effect=["/quit"]), captured():
            cli.run(StubChannel())
        self.assertTrue(thread.call_args.kwargs["daemon"])
        self.assertIs(thread.call_args.kwargs["args"][0].__class__, StubChannel)
        thread.return_value.start.assert_called_once_with()

    @patch("agent_bridge.cli.threading.Thread")
    def test_quit_returns_zero_and_sends_nothing(self, _thread):
        channel = StubChannel()
        with patch("builtins.input", side_effect=["/quit"]), captured():
            self.assertEqual(cli.run(channel), 0)
        self.assertEqual(channel.sent, [])

    @patch("agent_bridge.cli.threading.Thread")
    def test_blank_lines_are_not_sent(self, _thread):
        channel = StubChannel()
        with patch("builtins.input", side_effect=["", "   ", "\t", "ok", "/quit"]), captured():
            self.assertEqual(cli.run(channel), 0)
        self.assertEqual(channel.sent, ["ok"])

    @patch("agent_bridge.cli.threading.Thread")
    def test_quit_must_be_exact(self, _thread):
        channel = StubChannel()
        with patch("builtins.input", side_effect=[" /quit", "/QUIT", "/quit"]), captured():
            self.assertEqual(cli.run(channel), 0)
        self.assertEqual(channel.sent, [" /quit", "/QUIT"])

    @patch("agent_bridge.cli.threading.Thread")
    def test_send_failure_is_reported_and_the_loop_continues(self, _thread):
        channel = StubChannel(send_error=BridgeError("sendMessage failed."))
        with patch("builtins.input", side_effect=["one", "two", "/quit"]), captured() as (_o, err):
            self.assertEqual(cli.run(channel), 0)
        self.assertEqual(err.getvalue().count("sendMessage failed."), 2)

    @patch("agent_bridge.cli.threading.Thread")
    def test_a_stopped_listener_ends_the_session_without_sending(self, _thread):
        channel = StubChannel()
        stopped = {}

        def fake_input():
            stopped["event"].set()
            return "never sent"

        original = cli.threading.Event
        with patch("agent_bridge.cli.threading.Event", side_effect=lambda: stopped.setdefault(
                "event", original())):
            with patch("builtins.input", fake_input), captured():
                self.assertEqual(cli.run(channel), 1)
        self.assertEqual(channel.sent, [])

    @patch("agent_bridge.cli.threading.Thread")
    def test_a_listener_that_dies_immediately_ends_the_session(self, _thread):
        dead = threading.Event()
        dead.set()
        channel = StubChannel()
        with patch("agent_bridge.cli.threading.Event", return_value=dead):
            with patch("builtins.input", side_effect=AssertionError("must not read")):
                with captured():
                    self.assertEqual(cli.run(channel), 1)
        self.assertEqual(channel.sent, [])

    @patch("agent_bridge.cli.threading.Thread")
    def test_leading_prompt_mentions_display_only(self, _thread):
        with patch("builtins.input", side_effect=["/quit"]), captured() as (out, _e):
            cli.run(StubChannel())
        self.assertIn("display-only", out.getvalue())


class MainTests(unittest.TestCase):
    def setUp(self):
        saved = warnings.filters[:]
        self.addCleanup(lambda: warnings.filters.__setitem__(slice(None), saved))

    def run_main(self, argv, **patches):
        with patch("sys.argv", ["agent-bridge.sh"] + argv), captured() as (out, err):
            with patch("sys.stdin") as stdin:
                stdin.isatty.return_value = patches.pop("isatty", True)
                with contextlib.ExitStack() as stack:
                    for target, kwargs in patches.items():
                        stack.enter_context(patch(target, **kwargs))
                    code = cli.main()
        return code, out.getvalue(), err.getvalue()

    def usage(self, environment=None):
        with patch.dict(os.environ, environment or {}, clear=False):
            if environment is None:
                os.environ.pop("AGENT_BRIDGE_PROG", None)
            with patch("sys.argv", ["agent-bridge.sh", "--help"]), captured() as (out, _err):
                with patch("sys.stdin") as stdin:
                    stdin.isatty.return_value = True
                    with self.assertRaises(SystemExit):
                        cli.main()
        return out.getvalue()

    def test_usage_names_the_launcher_not_the_python_c_flag(self):
        # python3 -c leaves argv[0] as "-c"; argparse must not print that.
        usage = self.usage()
        self.assertTrue(usage.startswith("usage: agent-bridge.sh "), usage)
        self.assertNotIn("usage: -c", usage)

    def test_a_wrapper_can_name_itself(self):
        usage = self.usage({"AGENT_BRIDGE_PROG": "telegram-bridge.sh"})
        self.assertTrue(usage.startswith("usage: telegram-bridge.sh "), usage)

    def test_errors_are_prefixed_with_the_launcher_name(self):
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("AGENT_BRIDGE_PROG", None)
            with patch("sys.argv", ["agent-bridge.sh", "--nope"]), captured() as (_o, err):
                with patch("sys.stdin") as stdin:
                    stdin.isatty.return_value = True
                    with self.assertRaises(SystemExit):
                        cli.main()
        lines = err.getvalue().strip().splitlines()
        self.assertTrue(lines[0].startswith("usage: agent-bridge.sh "), lines)
        self.assertTrue(lines[-1].startswith("agent-bridge.sh: error:"), lines)

    def test_a_hostile_program_name_cannot_inject_terminal_controls(self):
        usage = self.usage({"AGENT_BRIDGE_PROG": "evil\x1b[2Jname"})
        self.assertNotIn("\x1b", usage)
        self.assertIn("evil", usage)

    def test_an_empty_program_name_falls_back(self):
        self.assertTrue(self.usage({"AGENT_BRIDGE_PROG": ""}).startswith("usage: agent-bridge.sh "))

    def test_an_absurdly_long_program_name_is_truncated(self):
        usage = self.usage({"AGENT_BRIDGE_PROG": "n" * 500})
        self.assertLess(len(usage.splitlines()[0]), 120)

    def test_telegram_is_the_only_registered_channel(self):
        self.assertEqual(sorted(cli.CHANNELS), ["telegram"])

    def test_non_interactive_stdin_is_refused(self):
        with patch("sys.argv", ["agent-bridge.sh"]), captured() as (_o, err):
            with patch("sys.stdin") as stdin:
                stdin.isatty.return_value = False
                with self.assertRaises(SystemExit) as caught:
                    cli.main()
        self.assertEqual(caught.exception.code, 2)
        self.assertIn("Use an interactive terminal", err.getvalue())

    def test_unknown_channel_is_refused_by_the_parser(self):
        with patch("sys.argv", ["agent-bridge.sh", "--channel", "carrier-pigeon"]), captured():
            with self.assertRaises(SystemExit):
                cli.main()

    def test_successful_setup_hands_the_channel_to_run(self):
        channel = StubChannel()
        setup = Mock(return_value=channel)
        with patch.dict(cli.CHANNELS, {"telegram": setup}):
            code, _out, _err = self.run_main(
                ["Infra", "RemoteBot"], **{"agent_bridge.cli.run": {"return_value": 0}})
        self.assertEqual(code, 0)
        setup.assert_called_once_with("Infra", "RemoteBot", None)

    def test_positional_arguments_default_to_none(self):
        setup = Mock(return_value=StubChannel())
        with patch.dict(cli.CHANNELS, {"telegram": setup}):
            self.run_main([], **{"agent_bridge.cli.run": {"return_value": 0}})
        setup.assert_called_once_with(None, None, None)

    def test_getpass_warnings_become_errors_before_setup_runs(self):
        seen = {}

        def setup(_room, _peer, _token=None):
            with self.assertRaises(GetPassWarning):
                warnings.warn("echo is on", GetPassWarning)
            seen["checked"] = True
            return StubChannel()

        with patch.dict(cli.CHANNELS, {"telegram": setup}):
            self.run_main([], **{"agent_bridge.cli.run": {"return_value": 0}})
        self.assertTrue(seen["checked"])

    def test_interruptions_exit_quietly(self):
        for failure in (KeyboardInterrupt, EOFError):
            with self.subTest(failure=failure):
                with patch.dict(cli.CHANNELS, {"telegram": Mock(side_effect=failure)}):
                    code, out, err = self.run_main([])
                self.assertEqual(code, 0)
                self.assertEqual(err, "")

    def test_chat_error_is_displayed_and_fails(self):
        setup = Mock(side_effect=BridgeError("Webhook active. Use a dedicated bot."))
        with patch.dict(cli.CHANNELS, {"telegram": setup}):
            code, _out, err = self.run_main([])
        self.assertEqual(code, 1)
        self.assertIn("Webhook active. Use a dedicated bot.", err)

    def test_unexpected_setup_errors_are_redacted(self):
        setup = Mock(side_effect=RuntimeError("bot123:SECRETTOKEN"))
        with patch.dict(cli.CHANNELS, {"telegram": setup}):
            code, _out, err = self.run_main([])
        self.assertEqual(code, 1)
        self.assertIn("Unexpected failure (RuntimeError).", err)
        self.assertNotIn("SECRETTOKEN", err)

    def test_run_failure_code_is_propagated(self):
        with patch.dict(cli.CHANNELS, {"telegram": Mock(return_value=StubChannel())}):
            code, _out, _err = self.run_main([], **{"agent_bridge.cli.run": {"return_value": 1}})
        self.assertEqual(code, 1)
