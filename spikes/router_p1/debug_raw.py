#!/usr/bin/env python3
"""Debug: raw requests against the Rust router (Host-check, chunked, no-CL)."""
import os, shutil, signal, socket, subprocess, sys, time, json

BASE = "/tmp/p1_dbg2"
shutil.rmtree(BASE, ignore_errors=True)
os.makedirs(BASE)
cfg = {
    "ports": {"router": 18186, "llamacpp": 18180, "strata": 18181, "embedding": 18182},
    "automation": {"auto_switch_on_request": False, "max_inflight_requests": 8},
    "hardware": {"strata_enabled": True},
    "logging": {"enabled": False, "log_dir": "", "max_file_mb": 4},
    "paths": {"base_dir": BASE, "strata_log": os.path.join(BASE, "strata.log")},
    "services": {}, "profiles": [{"id": "gemma4-31b", "engine": "llamacpp", "desc": "G"}],
}
p = os.path.join(BASE, "rs", ".config", "ai-switcher", "config.json")
os.makedirs(os.path.dirname(p))
json.dump(cfg, open(p, "w"))

HERE = "/workspace/spikes/router_p1"
mocks = [subprocess.Popen([sys.executable, f"{HERE}/mock_backend_p1.py", str(pt), md, f"{BASE}/rec_{md}.jsonl"],
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
         for pt, md in ((18180, "llamacpp"), (18181, "strata"))]
rs = subprocess.Popen(["/root/ai-router-rs/target/release/ai-router-rs"],
                      env={**os.environ, "HOME": os.path.join(BASE, "rs")},
                      stdout=subprocess.DEVNULL, stderr=open(f"{BASE}/rs.stderr", "wb"))
time.sleep(1.5)


def raw(payload, timeout=5):
    s = socket.create_connection(("127.0.0.1", 18186), timeout=timeout)
    s.sendall(payload)
    s.shutdown(socket.SHUT_WR)
    buf = b""
    try:
        while True:
            c = s.recv(65536)
            if not c:
                break
            buf += c
    except Exception as e:
        buf += b"<ERR " + str(e).encode() + b">"
    s.close()
    return buf


try:
    def raw2(payload, shutdown=True, timeout=5):
        s = socket.create_connection(("127.0.0.1", 18186), timeout=timeout)
        s.sendall(payload)
        if shutdown:
            s.shutdown(socket.SHUT_WR)
        buf = b""
        try:
            while True:
                c = s.recv(65536)
                if not c:
                    break
                buf += c
        except Exception as e:
            buf += b"<ERR " + str(e).encode() + b">"
        s.close()
        return buf

    print("a) SHUT_WR, conn-close: ", repr(raw2(b"GET /v1/models HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\n\r\n")[:120]))
    print("b) no SHUT, conn-close: ", repr(raw2(b"GET /v1/models HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\n\r\n", shutdown=False) [:120]))
    print("c) no SHUT, keep-alive: ", repr(raw2(b"GET /v1/models HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n", shutdown=False)[:120]))
    print("d) HTTP/1.0, no SHUT:   ", repr(raw2(b"GET /v1/models HTTP/1.0\r\nHost: 127.0.0.1\r\n\r\n", shutdown=False)[:120]))
    print("e) evil host, no SHUT:  ", repr(raw2(b"GET /v1/models HTTP/1.1\r\nHost: evil.com\r\nConnection: close\r\n\r\n", shutdown=False)[:120]))
    time.sleep(0.5)
finally:
    for pr in mocks + [rs]:
        pr.send_signal(signal.SIGTERM)
    time.sleep(0.3)
    print("--- rs stderr ---")
    print(open(f"{BASE}/rs.stderr").read()[:1500])