#!/usr/bin/env python3
"""Debug: instrumented Python router through the exact parity sequence T02-T06."""
import json, os, shutil, signal, subprocess, sys, time
import urllib.request, urllib.error

BASE = "/tmp/p1_dbg4"
shutil.rmtree(f"{BASE}/logs", ignore_errors=True)
os.makedirs(f"{BASE}/logs", exist_ok=True)
cfg = {
    "ports": {"router": 18185, "llamacpp": 18180, "strata": 18181, "embedding": 18182},
    "automation": {"smart_task_routing": True, "auto_route_context_enabled": True,
                   "auto_switch_on_request": False, "fast_profile": "qwen4-strata",
                   "deep_profile": "gemma4-31b", "long_context_profile": "qwen4-long",
                   "max_inflight_requests": 1},
    "hardware": {"strata_enabled": True},
    "logging": {"enabled": True, "log_dir": f"{BASE}/logs", "max_file_mb": 4},
    "paths": {"base_dir": BASE, "strata_log": f"{BASE}/strata.log"},
    "services": {"strata": "ai-strata", "llamacpp": "ai-llamacpp"},
    "profiles": [
        {"id": "gemma4-31b", "engine": "llamacpp", "max_context": 4096, "desc": "Gemma 31B"},
        {"id": "qwen4-strata", "engine": "strata", "desc": "Qwen4 Strata"},
        {"id": "qwen4-long", "engine": "strata", "max_context": 131072, "desc": "Long context"},
        {"id": "heretic-v3", "engine": "strata", "aliases": ["heretic"], "desc": "Heretic"},
        {"id": "slow-model", "engine": "llamacpp", "desc": "Slow"},
    ],
}
p = f"{BASE}/py/.config/ai-switcher/config.json"
os.makedirs(os.path.dirname(p), exist_ok=True)
json.dump(cfg, open(p, "w"))
open(f"{BASE}/strata.log", "w").write("2026-12-16 10:00:00 INFO prefill: prompt 500 tokens = 400 reused + 100 read in 25 ms (4000.00 tok/s), 45 generated in 900 ms (50.00 tok/s)\n")

HERE = "/workspace/spikes/router_p1"
mocks = [subprocess.Popen([sys.executable, f"{HERE}/mock_backend_p1.py", str(pt), md, f"{BASE}/rec_{md}.jsonl"],
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
         for pt, md in ((18180, "llamacpp"), (18181, "strata"), (18182, "embedding"))]
py = subprocess.Popen([sys.executable, f"{BASE}/ai-router-instrumented.py"],
                      env={**os.environ, "HOME": f"{BASE}/py"},
                      stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
time.sleep(1.5)


def post(path, body, timeout=15):
    r = urllib.request.Request(f"http://127.0.0.1:18185{path}", data=json.dumps(body).encode(),
                               headers={"Content-Type": "application/json"})
    try:
        resp = urllib.request.urlopen(r, timeout=timeout)
        return resp.status, resp.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


try:
    print("T02:", post("/v1/chat/completions", {"model": "gemma4-31b", "messages": [{"role": "user", "content": "hi"}], "stream": True})[0]); time.sleep(0.6)
    print("T03:", post("/v1/chat/completions", {"model": "heretic", "messages": [{"role": "user", "content": "hi"}]})[0]); time.sleep(0.6)
    print("T04:", post("/v1/chat/completions", {"model": "gemma4-31b", "messages": [{"role": "user", "content": "x" * 20000}]})[0]); time.sleep(0.6)
    print("T05:", post("/v1/chat/completions", {"model": "auto-code", "messages": [{"role": "user", "content": "architect the module"}]})[0]); time.sleep(0.6)
    print("T06:", post("/v1/messages", {"model": "heretic", "system": [{"type": "text", "text": "Be brief"}, {"type": "text"}],
                                          "messages": [{"role": "user", "content": [{"type": "text", "text": "hi"}, {"no_text": True}]}],
                                          "max_tokens": 64})[0])
    time.sleep(1.0)
    print("log dir:", sorted(os.listdir(f"{BASE}/logs")))
finally:
    for pr in mocks:
        pr.kill()
    py.send_signal(signal.SIGTERM)
    time.sleep(0.5)
    err = py.stderr.read().decode()
    print("--- py stderr (tracebacks) ---")
    print(err[:4000])