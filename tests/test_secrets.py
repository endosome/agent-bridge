"""Guard against committing anything a secret scanner will flag.

GitHub's push protection rejects values that merely *look* like credentials, so
invented samples must never be written as a single literal. Build them from
parts (see tests/test_api.py) instead.
"""
import pathlib
import re
import subprocess
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent

# Patterns a scanner would flag. Each is written so this file does not match itself.
PATTERNS = {
    "telegram bot token": re.compile(r"[0-9]{5,}" + ":" + r"[A-Za-z0-9_-]{25,}"),
    "github token": re.compile(r"gh[pousr]" + "_" + r"[A-Za-z0-9]{30,}"),
    "aws access key": re.compile(r"AKIA" + r"[0-9A-Z]{16}"),
    "private key block": re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    "bearer literal": re.compile(r"Authorization: Bearer [A-Za-z0-9._-]{20,}"),
}


def tracked_files():
    result = subprocess.run(["git", "-C", str(ROOT), "ls-files", "-z"],
                            capture_output=True, text=True)
    if result.returncode != 0:
        raise unittest.SkipTest("not a git checkout")
    return [ROOT / name for name in result.stdout.split("\0") if name]


class SecretScanTests(unittest.TestCase):
    def setUp(self):
        self.files = tracked_files()
        self.assertTrue(self.files)

    def test_no_tracked_file_contains_a_credential_shaped_literal(self):
        offenders = []
        for path in self.files:
            if path.resolve() == pathlib.Path(__file__).resolve():
                continue
            try:
                text = path.read_text(encoding="utf-8")
            except (UnicodeDecodeError, OSError):
                continue
            for label, pattern in PATTERNS.items():
                for found in pattern.finditer(text):
                    line = text.count("\n", 0, found.start()) + 1
                    offenders.append(
                        f"{path.relative_to(ROOT)}:{line} looks like a {label}")
        self.assertEqual(offenders, [], "\n".join(offenders))

    def test_no_windows_download_metadata_is_tracked(self):
        stray = [str(path.relative_to(ROOT)) for path in self.files
                 if ":Zone.Identifier" in path.name]
        self.assertEqual(stray, [])

    def test_the_guard_actually_matches_a_token_shaped_value(self):
        sample = "123456789" + ":" + "A" * 35
        self.assertTrue(PATTERNS["telegram bot token"].search(sample))
        self.assertFalse(PATTERNS["telegram bot token"].search("123" + ":" + "short"))

    def test_no_dotenv_or_key_file_is_tracked(self):
        risky = [str(path.relative_to(ROOT)) for path in self.files
                 if path.name in {".env", "id_rsa", "id_ed25519"}
                 or path.suffix in {".pem", ".p12", ".pfx", ".key"}]
        self.assertEqual(risky, [])


class ReadmeContractTests(unittest.TestCase):
    """The README is the operating contract two agents are pointed at, so the
    labels it promises must be the labels the code actually emits."""

    def setUp(self):
        self.readme = (ROOT / "README.md").read_text()

    def test_every_label_the_code_emits_is_documented(self):
        import sys
        sys.path.insert(0, str(ROOT))
        from agent_bridge.core import HUMAN, MASTER, PEER, WORKER, Session
        emitted = {Session(MASTER).label("x", PEER),
                   Session(WORKER).label("x", PEER),
                   Session().label("x", HUMAN),
                   Session().label("x", PEER)}
        worker = Session(WORKER)
        worker.peer = MASTER
        emitted.add(worker.label("x", PEER))
        for line in emitted:
            label = line[:line.index(")") + 1] if ")" in line else None
            if label:
                with self.subTest(label=label):
                    self.assertIn(label, self.readme)

    def test_the_readme_states_the_human_rule_and_the_privacy_requirement(self):
        for promise in ("never** a directive", "Group Privacy off",
                        "administrator", "--role master", "--role worker",
                        "untrusted"):
            with self.subTest(promise=promise):
                self.assertIn(promise, self.readme)

    def test_the_readme_no_longer_claims_the_protocol_is_absent(self):
        self.assertNotIn("no Master/Worker command protocol", self.readme)


class UnattendedContractTests(unittest.TestCase):
    """The README is what an agent is pointed at, so the names it gives for the
    four supplied values must be the names the code actually reads."""

    def setUp(self):
        self.readme = (ROOT / "README.md").read_text()
        self.cli = (ROOT / "agent_bridge" / "cli.py").read_text()
        self.bootstrap = (ROOT / "agent-bridge.sh").read_text()

    def test_every_environment_variable_the_bootstrap_reads_is_documented(self):
        names = set(re.findall(r"AGENT_BRIDGE_[A-Z_]+", self.bootstrap))
        self.assertIn("AGENT_BRIDGE_STDIN", names)
        for name in names:
            with self.subTest(name=name):
                self.assertIn(name, self.readme)

    def test_the_readme_names_both_values_the_speaking_side_needs(self):
        """A side given --room-id but no --peer cannot address a message either,
        so it waits in adopt() and both sides deadlock."""
        self.assertIn("must be given both `--room-id` and `--peer`", self.readme)

    def test_the_readme_warns_about_start_order(self):
        """adopt() skips anything older than start minus the skew, so a role
        announced well before the other side starts never binds."""
        self.assertIn("Start the deriving side first", self.readme)

    def test_the_readme_warns_that_a_piped_run_has_no_stdin(self):
        self.assertIn("cannot carry messages", self.readme)
        self.assertIn("mkfifo", self.readme)

    def test_every_environment_variable_the_cli_reads_is_documented(self):
        tailcat = (ROOT / "agent_bridge" / "tailcat.py").read_text()
        names = set(re.findall(r"AGENT_BRIDGE_[A-Z_]+", self.cli + tailcat))
        self.assertIn("AGENT_BRIDGE_TOKEN", names)
        for name in names:
            with self.subTest(name=name):
                self.assertIn(name, self.readme)

    def test_the_readme_documents_the_output_contract(self):
        for promise in ("stdout", "stderr", "--room-id", "--peer-id",
                        "numeric sender id", "webhook"):
            with self.subTest(promise=promise):
                self.assertIn(promise, self.readme)

    def test_the_token_is_documented_as_environment_only(self):
        self.assertIn("never a flag", self.readme)
        self.assertNotIn("--token", self.cli)
