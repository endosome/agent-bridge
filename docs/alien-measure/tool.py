"""The tool server clock, by a compiled client (tool.c).
Needs: cargo build --release in alien/. Run: python3 -I -B docs/alien-measure/tool.py"""
import os, pathlib, shutil, subprocess, sys, tempfile, time
HERE = pathlib.Path(__file__).resolve().parent
B = str(HERE.parents[1] / "alien/target/release/alien")
T = tempfile.mkdtemp(prefix="al-tool-")
subprocess.run(["gcc", "-O2", "-o", T + "/tool", str(HERE / "tool.c")], check=True)
def run(spin, client):
    d = tempfile.mkdtemp(prefix="al-c-")
    env = dict(os.environ, AGENT_BRIDGE_ALIEN_DIR=d + "/run", XDG_STATE_HOME=d + "/state")
    procs = []
    for args in (["--listen"], ["--connect", "--name=bob"]):
        procs.append(subprocess.Popen([B, "side", *args, *(["--spin"] if spin else []), "--no-stdin", "--send-limit=0"],
                                      env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
        time.sleep(0.7)
    out = subprocess.run([T + "/tool", B, client, *(["spin"] if spin else [])], env=env, capture_output=True, text=True, timeout=60)
    for p in procs: p.kill(); p.wait()
    time.sleep(0.3); shutil.rmtree(d, True)
    return (out.stdout or out.stderr).strip()
for round in range(3):
    for spin in (False, True):
        for client in ("block", "spin"):
            print(f"load {os.getloadavg()[0]:4.1f}  alien {'spinning' if spin else 'default '}  client {'reads, asleep' if client == 'block' else 'spins        '}  {run(spin, client)}", flush=True)
shutil.rmtree(T, True)
