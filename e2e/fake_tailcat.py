#!/usr/bin/env python3
"""Stands in for the tailcat binary on one machine.

`serve ... SOCKET` publishes the listener's socket path in $FAKE_MEET; a client
connects to it and relays stdin and stdout, as tailcat does across a network.
Creating $FAKE_MEET/silent loses every byte, and every close, without ending
either process: a network that has silently gone away.

`serve --allow=KEYS exec -- COMMAND` runs COMMAND for each connection, as tailcat
0.8.0 was seen to do with several clients at once: the client's key is in
$TAILCAT_PEER_KEY, and a key that is not listed gets nothing. A client's key is made
from the name of its key file."""
import hashlib
import os
import signal
import socket
import subprocess
import sys
import threading
import time

meet = os.environ["FAKE_MEET"]
published = os.path.join(meet, "socket")
silent = os.path.join(meet, "silent")

with open(os.path.join(meet, "argv"), "a") as log:
    log.write(f"{os.getpid()} " + " ".join(sys.argv[1:]).replace("\n", ";") + "\n")

# Ignored so that only the program's own cleanup can end this on a hangup.
signal.signal(signal.SIGHUP, signal.SIG_IGN)



def option(name):
    return next(a.split("=", 1)[1] for a in sys.argv if a.startswith(f"--{name}="))


def publish(path):
    with open(published + ".new", "w") as f:
        f.write(path)
    os.replace(published + ".new", published)


def serve(conn, allowed, command):
    key = b""
    while not key.endswith(b"\n"):
        key += conn.recv(1) or b"\n"
    key = key.decode().strip()
    if key in allowed:
        subprocess.run(command, stdin=conn, stdout=conn,
                       env={**os.environ, "TAILCAT_PEER_KEY": key})
    conn.close()


if sys.argv[1] == "serve" and "exec" in sys.argv:
    own = os.path.join(meet, f"exec-{os.getpid()}")
    server = socket.socket(socket.AF_UNIX)
    server.bind(own)
    server.listen()
    publish(own)
    while True:
        threading.Thread(target=serve, daemon=True, args=(
            server.accept()[0], option("allow").split(","),
            sys.argv[sys.argv.index("--") + 1:])).start()
if sys.argv[1] == "serve":
    publish(sys.argv[-1])
    while True:
        signal.pause()


def dial():
    """Real tailcat keeps trying while the listener is away."""
    while True:
        if not os.path.exists(silent):
            conn = socket.socket(socket.AF_UNIX)
            try:
                with open(published) as f:
                    path = f.read()
                conn.connect(path)
                if os.path.basename(path).startswith("exec-"):
                    key = hashlib.sha256(option("key").encode()).hexdigest()
                    conn.sendall(f"nodekey:{key}\n".encode())
                return conn
            except OSError:
                conn.close()
        time.sleep(0.05)


conn = dial()
lost = threading.Event()      # once silent, this connection stays dead


def gone():
    if os.path.exists(silent):
        lost.set()
    return lost.is_set()


def up():
    while True:
        data = os.read(0, 65536)
        if not data:
            break
        if not gone():
            try:
                conn.sendall(data)
            except OSError:
                break


def watch():
    while not gone():
        time.sleep(0.05)


threading.Thread(target=up, daemon=True).start()
threading.Thread(target=watch, daemon=True).start()
while True:
    try:
        data = conn.recv(65536)
    except OSError:
        data = b""
    if gone():
        data or time.sleep(3600)     # not even the close gets through
        continue
    if not data:
        break
    os.write(1, data)
