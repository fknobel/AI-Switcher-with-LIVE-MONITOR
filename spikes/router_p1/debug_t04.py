#!/usr/bin/env python3
"""Debug: T04 (context overflow) in isolation against the Python router."""
import json, os, shutil, signal, subprocess, sys, time
import urllib.request

BASE = "/tmp/p1_dbg3"
shutil.rmtree(BASE, ignore_errors=True)
os.makedirs(BASE)
cfg = {
    "ports": {"router": 18185, "llamacpp": 18180, "strata": 18181, "embedding": 18182},
    "automation": {"auto_switch_on_request": False, "smart_task_routing": True,
                   "auto_route_context_enabled": True, "deep_profile": "gemma4-31b",
                   "long_context_profile": "qwen4-long", "max_inflight_requests": 8},
    "hardware": {"strata_enabled": True},
    "logging": {"enabled": True, "log_dir": os.path.join(BASE, "logs"), "max_file_mb": 4},
    "paths": {"base_dir": BASE, "strata_log": os.path.join(BASE, "strata.log")},
    "services": {"strata": "ai-strata", "llamacpp": "ai-llamacpp"},
    "profiles": [
        {"id": "gemma4-31b", "engine": "llamacpp", "max_context": 4096, "desc": "G"},
        {"id": "qwen4-long", "engine": "strata", "max_context": 131072, "desc": "L"},
    ],
}
p = os.path.join(BASE, "py", ".config", "ai-switcher", "config.json")
os.makedirs(os.path.dirname(p))
json.dump(cfg, open(p, "w"))
open(os.path.join(BASE, "strata.log"), "w").write("")

HERE = "/workspace/spikes/router_p1"
mocks = [subprocess.Popen([sys.executable, f"{HERE}/mock_backend_p1.py", str(pt), md, f"{BASE}/rec_{md}.jsonl"],
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE)
         for pt, md in ((18180, "llamacpp"), (18181, "strata"))]
py = subprocess.Popen([sys.executable, "/workspace/scripts/ai-router.py"],
                      env={**os.environ, "HOME": os.path.join(BASE, "py")},
                      stdout=subprocess.PIPE, stderr=subprocess.PIPE)
time.sleep(1.5)
try:
    def post(model, content):
        body = json.dumps({"model": model, "messages": [{"role": "user", "content": content}]}).encode()
        r = urllib.request.Request("http://127.0.0.1:18185/v1/chat/completions", data=body,
                                   headers={"Content-Type": "application/json"})
        resp = urllib.request.urlopen(r, timeout=10)
        print("  ->", resp.status)

    print("T02-like (stream gemma):")
    body = json.dumps({"model": "gemma4-31b", "messages": [{"role": "user", "content": "hi"}], "stream": True}).encode()
    r = urllib.request.Request("http://127.0.0.1:18185/v1/chat/completions", data=body,
                               headers={"Content-Type": "application/json"})
    resp = urllib.request.urlopen(r, timeout=10)
    resp.read()
    print("  ->", resp.status)
    print("T03-like (heretic non-stream):")
    post("heretic-v3", "hi")
    print("T04-like (context overflow):")
    post("gemma4-31b", "x" * 20000)
    time.sleep(1.0)
    logs = os.path.join(BASE, "logs")
    print("log dir:", sorted(os.listdir(logs)) if os.path.isdir(logs) else "MISSING")
    print("strata rec lines:", sum(1 for _ in open(f"{BASE}/rec_strata.jsonl")) if os.path.exists(f"{BASE}/rec_strata.jsonl") else 0)
    print("--- py stderr ---")
    py.send_signal(signal.SIGTERM)
    time.sleep(0.3)
    print(py.stderr.read().decode()[:1500])
finally:
    for pr in mocks:
        pr.kill()
    try:
        py.kill()
    except Exception:
        pass