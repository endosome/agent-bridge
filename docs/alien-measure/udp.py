import socket, sys, time
s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
if sys.argv[1] == "echo":
    s.bind(("0.0.0.0", 7800))
    while True:
        d, a = s.recvfrom(2000); s.sendto(d, a)
s.connect((sys.argv[1], 7800)); t = []
for i in range(2000):
    time.sleep(0.003); a = time.perf_counter(); s.send(b"x" * 100); s.recv(2000); t.append((time.perf_counter() - a) * 1e6)
t.sort(); print(f"bare UDP echo, round trip: median {t[1000]:.0f} us  99th {t[1980]:.0f} us  (n=2000)")
