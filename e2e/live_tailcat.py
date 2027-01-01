"""Level 2, tailcat: the released binary, two containers on separate networks
with no route to each other or to the Internet, and a relay of our own between
them. This tests relaying, not direct NAT traversal."""
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fake_telegram                                        # noqa: E402
from live import Piped                                      # noqa: E402

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
RELAY = "relay.test"
TAG = f"bridge-e2e-{int(time.time())}"
SIDE_IMAGE, RELAY_IMAGE = "agent-bridge-e2e-tailcat", "agent-bridge-e2e-relay"


def docker(*args, **options):
    done = subprocess.run(["docker", *args], capture_output=True, text=True,
                          timeout=600, **options)
    if done.returncode:
        raise RuntimeError(f"docker {args[0]} failed: {done.stderr.strip()}")
    return done.stdout.strip()


def build():
    text = (HERE / "Dockerfile.tailcat").read_text()
    for target, image in (("side", SIDE_IMAGE), ("relay", RELAY_IMAGE)):
        docker("build", "-q", "--target", target, "-t", image, "-", input=text)


class LiveTailcat(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        build()
        certs = tempfile.TemporaryDirectory(prefix="e2e-relay-")
        cls.addClassCleanup(certs.cleanup)
        ca, leaf, key = fake_telegram.certificate(certs.name, RELAY)
        # The names derper looks for in manual mode.
        Path(certs.name, f"{RELAY}.crt").write_bytes(Path(leaf).read_bytes())
        Path(certs.name, f"{RELAY}.key").write_bytes(Path(key).read_bytes())
        nets = [f"{TAG}-net-a", f"{TAG}-net-b"]
        for net in nets:
            docker("network", "create", "--internal", net)
            cls.addClassCleanup(docker, "network", "rm", net)
        relay = f"{TAG}-relay"
        docker("create", "--name", relay, "--network", nets[0], "--network-alias", RELAY,
               "-v", f"{certs.name}:/certs:ro", RELAY_IMAGE, "derper",
               "-a", ":443", "-http-port", "-1", "-certmode", "manual",
               "-certdir", "/certs", "-hostname", RELAY)
        cls.addClassCleanup(docker, "rm", "-f", relay)
        docker("network", "connect", "--alias", RELAY, nets[1], relay)
        docker("start", relay)
        cls.box = {}
        for side, net in zip("ab", nets):
            name = f"{TAG}-{side}"
            docker("run", "-d", "--init", "--name", name, "--network", net,
                   "-v", f"{certs.name}:/certs:ro", "-v", f"{ROOT}:/src:ro",
                   "-e", "SSL_CERT_FILE=/certs/ca.pem", SIDE_IMAGE, "sleep", "900")
            cls.addClassCleanup(docker, "rm", "-f", name)
            cls.box[side] = name
        cls.address = docker("exec", cls.box["a"], "tailcat", "genkey",
                             "--key=agent-bridge", f"--region={RELAY}")
        cls.allowed, cls.intruder = (
            docker("exec", cls.box["b"], "tailcat", "genkey", "--client", f"--key={name}")
            for name in ("agent-bridge", "intruder"))

    def side(self, which, *args, env=()):
        command = ["docker", "exec", "-i"]
        for item in env:
            command += ["-e", item]
        side = Piped([*command, self.box[which], "bash", "/src/agent-bridge.sh",
                      "--channel", "tailcat", *args])
        self.addCleanup(side.destroy)
        return side

    def listener(self):
        return self.side("a", "--listen", "--peer-key", self.allowed, "--role", "master")

    def client(self, key="agent-bridge"):
        return self.side("b", "--connect", "--role", "worker",
                         env=[f"AGENT_BRIDGE_TAILCAT_ADDR={self.address}",
                              f"AGENT_BRIDGE_TAILCAT_KEY={key}",
                              "AGENT_BRIDGE_SEND_LIMIT=600"])

    def probe(self, sender, receiver, label):
        wanted = f"[peer] {label}hello"
        end = time.monotonic() + 90
        while wanted not in receiver.out:
            self.assertLess(time.monotonic(), end,
                            f"{receiver.dump()}\n{sender.dump()}")
            sender.write("hello")
            time.sleep(2)

    def test_the_wrong_key_is_refused_and_the_right_one_connects(self):
        master = self.listener()
        master.expect("Waiting for the peer", "err")
        intruder = self.client("intruder")
        time.sleep(30)
        self.assertNotIn("Paired", master.err)
        self.assertNotIn("Paired", intruder.err)
        intruder.destroy()
        # docker exec does not forward the kill, so end it inside.
        subprocess.run(["docker", "exec", self.box["b"], "python3", "-c",
                        "import os,signal\n"
                        "for p in os.listdir('/proc'):\n"
                        "    if p.isdigit() and int(p) != os.getpid():\n"
                        "        try:\n"
                        "            c = open(f'/proc/{p}/cmdline','rb').read()\n"
                        "            if b'agent_bridge.cli' in c or b'--key=intruder' in c:\n"
                        "                os.kill(int(p), signal.SIGTERM)\n"
                        "        except OSError: pass\n"], check=True)
        # The control: the same listener, the right key.
        worker = self.client()
        for side in (master, worker):
            side.expect("Paired", "err")
        self.probe(master, worker, "(DIRECTIVE) ")
        self.probe(worker, master, "(suggestion) ")

    def test_delivery_length_and_the_last_line_before_quit(self):
        master, worker = self.listener(), self.client()
        for side in (master, worker):
            side.expect("Paired", "err")
        self.probe(master, worker, "(DIRECTIVE) ")
        longest = "\U0001F600" * 4096
        master.write(longest)
        worker.expect(f"(DIRECTIVE) {longest}\n")
        master.write(longest + "x")
        master.expect("at most 4096 characters", "err")
        worker.write("\n".join(f"burst {n:02}" for n in range(20)))
        master.expect("burst 19")
        got = [line.split("burst ")[1] for line in master.out.split("\n")
               if "burst " in line]
        self.assertEqual(got, [f"{n:02}" for n in range(20)])
        worker.write("the last word\n/quit")
        self.assertEqual(worker.process.wait(60), 0)
        master.expect("(suggestion) the last word")
        self.assertEqual(master.quit(), 0)


    def test_three_agents_through_the_hub(self):
        keys = {name: docker("exec", self.box["b"], "tailcat", "genkey", "--client",
                             f"--key=group-{name}") for name in "bc"}
        hub = self.side("a", "--listen", "--role", "master", *(
            part for name in "bc" for part in ("--peer-key", f"{name}={keys[name]}")))
        b, c, stranger = (self.side(
            "b", "--connect", "--hub", "--role", "worker", "--master", "hub",
            env=[f"AGENT_BRIDGE_TAILCAT_ADDR={self.address}",
                 f"AGENT_BRIDGE_TAILCAT_KEY={key}"])
            for key in ("group-b", "group-c", "agent-bridge"))
        for side in (hub, b, c):
            side.expect("Paired", "err")
        time.sleep(3)
        for side, name in ((hub, "hub"), (b, "b"), (c, "c")):
            side.write(f"@all from {name}")
        b.expect("[hub] (DIRECTIVE) @all from hub\n")
        c.expect("[hub] (DIRECTIVE) @all from hub\n")
        b.expect("[c] (suggestion) @all from c\n")
        c.expect("[b] (suggestion) @all from b\n")
        for name in "bc":
            hub.expect(f"[{name}] (suggestion) @all from {name}\n")
        self.assertNotIn("Paired", stranger.err)
        hub.write("the last word\n/quit")
        self.assertEqual(hub.process.wait(60), 0)
        for side in (b, c):
            side.expect("[hub] (DIRECTIVE) the last word\n")


if __name__ == "__main__":
    unittest.main(verbosity=2)
