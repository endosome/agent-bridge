"""The Python side of the alien channel: the launcher module, the command line,
and the two things the Rust program copies from Python. No program is built or
run here; e2e/level1_alien.py does that."""
import contextlib
import hashlib
import io
import os
import pathlib
import re
import shutil
import sys
import tempfile
import unicodedata
import unittest
from unittest.mock import patch

from agent_bridge import alien, cli
from agent_bridge.core import BridgeError

from . import alien_runs

ROOT = pathlib.Path(__file__).resolve().parent.parent


class CopiedRulesTests(unittest.TestCase):
    """alien/src says again what core.py says. These keep the two together."""

    def test_the_recording_the_rust_rules_replay_is_what_core_does(self):
        recorded = (ROOT / "alien" / "tests" / "role_runs.json").read_text()
        self.assertTrue(recorded == alien_runs.recorded(),
                        "The role rules changed. Record again: python3 -B -m "
                        "tests.alien_runs > alien/tests/role_runs.json, then fix "
                        "alien/src/rules.rs until cargo test passes.")

    def test_rust_escapes_what_python_escapes(self):
        text = (ROOT / "alien" / "src" / "printable.rs").read_text()
        version = re.search(r'UNICODE: &str = "([0-9.]+)"', text)[1]
        if unicodedata.unidata_version != version:
            self.skipTest(f"this Python has Unicode {unicodedata.unidata_version}, "
                          f"the table {version}")
        table = set()
        for first, last in re.findall(r"\(0x([0-9a-f]+), 0x([0-9a-f]+)\)", text):
            table.update(range(int(first, 16), int(last, 16) + 1))
        wrong = [hex(code) for code in range(sys.maxunicode + 1)
                 if chr(code).isprintable() == (code in table)]
        self.assertEqual(wrong[:10], [])


class ProgramTests(unittest.TestCase):
    def setUp(self):
        self.tmp = pathlib.Path(tempfile.mkdtemp(prefix="alien-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        environment = patch.dict(os.environ, {"XDG_CACHE_HOME": str(self.tmp / "cache")})
        environment.start()
        self.addCleanup(environment.stop)
        os.environ.pop("AGENT_BRIDGE_ALIEN_BIN", None)
        linux = patch.object(alien.sys, "platform", "linux")
        linux.start()
        self.addCleanup(linux.stop)
        machine = patch.object(alien.platform, "machine", lambda: "x86_64")
        machine.start()
        self.addCleanup(machine.stop)

    def published(self, data, served):
        """The release holds `data`; the download gives `served`."""
        return (patch.object(alien, "SHA256", hashlib.sha256(data).hexdigest()),
                patch.object(alien, "RELEASE", "alien-v0"),
                patch.object(alien.urllib.request, "urlopen",
                             lambda url, timeout: io.BytesIO(served)))

    def fetch(self, data, served):
        with contextlib.ExitStack() as stack:
            for item in self.published(data, served):
                stack.enter_context(item)
            with contextlib.redirect_stderr(io.StringIO()):
                return alien.program(self.tmp)

    def test_a_built_program_is_installed_under_its_hash(self):
        built = self.tmp / "alien" / "target" / "release" / "alien"
        built.parent.mkdir(parents=True)
        built.write_bytes(b"one")
        path = alien.program(self.tmp)
        self.assertEqual(path.name, "alien-" + hashlib.sha256(b"one").hexdigest()[:16])
        self.assertEqual(path.read_bytes(), b"one")
        self.assertTrue(os.access(path, os.X_OK))
        self.assertEqual(path.parent.stat().st_mode & 0o777, 0o700)
        # A changed build is another file; the path of the first stays good.
        built.write_bytes(b"two")
        self.assertNotEqual(alien.program(self.tmp), path)
        self.assertEqual(path.read_bytes(), b"one")

    def test_the_named_program_wins_and_must_be_readable(self):
        named = self.tmp / "named"
        named.write_bytes(b"mine")
        with patch.dict(os.environ, {"AGENT_BRIDGE_ALIEN_BIN": str(named)}):
            self.assertEqual(alien.program(self.tmp).read_bytes(), b"mine")
        with patch.dict(os.environ, {"AGENT_BRIDGE_ALIEN_BIN": str(self.tmp / "no")}):
            with self.assertRaises(BridgeError):
                alien.program(self.tmp)

    def test_a_cached_file_that_was_changed_is_written_again(self):
        built = self.tmp / "alien" / "target" / "release" / "alien"
        built.parent.mkdir(parents=True)
        built.write_bytes(b"good")
        path = alien.program(self.tmp)
        path.write_bytes(b"evil")
        self.assertEqual(alien.program(self.tmp).read_bytes(), b"good")

    def test_nothing_published_says_how_to_build(self):
        with patch.object(alien, "SHA256", ""):
            with self.assertRaisesRegex(BridgeError, "cargo build"):
                alien.program(self.tmp)

    def test_only_the_published_bytes_are_run(self):
        self.assertEqual(self.fetch(b"release", b"release").read_bytes(), b"release")
        shutil.rmtree(self.tmp / "cache")
        with self.assertRaisesRegex(BridgeError, "not the published one"):
            self.fetch(b"release", b"something else")
        self.assertEqual(list((self.tmp / "cache" / "agent-bridge").iterdir()), [])

    def test_other_systems_are_refused(self):
        with patch.object(alien.sys, "platform", "darwin"):
            with self.assertRaisesRegex(BridgeError, "Linux only"):
                alien.program(self.tmp)

    def test_the_program_gets_neither_of_the_other_secrets(self):
        with patch.dict(os.environ, {"AGENT_BRIDGE_TOKEN": "t",
                                     "AGENT_BRIDGE_TAILCAT_ADDR": "a",
                                     "AGENT_BRIDGE_ALIEN_DIR": "d"}):
            left = alien.environment()
        self.assertNotIn("AGENT_BRIDGE_TOKEN", left)
        self.assertNotIn("AGENT_BRIDGE_TAILCAT_ADDR", left)
        self.assertEqual(left["AGENT_BRIDGE_ALIEN_DIR"], "d")


class CommandLineTests(unittest.TestCase):
    def run_cli(self, *arguments, environment=None):
        """(exit status, what alien.start was given, stderr)."""
        given, err = [], io.StringIO()

        def start(forward):
            given.extend(forward)
            return 0

        clean = {k: v for k, v in os.environ.items() if not k.startswith("AGENT_BRIDGE_")}
        with patch.object(alien, "start", start), \
                patch.object(sys, "argv", ["agent-bridge", *arguments]), \
                patch.dict(os.environ, {**clean, **(environment or {})}, clear=True), \
                contextlib.redirect_stderr(err), contextlib.redirect_stdout(err):
            try:
                status = cli.main()
            except SystemExit as error:
                status = error.code
        return status, given, err.getvalue()

    def test_the_hub_and_its_defaults(self):
        status, given, _ = self.run_cli("--channel", "alien", "--listen")
        self.assertEqual((status, given), (0, ["--listen", "--send-limit=120"]))

    def test_every_option_reaches_the_program(self):
        status, given, _ = self.run_cli(
            "--channel", "alien", "--connect", "--name", "bob", "--role", "worker",
            "--master", "hub", "--overhear", "--read", "short", "--speak", "ops",
            "--cargo-out", "o", "--cargo-in", "i", "--room-name", "r", "--no-stdin",
            "--udp", "h:1", "--hub-key", "alien:00", "--send-limit", "7")
        self.assertEqual(status, 0)
        self.assertEqual(given, [
            "--connect", "--send-limit=7", "--role=worker", "--master=hub",
            "--name=bob", "--overhear", "--read=short", "--speak=ops", "--cargo-out=o",
            "--cargo-in=i", "--room=r", "--udp=h:1", "--hub-key=alien:00", "--no-stdin"])
        _, given, _ = self.run_cli("--channel", "alien", "--listen", "--spin")
        self.assertIn("--spin", given)

    def test_repeatable_options(self):
        _, given, _ = self.run_cli(
            "--channel", "alien", "--listen", "--dialect", "a", "--dialect", "b",
            "--peer-key", "x=alien:1", "--peer-key", "y=alien:2")
        self.assertEqual([item for item in given if "=" in item][1:],
                         ["--peer-key=x=alien:1", "--peer-key=y=alien:2",
                          "--dialect=a", "--dialect=b"])

    def test_the_master_and_the_limit_from_the_environment(self):
        environment = {"AGENT_BRIDGE_MASTER": "boss", "AGENT_BRIDGE_SEND_LIMIT": "9"}
        _, given, _ = self.run_cli("--channel", "alien", "--connect", "--name", "b",
                                   "--role", "worker", environment=environment)
        self.assertIn("--master=boss", given)
        self.assertIn("--send-limit=9", given)
        # Only a worker has a master.
        _, given, _ = self.run_cli("--channel", "alien", "--listen", "--role", "master",
                                   environment=environment)
        self.assertNotIn("--master=boss", given)

    def test_what_belongs_to_another_channel_is_refused(self):
        for arguments in (["--channel", "alien"],
                          ["--channel", "alien", "--listen", "--group"],
                          ["--channel", "alien", "--listen", "--hub"],
                          ["--channel", "alien", "--listen", "--room-id", "1"],
                          ["--channel", "alien", "--listen", "a-room"],
                          ["--channel", "alien", "--listen", "--master", "x"],
                          ["--channel", "tailcat", "--listen", "--name", "x"],
                          ["--channel", "tailcat", "--listen", "--no-stdin"],
                          ["--overhear"]):
            status, given, err = self.run_cli(*arguments)
            self.assertEqual((status, given), (2, []), f"{arguments}: {err}")

    def test_the_readme_gives_each_phrase_as_the_program_writes_it(self):
        root = pathlib.Path(__file__).resolve().parent.parent
        code = (root / "alien" / "src" / "dialect.rs").read_text()
        readme = (root / "README.md").read_text()
        for name in ("CODE_BOOK", "OPS_BOOK"):
            book = code[code.index(f"const {name}"):]
            book = book[:book.index("\n];")]
            phrases = re.findall(r'\("(\w+)", "(.*)"\),', book)
            self.assertGreaterEqual(len(phrases), 20)
            for word, sentence in phrases:
                self.assertIn(f"| `:{word}` | {sentence} |", readme)

    def test_the_other_channels_do_not_get_the_alien_options(self):
        # argparse takes any unambiguous start of an option, so a new option
        # must not be declared beside the old ones: --s is --send-limit.
        for argv in ([], ["--channel", "tailcat", "--s", "1"], ["--channel=telegram"],
                     ["--channel", "alien", "--chan", "tailcat"], ["--room-id", "alien"]):
            self.assertFalse(cli._offers_alien(argv), argv)
        for argv in (["--channel", "alien"], ["--chan=alien"], ["-h"], ["--help"],
                     ["--channel", "tailcat", "--channel", "alien"]):
            self.assertTrue(cli._offers_alien(argv), argv)
        for short in ("--s=-1", "--send=-1"):
            status, _, err = self.run_cli("--channel", "tailcat", "--listen", short)
            self.assertIn("--send-limit cannot be negative", err, short)
        status, _, err = self.run_cli("--channel", "tailcat", "--listen", "--hu",
                                      "--send-limit=-1")
        self.assertNotIn("ambiguous", err)

    def test_an_alien_option_on_another_channel_is_named(self):
        for flag in (["--speak", "code"], ["--no-stdin"], ["--hub-key=x"]):
            status, _, err = self.run_cli("--channel", "tailcat", "--listen", *flag)
            self.assertEqual(status, 2, flag)
            self.assertIn("belongs to --channel alien", err)

    def test_the_other_channels_keep_their_limit(self):
        status, _, err = self.run_cli("--help")
        self.assertEqual(status, 0)
        self.assertIn("20, or", err)
        self.assertIn("alien channel", err)


if __name__ == "__main__":
    unittest.main()
