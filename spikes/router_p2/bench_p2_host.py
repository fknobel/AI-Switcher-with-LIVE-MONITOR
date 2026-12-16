#!/usr/bin/env python3
"""P2 benchmark: Python vs Rust router against REAL backends on the Z840 host.

Run ON THE HOST (not in the sandbox):  python3 spikes/router_p2/bench_p2_host.py

Methodology per P0 §11 (per-round median vs. same-round direct baseline):
  - discovers the live backend (strata 8081 preferred, else llama.cpp 8080)
  - isolated configs (auto-switch OFF, logging OFF, router ports 18185/18186)
    so no production model switching and no port 8085 involvement
  - warmup round, then ROUNDS rounds at CONC in {8, 32}; per round the py
    router, the rs router and the direct backend are measured in sequence
    (drift cancellation); per-round medians; overhead = proxied - direct
  - peak RSS from /proc/<pid>/status (VmHWM)

Safety: never binds 8081/8082/8085, never calls systemctl (auto-switch off,
services point at non-existent units), kills its own router processes at the end.
"""
import http.client, json, os, shutil, signal, socket, statistics, subprocess, sys, tempfile, threading, time
from concurrent.futures import ThreadPoolExecutor

REPO = os.environ.get("P2_REPO", os.path.expanduser("~/AI-Switcher-with-LIVE-MONITOR"))
if not os.path.isdir(REPO):
    # fallback: repo root = parent of spikes/
    REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
PY_ROUTER = os.path.join(REPO, "scripts", "ai-router.py")
RS_BIN_CANDIDATES = [
    os.path.join(REPO, "ai-router-rs", "target", "release", "ai-router-rs"),
    os.path.expanduser("~/.cache/ai-router-rs-build/target/release/ai-router-rs"),
    "/usr/local/bin/ai-router-rs",
]
RS_BIN = next((p for p in RS_BIN_CANDIDATES if os.path.exists(p)), RS_BIN_CANDIDATES[0])
P_LLAMA, P_STRATA, P_PY, P_RS = 8080, 8081, 18185, 18186
ROUNDS, CONCURRENCY = 5, (8, 32)
MAX_TOKENS = 32
PROMPT = "Antworte mit genau einem Satz."
BASE = tempfile.mkdtemp(prefix="ai-p2-bench-")


def tcp_up(port, timeout=1.0):
    s = socket.socket(); s.settimeout(timeout)
    try:
        s.connect(("127.0.0.1", port)); return True
    except Exception:
        return False
    finally:
        s.close()


def discover():
    if tcp_up(P_STRATA):
        return P_STRATA, "strata"
    if tcp_up(P_LLAMA):
        return P_LLAMA, "llamacpp"
    sys.exit("no live backend found (8081/8080 closed) — start strata/llama.cpp first")


def make_config(router_port, backend_port, engine):
    real = json.load(open(os.path.expanduser("~/.config/ai-switcher/config.json")))
    cfg = dict(real)
    cfg["ports"] = dict(real.get("ports", {}), router=router_port, llamacpp=P_LLAMA,
                       strata=P_STRATA, embedding=real.get("ports", {}).get("embedding", 8082))
    auto = dict(real.get("automation", {}))
    auto.update(auto_switch_on_request=False, notify_on_switch=False,
                smart_task_routing=False, auto_route_context_enabled=False,
                max_inflight_requests=64)
    cfg["automation"] = auto
    cfg["logging"] = dict(real.get("logging", {}), enabled=False)
    cfg["services"] = {"strata": "ai-strata-p2-nonexistent", "llamacpp": "ai-llamacpp-p2-nonexistent"}
    cfg["paths"] = dict(real.get("paths", {}), base_dir=BASE)
    hw = dict(real.get("hardware", {}))
    hw["strata_enabled"] = engine == "strata"
    cfg["hardware"] = hw
    d = os.path.join(BASE, f"home{router_port}", ".config", "ai-switcher")
    os.makedirs(d, exist_ok=True)
    p = os.path.join(d, "config.json")
    json.dump(cfg, open(p, "w"))
    return os.path.join(BASE, f"home{router_port}"), cfg


def pick_model(cfg, engine):
    profs = cfg.get("profiles", [])
    cands = [p for p in profs if p.get("engine") == engine]
    if not cands:
        sys.exit(f"no profile with engine {engine} in real config")
    for p in cands:  # prefer fast/strata-typical ids
        if engine == "strata" and ("qwen4" in p.get("id", "") or "strata" in p.get("id", "")):
            return p["id"]
    return cands[0]["id"]


def one_request(port, model, attempts=3):
    body = json.dumps({"model": model, "messages": [{"role": "user", "content": PROMPT}],
                       "stream": True, "max_tokens": MAX_TOKENS, "temperature": 0}).encode()
    for i in range(attempts):
        t0 = time.perf_counter()
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=120)
        try:
            conn.request("POST", "/v1/chat/completions", body=body,
                         headers={"Content-Type": "application/json"})
            resp = conn.getresponse()
            first = resp.read(1)
            ttft = time.perf_counter() - t0
            while resp.read(4096):
                pass
            total = time.perf_counter() - t0
            return ttft, total, resp.status
        except (OSError, http.client.HTTPException):
            # Connection resets under burst: Python router listens with the
            # default backlog (5), hyper has none — retries keep the run alive,
            # final failures are counted as bad per target.
            if i == attempts - 1:
                return None, None, -1
            time.sleep(0.05 * (i + 1))
        finally:
            conn.close()
    return None, None, -1


def bench_round(port, model, conc):
    barrier = threading.Barrier(conc)

    def worker():
        barrier.wait()
        return one_request(port, model)

    with ThreadPoolExecutor(max_workers=conc) as ex:
        raw = list(ex.map(lambda _: worker(), range(conc)))
    ok = [o for o in raw if o[0] is not None]
    bad = (conc - len(ok)) + sum(1 for o in ok if o[2] != 200)
    med = lambda xs: statistics.median(xs) if xs else float("nan")
    return {"ttft_p50": med([o[0] for o in ok]), "total_p50": med([o[1] for o in ok]), "bad": bad}


def hwm_mb(pid):
    try:
        for line in open(f"/proc/{pid}/status"):
            if line.startswith("VmHWM:"):
                return int(line.split()[1]) / 1024.0
    except Exception:
        pass
    return -1.0


def main():
    if not os.path.exists(RS_BIN):
        sys.exit(f"missing {RS_BIN} — run scripts/deploy_rust_router.sh build first")
    backend_port, engine = discover()
    home_py, cfg_py = make_config(P_PY, backend_port, engine)
    home_rs, cfg_rs = make_config(P_RS, backend_port, engine)
    open(os.path.join(BASE, "strata.log"), "w").close()
    model = pick_model(cfg_py, engine)
    print(f"backend: {'strata' if engine == 'strata' else 'llama.cpp'} :{backend_port} | model: {model}")
    print(f"configs: {BASE} (auto-switch OFF, logging OFF, ports {P_PY}/{P_RS})")

    procs = [
        subprocess.Popen([sys.executable, PY_ROUTER], env={**os.environ, "HOME": home_py},
                         stdout=subprocess.DEVNULL, stderr=subprocess.PIPE),
        subprocess.Popen([RS_BIN], env={**os.environ, "HOME": home_rs},
                         stdout=subprocess.DEVNULL, stderr=subprocess.PIPE),
    ]
    time.sleep(2.0)
    for p, port in zip(procs, (P_PY, P_RS)):
        if p.poll() is not None:
            sys.exit(f"router on {port} died: {p.stderr.read().decode()[:400]}")
        if not tcp_up(port, 2.0):
            for q in procs:
                q.kill()
            sys.exit(f"router on {port} not listening")

    results = {"backend": backend_port, "engine": engine, "model": model, "rounds": ROUNDS}
    try:
        for conc in CONCURRENCY:
            print(f"\n== conc {conc} ==")
            bench_round(P_PY, model, conc)  # warmup (both targets)
            bench_round(P_RS, model, conc)
            bench_round(backend_port, model, conc)
            rows = []
            for r in range(ROUNDS):
                py = bench_round(P_PY, model, conc)
                rs = bench_round(P_RS, model, conc)
                di = bench_round(backend_port, model, conc)
                rows.append((py, rs, di))
                print(f"  round {r+1}: py total_p50 {py['total_p50']*1000:7.1f} ms | "
                      f"rs {rs['total_p50']*1000:7.1f} ms | direct {di['total_p50']*1000:7.1f} ms | "
                      f"bad {py['bad']}/{rs['bad']}/{di['bad']}")
            ov_py = statistics.median([py["total_p50"] - di["total_p50"] for py, rs, di in rows])
            ov_rs = statistics.median([rs["total_p50"] - di["total_p50"] for py, rs, di in rows])
            tf_py = statistics.median([py["ttft_p50"] for py, rs, di in rows])
            tf_rs = statistics.median([rs["ttft_p50"] for py, rs, di in rows])
            results[f"conc{conc}"] = {"overhead_py_p50_ms": ov_py * 1000, "overhead_rs_p50_ms": ov_rs * 1000,
                                      "ttft_py_p50_ms": tf_py * 1000, "ttft_rs_p50_ms": tf_rs * 1000}
            red = (1 - ov_rs / ov_py) * 100 if ov_py > 0 else float("nan")
            print(f"  -> overhead p50: python {ov_py*1000:+.1f} ms | rust {ov_rs*1000:+.1f} ms "
                  f"| reduction {red:+.0f}% | TTFB {tf_py*1000:.1f} -> {tf_rs*1000:.1f} ms")
        results["rss_py_mb"] = hwm_mb(procs[0].pid)
        results["rss_rs_mb"] = hwm_mb(procs[1].pid)
        print(f"\npeak RSS: python {results['rss_py_mb']:.1f} MB | rust {results['rss_rs_mb']:.1f} MB")
        c32 = results.get("conc32", {})
        go = (c32.get("overhead_rs_p50_ms", 1e9) <= c32.get("overhead_py_p50_ms", 0) * 0.7
              and results["rss_rs_mb"] < 30.0)
        results["verdict"] = "GO" if go else "NO-GO/REVIEW"
        print(f"verdict (§9 criteria at conc 32): {results['verdict']}")
    finally:
        for p in procs:
            p.send_signal(signal.SIGTERM)
        shutil.rmtree(BASE, ignore_errors=True)
    # Repo mount on /mnt may be read-only for the user; write results to $HOME.
    out = os.path.expanduser("~/P2_RESULTS.json")
    json.dump(results, open(out, "w"), indent=2)
    print(f"results: {out}")


if __name__ == "__main__":
    main()