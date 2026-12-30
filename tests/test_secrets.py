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
