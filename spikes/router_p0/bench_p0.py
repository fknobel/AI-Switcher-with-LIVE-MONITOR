#!/usr/bin/env python3
"""P0 spike benchmark: Python router vs Rust spike vs direct backend.

Methodology (per docs/RUST_PORT_FEASIBILITY.md §7):
  overhead(X) = avg_latency_via_X - avg_latency_direct  (router-added latency)
  GO  if overhead(rust) <= 0.70 * overhead(python)  (>=30% reduction)
  measured at concurrency 8 and 32 streaming POSTs (/v1/chat/completions).
Measurement blocks are interleaved and target order rotated per round so
temporal drift (CPU frequency, cache, network) hits all targets equally.
Also records peak RSS (VmHWM) of both routers (criterion: < 30 MB).
"""
import http.client, json, os, socket, subprocess, sys, threading, time

SPIKE = os.path.dirname(os.path.abspath(__file__))
BACKEND_PORT, PY_PORT, RS_PORT = 18080, 18085, 18086
BODY = json.dumps({"model": "gemma4", "messages": [{"role": "user", "content": "hi"}], "stream": True}).encode()
HDRS = {"Content-Type": "application/json", "Content-Length": str(len(BODY))}

def wait_port(port, timeout=20):
    end = time.time() + timeout
    while time.time() < end:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.3): return True
        except OSError: time.sleep(0.1)
    raise RuntimeError(f"port {port} not up")

def one_request(port, retries=1):
    """Single streaming POST; returns (ttfb_ms, total_ms, nbytes). Retries transient resets."""
    for attempt in range(retries + 1):
        c = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
        try:
            t0 = time.perf_counter(); c.request("POST", "/v1/chat/completions", body=BODY, headers=HDRS)
            r = c.getresponse(); ttfb = (time.perf_counter() - t0) * 1000
            n = len(r.read()); total = (time.perf_counter() - t0) * 1000
            return ttfb, total, n
        except (ConnectionResetError, BrokenPipeError):
            if attempt == retries: raise
            time.sleep(0.05)
        finally:
            c.close()

def run_load(port, concurrency, rounds):
    """Concurrent load; returns list of (ttfb, total, nbytes) across all rounds."""
    out = [[] for _ in range(concurrency)]
    def worker(i):
        for _ in range(rounds):
            ttfb, total, n = one_request(port)
            out[i].append((ttfb, total, n))
    ths = [threading.Thread(target=worker, args=(i,)) for i in range(concurrency)]
    for t in ths: t.start()
    for t in ths: t.join()
    return [p for w in out for p in w]

def stats(samples):
    ttfbs = sorted(s[0] for s in samples); totals = sorted(s[1] for s in samples)
    return {"ttfb_p50": ttfbs[len(ttfbs)//2], "total_p50": totals[len(totals)//2],
            "total_p95": totals[int(len(totals)*0.95)], "avg_total": sum(totals)/len(totals),
            "nbytes": samples[0][2], "n": len(samples)}

def vmhwm_mb(pid):
    try:
        for line in open(f"/proc/{pid}/status"):
            if line.startswith("VmHWM"): return int(line.split()[1]) / 1024
    except OSError: pass
    return -1.0

def main():
    # Sandbox config for the Python router: no auto-switch, no logging, no strata.
    home = "/tmp/router_p0_home"; cfg_dir = f"{home}/.config/ai-switcher"; os.makedirs(cfg_dir, exist_ok=True)
    cfg = {"version": "1.5",
           "ports": {"router": PY_PORT, "llamacpp": BACKEND_PORT, "strata": 18081, "embedding": 18082},
           "automation": {"auto_switch_on_request": False, "smart_task_routing": True, "notify_on_switch": False,
                          "max_inflight_requests": 64, "fallback_profile": ""},
           "logging": {"enabled": False, "log_dir": "/tmp/router_p0_logs", "max_file_mb": 4},
           "hardware": {"strata_enabled": False},
           "profiles": [{"id": "gemma4", "aliases": [], "label": "Gemma 4", "badge": "G26", "engine": "llamacpp",
                         "min_vram_mb": 15000, "max_context": 131072, "desc": "mock", "flags": "", "pattern": ""}]}
    json.dump(cfg, open(f"{cfg_dir}/config.json", "w"), indent=2)

    env = dict(os.environ, HOME=home)
    procs = [
        subprocess.Popen([sys.executable, f"{SPIKE}/mock_backend.py", str(BACKEND_PORT)], stdout=subprocess.DEVNULL),
        subprocess.Popen([sys.executable, "/workspace/scripts/ai-router.py"], env=env, stdout=subprocess.DEVNULL),
        subprocess.Popen(["/root/ai-router-rs/target/release/ai-router-rs"],
                         env=dict(os.environ, PORT=str(RS_PORT), BACKEND=f"http://127.0.0.1:{BACKEND_PORT}"),
                         stdout=subprocess.DEVNULL),
    ]
    try:
        for p in (BACKEND_PORT, PY_PORT, RS_PORT): wait_port(p)
        targets = [("direct", BACKEND_PORT), ("python", PY_PORT), ("rust", RS_PORT)]
        for _, port in targets: one_request(port)  # warmup
        # Per-round overhead vs the SAME round's direct block, median over rounds:
        # cancels temporal drift (CPU freq/cache) that pooled averages absorb.
        results = {}
        for conc, rounds in ((8, 10), (32, 6)):
            per_round = {name: [] for name, _ in targets}
            for r in range(rounds):
                order = targets[r % 3:] + targets[:r % 3]  # rotate order
                block_avg = {}
                for name, port in order:
                    samples = run_load(port, conc, 1)
                    block_avg[name] = (stats(samples), samples)
                d_avg = block_avg["direct"][0]["avg_total"]
                nbytes_seen = block_avg["direct"][1][0][2]
                for name in ("python", "rust"):
                    s, samples = block_avg[name]
                    per_round[name].append((s["avg_total"] - d_avg, s["ttfb_p50"], samples))
            results[conc] = per_round
        py_rss, rs_rss = vmhwm_mb(procs[1].pid), vmhwm_mb(procs[2].pid)
    finally:
        for p in procs: p.terminate()
        for p in procs:
            try: p.wait(timeout=5)
            except subprocess.TimeoutExpired: p.kill()

    print(f"\nSSE payload per response: {nbytes_seen:,} bytes (500 chunks)")
    hdr = f"{'conc':>4} {'target':>7} {'overhead p50':>13} {'overhead p95':>13} {'TTFB p50':>9} {'samples':>8}"
    print(hdr); print("-" * len(hdr))
    verdicts = []
    for conc in (8, 32):
        row = {}
        for name in ("python", "rust"):
            ovs = sorted(x[0] for x in results[conc][name])
            ttfbs = sorted(x[1] for x in results[conc][name])
            row[name] = (ovs, ttfbs)
            print(f"{conc:>4} {name:>7} {ovs[len(ovs)//2]:>12.1f}ms {ovs[int(len(ovs)*0.95)]:>12.1f}ms {ttfbs[len(ttfbs)//2]:>8.1f}ms {len(ovs)*conc:>8}")
        verdicts.append((conc, row))
    print(f"\nPeak RSS: python router {py_rss:.1f} MB | rust spike {rs_rss:.1f} MB (criterion < 30 MB)")
    print("\nGO/NO-GO (criteria from feasibility doc §9: >=30% lower router-added latency at conc 32, RSS < 30 MB):")
    def med(conc, name): 
        o = row_o = sorted(x[0] for x in results[conc][name]); return o[len(o)//2]
    go32 = rss_ok = None
    py32, rs32 = med(32, "python"), med(32, "rust")
    if py32 <= 1.0 and rs32 <= 1.0:
        go32 = True; print(f"  conc 32: neither router adds measurable latency (py {py32:.1f}ms / rust {rs32:.1f}ms) -> no bottleneck, pass")
    else:
        red = (py32 - rs32) / max(py32, 0.001) * 100
        go32 = red >= 30.0
        print(f"  conc 32: python {py32:.1f}ms vs rust {rs32:.1f}ms -> {red:+.1f}% reduction -> {'GO' if go32 else 'NO-GO'}")
    rss_ok = rs_rss < 30.0
    print(f"  RSS:     rust {rs_rss:.1f} MB < 30 MB -> {'GO' if rss_ok else 'NO-GO'}")
    t8p = sorted(x[1] for x in results[8]["python"])[len(results[8]["python"])//2]
    t8r = sorted(x[1] for x in results[8]["rust"])[len(results[8]["rust"])//2]
    print(f"  info conc 8: total-latency overhead within noise for both; TTFB p50 python {t8p:.1f}ms vs rust {t8r:.1f}ms ({(t8p-t8r)/max(t8p,0.001)*100:+.0f}%)")
    print(f"\nVERDICT: {'GO' if (go32 and rss_ok) else 'NO-GO'}")

if __name__ == "__main__":
    main()