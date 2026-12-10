#!/usr/bin/env python3
"""Automated live switch event recorder and timing benchmark across AI profiles."""
import sys, os, time, json, subprocess, urllib.request

sys.path.insert(0, "/mnt/programme/Local_Ai/Basic_Config")
import ai_config

def gpu_vram():
    out = subprocess.check_output(
        ["nvidia-smi", "--query-gpu=memory.used,memory.free,memory.total", "--format=csv,noheader,nounits"],
        text=True,
    ).strip()
    u, f, t = [int(x.strip()) for x in out.split(",")]
    return u, f, t

def wait_ready(port, timeout_s=120):
    t0 = time.perf_counter()
    while (time.perf_counter() - t0) < timeout_s:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=1.5) as r:
                if r.status == 200:
                    return round(time.perf_counter() - t0, 2), True
        except Exception:
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/v1/models", timeout=1.5) as r:
                    if r.status == 200:
                        return round(time.perf_counter() - t0, 2), True
            except Exception:
                pass
        time.sleep(0.5)
    return round(time.perf_counter() - t0, 2), False

def probe_tokens(port, model_id):
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}/v1/chat/completions",
        data=json.dumps({
            "model": model_id,
            "messages": [{"role": "user", "content": "Reply with OK only."}],
            "max_tokens": 8,
            "temperature": 0.0,
        }).encode(),
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=60) as r:
        d = json.loads(r.read().decode())
    t = d.get("timings", {})
    return round(t.get("prompt_per_second", 0.0), 1), round(t.get("predicted_per_second", 0.0), 1)

def run_benchmark(profile_ids):
    cfg = ai_config.load_config()
    p_map = {p["id"]: p for p in cfg.get("profiles", [])}
    events = []
    print(f"=== Live Switch Event Recorder ({time.strftime('%Y-%m-%d %H:%M:%S')}) ===")
    for pid in profile_ids:
        prof = p_map.get(pid)
        if not prof:
            print(f"[SKIP] Unknown profile: {pid}")
            continue
        port = cfg["ports"]["strata"] if prof.get("engine") == "strata" else cfg["ports"]["llamacpp"]
        t_start = time.perf_counter()
        res = subprocess.run(["/usr/local/bin/ai-switch", pid, "--no-ide-sync"], capture_output=True, text=True)
        cmd_s = round(time.perf_counter() - t_start, 2)
        wait_s, ok = wait_ready(port, timeout_s=120) if res.returncode == 0 else (0.0, False)
        v_used, v_free, v_tot = gpu_vram()
        pp_tps, tg_tps = probe_tokens(port, pid) if ok else (0.0, 0.0)
        slot_files = os.listdir("/tmp/ai-slot-cache") if os.path.isdir("/tmp/ai-slot-cache") else []
        ev = {
            "profile": pid, "ok": ok, "switch_cmd_s": cmd_s, "model_load_s": wait_s,
            "total_s": round(cmd_s + wait_s, 2), "vram_used_mb": v_used, "vram_free_mb": v_free,
            "pp_tps": pp_tps, "tg_tps": tg_tps, "slot_cache_files": slot_files,
        }
        events.append(ev)
        status = "OK" if ok else "FAIL"
        print(f"[{status}] {pid:12s} | cmd={cmd_s:5.2f}s | load={wait_s:6.2f}s | total={ev['total_s']:6.2f}s | VRAM={v_used}/{v_tot} MiB | PP={pp_tps:5.1f} TG={tg_tps:5.1f} Tok/s")
        if res.returncode != 0:
            print("       stderr/stdout:", (res.stdout + res.stderr).strip())
    out_path = "/tmp/switch_events_report.json"
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(events, f, indent=2)
    print(f"\n[SAVED] Full event trace written to {out_path}")

if __name__ == "__main__":
    targets = sys.argv[1:] or ["qwen4-strata", "qwen4", "gemma4", "gemma4-31b", "devstral", "gpt120b", "qwen4"]
    run_benchmark(targets)
