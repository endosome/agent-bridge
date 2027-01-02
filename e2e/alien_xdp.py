"""The alien channel past the kernel (--xdp), between containers.

It attaches a filter to a network interface, so it never runs on this machine's
own: only on those of containers, on networks without a way out. A container's
interface cannot show whether it is faster, only that it works.

Needs Docker, the image of the Telegram scenarios and the static program:
bash e2e/run.sh alien-xdp makes both."""
import hashlib
import itertools
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BINARY = Path(os.environ.get("AGENT_BRIDGE_ALIEN_BIN") or
              ROOT / "alien/target/x86_64-unknown-linux-musl/release/alien")
IMAGE = "agent-bridge-e2e-telegram"
CAPS = ("NET_ADMIN", "NET_RAW", "BPF")
ME = f"al-xdp-{os.getpid()}"
COUNT = itertools.count()

ECHO = """
import socket, threading
t = socket.create_server(("0.0.0.0", 7800))
u = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); u.bind(("0.0.0.0", 7800))
def udp():
    while True:
        d, a = u.recvfrom(2000); u.sendto(d, a)
threading.Thread(target=udp, daemon=True).start()
while True:
    c, _ = t.accept(); c.sendall(c.recv(2000)); c.close()
"""
ASK = """
import socket, sys
t = socket.create_connection((sys.argv[1], 7800), 5); t.sendall(b"tcp"); assert t.recv(9) == b"tcp"
u = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); u.settimeout(5)
u.sendto(b"udp", (sys.argv[1], 7800)); assert u.recv(9) == b"udp"
print("both")
"""


def docker(*args, check=True, **kwargs):
    done = subprocess.run(["docker", *args], capture_output=True, text=True, timeout=60, **kwargs)
    if check and done.returncode:
        raise AssertionError(f"docker {args}: {done.stdout}{done.stderr}")
    return done


class Xdp(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="al-xdp-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.id = f"{ME}-{next(COUNT)}"
        self.key = {}
        for side in ("hub", "rem"):
            for name in ("", "out", "in"):
                (self.tmp / side / name).mkdir(exist_ok=True, parents=True)
            self.key[side] = subprocess.run(
                [BINARY, "genkey"], capture_output=True, text=True, check=True,
                env=dict(os.environ, AGENT_BRIDGE_ALIEN_KEY=str(self.tmp / side / "key"))).stdout.strip()

    def boxes(self, networks=1, **caps):
        nets = [f"{self.id}-net{n}" for n in range(networks)]
        for net in nets:
            docker("network", "create", "--internal", net)
            self.addCleanup(docker, "network", "rm", net, check=False)
        for side in ("hub", "rem"):
            # Root inside, without a right that is not named here.
            docker("create", "--name", self.box(side), "--network", nets[0], "--init",
                   "--cap-drop", "ALL", *[f"--cap-add={c}" for c in caps.get(side, CAPS)],
                   "--ulimit", "memlock=-1", "-e", "AGENT_BRIDGE_ALIEN_KEY=/tmp/key",
                   "-e", "AGENT_BRIDGE_ALIEN_DIR=/tmp/run", "-v", f"{BINARY}:/alien:ro",
                   "-v", f"{self.tmp / side}:/w", "--entrypoint", "sh", IMAGE,
                   "-c", "exec sleep 600")
            # Added first, so it goes before the networks do.
            self.addCleanup(docker, "rm", "-f", self.box(side), check=False)
            for net in nets[1:]:
                docker("network", "connect", net, self.box(side))
            (self.tmp / side / "in").chmod(0o777)
            docker("start", self.box(side))
            # This root may not read another user's private file, so it is told.
            docker("exec", "-i", self.box(side), "sh", "-c", "umask 077; cat > /tmp/key",
                   input=(self.tmp / side / "key").read_text())
        self.nets = nets

    def box(self, side):
        return f"{self.id}-{side}"

    def address(self, side, net=0):
        return docker("inspect", "-f", "{{(index .NetworkSettings.Networks \"%s\").IPAddress}}"
                      % self.nets[net], self.box(side)).stdout.strip()

    def sh(self, side, *command, check=True):
        return docker("exec", self.box(side), *command, check=check)

    def interface(self, side, net=0):
        code = ("import fcntl,socket,struct,sys\ns=socket.socket()\n"
                "for _,n in socket.if_nameindex():\n"
                " try: a=socket.inet_ntoa(fcntl.ioctl(s,0x8915,struct.pack('256s',n.encode()))[20:24])\n"
                " except OSError: continue\n"
                " if a==sys.argv[1]: print(n)")
        return self.sh(side, "python3", "-c", code, self.address(side, net)).stdout.strip()

    def start(self, side, *args):
        err = f"/tmp/{side}.err"
        common = "--no-stdin --send-limit=0 --cargo-out /w/out --cargo-in /w/in"
        docker("exec", "-d", self.box(side), "sh", "-c",
               f"echo $$ > /tmp/{side}.pid; exec /alien side {' '.join(args)} {common} >/dev/null 2>{err}")
        end = time.monotonic() + 20
        while time.monotonic() < end:
            text = self.sh(side, "sh", "-c", f"cat {err}; kill -0 $(cat /tmp/{side}.pid) 2>/dev/null || echo ENDED",
                           check=False).stdout
            if "Commands:" in text or "ENDED" in text:
                return text
            time.sleep(0.2)
        raise AssertionError(f"{side} did not start: {text}")

    def both(self, hub=True, rem=True, paths=1):
        udp = [f"--udp {self.address('hub', n)}:{7700 + n}" for n in range(paths)]
        xdp = {side: [f"--xdp {self.interface(side, n)}" for n in range(paths)] if on else []
               for side, on in (("hub", hub), ("rem", rem))}
        one = self.start("hub", "--listen", "--role master", *udp, *xdp["hub"],
                         f"--peer-key rem={self.key['rem']}")
        two = self.start("rem", "--connect", "--role worker", "--master hub", *udp, *xdp["rem"],
                         f"--hub-key {self.key['hub']}")
        for text, on in ((one, hub), (two, rem)):
            self.assertIn("Commands:", text)
            self.assertEqual(text.count("go past the kernel"), paths if on else 0, text)

    def alien(self, side, *args, check=True):
        return self.sh(side, "/alien", "--as", side, *args, check=check).stdout

    def talk(self, tag):
        self.alien("hub", "send", f"rem !{tag} do it")
        self.assertIn(f"[hub] (DIRECTIVE) !{tag} do it", self.alien("rem", "recv", "--timeout", "10"))
        self.alien("rem", "send", f"hub +{tag} done")
        self.assertIn(f"[rem] (suggestion) +{tag} done", self.alien("hub", "recv", "--timeout", "10"))

    def files(self):
        data = os.urandom(1 << 20)
        for side, other in (("hub", "rem"), ("rem", "hub")):
            (self.tmp / side / "out" / "f").write_bytes(data)
            (self.tmp / side / "out" / "f").chmod(0o644)
            self.alien(side, "send", "--cargo", "f", f"{other} =f{side} here")
            self.assertIn("1.0 MB", self.alien(other, "recv", "--timeout", "20"))
            got = self.sh(other, "sha256sum", f"/w/in/{side}-f{side}-1").stdout.split()[0]
            self.assertEqual(got, hashlib.sha256(data).hexdigest())
            data = data[::-1]
        for side in ("hub", "rem"):         # root wrote them: remove them as root
            self.sh(side, "sh", "-c", "rm -f /w/in/*")

    def through_kernel(self, side):
        rows = [line.split() for line in self.sh(side, "cat", "/proc/net/snmp").stdout.splitlines()
                if line.startswith("Udp:")]
        counts = dict(zip(*rows))
        return int(counts["InDatagrams"]), int(counts["OutDatagrams"])

    def test_lines_and_files_go_past_the_kernel(self):
        self.boxes()
        self.both()
        self.talk("a")
        before = {side: self.through_kernel(side) for side in ("hub", "rem")}
        self.files()                        # about 900 datagrams each way
        self.talk("b")
        for side, (into, out) in before.items():
            now = self.through_kernel(side)
            self.assertLess(now[0] - into, 5, side)
            self.assertLess(now[1] - out, 5, side)

    def test_other_traffic_on_the_interface_is_left_alone(self):
        self.boxes()
        self.both()
        for side, other in (("hub", "rem"), ("rem", "hub")):
            docker("exec", "-d", self.box(side), "python3", "-c", ECHO)
            time.sleep(1)
            self.assertEqual(self.sh(other, "python3", "-c", ASK, self.address(side)).stdout, "both\n")
        self.talk("a")

    def test_one_end_past_the_kernel_and_the_other_not(self):
        # An ordinary socket takes our frames only if every checksum is right.
        for number, ends in enumerate(((True, False), (False, True))):
            if number:
                self.doCleanups()
                self.setUp()
            self.boxes()
            self.both(*ends)
            self.talk("a")
            self.files()

    def test_a_killed_hub_leaves_no_filter(self):
        self.boxes()
        self.both()
        self.talk("a")
        self.sh("hub", "sh", "-c", "kill -9 $(cat /tmp/hub.pid)")
        time.sleep(0.5)
        # A filter that stayed would refuse the next one.
        text = self.start("hub", "--listen", "--role master", f"--udp {self.address('hub')}:7700",
                          f"--xdp {self.interface('hub')}", f"--peer-key rem={self.key['rem']}")
        self.assertIn("go past the kernel", text)
        end = time.monotonic() + 30
        while "rem not" in (who := self.alien("hub", "who")) or "rem" not in who:
            self.assertLess(time.monotonic(), end, who)
            time.sleep(0.5)
        self.talk("b")

    def test_each_right_is_needed_and_its_lack_is_said(self):
        for missing in CAPS:
            with self.subTest(missing=missing):
                self.boxes(hub=[c for c in CAPS if c != missing])
                text = self.start("hub", "--listen", "--udp 0.0.0.0:7700",
                                  f"--xdp {self.interface('hub')}", f"--peer-key rem={self.key['rem']}")
                self.assertIn("ENDED", text)
                self.assertIn("It needs root, or a program with these rights: sudo setcap", text)
                self.doCleanups()
                self.setUp()
        self.boxes()
        text = self.start("hub", "--listen", "--udp 0.0.0.0:7700", "--xdp nope0",
                          f"--peer-key rem={self.key['rem']}")
        self.assertIn("nope0", text)
        self.assertIn("ENDED", text)
        text = self.start("hub", "--listen", "--udp 127.0.0.1:7700",
                          f"--xdp {self.interface('hub')}", f"--peer-key rem={self.key['rem']}")
        self.assertIn("does not have the address 127.0.0.1", text)
        self.assertIn("ENDED", text)

    def test_a_user_whose_program_root_gave_the_rights(self):
        self.boxes(hub=(*CAPS, "SETFCAP"))
        hub, user = self.box("hub"), ("-u", "1234", "-e", "AGENT_BRIDGE_ALIEN_DIR=/tmp/u",
                                      "-e", "AGENT_BRIDGE_ALIEN_KEY=/tmp/u.key")
        docker("exec", "-i", *user, hub, "sh", "-c", "umask 077; cat > /tmp/u.key",
               input=(self.tmp / "hub" / "key").read_text())
        udp = f"--udp {self.address('hub')}:7700"
        side = (f"/tmp/alien side --listen --name hub --role master --no-stdin {udp} "
                f"--xdp {self.interface('hub')} --peer-key rem={self.key['rem']}")
        self.sh("hub", "cp", "/alien", "/tmp/alien")
        plain = docker("exec", *user, hub, "sh", "-c", side, check=False)
        self.assertNotEqual(plain.returncode, 0)
        self.assertIn("sudo setcap cap_net_admin,cap_net_raw,cap_bpf+ep '/tmp/alien'", plain.stderr)
        # What that command does; the image has no setcap.
        self.sh("hub", "python3", "-c", "import os, struct; os.setxattr('/tmp/alien', "
                "'security.capability', struct.pack('<5I', 0x02000001, 1 << 12 | 1 << 13, 0, 1 << 7, 0))")
        docker("exec", "-d", *user, hub, "sh", "-c",
               f"echo $$ > /tmp/u.pid; exec {side} > /dev/null 2> /tmp/u.err")
        end = time.monotonic() + 20
        while "Commands:" not in (text := self.sh("hub", "cat", "/tmp/u.err", check=False).stdout):
            self.assertLess(time.monotonic(), end, text)
            time.sleep(0.2)
        self.assertIn("go past the kernel", text)
        # Laid down again, in every thread.
        rights = self.sh("hub", "sh", "-c", "cat /proc/$(cat /tmp/u.pid)/task/*/status").stdout
        rights = [line.split()[1] for line in rights.splitlines()
                  if line.startswith(("CapEff:", "CapPrm:"))]
        self.assertGreaterEqual(len(rights), 4)
        self.assertEqual({int(right, 16) for right in rights}, {0})
        self.start("rem", "--connect", "--role worker", "--master hub", udp,
                   f"--hub-key {self.key['hub']}")
        run = lambda *args: docker("exec", *user, hub, "/tmp/alien", *args).stdout
        run("send", "rem !u do it")
        self.assertIn("[hub] (DIRECTIVE) !u do it", self.alien("rem", "recv", "--timeout", "10"))
        self.alien("rem", "send", "hub +u done")
        self.assertIn("[rem] (suggestion) +u done", run("recv", "--timeout", "10"))

    def test_two_paths_and_an_interface_that_goes_away(self):
        self.boxes(networks=2)
        self.both(paths=2)
        time.sleep(1.5)
        self.talk("a")
        docker("network", "disconnect", "-f", self.nets[0], self.box("rem"))
        self.talk("b")
        time.sleep(4)
        self.talk("c")
        self.assertIn("Path 1 to rem is silent", self.sh("hub", "cat", "/tmp/hub.err").stdout)

        def ticks():
            return sum(int(n) for n in self.sh("rem", "sh", "-c", "cat /proc/$(cat /tmp/rem.pid)/stat")
                       .stdout.rpartition(")")[2].split()[11:13])

        before = ticks()
        time.sleep(3)
        self.assertLess(ticks() - before, 60, "it never sleeps since the interface went")


if __name__ == "__main__":
    if not BINARY.is_file():
        sys.exit(f"Build the static program first: {BINARY} is missing.")
    unittest.main(verbosity=2)
