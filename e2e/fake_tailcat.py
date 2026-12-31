#!/usr/bin/env python3
"""Stands in for the tailcat binary on one machine.

`serve ... SOCKET` publishes the listener's socket path in $FAKE_MEET; a client
connects to it and relays stdin and stdout, as tailcat does across a network.
Creating $FAKE_MEET/silent loses every byte, and every close, without ending
either process: a network that has silently gone away."""
import os
import signal
import socket
import sys
import threading
import time

meet = os.environ["FAKE_MEET"]
published = os.path.join(meet, "socket")
silent = os.path.join(meet, "silent")

with open(os.path.join(meet, "argv"), "a") as log:
    log.write(f"{os.getpid()} " + " ".join(sys.argv[1:]) + "\n")

# Ignored so that only the program's own cleanup can end this on a hangup.
signal.signal(signal.SIGHUP, signal.SIG_IGN)

if sys.argv[1] == "serve":
    with open(published + ".new", "w") as f:
        f.write(sys.argv[-1])
    os.replace(published + ".new", published)
    while True:
        signal.pause()


def dial():
    """Real tailcat keeps trying while the listener is away."""
    while True:
        if not os.path.exists(silent):
            conn = socket.socket(socket.AF_UNIX)
            try:
                with open(published) as f:
                    conn.connect(f.read())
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
