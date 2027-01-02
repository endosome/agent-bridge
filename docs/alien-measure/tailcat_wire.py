"""Time a line on the real tailcat channel: two containers, our own relay.
Needs Docker, and may pull images. Run: python3 -I -B docs/alien-measure/tailcat_wire.py"""
import os, pathlib, select, subprocess, sys, time
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "e2e"))
import live_tailcat as L

def pipe(command):
    return subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True)

def wait(stream, wanted, seconds):
    got, end = b"", time.monotonic() + seconds
    while wanted not in got:
        left = end - time.monotonic()
        assert left > 0 and select.select([stream], [], [], left)[0], f"no {wanted!r}: {got[-400:]!r}"
        got += os.read(stream.fileno(), 65536)

def summary(label, times):
    times.sort()
    print(f"load {os.getloadavg()[0]:4.1f}  {label}: median {times[len(times)//2]:.1f} ms  99th {times[int(len(times)*.99)]:.1f} ms  (n={len(times)})", flush=True)

case = L.LiveTailcat
case.setUpClass()
sides = []
try:
    box = case.box
    echo = pipe(["docker", "exec", "-i", box["a"], "cat"]); sides.append(echo)
    times = []
    for i in range(100):
        time.sleep(0.12); t = time.perf_counter(); echo.stdin.write(b"x%d\n" % i); echo.stdin.flush()
        wait(echo.stdout, b"x%d\n" % i, 10); times.append((time.perf_counter() - t) * 1000)
    summary("docker exec to cat and back (the harness itself)", times)
    base = ["bash", "/src/agent-bridge.sh", "--channel", "tailcat"]
    master = pipe(["docker", "exec", "-i", box["a"], *base, "--listen", "--peer-key", case.allowed, "--role", "master"]); sides.append(master)
    client = pipe(["docker", "exec", "-i", "-e", f"AGENT_BRIDGE_TAILCAT_ADDR={case.address}", "-e", "AGENT_BRIDGE_SEND_LIMIT=600",
                   box["b"], *base, "--connect", "--role", "worker"]); sides.append(client)
    wait(client.stderr, b"Paired", 90)
    time.sleep(3)
    times = []
    for i in range(150):
        time.sleep(0.12); mark = b"wire-%d." % i
        t = time.perf_counter(); client.stdin.write(mark + b"\n"); client.stdin.flush()
        wait(master.stdout, mark, 30); times.append((time.perf_counter() - t) * 1000)
    summary("tailcat, a line typed on one side to stdout of the other, relayed", times)
finally:
    for side in sides:
        side.kill()
    case.doClassCleanups()
