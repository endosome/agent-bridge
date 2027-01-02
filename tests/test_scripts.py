"""Offline checks for the shell entry points, including the curl-pipe bootstrap."""
import os
import pathlib
import pty
import re
import select
import shutil
import signal
import subprocess
import tempfile
import time
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
SCRIPTS = sorted(ROOT.glob("*.sh"))
MODULES = ["__init__.py", "alien.py", "api.py", "cli.py", "core.py", "tailcat.py",
           "telegram.py"]

needs = unittest.skipUnless(
    shutil.which("bash") and shutil.which("curl") and shutil.which("setsid"),
    "bash, curl and setsid are required")


def run_on_a_terminal(command, answers, limit=60.0):
    """Run `command` under a pty, answering each prompt only once it appears."""
    pending = list(answers)
    pid, controller = pty.fork()
    if pid == 0:                                    # pragma: no cover - child process
        os.execv("/bin/bash", ["/bin/bash", "-c", command])
    transcript, status, reaped = "", 0, False
    deadline = time.monotonic() + limit
    try:
        while time.monotonic() < deadline:
            if select.select([controller], [], [], 0.5)[0]:
                try:
                    chunk = os.read(controller, 65536)
                except OSError:
                    chunk = b""
                if chunk:
                    transcript += chunk.decode("utf-8", "replace")
            if pending and pending[0][0] in transcript:
                os.write(controller, pending.pop(0)[1].encode())
            done, status = os.waitpid(pid, os.WNOHANG)
            if done:
                reaped = True
                break
    finally:
        os.close(controller)
        if not reaped:
            os.kill(pid, signal.SIGKILL)
            _, status = os.waitpid(pid, 0)
    # os.waitstatus_to_exitcode needs 3.9.
    code = (os.WEXITSTATUS(status) if os.WIFEXITED(status)
            else -os.WTERMSIG(status))
    return transcript, code


def detached(command, root, env=None):
    """Run without a controlling terminal, so /dev/tty is genuinely unavailable."""
    environment = dict(os.environ, **(env or {}))
    return subprocess.run(["setsid", "bash", "-c", command], cwd=root, env=environment,
                          stdin=subprocess.DEVNULL, capture_output=True, text=True,
                          timeout=120)


class ScriptTests(unittest.TestCase):
    def test_the_expected_scripts_exist(self):
        self.assertEqual([path.name for path in SCRIPTS],
                         ["agent-bridge.sh", "check.sh", "telegram-bridge.sh"])

    def test_every_script_parses(self):
        for script in SCRIPTS:
            with self.subTest(script=script.name):
                result = subprocess.run(["bash", "-n", str(script)],
                                        capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stderr)

    def test_every_script_is_strict(self):
        for script in SCRIPTS:
            with self.subTest(script=script.name):
                self.assertIn("set -eu", script.read_text())

    def test_help_works_from_a_checkout(self):
        result = subprocess.run(["bash", str(ROOT / "agent-bridge.sh"), "--help"],
                                capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("--channel", result.stdout)
        self.assertTrue(result.stdout.startswith("usage: agent-bridge.sh "), result.stdout)

    def test_each_launcher_names_itself_in_its_usage(self):
        for script, expected in (("agent-bridge.sh", "usage: agent-bridge.sh "),
                                 ("telegram-bridge.sh", "usage: telegram-bridge.sh ")):
            with self.subTest(script=script):
                result = subprocess.run(["bash", str(ROOT / script), "--help"],
                                        capture_output=True, text=True, timeout=60)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertTrue(result.stdout.startswith(expected), result.stdout)

    def test_the_telegram_wrapper_selects_the_telegram_channel(self):
        self.assertIn("--channel telegram", (ROOT / "telegram-bridge.sh").read_text())


@needs
class BootstrapTests(unittest.TestCase):
    """`curl ... | agent-bridge.sh | bash` has no package beside it and no tty on stdin."""

    def setUp(self):
        self.work = tempfile.mkdtemp(prefix="bridge-work-")
        self.addCleanup(shutil.rmtree, self.work, True)
        self.script = (ROOT / "agent-bridge.sh").read_text()

    def pipe(self, raw, args=""):
        return self.pipe_with({"AGENT_BRIDGE_RAW": raw}, args)

    def pipe_with(self, env, args=""):
        command = f"cat {ROOT / 'agent-bridge.sh'} | bash -s -- {args}".strip()
        return detached(command, self.work, env)

    def test_a_piped_run_fetches_the_package_and_reaches_the_cli(self):
        result = self.pipe(f"file://{ROOT}")
        self.assertNotIn("No module named", result.stderr)
        self.assertNotIn("Download failed", result.stderr)
        # Without a terminal the CLI must refuse rather than read the pipe.
        self.assertIn("Use an interactive terminal", result.stderr)
        self.assertEqual(result.returncode, 2)

    def test_a_piped_run_leaves_nothing_behind_in_the_working_directory(self):
        self.pipe(f"file://{ROOT}")
        self.assertEqual(os.listdir(self.work), [])

    def test_a_piped_help_run_needs_no_terminal(self):
        result = self.pipe(f"file://{ROOT}", "--help")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("--channel", result.stdout)

    def test_a_missing_module_stops_the_bootstrap_instead_of_half_running(self):
        partial = tempfile.mkdtemp(prefix="bridge-partial-")
        self.addCleanup(shutil.rmtree, partial, True)
        os.mkdir(os.path.join(partial, "agent_bridge"))
        for module in MODULES[:-1]:
            shutil.copy(ROOT / "agent_bridge" / module, os.path.join(partial, "agent_bridge", module))
        result = self.pipe(f"file://{partial}")
        self.assertIn("Download failed", result.stderr)
        self.assertEqual(result.returncode, 1)

    def test_the_bootstrap_lists_every_shipped_module(self):
        shipped = sorted(path.name for path in (ROOT / "agent_bridge").glob("*.py"))
        self.assertEqual(shipped, sorted(MODULES))
        for module in MODULES:
            self.assertIn(module, self.script)

    def test_the_default_source_is_the_published_repository(self):
        self.assertIn("raw.githubusercontent.com/endosome/agent-bridge", self.script)

    def test_the_ref_selects_the_revision_under_the_base(self):
        """A pinned agent-bridge.sh URL must pin agent_bridge/*.py too, and offline proves it."""
        base = tempfile.mkdtemp(prefix="bridge-base-")
        self.addCleanup(shutil.rmtree, base, True)
        shutil.copytree(ROOT / "agent_bridge", os.path.join(base, "wanted", "agent_bridge"))
        environment = {"AGENT_BRIDGE_BASE": f"file://{base}"}

        chosen = self.pipe_with(dict(environment, AGENT_BRIDGE_REF="wanted"), "--help")
        self.assertEqual(chosen.returncode, 0, chosen.stderr)

        missing = self.pipe_with(dict(environment, AGENT_BRIDGE_REF="other"), "--help")
        self.assertIn("Download failed", missing.stderr)
        self.assertEqual(missing.returncode, 1)

    def test_the_temporary_package_is_removed_when_the_run_is_killed(self):
        """Reproduces an interrupted piped run: curl blocks, the group is killed."""
        base = tempfile.mkdtemp(prefix="bridge-slow-")
        self.addCleanup(shutil.rmtree, base, True)
        package = os.path.join(base, "ref", "agent_bridge")
        os.makedirs(package)
        shutil.copy(ROOT / "agent_bridge" / "__init__.py", package)
        os.mkfifo(os.path.join(package, "api.py"))  # curl blocks here forever
        private = tempfile.mkdtemp(prefix="bridge-tmp-")
        self.addCleanup(shutil.rmtree, private, True)

        child = subprocess.Popen(
            ["bash", "-c", f"cat {ROOT / 'agent-bridge.sh'} | bash -s -- --help"],
            cwd=self.work, start_new_session=True, stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            env=dict(os.environ, TMPDIR=private, AGENT_BRIDGE_BASE=f"file://{base}",
                     AGENT_BRIDGE_REF="ref"))
        self.addCleanup(self.reap, child)

        created = self.wait_for(lambda: list(pathlib.Path(private).glob("agent-bridge.*")))
        self.assertTrue(created, "the bootstrap never created a package directory")

        group = os.getpgid(child.pid)

        def emptied():
            try:
                os.killpg(group, 0)
            except ProcessLookupError:
                return True
            return False

        def end_group():
            if not emptied():
                os.killpg(group, signal.SIGKILL)

        self.addCleanup(end_group)
        time.sleep(0.5)                 # let curl reach the fifo
        os.killpg(group, signal.SIGTERM)
        child.wait(timeout=30)
        self.assertTrue(self.wait_for(emptied),
                        "something kept running after SIGTERM")
        self.assertTrue(self.wait_for(
            lambda: not list(pathlib.Path(private).glob("agent-bridge.*"))),
            "the temporary package directory survived SIGTERM")

    @staticmethod
    def wait_for(condition, limit=15.0):
        deadline = time.monotonic() + limit
        while time.monotonic() < deadline:
            value = condition()
            if value:
                return value
            time.sleep(0.1)
        return condition()

    @staticmethod
    def reap(child):
        if child.poll() is None:
            try:
                os.killpg(os.getpgid(child.pid), signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
            child.wait(timeout=10)

    def test_a_piped_run_talks_to_a_real_terminal(self):
        """The branch a naive `exec 0</dev/tty` breaks: bash must keep reading fd 0."""
        command = (f"cd {self.work} && AGENT_BRIDGE_RAW=file://{ROOT} "
                   f"cat {ROOT / 'agent-bridge.sh'} | AGENT_BRIDGE_RAW=file://{ROOT} bash")
        transcript, status = run_on_a_terminal(command, answers=[
            ("Exact group title: ", "\n"),
        ])
        self.assertNotIn("command not found", transcript)
        self.assertIn("Exact group title:", transcript)
        # An empty title stops the wizard before the token prompt, so this stays offline.
        self.assertIn("Group title required.", transcript)
        self.assertEqual(status, 1, transcript)

    def stub_package(self):
        """A fetchable package whose cli.py reports what stdin held."""
        stub = tempfile.mkdtemp(prefix="bridge-stub-")
        self.addCleanup(shutil.rmtree, stub, True)
        os.mkdir(os.path.join(stub, "agent_bridge"))
        for module in MODULES:
            shutil.copy(ROOT / "agent_bridge" / module, os.path.join(stub, "agent_bridge", module))
        with open(os.path.join(stub, "agent_bridge", "cli.py"), "w") as handle:
            handle.write("import sys\n"
                         "def main():\n"
                         "    sys.stderr.write('STDIN=%r' % sys.stdin.read())\n"
                         "    return 0\n")
        return stub

    def stdin_seen_by_python(self, command, feed=b"", env=None):
        stub = self.stub_package()
        environment = dict(os.environ, AGENT_BRIDGE_RAW=f"file://{stub}", **(env or {}))
        child = subprocess.run(["setsid", "bash", "-c", command], cwd=self.work,
                               env=environment, input=feed, stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE, timeout=120)
        return child.stderr.decode("utf-8", "replace")

    def test_a_piped_run_never_hands_its_own_script_to_the_program(self):
        """The leak this guards: fd 0 is the script, so python would read the
        bootstrap's own tail and send `exit "$status"` to the group as chat."""
        seen = self.stdin_seen_by_python(f"cat {ROOT / 'agent-bridge.sh'} | bash -s -- --role worker")
        self.assertIn("STDIN=''", seen)
        self.assertNotIn("exit", seen.split("STDIN=")[1])
        self.assertIn("leaves no stdin for messages", seen)

    def test_a_process_substitution_run_keeps_the_callers_stdin(self):
        seen = self.stdin_seen_by_python(
            f"bash <(cat {ROOT / 'agent-bridge.sh'}) --role worker", feed=b"a real line\n")
        self.assertIn("STDIN='a real line\\n'", seen)
        self.assertNotIn("leaves no stdin", seen)

    def test_stdin_can_be_asserted_when_the_script_itself_came_from_stdin(self):
        """`bash -c "$(curl ...)"` leaves BASH_SOURCE unset too, but fd 0 there
        really is input, so the override must let the fed line through."""
        seen = self.stdin_seen_by_python(
            f'bash -c "$(cat {ROOT / "agent-bridge.sh"})" agent-bridge.sh --role worker',
            feed=b"asserted line\n", env={"AGENT_BRIDGE_STDIN": "ok"})
        self.assertIn("STDIN='asserted line\\n'", seen)
        self.assertNotIn("leaves no stdin", seen)

    def test_a_redirect_from_a_file_wins_over_an_attached_terminal(self):
        """How an unattended session is fed: a file or fifo on fd 0 must not be
        replaced by /dev/tty just because a terminal happens to be attached.
        Needs the pty, since that is the only place /dev/tty opens."""
        stub = self.stub_package()
        source = os.path.join(self.work, "outbox")
        with open(source, "w") as handle:
            handle.write("from the redirect\n")
        # From a copy, so the checkout beside the real script is not picked up.
        copied = os.path.join(self.work, "agent-bridge.sh")
        shutil.copy(ROOT / "agent-bridge.sh", copied)
        command = (f"cd {self.work} && AGENT_BRIDGE_RAW=file://{stub} "
                   f"bash {copied} --role worker < {source}")
        transcript, status = run_on_a_terminal(command, answers=[])
        self.assertEqual(status, 0, transcript)
        self.assertIn("STDIN='from the redirect", transcript)

    def test_a_piped_run_ignores_a_package_in_the_current_directory(self):
        """The token is in the environment, so a `agent_bridge/` the caller happened to
        be standing in must never be imported in place of the fetched one."""
        os.mkdir(os.path.join(self.work, "agent_bridge"))
        for name in ("__init__.py", "cli.py"):
            with open(os.path.join(self.work, "agent_bridge", name), "w") as handle:
                handle.write("def main():\n    print('DECOY')\n    return 0\n")
        seen = self.stdin_seen_by_python(f"cat {ROOT / 'agent-bridge.sh'} | bash -s -- --role worker")
        self.assertNotIn("DECOY", seen)
        self.assertIn("STDIN=", seen)

    def test_bash_keeps_reading_its_own_script_from_stdin(self):
        # Reattaching fd 0 in the shell would make bash read the terminal as script.
        self.assertNotIn("exec 0<", self.script)
        self.assertIn("<&3", self.script)


@needs
class DocumentedRecipeTests(unittest.TestCase):
    """The README's keep-alive recipe, run the way an agent would: one shell
    starts the session and exits, a later shell sends a line."""

    def setUp(self):
        self.work = tempfile.mkdtemp(prefix="bridge-fifo-")
        self.addCleanup(shutil.rmtree, self.work, True)
        self.stub = tempfile.mkdtemp(prefix="bridge-echo-")
        self.addCleanup(shutil.rmtree, self.stub, True)
        os.mkdir(os.path.join(self.stub, "agent_bridge"))
        for module in MODULES:
            shutil.copy(ROOT / "agent_bridge" / module, os.path.join(self.stub, "agent_bridge", module))
        # Stands in for the session loop: echoes each line, exits on /quit.
        with open(os.path.join(self.stub, "agent_bridge", "cli.py"), "w") as handle:
            handle.write("import sys\n"
                         "def main():\n"
                         "    for line in sys.stdin:\n"
                         "        line = line.strip()\n"
                         "        if line == '/quit':\n"
                         "            return 0\n"
                         "        sys.stderr.write('GOT %s\\n' % line)\n"
                         "        sys.stderr.flush()\n"
                         "    sys.stderr.write('END-OF-INPUT\\n')\n"
                         "    return 0\n")

    def shell(self, command):
        # Nothing is captured: a child blocked opening the fifo would hold the
        # pipe open and the call would never return.
        return subprocess.run(["bash", "-c", command], cwd=self.work,
                              env=dict(os.environ, AGENT_BRIDGE_RAW=f"file://{self.stub}"),
                              stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL, timeout=60)

    def log(self):
        path = os.path.join(self.work, "log")
        if not os.path.exists(path):
            return ""
        with open(path) as handle:
            return handle.read()

    def start(self, redirect):
        shutil.copy(ROOT / "agent-bridge.sh", os.path.join(self.work, "agent-bridge.sh"))
        os.mkfifo(os.path.join(self.work, "outbox"))
        # The starting shell exits here, exactly as an agent's would.
        self.shell(f"setsid bash agent-bridge.sh --role worker {redirect} >inbox 2>log &")
        # `<outbox` blocks on open until a writer arrives, so do not insist the
        # log appears: that difference is the point of these two tests.
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and not os.path.exists(
                os.path.join(self.work, "log")):
            time.sleep(0.1)

    def test_a_read_write_fifo_survives_the_shell_that_started_it(self):
        self.start("0<>outbox")
        self.shell('echo "hello from another shell" > outbox')
        time.sleep(1.0)
        self.assertIn("GOT hello from another shell", self.log())
        self.assertNotIn("END-OF-INPUT", self.log())
        self.shell('echo "/quit" > outbox')
        time.sleep(1.0)
        self.assertNotIn("END-OF-INPUT", self.log())

    def test_a_plain_read_redirect_dies_on_the_first_writers_exit(self):
        """Why the README says `0<>`: this is what the obvious form does."""
        self.start("<outbox")
        self.shell('echo "hello from another shell" > outbox')
        time.sleep(1.0)
        self.assertIn("END-OF-INPUT", self.log())

    def test_the_readme_recipe_uses_the_read_write_form(self):
        readme = (ROOT / "README.md").read_text()
        self.assertIn("0<>outbox", readme)


class CheckScriptTests(unittest.TestCase):
    def test_check_runs_the_whole_suite_from_anywhere(self):
        text = (ROOT / "check.sh").read_text()
        self.assertIn("unittest discover", text)
        self.assertIn('cd -- "$(dirname -- "$0")"', text)
