#!/usr/bin/env python3
"""Debug: raw Host-check request against a live Python router."""
import os, signal, socket, subprocess, sys, time

BASE = "/tmp/p1_parity"
proc = subprocess.Popen([sys.executable, "/workspace/scripts/ai-router.py"],
                        env={**os.environ, "HOME": os.path.join(BASE, "py")},
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
time.sleep(1.5)
try:
    s = socket.create_connection(("127.0.0.1", 18185), timeout=5)
    s.sendall(b"GET /v1/models HTTP/1.1\r\nHost: evil.com\r\nConnection: close\r\n\r\n")
    s.shutdown(socket.SHUT_WR)
    buf = b""
    try:
        while True:
            c = s.recv(65536)
            if not c:
                break
            buf += c
    except Exception as e:
        print("recv err:", e)
    print("RAW:", repr(buf[:400]))
    s.close()
finally:
    proc.send_signal(signal.SIGTERM)
    proc.wait(timeout=5)