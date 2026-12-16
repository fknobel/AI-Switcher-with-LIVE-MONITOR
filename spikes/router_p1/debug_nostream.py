#!/usr/bin/env python3
"""Debug: non-stream chat through the Rust router; watch stderr + log dir."""
import os, shutil, signal, subprocess, sys, time
import urllib.request, json

BASE = "/tmp/p1_dbg"
shutil.rmtree(BASE, ignore_errors=True)
os.makedirs(BASE)
cfg = {
    "ports": {"router": 18186, "llamacpp": 18180, "strata": 18181, "embedding": 18182},
    "automation": {"auto_switch_on_request": False, "smart_task_routing": True,
                   "max_inflight_requests": 8},
    "hardware": {"strata_enabled": True},
    "logging": {"enabled": True, "log_dir": os.path.join(BASE, "logs"), "max_file_mb": 4},
    "paths": {"base_dir": BASE, "strata_log": os.path.join(BASE, "strata.log")},
    "services": {"strata": "ai-strata", "llamacpp": "ai-llamacpp"},
    "profiles": [{"id": "gemma4-31b", "engine": "llamacpp", "desc": "G"},
                 {"id": "qwen4-strata", "engine": "strata", "desc": "Q"}],
}
p = os.path.join(BASE, "rs", ".config", "ai-switcher", "config.json")
os.makedirs(os.path.dirname(p))
json.dump(cfg, open(p, "w"))
open(os.path.join(BASE, "strata.log"), "w").write("")

HERE = "/workspace/spikes/router_p1"
mocks = [subprocess.Popen([sys.executable, f"{HERE}/mock_backend_p1.py", str(pt), md, f"{BASE}/rec_{md}.jsonl"],
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
         for pt, md in ((18180, "llamacpp"), (18181, "strata"))]
rs = subprocess.Popen(["/root/ai-router-rs/target/release/ai-router-rs"],
                      env={**os.environ, "HOME": os.path.join(BASE, "rs")},
                      stdout=subprocess.DEVNULL, stderr=open(f"{BASE}/rs.stderr", "wb"))
time.sleep(1.5)
try:
    body = json.dumps({"model": "gemma4-31b", "messages": [{"role": "user", "content": "hi"}]}).encode()
    r = urllib.request.Request("http://127.0.0.1:18186/v1/chat/completions", data=body,
                               headers={"Content-Type": "application/json"})
    resp = urllib.request.urlopen(r, timeout=10)
    print("status:", resp.status, "body:", resp.read()[:80])
    time.sleep(1.5)
    logs = os.path.join(BASE, "logs")
    print("log dir:", os.listdir(logs) if os.path.isdir(logs) else "MISSING")
    for fn in os.listdir(logs) if os.path.isdir(logs) else []:
        print(fn, "->", open(os.path.join(logs, fn)).read()[:200])
finally:
    for pr in mocks + [rs]:
        pr.send_signal(signal.SIGTERM)
    time.sleep(0.3)
    print("--- rs stderr ---")
    print(open(f"{BASE}/rs.stderr").read()[:2000])