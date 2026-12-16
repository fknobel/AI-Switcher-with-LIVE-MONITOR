#!/usr/bin/env python3
"""P1 parity tests: Rust ai-router-rs vs the Python ai-router.py reference.

Starts deterministic mock backends (llamacpp/strata/embedding), one Python
router and one Rust router against separate HOME configs, replays the same
request sequence to both and compares: status, response bytes/JSON, the
request bodies the backends recorded, guard bodies, JSONL log entries and
the ai_logs_index.json aggregates.

Run: python3 parity_tests.py   (exit 0 = all parity, 1 = divergences)
"""
import json, os, re, shutil, signal, socket, subprocess, sys, threading, time
import urllib.request, urllib.error

BASE = "/tmp/p1_parity"
HERE = os.path.dirname(os.path.abspath(__file__))
REPO = "/workspace"
RUST_BIN = "/root/ai-router-rs/target/release/ai-router-rs"
PY_ROUTER = os.environ.get("P1_PY_ROUTER", os.path.join(REPO, "scripts", "ai-router.py"))
PY_STDERR = os.path.join(BASE, "py_router.stderr")

P_LLAMA, P_STRATA, P_EMB = 18180, 18181, 18182
P_PY, P_RS = 18185, 18186
LG = "Respond strictly in the user's language (German or English). Never mix in Chinese characters or foreign words."

procs = []
results = []


def sh(*cmd, env=None, stderr_file=None):
    e = dict(os.environ)
    if env:
        e.update(env)
    err = open(stderr_file, "wb") if stderr_file else subprocess.DEVNULL
    return subprocess.Popen(list(cmd), env=e,
                            stdout=subprocess.DEVNULL, stderr=err)


def make_config(home, router_port, log_dir):
    cfg = {
        "ports": {"router": router_port, "llamacpp": P_LLAMA, "strata": P_STRATA, "embedding": P_EMB},
        "automation": {"smart_task_routing": True, "auto_route_context_enabled": True,
                       "auto_switch_on_request": False, "fast_profile": "qwen4-strata",
                       "deep_profile": "gemma4-31b", "long_context_profile": "qwen4-long",
                       "max_inflight_requests": 1},
        "hardware": {"strata_enabled": True},
        "logging": {"enabled": True, "log_dir": log_dir, "max_file_mb": 4},
        "paths": {"base_dir": BASE, "strata_log": os.path.join(BASE, "strata.log")},
        "services": {"strata": "ai-strata", "llamacpp": "ai-llamacpp"},
        "profiles": [
            {"id": "gemma4-31b", "engine": "llamacpp", "max_context": 4096, "desc": "Gemma 31B"},
            {"id": "qwen4-strata", "engine": "strata", "desc": "Qwen4 Strata"},
            {"id": "qwen4-long", "engine": "strata", "max_context": 131072, "desc": "Long context"},
            {"id": "heretic-v3", "engine": "strata", "aliases": ["heretic"], "desc": "Heretic"},
            {"id": "slow-model", "engine": "llamacpp", "desc": "Slow"},
        ],
    }
    p = os.path.join(home, ".config", "ai-switcher", "config.json")
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=2)


def wait_up(port, timeout=15):
    t0 = time.time()
    while time.time() - t0 < timeout:
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/v1/models", timeout=0.5).read()
            return True
        except Exception:
            time.sleep(0.1)
    return False


def req(port, method, path, body=None, ctype="application/json", timeout=15):
    data = body if body is None else (body.encode() if isinstance(body, str) else json.dumps(body).encode())
    r = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=data, method=method,
                               headers={"Content-Type": ctype} if data else {})
    try:
        resp = urllib.request.urlopen(r, timeout=timeout)
        out = resp.read()
        time.sleep(0.15)  # let the router's logging thread finish (max_inflight races)
        return resp.status, out
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def raw_req(payload: bytes, timeout=8):
    # NOTE: no SHUT_WR — hyper drops the response when the client half-closes
    # before reading (documented deviation vs BaseHTTPRequestHandler; real
    # clients never half-close). Read with socket timeout, then close.
    s = socket.create_connection(("127.0.0.1", payload_port[0]), timeout=timeout)
    try:
        s.sendall(payload)
        buf = b""
        try:
            while True:
                c = s.recv(65536)
                if not c:
                    break
                buf += c
        except socket.timeout:
            pass
        head, _, rest = buf.partition(b"\r\n\r\n")
        if not head:
            print(f"  raw_req: EMPTY RESPONSE (buf={buf[:80]!r})")
            return 0, b""
        parts = head.split(b" ")
        status = int(parts[1]) if len(parts) > 1 else 0
        cl = 0
        for line in head.split(b"\r\n")[1:]:
            if line.lower().startswith(b"content-length:"):
                cl = int(line.split(b":")[1])
        return status, rest[:cl] if cl else rest
    finally:
        s.close()


payload_port = [P_PY]


def record_new(recfile, before_size):
    with open(recfile, encoding="utf-8") as f:
        f.seek(before_size)
        lines = [l for l in f.read().splitlines() if l.strip()]
    return [json.loads(l) for l in lines]


def rec_size(recfile):
    return os.path.getsize(recfile) if os.path.exists(recfile) else 0


def check(name, ok, detail=""):
    results.append((name, ok, detail))
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f" — {detail}" if detail and not ok else ""))


def norm_entry(e):
    e = dict(e)
    e.pop("timestamp", None)
    e.pop("duration_sec", None)
    return json.dumps(e, sort_keys=True)


def suffix_key(fname):
    m = re.match(r"ai_log_\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2}_(.+)\.jsonl", fname)
    return m.group(1) if m else fname


def compare_logs(dir_py, dir_rs, name):
    def load(d):
        out = {}
        for fn in sorted(os.listdir(d)) if os.path.isdir(d) else []:
            if fn.startswith("ai_log_") and fn.endswith(".jsonl"):
                with open(os.path.join(d, fn), encoding="utf-8") as f:
                    out[suffix_key(fn)] = sorted(norm_entry(json.loads(l)) for l in f if l.strip())
        return out
    a, b = load(dir_py), load(dir_rs)
    check(f"{name}/jsonl", a == b, f"py={json.dumps(a)[:300]} rs={json.dumps(b)[:300]}")

    def load_idx(d):
        p = os.path.join(d, "ai_logs_index.json")
        if not os.path.exists(p):
            return {}
        with open(p, encoding="utf-8") as f:
            idx = json.load(f)
        # Merge per (engine, model): file SPLIT is timing-dependent (Python logs
        # sync, Rust from a spawned task), so aggregates are summed and averages
        # recomputed weighted — deterministic across both routers.
        out = {}
        for fn, rec in idx.get("files", {}).items():
            key = suffix_key(fn)
            t = out.setdefault(key, {"requests": 0, "_tg_ms": 0.0, "_pp_ms": 0.0,
                                     "tokens": {"in_total": 0, "in_new": 0, "in_cached": 0, "out_total": 0},
                                     "tg_min": None, "tg_max": None, "pp_min": None, "pp_max": None})
            t["requests"] += rec.get("requests", 0)
            for tk in t["tokens"]:
                t["tokens"][tk] += rec.get("tokens", {}).get(tk, 0)
            t["_tg_ms"] += rec.get("_tg_ms", 0.0)
            t["_pp_ms"] += rec.get("_pp_ms", 0.0)
            for side, pref in (("tg", "tg"), ("pp", "pp")):
                src = rec.get(f"{side}_tok_s", {})
                if "min" in src:
                    t[f"{pref}_min"] = min(t[f"{pref}_min"], src["min"]) if t[f"{pref}_min"] is not None else src["min"]
                    t[f"{pref}_max"] = max(t[f"{pref}_max"], src["max"]) if t[f"{pref}_max"] is not None else src["max"]
        res = {}
        for key, t in out.items():
            r = {"requests": t["requests"], "tokens": t["tokens"]}
            if t["_tg_ms"]:
                r["tg_tok_s"] = {"min": t["tg_min"], "max": t["tg_max"],
                                 "avg": round(t["tokens"]["out_total"] / (t["_tg_ms"] / 1000), 2)}
            if t["_pp_ms"]:
                r["pp_tok_s"] = {"min": t["pp_min"], "max": t["pp_max"],
                                 "avg": round(t["tokens"]["in_new"] / (t["_pp_ms"] / 1000), 2)}
            res[key] = json.dumps(r, sort_keys=True)
        return res
    ia, ib = load_idx(dir_py), load_idx(dir_rs)
    check(f"{name}/index", ia == ib, f"py={json.dumps(ia)[:300]} rs={json.dumps(ib)[:300]}")


def main():
    shutil.rmtree(BASE, ignore_errors=True)
    os.makedirs(BASE)
    # Deterministic strata log (regex row; routers read only the tail AFTER
    # `since` == EOF, so pp stays 0.0 on both sides — deterministic).
    with open(os.path.join(BASE, "strata.log"), "w") as f:
        f.write("2026-12-16 10:00:00 INFO prefill: prompt 500 tokens = 400 reused + 100 read in 25 ms (4000.00 tok/s), 45 generated in 900 ms (50.00 tok/s)\n")

    rec_llama = os.path.join(BASE, "rec_llama.jsonl")
    rec_strata = os.path.join(BASE, "rec_strata.jsonl")
    rec_emb = os.path.join(BASE, "rec_emb.jsonl")
    make_config(os.path.join(BASE, "py"), P_PY, os.path.join(BASE, "logs_py"))
    make_config(os.path.join(BASE, "rs"), P_RS, os.path.join(BASE, "logs_rs"))

    procs.append(sh(sys.executable, os.path.join(HERE, "mock_backend_p1.py"), str(P_LLAMA), "llamacpp", rec_llama))
    procs.append(sh(sys.executable, os.path.join(HERE, "mock_backend_p1.py"), str(P_STRATA), "strata", rec_strata))
    procs.append(sh(sys.executable, os.path.join(HERE, "mock_backend_p1.py"), str(P_EMB), "embedding", rec_emb))
    procs.append(sh(sys.executable, PY_ROUTER, env={"HOME": os.path.join(BASE, "py")},
                    stderr_file=PY_STDERR))
    procs.append(sh(RUST_BIN, env={"HOME": os.path.join(BASE, "rs")}))

    try:
        ok = all(wait_up(p) for p in (P_LLAMA, P_STRATA, P_EMB, P_PY, P_RS))
        if not ok:
            print("FATAL: a service did not come up")
            return 1

        # T01 models listing
        s1, b1 = req(P_PY, "GET", "/v1/models")
        s2, b2 = req(P_RS, "GET", "/v1/models")
        check("T01 models", s1 == s2 == 200 and json.loads(b1) == json.loads(b2),
              f"py={b1[:200]!r} rs={b2[:200]!r}")

        # T02 chat stream (llamacpp, timings telemetry)
        payload_port[0] = P_PY
        body = {"model": "gemma4-31b", "messages": [{"role": "user", "content": "hi"}], "stream": True}
        before = rec_size(rec_llama)
        s1, b1 = req(P_PY, "POST", "/v1/chat/completions", body)
        r1 = record_new(rec_llama, before)
        before = rec_size(rec_llama)
        s2, b2 = req(P_RS, "POST", "/v1/chat/completions", body)
        r2 = record_new(rec_llama, before)
        check("T02 stream status", s1 == s2 == 200, f"{s1}/{s2}")
        check("T02 stream bytes", b1 == b2, f"py={b1[:150]!r} rs={b2[:150]!r}")
        check("T02 backend body", len(r1) == 1 and len(r2) == 1 and json.loads(r1[0]["body"]) == json.loads(r2[0]["body"]),
              f"py={r1} rs={r2}")
        check("T02 routed llamacpp", r1 and r1[0]["mode"] == "llamacpp" and r2 and r2[0]["mode"] == "llamacpp")

        # T03 heretic alias -> strata, sampling defaults + language guard
        body = {"model": "heretic", "messages": [{"role": "user", "content": "hi"}]}
        before = rec_size(rec_strata)
        s1, b1 = req(P_PY, "POST", "/v1/chat/completions", body)
        r1 = record_new(rec_strata, before)
        before = rec_size(rec_strata)
        s2, b2 = req(P_RS, "POST", "/v1/chat/completions", body)
        r2 = record_new(rec_strata, before)
        check("T03 status+bytes", s1 == s2 == 200 and b1 == b2, f"{s1}/{s2} equal={b1==b2}")
        j1 = json.loads(r1[0]["body"]) if r1 else {}
        j2 = json.loads(r2[0]["body"]) if r2 else {}
        check("T03 heretic defaults", (j1.get("temperature"), j1.get("top_p"), j1.get("top_k"), j1.get("min_p")) == (0.8, 0.95, 20, 0.05)
              and (j2.get("temperature"), j2.get("top_p"), j2.get("top_k"), j2.get("min_p")) == (0.8, 0.95, 20, 0.05),
              f"py={j1} rs={j2}")
        g1 = j1.get("messages", [{}])[0]
        g2 = j2.get("messages", [{}])[0]
        check("T03 language guard", g1.get("role") == "system" and LG in g1.get("content", "")
              and g2.get("role") == "system" and LG in g2.get("content", ""), f"py={g1} rs={g2}")
        check("T03 backend bodies equal", json.loads(r1[0]["body"]) == json.loads(r2[0]["body"]), f"{r1[0]['body'][:200]} vs {r2[0]['body'][:200]}")

        # T04 context overflow -> long_context_profile (backend port switches;
        # the forwarded body keeps the client model — auto_switch is off).
        body = {"model": "gemma4-31b", "messages": [{"role": "user", "content": "x" * 20000}]}
        before = rec_size(rec_strata)
        s1, b1 = req(P_PY, "POST", "/v1/chat/completions", body)
        r1 = record_new(rec_strata, before)
        before = rec_size(rec_strata)
        s2, b2 = req(P_RS, "POST", "/v1/chat/completions", body)
        r2 = record_new(rec_strata, before)
        check("T04 context route", s1 == s2 == 200
              and r1 and r1[0]["mode"] == "strata" and r2 and r2[0]["mode"] == "strata"
              and json.loads(r1[0]["body"]) == json.loads(r2[0]["body"]),
              f"statuses={s1}/{s2} py={r1[:1]} rs={r2[:1]}")

        # T05 auto-code -> deep profile (pattern parity; backend port + body)
        body = {"model": "auto-code", "messages": [{"role": "user", "content": "architect the module"}]}
        before = rec_size(rec_llama)
        s1, b1 = req(P_PY, "POST", "/v1/chat/completions", body)
        r1 = record_new(rec_llama, before)
        before = rec_size(rec_llama)
        s2, b2 = req(P_RS, "POST", "/v1/chat/completions", body)
        r2 = record_new(rec_llama, before)
        check("T05 auto-code route", s1 == s2 == 200
              and r1 and r1[0]["mode"] == "llamacpp" and r2 and r2[0]["mode"] == "llamacpp"
              and json.loads(r1[0]["body"]) == json.loads(r2[0]["body"]),
              f"statuses={s1}/{s2} py={r1[:1]} rs={r2[:1]}")

        # T06 anthropic translation (blocks, system blocks, max_tokens)
        body = {"model": "heretic", "system": [{"type": "text", "text": "Be brief"}, {"type": "text"}],
                "messages": [{"role": "user", "content": [{"type": "text", "text": "hi"}, {"no_text": True}]}],
                "max_tokens": 64}
        before = rec_size(rec_strata)
        s1, b1 = req(P_PY, "POST", "/v1/messages", body)
        r1 = record_new(rec_strata, before)
        before = rec_size(rec_strata)
        s2, b2 = req(P_RS, "POST", "/v1/messages", body)
        r2 = record_new(rec_strata, before)
        check("T06 anthropic status", s1 == s2 == 200, f"{s1}/{s2}")
        j1 = json.loads(b1) if s1 == 200 else {}
        j2 = json.loads(b2) if s2 == 200 else {}
        env_ok = (j1.get("type") == "message" and j1.get("role") == "assistant"
                  and j2.get("type") == "message" and j2.get("role") == "assistant"
                  and j1.get("content") == j2.get("content")
                  and j1.get("stop_reason") == j2.get("stop_reason"))
        check("T06 envelope", env_ok, f"py={j1} rs={j2}")
        t1 = json.loads(r1[0]["body"]) if r1 else {}
        t2 = json.loads(r2[0]["body"]) if r2 else {}
        conv_ok = (t1.get("messages") == t2.get("messages") and t1.get("max_tokens") == t2.get("max_tokens")
                   and t1.get("stream") is False and t2.get("stream") is False
                   and t1.get("temperature") == 0.8 and t2.get("temperature") == 0.8)
        check("T06 translated body", conv_ok, f"py={json.dumps(t1)[:300]} rs={json.dumps(t2)[:300]}")

        # T07 anthropic stream -> 501
        s1, b1 = req(P_PY, "POST", "/v1/messages", {"model": "heretic", "messages": [], "stream": True})
        s2, b2 = req(P_RS, "POST", "/v1/messages", {"model": "heretic", "messages": [], "stream": True})
        check("T07 anthropic stream 501", s1 == s2 == 501 and json.loads(b1) == json.loads(b2), f"{s1}/{s2} {b1[:120]!r} vs {b2[:120]!r}")

        # T08 Host guard (raw socket, Host: evil.com)
        for port, tag in ((P_PY, "py"), (P_RS, "rs")):
            payload_port[0] = port
            st, bd = raw_req(b"GET /v1/models HTTP/1.1\r\nHost: evil.com\r\nConnection: close\r\n\r\n")
            check(f"T08 host {tag}", st == 403 and json.loads(bd) == {"error": {"message": "host not allowed"}}, f"{st} {bd[:120]!r}")

        # T09 chunked rejection (raw socket)
        for port, tag in ((P_PY, "py"), (P_RS, "rs")):
            payload_port[0] = port
            st, bd = raw_req(b"POST /v1/chat/completions HTTP/1.1\r\nHost: 127.0.0.1\r\nTransfer-Encoding: chunked\r\nConnection: close\r\n\r\n0\r\n\r\n")
            check(f"T09 chunked {tag}", st == 400, f"{st} {bd[:120]!r}")

        # T10 oversized Content-Length (raw socket, body never sent)
        for port, tag in ((P_PY, "py"), (P_RS, "rs")):
            payload_port[0] = port
            st, bd = raw_req(b"POST /v1/chat/completions HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Length: 300000000\r\nConnection: close\r\n\r\n")
            check(f"T10 maxbody {tag}", st == 400, f"{st} {bd[:120]!r}")

        # T11 embeddings -> embedding port
        body = {"model": "bge", "input": "hi"}
        before = rec_size(rec_emb)
        s1, b1 = req(P_PY, "POST", "/v1/embeddings", body)
        r1 = record_new(rec_emb, before)
        before = rec_size(rec_emb)
        s2, b2 = req(P_RS, "POST", "/v1/embeddings", body)
        r2 = record_new(rec_emb, before)
        check("T11 embeddings", s1 == s2 == 200 and json.loads(b1) == json.loads(b2)
              and r1 and r2 and json.loads(r1[0]["body"]) == json.loads(r2[0]["body"]), f"{s1}/{s2}")

        # T12 inflight cap: max_inflight=1 -> one 200, one 503 per router
        def overload(port):
            out = []
            def hit():
                out.append(req(port, "POST", "/v1/chat/completions",
                               {"model": "slow-model", "messages": [{"role": "user", "content": "hi"}]}, timeout=20)[0])
            th = [threading.Thread(target=hit) for _ in range(2)]
            for t in th: t.start()
            for t in th: t.join()
            return sorted(out)
        o1, o2 = overload(P_PY), overload(P_RS)
        time.sleep(1.2)  # let permits drain
        check("T12 inflight cap", o1 == o2 == [200, 503], f"py={o1} rs={o2}")

        # T13 /v1/status structure
        s1, b1 = req(P_PY, "GET", "/v1/status")
        s2, b2 = req(P_RS, "GET", "/v1/status")
        j1, j2 = json.loads(b1), json.loads(b2)
        st_ok = (s1 == s2 == 200 and j1.get("active_model") == j2.get("active_model") is None
                 and j1.get("embedding_active") == j2.get("embedding_active") is True
                 and j1.get("active_requests") == j2.get("active_requests") == 0)
        check("T13 status", st_ok, f"py={j1} rs={j2}")

        # T15 POST without Content-Length (HTTP/1.0, empty body) — parity on
        # status AND log entry, so it must run before the log comparison.
        # (No SHUT_WR: hyper drops responses on client half-close — harness
        # deviation only; real clients never half-close.)
        payload_port[0] = P_PY
        st1, bd1 = raw_req(b"POST /v1/chat/completions HTTP/1.0\r\nHost: 127.0.0.1\r\nConnection: close\r\n\r\n")
        payload_port[0] = P_RS
        st2, bd2 = raw_req(b"POST /v1/chat/completions HTTP/1.0\r\nHost: 127.0.0.1\r\nConnection: close\r\n\r\n")
        check("T15 no-CL parity", st1 == st2 and (st1 != 200 or bd1 == bd2), f"py={st1} rs={st2}")

        # T14 JSONL logs + index aggregates (after a drain: Rust logs async)
        time.sleep(1.0)
        compare_logs(os.path.join(BASE, "logs_py"), os.path.join(BASE, "logs_rs"), "T14 logs")

    finally:
        for p in procs:
            try:
                p.send_signal(signal.SIGTERM)
            except Exception:
                pass
        time.sleep(0.3)
        for p in procs:
            if p.poll() is None:
                p.kill()

    passed = sum(1 for _, ok, _ in results if ok)
    print(f"\n{passed}/{len(results)} parity checks passed")
    if os.path.exists(PY_STDERR):
        txt = open(PY_STDERR).read()
        if txt.strip():
            print("--- py router stderr ---")
            print(txt[:3000])
    with open(os.path.join(HERE, "PARITY_RESULTS.json"), "w", encoding="utf-8") as f:
        json.dump([{"test": n, "ok": ok, "detail": d} for n, ok, d in results], f, indent=2)
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())