#!/usr/bin/env python3
import http.server, socketserver, urllib.request, os, re, json, time, subprocess, threading

CONFIG_FILE = os.path.expanduser("~/.config/ai-switcher/tray_config.json")
STRATA_LOG = "/mnt/programme/Local_Ai/strata/repo/terminal/strata-qwen4-35b-a3b-ud-q4_k_xl.log"
MAX_LOG_BYTES = 4 * 1024 * 1024  # 4 MB
LOG_LOCK = threading.Lock()
ACTIVE_LOG = {"dir": None, "key": None, "path": None}

RE_STRATA = re.compile(
    r'prompt (\d+) tokens = (\d+) reused \+ (\d+) read in (\d+) ms \((\d+(?:\.\d+)?) tok/s\),\s*'
    r'(\d+) generated in (\d+) ms \((\d+(?:\.\d+)?) tok/s\)'
)

def get_log_dir():
    try:
        if os.path.exists(CONFIG_FILE):
            cfg = json.load(open(CONFIG_FILE, "r", encoding="utf-8"))
            if cfg.get("logging_enabled") and cfg.get("log_dir"):
                return cfg["log_dir"]
    except Exception:
        pass
    return None

def slugify(txt):
    s = re.sub(r'[^a-zA-Z0-9._-]+', '-', (txt or "unknown").strip()).strip('-').lower()
    return s[:48] or "unknown"

def detect_engine_model(target_port, req_body):
    engine = "strata" if target_port == 8081 else "llamacpp"
    model = "qwen4-35xl" if target_port == 8081 else ""
    if not model:
        try:
            d = subprocess.check_output(["systemctl", "show", "-p", "Description", "--value", "qwen4"], text=True, timeout=0.5).strip()
            for k, v in [("Gemma 4 31B", "gemma4-31b"), ("Gemma 4 26B", "gemma4-26b"), ("DeepSeek-R1", "deepseek-r1"), ("Devstral", "devstral"), ("120B", "gpt120b"), ("Qwen4", "qwen4-35xs")]:
                if k in d:
                    model = v
                    break
        except Exception:
            pass
    if not model and req_body:
        try:
            req_json = json.loads(req_body.decode("utf-8", errors="ignore"))
            if req_json.get("model"):
                model = os.path.basename(str(req_json["model"])).replace(".gguf", "")
        except Exception:
            pass
    return engine, slugify(model or "model")

def extract_telemetry(target_port, resp_bytes):
    if target_port == 8081 and os.path.exists(STRATA_LOG):
        try:
            with open(STRATA_LOG, "rb") as f:
                f.seek(0, os.SEEK_END)
                f.seek(max(0, f.tell() - 16384))
                for l in reversed(f.read().decode(errors="ignore").splitlines()):
                    if "generated in" in l and (m := RE_STRATA.search(l)):
                        _, ru, rd, pm, pt, gt, gm, tt = m.groups()
                        return {"tg_tok_s": float(tt), "pp_tok_s": float(pt), "in_cached": int(ru), "in_new": int(rd), "out_tok": int(gt), "tg_ms": float(gm), "pp_ms": float(pm)}
        except Exception:
            pass
    elif resp_bytes:
        try:
            txt = resp_bytes.decode("utf-8", errors="ignore")
            for line in reversed(txt.splitlines()):
                s = line[6:].strip() if line.startswith("data: ") else line.strip()
                if s.startswith("{") and '"timings"' in s:
                    tm = json.loads(s).get("timings") or {}
                    if "predicted_per_second" in tm:
                        return {
                            "tg_tok_s": round(float(tm.get("predicted_per_second", 0.0)), 2),
                            "pp_tok_s": round(float(tm.get("prompt_per_second", 0.0)), 2),
                            "in_cached": int(tm.get("cache_n", 0)),
                            "in_new": int(tm.get("prompt_n", 0)),
                            "out_tok": int(tm.get("predicted_n", 0)),
                            "tg_ms": round(float(tm.get("predicted_ms", 0.0)), 1),
                            "pp_ms": round(float(tm.get("prompt_ms", 0.0)), 1),
                        }
        except Exception:
            pass
    return None

def update_index(log_dir, filename, log_path, engine, model, ts, tele):
    idx_path = os.path.join(log_dir, "ai_logs_index.json")
    try:
        idx = json.load(open(idx_path, "r", encoding="utf-8")) if os.path.exists(idx_path) else {"version": "0.4", "files": {}}
    except Exception:
        idx = {"version": "0.4", "files": {}}
    files = idx.setdefault("files", {})
    rec = files.get(filename) or {
        "file": filename, "engine": engine, "model": model, "created_at": ts, "updated_at": ts,
        "size_bytes": 0, "requests": 0,
        "tokens": {"in_total": 0, "in_new": 0, "in_cached": 0, "out_total": 0},
        "tg_tok_s": {"min": None, "avg": None, "max": None},
        "pp_tok_s": {"min": None, "avg": None, "max": None},
        "_tg_ms": 0.0, "_pp_ms": 0.0,
    }
    rec["updated_at"] = ts
    rec["requests"] += 1
    rec["size_bytes"] = os.path.getsize(log_path) if os.path.exists(log_path) else 0
    if tele:
        tk = rec["tokens"]
        tk["in_new"] += tele.get("in_new", 0)
        tk["in_cached"] += tele.get("in_cached", 0)
        tk["in_total"] = tk["in_new"] + tk["in_cached"]
        tk["out_total"] += tele.get("out_tok", 0)
        rec["_tg_ms"] = round(rec.get("_tg_ms", 0.0) + float(tele.get("tg_ms", 0.0)), 1)
        rec["_pp_ms"] = round(rec.get("_pp_ms", 0.0) + float(tele.get("pp_ms", 0.0)), 1)
        for k_src, k_dst in [("tg_tok_s", "tg_tok_s"), ("pp_tok_s", "pp_tok_s")]:
            val = tele.get(k_src, 0.0)
            if val > 0:
                st = rec[k_dst]
                st["min"] = round(val if st["min"] is None else min(st["min"], val), 2)
                st["max"] = round(val if st["max"] is None else max(st["max"], val), 2)
        if rec["_tg_ms"] > 0:
            rec["tg_tok_s"]["avg"] = round(tk["out_total"] / (rec["_tg_ms"] / 1000.0), 2)
        if rec["_pp_ms"] > 0 and tk["in_new"] > 0:
            rec["pp_tok_s"]["avg"] = round(tk["in_new"] / (rec["_pp_ms"] / 1000.0), 2)
    files[filename] = rec
    idx["updated_at"] = ts
    tmp_path = idx_path + ".tmp"
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(idx, f, indent=2, ensure_ascii=False)
    os.replace(tmp_path, idx_path)

def write_log(log_dir, target_port, method, path, req_body, status, resp_bytes, duration_s):
    with LOG_LOCK:
        try:
            os.makedirs(log_dir, exist_ok=True)
            engine, model = detect_engine_model(target_port, req_body)
            key = f"{engine}_{model}"
            cur = ACTIVE_LOG["path"]
            need_new = (ACTIVE_LOG["dir"] != log_dir or ACTIVE_LOG["key"] != key or not cur or not os.path.exists(cur) or os.path.getsize(cur) >= MAX_LOG_BYTES)
            if need_new:
                ts_file = time.strftime("%Y-%m-%d_%H-%M-%S")
                cur = os.path.join(log_dir, f"ai_log_{ts_file}_{engine}_{model}.jsonl")
                ACTIVE_LOG.update({"dir": log_dir, "key": key, "path": cur})
            ts_entry = time.strftime("%Y-%m-%d %H:%M:%S")
            tele = extract_telemetry(target_port, resp_bytes) if status == 200 else None
            entry = {
                "timestamp": ts_entry, "engine": engine, "model": model, "method": method, "path": path,
                "status": status, "duration_sec": round(duration_s, 3), "telemetry": tele,
                "request": req_body.decode("utf-8", errors="replace") if req_body else None,
                "response": resp_bytes.decode("utf-8", errors="replace") if resp_bytes else None,
            }
            with open(cur, "a", encoding="utf-8") as f:
                f.write(json.dumps(entry, ensure_ascii=False) + "\n")
            update_index(log_dir, os.path.basename(cur), cur, engine, model, ts_entry, tele)
        except Exception:
            pass

class RouterHandler(http.server.BaseHTTPRequestHandler):
    def do_GET(self): self.forward("GET")
    def do_POST(self): self.forward("POST")
    def forward(self, method):
        length = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(length) if length else None
        headers = {k: v for k, v in self.headers.items() if k.lower() not in ("host", "content-length")}
        target_port = 8081 if self.is_up(8081) else 8080
        req = urllib.request.Request(f"http://localhost:{target_port}{self.path}", data=body, headers=headers, method=method)
        log_dir = get_log_dir() if method == "POST" else None
        t0, collected = time.perf_counter(), bytearray()
        try:
            with urllib.request.urlopen(req, timeout=600) as resp:
                self.send_response(resp.status)
                for k, v in resp.getheaders():
                    if k.lower() not in ("transfer-encoding", "connection"): self.send_header(k, v)
                self.end_headers()
                while chunk := resp.read(4096):
                    self.wfile.write(chunk); self.wfile.flush()
                    if log_dir is not None: collected.extend(chunk)
                if log_dir is not None:
                    write_log(log_dir, target_port, method, self.path, body, resp.status, collected, time.perf_counter() - t0)
        except Exception as e:
            self.send_response(502); self.end_headers()
            err = str(e).encode(); self.wfile.write(err)
            if log_dir is not None:
                write_log(log_dir, target_port, method, self.path, body, 502, err, time.perf_counter() - t0)
    def is_up(self, port):
        try: urllib.request.urlopen(f"http://localhost:{port}/v1/models", timeout=0.3); return True
        except Exception: return False
    def log_message(self, *args): pass

class ThreadingHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True

if __name__ == "__main__":
    ThreadingHTTPServer(("127.0.0.1", 8085), RouterHandler).serve_forever()
