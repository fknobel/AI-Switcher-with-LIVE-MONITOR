#!/usr/bin/env python3
"""
Unified OpenAI/Anthropic local AI gateway with automatic model switching,
proactive context-length routing, task-based routing, SSE telemetry, and auto-recovery.
"""
import http.server, socketserver, urllib.request, urllib.error, os, re, json, time, subprocess, threading, tempfile, uuid, socket
from ai_config import load_config

LOG_LOCK, SWITCH_LOCK, REQ_LOCK, GEN_LOCK = threading.Lock(), threading.Lock(), threading.Lock(), threading.Lock()
# Hop-by-hop/proxy headers must not be relayed; Accept-Encoding stripped so backends
# answer uncompressed and extract_telemetry can parse the response.
_HOP_HEADERS = {"host", "content-length", "connection", "proxy-connection", "proxy-authorization",
                "proxy-authenticate", "te", "trailer", "transfer-encoding", "upgrade", "keep-alive", "accept-encoding"}
MAX_INFLIGHT = 32  # concurrent request cap; overridden from cfg (automation.max_inflight_requests) at startup
ACTIVE_LOG = {"dir": None, "key": None, "path": None}
LAST_ACTIVITY, ACTIVE_REQUESTS, LAST_RECOVERY = time.time(), 0, {}
RE_STRATA = re.compile(r'prompt (\d+) tokens = (\d+) reused \+ (\d+) read in (\d+) ms \((\d+(?:\.\d+)?) tok/s\),\s*(\d+) generated in (\d+) ms \((\d+(?:\.\d+)?) tok/s\)')

def notify_desktop(cfg, title, msg):
    """Send non-blocking desktop notification if notifications are enabled."""
    if not cfg.get("automation", {}).get("notify_on_switch", True): return
    try: subprocess.Popen(["notify-send", "-a", "AI-Router", "-i", "dialog-information", title, msg], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    except Exception: pass

def slugify(txt):
    """Normalize arbitrary strings into filesystem-safe log identifiers."""
    return re.sub(r'[^a-zA-Z0-9._-]+', '-', (txt or "unknown").strip()).strip('-').lower()[:48] or "unknown"

def backend_port(cfg, profile):
    """Resolve backend port for a profile across Strata, Seppia (multi-port/version), llama.cpp and llamAmpere."""
    prof = profile or {}
    eng = str(prof.get("engine", "")).lower()
    if eng.startswith("strata"):
        return cfg["ports"]["strata"]
    if eng == "seppia":
        return int(prof.get("port") or cfg["ports"].get("seppia", 8090))
    return int(prof.get("port") or cfg["ports"]["llamacpp"])

def secure_temp_path(prefix, suffix):
    """Atomic temp path via mkstemp (fd closed immediately; caller writes/overwrites)."""
    fd, path = tempfile.mkstemp(prefix=prefix, suffix=suffix)
    os.close(fd)
    return path

GEN_QUEUE_TIMEOUT = 120  # max seconds a request may wait for the image generator
MAX_BODY = 256 * 1024 * 1024  # sane upper bound for Content-Length (base64 images included)

class IdeogramBusyError(RuntimeError):
    """Image generator lock timed out: transient resource busy -> 503 + Retry-After (not 500)."""

def cleanup_ideogram_outputs(out_dir, max_age_sec=86400):
    """Remove router-generated images older than max_age_sec. Prefix-scoped: foreign ComfyUI files untouched."""
    now = time.time()
    try:
        for name in os.listdir(out_dir):
            if not name.startswith(("edit_", "ideogram_api_")) or not name.endswith(".png"): continue
            path = os.path.join(out_dir, name)
            if os.path.islink(path) or not os.path.isfile(path): continue
            if now - os.path.getmtime(path) > max_age_sec: os.remove(path)
    except OSError: pass

def run_ideogram(cmd):
    """Run ideogram-gen exclusively (single GPU); fail fast instead of queueing behind a stuck job."""
    global LAST_ACTIVITY
    cleanup_ideogram_outputs(_comfy_out_dir(load_config()))  # N1: bound output-dir growth before each job
    if not GEN_LOCK.acquire(timeout=GEN_QUEUE_TIMEOUT): raise IdeogramBusyError("image generator busy, retry later")
    try: subprocess.run(cmd, check=True, timeout=660)
    finally: GEN_LOCK.release(); LAST_ACTIVITY = time.time()

def _ideogram_bin(cfg):
    """Absolute path for ideogram-gen: config key > base_dir > /usr/local/bin > PATH fallback."""
    for cand in (cfg.get("paths", {}).get("ideogram_gen", ""),
                 os.path.join(cfg.get("paths", {}).get("base_dir", ""), "ideogram-gen"),
                 "/usr/local/bin/ideogram-gen"):
        if cand and os.path.isfile(cand) and os.access(cand, os.X_OK): return cand
    return "ideogram-gen"

def _comfy_out_dir(cfg):
    """ComfyUI output dir: config key > project-root/ComfyUI/output > legacy fallback (migration-free)."""
    d = cfg.get("paths", {}).get("comfy_output_dir", "")
    if not d:
        base = cfg.get("paths", {}).get("comfyui_dir", "")
        d = os.path.join(base, "ComfyUI", "output") if base else "/mnt/programme/Local_Ai/ideogram-comfy/ComfyUI/output"
    return d

def _read_body(handler):
    """Read request body; None signals invalid/missing Content-Length or unsupported chunked encoding (caller answers 400)."""
    if "chunked" in (handler.headers.get("Transfer-Encoding") or "").lower(): return None  # T9: chunked bodies unsupported -> 400, never a silent empty body
    try: n = int(handler.headers.get("Content-Length", 0))
    except (TypeError, ValueError): return None
    if n < 0 or n > MAX_BODY: return None  # B5: negative (Claude S3) and absurd sizes -> 400, never a blocking read
    return handler.rfile.read(n) if n else b""

def _send_json_error(handler, code, msg, extra_headers=()):
    """Structured JSON error with Content-Length (and optional Retry-After etc.)."""
    if getattr(handler, "_started", False): return  # T1: a response is already in flight — never write a second one onto the same connection
    payload = json.dumps({"error": {"message": str(msg)}}).encode("utf-8")
    handler.send_response(code)
    handler.send_header("Content-Type", "application/json")
    for k, v in extra_headers: handler.send_header(k, v)
    handler.send_header("Content-Length", str(len(payload)))
    handler.end_headers(); handler.wfile.write(payload)

def estimate_prompt_tokens(payload_obj):
    """Estimate input token count from OpenAI chat payload (~3.5 chars per token)."""
    try:
        msgs = payload_obj.get("messages", [])
        tools = payload_obj.get("tools", [])
        raw_len = len(json.dumps(msgs, ensure_ascii=False)) + len(json.dumps(tools, ensure_ascii=False))
        return int(raw_len / 3.5)
    except Exception:
        return 0

def resolve_profile(cfg, model_name, payload_obj=None):
    """
    Resolve requested model string or alias to a concrete profile dict.
    Supports 'auto'/'auto-code' task routing and proactive context-overflow routing.
    """
    if not model_name: return None, ""
    q = model_name.strip().lower()
    auto = cfg.get("automation", {})
    profiles = cfg.get("profiles", [])
    by_id = {p["id"].lower(): p for p in profiles}
    reason = ""
    target = None

    if q in ("active", "current"):
        aid = get_active_profile_id(cfg) or cfg.get("automation", {}).get("fallback_profile", "seppia")
        return by_id.get(aid.lower()), "Follow active AI-Switcher model"

    # 1. Virtual smart-routing aliases ('auto', 'auto-code')
    if q in ("auto", "auto-code") and auto.get("smart_task_routing", True):
        # Depth = explicit task keywords ONLY. Agentic clients (Hermes, Cline,
        # ...) attach a large tool catalog + reasoning flag to every request,
        # and estimate_prompt_tokens counts the tool JSON too -- so has_tools /
        # reasoning_effort / est_tok are always-true here and would force every
        # chat onto the deep profile (endless switch thrashing).
        last_txt = ""
        for m in reversed((payload_obj or {}).get("messages", [])):
            if m.get("role") == "user":
                last_txt = str(m.get("content", "")).lower()[:1000]
                break
        is_deep = any(k in last_txt for k in ("architect", "refactor", "debug", "analyze", "step by step")) or bool(re.search(r"\bplan(s|ned|ning)?\b", last_txt))
        chosen_id = auto.get("deep_profile" if is_deep else "fast_profile", "qwen4-strata").lower()
        target = by_id.get(chosen_id)
        reason = f"Smart-Route ({'deep' if is_deep else 'fast'})"

    # 2. Direct profile ID, label, description, or alias lookup
    if not target:
        for p in profiles:
            aliases = [str(a).strip().lower() for a in p.get("aliases", [])]
            if q in (p["id"].lower(), str(p.get("label", "")).lower(), str(p.get("desc", "")).lower(), *aliases):
                target = p
                break

    # 3. Proactive context-length routing if prompt exceeds profile max_context
    if target and payload_obj and auto.get("auto_route_context_enabled", True):
        est_tok = estimate_prompt_tokens(payload_obj)
        max_ctx = int(target.get("max_context", 32768))
        # Reserve a response budget: requested output tokens (default 2048) plus a
        # 10% safety margin must fit into max_context -- not just the prompt.
        # (Replaces the old bare "est_tok > 0.90 * max_ctx" prompt-only check.)
        try: want_out = int(payload_obj.get("max_tokens") or payload_obj.get("max_completion_tokens") or 2048)
        except (TypeError, ValueError): want_out = 2048
        want_out = min(want_out, max(2048, max_ctx // 4))  # B4: a huge max_tokens must not force every request onto the long-context profile
        if int((est_tok + want_out) * 1.1) > max_ctx:
            lc_id = auto.get("long_context_profile", "").lower()
            lc_prof = by_id.get(lc_id)
            if lc_prof and lc_prof["id"] != target["id"] and int(lc_prof.get("max_context", 32768)) > max_ctx:
                target = lc_prof
                reason = f"Context-Auto-Route (~{est_tok}+{want_out} tok > {max_ctx})"

    return target, reason

def _tcp_up(port, timeout=0.05):
    """Cheap listening check (no HTTP round-trip) to pre-filter systemd queries."""
    try:
        with socket.create_connection(("127.0.0.1", int(port)), timeout=timeout): return True
    except OSError: return False

def get_active_profile_id(cfg):
    """Identify the running profile ID. TCP pre-check first: systemd is only
    queried for services whose backend port is actually listening (saves 2-3
    subprocess spawns per request while idle). Trade-off: a service that is
    active but still loading (port not up yet) reports as None for that window."""
    for p in cfg.get("profiles", []):
        if str(p.get("engine", "")).lower() == "seppia":
            sp_port = int(p.get("port") or cfg.get("ports", {}).get("seppia", 8090))
            if _tcp_up(sp_port):
                return p["id"]
    p_strata, p_llama = cfg["ports"]["strata"], cfg["ports"]["llamacpp"]
    strata_up, llama_up = _tcp_up(p_strata), _tcp_up(p_llama)
    if not strata_up and not llama_up: return None
    for eng_key, svc_key in (("strata_heretic", "strata_heretic"), ("strata", "strata"), ("llamacpp", "llamacpp")):
        if not (llama_up if eng_key == "llamacpp" else strata_up): continue
        svc = cfg["services"].get(svc_key)
        if not svc: continue
        try:
            if subprocess.check_output(["systemctl", "is-active", svc], text=True, stderr=subprocess.DEVNULL, timeout=2.0).strip() != "active": continue
            if eng_key == "strata_heretic": return "heretic-v3-strata"
            if eng_key == "strata": return "qwen4-strata"
            desc = subprocess.check_output(["systemctl", "show", "-p", "Description", "--value", svc], text=True, timeout=2.0).strip()
            for p in cfg.get("profiles", []):
                if str(p.get("engine", "")).lower() in ("llamacpp", "llamampere") and ((p.get("desc") and p["desc"] in desc) or p["id"] in desc.lower()):
                    return p["id"]
            # Fallback: inspect loaded model path via /props on llama port
            try:
                props = json.loads(urllib.request.urlopen(f"http://127.0.0.1:{p_llama}/props", timeout=0.5).read().decode("utf-8", errors="ignore"))
                mpath = str(props.get("model_path") or "").lower()
                if "llamampere" in mpath or "atx-ai4" in mpath:
                    return "nemochonk-llamampere"
                for p in cfg.get("profiles", []):
                    if str(p.get("engine", "")).lower() in ("llamacpp", "llamampere") and p["id"].lower() in mpath:
                        return p["id"]
            except Exception:
                pass
        except Exception: pass
    return None

def detect_engine_model(cfg, target_port, req_body):
    """Determine backend engine name and normalized model slug for JSONL logging."""
    active_id = get_active_profile_id(cfg) or ""
    active_p = next((p for p in cfg.get("profiles", []) if p.get("id") == active_id), {})
    engine = str(active_p.get("engine") or ("strata" if target_port == cfg["ports"]["strata"] else "llamacpp")).lower()
    model = get_active_profile_id(cfg) or ""
    if not model and req_body:
        try:
            rj = json.loads(req_body.decode("utf-8", errors="ignore"))
            if rj.get("model"): model = os.path.basename(str(rj["model"])).replace(".gguf", "")
        except Exception: pass
    return engine, slugify(model or ("qwen4-35xl" if engine == "strata" else "model"))

TELEM_SEEN = {}  # insertion-ordered set of already-attributed Strata telemetry row IDs
TELEM_LOCK = threading.Lock()

def fetch_strata_telemetry(cfg, timeout=0.5):
    """Pull per-request rows from Strata's read-only /v1/telemetry contract.
    Rows carry unique IDs, so returning only UNSEEN rows removes the shared-log
    attribution race (older rows can never be re-counted)."""
    try:
        r = urllib.request.urlopen(f"http://localhost:{cfg['ports']['strata']}/v1/telemetry", timeout=timeout)
        # only finished rows count: in-flight rows (state reading/decoding) carry zeros
        rows = [r for r in (json.loads(r.read().decode("utf-8", errors="ignore")).get("recent") or [])[-8:]
                if float(r.get("elapsed_s") or r.get("duration_s") or 0) > 0]
        fresh = []
        with TELEM_LOCK:
            for row in rows:
                rid = str(row.get("id") or "")
                if rid and rid not in TELEM_SEEN:
                    TELEM_SEEN[rid] = True
                    fresh.append(row)
            while len(TELEM_SEEN) > 512:  # bounded memory
                TELEM_SEEN.pop(next(iter(TELEM_SEEN)))
        return fresh
    except Exception:
        return None

def _usage_from_response(resp_bytes):
    """Extract usage counts (incl. cached_tokens details) from a streaming or plain OpenAI-style response."""
    if not resp_bytes: return None
    try:
        for line in reversed(resp_bytes.decode("utf-8", errors="ignore").splitlines()):
            s = line[6:].strip() if line.startswith("data: ") else line.strip()
            if not s.startswith("{"): continue
            u = json.loads(s).get("usage")
            if isinstance(u, dict) and "prompt_tokens" in u:
                pt = int(u.get("prompt_tokens") or 0)
                cached = int((u.get("prompt_tokens_details") or {}).get("cached_tokens") or 0)
                return {"in_cached": min(cached, pt), "in_new": max(0, pt - cached), "out_tok": int(u.get("completion_tokens") or 0)}
    except Exception:
        pass
    return None

def strata_log_pos(cfg):
    """End-of-file offset of the Strata log — captured before a request as attribution mark."""
    try: return os.path.getsize(cfg["paths"]["strata_log"])
    except OSError: return 0

def _strata_log_tele(cfg, since=0):
    """Newest finished 'prompt/generated' row in the strata log tail (only source for pp speed)."""
    slog = cfg["paths"]["strata_log"]
    if not os.path.exists(slog): return None
    try:
        with open(slog, "rb") as f:
            f.seek(0, os.SEEK_END); end = f.tell()
            start = max(0, end - 16384)
            if since > start: start = min(since, end)
            f.seek(start)
            for l in reversed(f.read().decode(errors="ignore").splitlines()):
                if "generated in" in l and (m := RE_STRATA.search(l)):
                    _, ru, rd, pm, pt, gt, gm, tt = m.groups()
                    return {"tg_tok_s": float(tt), "pp_tok_s": float(pt), "in_cached": int(ru), "in_new": int(rd),
                            "out_tok": int(gt), "tg_ms": float(gm), "pp_ms": float(pm)}
    except Exception: pass
    return None

def extract_telemetry(cfg, target_port, resp_bytes, since=0, duration_s=0.0):
    """Parse token counts and tokens/sec speeds from Strata logs or llama.cpp SSE/JSON responses.
    Strata rows come from /v1/telemetry (ID-correlated) when reachable; the log-tail
    path with `since` (offset at request start) is the fallback and only narrows the race."""
    if target_port == cfg["ports"]["strata"]:
        # 1) usage from this response (exact, race-free, incl. cached_tokens);
        # 2) finished /v1/telemetry row (ID-correlated, adds true tok_s); 3) log tail.
        u = _usage_from_response(resp_bytes)
        row = None
        if not u:
            fresh = fetch_strata_telemetry(cfg)
            if fresh: row = fresh[-1]
        if u or row:
            lg = _strata_log_tele(cfg, since) or {}  # pp speed exists only in the log line
            if row:
                pt, pr = int(row.get("prompt_tokens") or 0), int(row.get("prompt_read") or 0)
                el = float(row.get("elapsed_s") or 0.0)
                return {"tg_tok_s": round(float(row.get("tok_s") or 0.0), 2), "pp_tok_s": lg.get("pp_tok_s", 0.0),
                        "in_cached": min(pr, pt), "in_new": max(0, pt - pr), "out_tok": int(row.get("generated") or 0),
                        "tg_ms": round(el * 1000.0, 1), "pp_ms": lg.get("pp_ms", 0.0)}
            tg = round(u["out_tok"] / duration_s, 2) if (u["out_tok"] and duration_s > 0) else 0.0
            return {"tg_tok_s": tg, "pp_tok_s": lg.get("pp_tok_s", 0.0), "in_cached": u["in_cached"], "in_new": u["in_new"],
                    "out_tok": u["out_tok"], "tg_ms": round(duration_s * 1000.0, 1), "pp_ms": lg.get("pp_ms", 0.0)}
    if target_port == cfg["ports"]["strata"]:
        lg = _strata_log_tele(cfg, since)
        if lg: return lg
    elif resp_bytes:
        try:
            for line in reversed(resp_bytes.decode("utf-8", errors="ignore").splitlines()):
                s = line[6:].strip() if line.startswith("data: ") else line.strip()
                if not s.startswith("{"): continue
                obj = json.loads(s)
                if "timings" in obj and isinstance(obj["timings"], dict) and "predicted_per_second" in obj["timings"]:
                    tm = obj["timings"]
                    return {"tg_tok_s": round(float(tm.get("predicted_per_second", 0.0)), 2), "pp_tok_s": round(float(tm.get("prompt_per_second", 0.0)), 2),
                            "in_cached": int(tm.get("cache_n", 0)), "in_new": int(tm.get("prompt_n", 0)), "out_tok": int(tm.get("predicted_n", 0)),
                            "tg_ms": round(float(tm.get("predicted_ms", 0.0)), 1), "pp_ms": round(float(tm.get("prompt_ms", 0.0)), 1)}
                if "usage" in obj and isinstance(obj["usage"], dict):
                    u = obj["usage"]
                    return {"tg_tok_s": 0.0, "pp_tok_s": 0.0, "in_cached": 0, "in_new": int(u.get("prompt_tokens", 0)), "out_tok": int(u.get("completion_tokens", 0)), "tg_ms": 0.0, "pp_ms": 0.0}
        except Exception: pass
    return None

def update_index(log_dir, filename, log_path, engine, model, ts, tele):
    """Update aggregated token and token-weighted speed statistics in ai_logs_index.json."""
    idx_path = os.path.join(log_dir, "ai_logs_index.json")
    try: idx = json.load(open(idx_path, "r", encoding="utf-8")) if os.path.exists(idx_path) else {"version": "1.0", "files": {}}
    except Exception: idx = {"version": "1.0", "files": {}}
    files = idx.setdefault("files", {})
    rec = files.get(filename) or {"file": filename, "engine": engine, "model": model, "created_at": ts, "updated_at": ts, "size_bytes": 0, "requests": 0,
        "tokens": {"in_total": 0, "in_new": 0, "in_cached": 0, "out_total": 0}, "tg_tok_s": {"min": None, "avg": None, "max": None},
        "pp_tok_s": {"min": None, "avg": None, "max": None}, "_tg_ms": 0.0, "_pp_ms": 0.0}
    rec["updated_at"], rec["requests"] = ts, rec["requests"] + 1
    rec["size_bytes"] = os.path.getsize(log_path) if os.path.exists(log_path) else 0
    if tele:
        tk = rec["tokens"]
        tk["in_new"] += tele.get("in_new", 0); tk["in_cached"] += tele.get("in_cached", 0)
        tk["in_total"] = tk["in_new"] + tk["in_cached"]; tk["out_total"] += tele.get("out_tok", 0)
        rec["_tg_ms"] = round(rec.get("_tg_ms", 0.0) + float(tele.get("tg_ms", 0.0)), 1)
        rec["_pp_ms"] = round(rec.get("_pp_ms", 0.0) + float(tele.get("pp_ms", 0.0)), 1)
        for k in ("tg_tok_s", "pp_tok_s"):
            v = tele.get(k, 0.0)
            if v > 0:
                rec[k]["min"] = round(v if rec[k]["min"] is None else min(rec[k]["min"], v), 2)
                rec[k]["max"] = round(v if rec[k]["max"] is None else max(rec[k]["max"], v), 2)
        if rec["_tg_ms"] > 0: rec["tg_tok_s"]["avg"] = round(tk["out_total"] / (rec["_tg_ms"] / 1000.0), 2)
        if rec["_pp_ms"] > 0 and tk["in_new"] > 0: rec["pp_tok_s"]["avg"] = round(tk["in_new"] / (rec["_pp_ms"] / 1000.0), 2)
    files[filename], idx["updated_at"] = rec, ts
    with open(idx_path + ".tmp", "w", encoding="utf-8") as f: json.dump(idx, f, indent=2, ensure_ascii=False)
    os.replace(idx_path + ".tmp", idx_path)

def write_log(cfg, target_port, method, path, req_body, status, resp_bytes, duration_s, tele_since=0):
    """Append request/response telemetry to size-rotated JSONL log files."""
    with LOG_LOCK:
        try:
            log_dir, max_bytes = cfg["logging"]["log_dir"], int(cfg["logging"].get("max_file_mb", 4)) * 1024 * 1024
            os.makedirs(log_dir, exist_ok=True)
            engine, model = detect_engine_model(cfg, target_port, req_body)
            key, cur = f"{engine}_{model}", ACTIVE_LOG["path"]
            if ACTIVE_LOG["dir"] != log_dir or ACTIVE_LOG["key"] != key or not cur or not os.path.exists(cur) or os.path.getsize(cur) >= max_bytes:
                cur = os.path.join(log_dir, f"ai_log_{time.strftime('%Y-%m-%d_%H-%M-%S')}_{engine}_{model}.jsonl")
                ACTIVE_LOG.update({"dir": log_dir, "key": key, "path": cur})
            ts = time.strftime("%Y-%m-%d %H:%M:%S")
            tele = extract_telemetry(cfg, target_port, resp_bytes, since=tele_since, duration_s=duration_s) if status == 200 else None
            entry = {"timestamp": ts, "engine": engine, "model": model, "method": method, "path": path, "status": status,
                     "duration_sec": round(duration_s, 3), "telemetry": tele,
                     "request": req_body.decode("utf-8", errors="replace") if req_body else None,
                     "response": resp_bytes.decode("utf-8", errors="replace") if resp_bytes else None}
            with open(cur, "a", encoding="utf-8") as f: f.write(json.dumps(entry, ensure_ascii=False) + "\n")
            update_index(log_dir, os.path.basename(cur), cur, engine, model, ts, tele)
        except Exception: pass

def translate_anthropic_to_openai(body):
    """Translate Anthropic /v1/messages JSON payload into OpenAI /v1/chat/completions format."""
    try:
        data = json.loads(body.decode("utf-8"))
        msgs = []
        if data.get("system"):
            sys_txt = data["system"] if isinstance(data["system"], str) else "\n".join(b.get("text", "") for b in data["system"] if isinstance(b, dict))
            if sys_txt: msgs.append({"role": "system", "content": sys_txt})
        for m in data.get("messages", []):
            c = m.get("content", "")
            if isinstance(c, list): c = "\n".join(b.get("text", json.dumps(b)) for b in c if isinstance(b, dict))
            msgs.append({"role": m.get("role", "user"), "content": c})
        oai = {"model": data.get("model", ""), "messages": msgs, "stream": bool(data.get("stream", False))}
        for k in ("temperature", "max_tokens"):
            if k in data: oai[k] = data[k]
        if data.get("tools"):
            oai["tools"] = [{"type": "function", "function": {"name": t["name"], "description": t.get("description", ""), "parameters": t.get("input_schema", {})}} for t in data["tools"]]
        return json.dumps(oai).encode("utf-8")
    except Exception: return body

def idle_watchdog():
    """Background daemon that stops active models after idle_timeout_min of inactivity."""
    while True:
        time.sleep(30)
        try:  # one bad iteration (half-written config.json, ai-switch hang) must not kill the thread
            cfg = load_config()
            timeout_min = float(cfg.get("hardware", {}).get("idle_timeout_min", 0))
            if timeout_min > 0 and ACTIVE_REQUESTS == 0 and not GEN_LOCK.locked() and (time.time() - LAST_ACTIVITY) >= timeout_min * 60:
                with SWITCH_LOCK:  # re-check under the switch lock: a request may have registered meanwhile
                    with REQ_LOCK: idle = ACTIVE_REQUESTS == 0
                    if idle and get_active_profile_id(cfg):
                        subprocess.run([os.path.join(cfg["paths"]["base_dir"], "ai-switch"), "off"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=120)
        except Exception as e: print(f"[WATCHDOG-ERR] {e}", flush=True)

class RouterHandler(http.server.BaseHTTPRequestHandler):
    """HTTP request handler providing unified model endpoints, auto-switching, and streaming proxy."""
    def send_response(self, code, message=None):
        self._started = True  # T1: the status line is out — _send_json_error must not start a second response
        super().send_response(code, message)
    timeout = 300  # B1: socket timeout — a stalled client must not hold an inflight slot (MAX_INFLIGHT) forever

    def _host_ok(self):
        """C3: reject Host headers that are not loopback (DNS-rebinding defense)."""
        host = (self.headers.get("Host") or "").split(":")[0].lower()
        return host in ("", "localhost", "127.0.0.1", "::1", "[::1]")

    def do_GET(self):
        if not self._host_ok(): return _send_json_error(self, 403, "host not allowed")
        if self.path.startswith("/ideogram-out/"):
            import os
            fname = os.path.basename(self.path.split("?", 1)[0])
            fpath = os.path.join(_comfy_out_dir(load_config()), fname)
            # Only real image files from the output dir; refuse symlinks (no exotic file delivery).
            if fname.lower().endswith((".png", ".jpg", ".jpeg", ".webp", ".gif")) and os.path.isfile(fpath) and not os.path.islink(fpath):
                data = open(fpath, "rb").read()
                self.send_response(200)
                self.send_header("Content-Type", "image/png")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
                return
        self.forward("GET")
    def do_POST(self):
        if not self._host_ok(): return _send_json_error(self, 403, "host not allowed")
        # --- IDEOGRAM /v1/images/edits & CHAT-EDIT HOOK ---
        if self.path.rstrip("/") == "/v1/images/edits":
            import base64, subprocess, time, tempfile, os, email
            raw_body = _read_body(self)
            if raw_body is None:
                _send_json_error(self, 400, "invalid Content-Length"); return
            ct = self.headers.get("Content-Type", "")
            prompt, img_bytes, size = "", None, "1024x1024"
            if "multipart/form-data" in ct:
                msg = email.message_from_bytes(b"Content-Type: " + ct.encode() + b"\r\n\r\n" + raw_body)
                for part in msg.walk():
                    cd = part.get("Content-Disposition", "")
                    if 'name="prompt"' in cd:
                        prompt = part.get_payload(decode=True).decode("utf-8", errors="ignore").strip()
                    elif 'name="size"' in cd:
                        size = part.get_payload(decode=True).decode("utf-8", errors="ignore").strip()
                    elif 'name="image"' in cd or 'name="image[]"' in cd:
                        if img_bytes is None:
                            img_bytes = part.get_payload(decode=True)
            else:
                try: body = json.loads(raw_body.decode("utf-8")) if raw_body else {}
                except (ValueError, UnicodeDecodeError):
                    _send_json_error(self, 400, "invalid JSON body"); return
                prompt = body.get("prompt", "")
                size = body.get("size", "2048x2048")
                b64_in = body.get("image", "")
                if b64_in:
                    img_bytes = base64.b64decode(b64_in.split(",", 1)[-1])
            try:
                w, h = [max(256, (int(x) // 16) * 16) for x in size.lower().split("x")]
            except Exception:
                w, h = 1024, 1024
            src_png = secure_temp_path("ideogram_src_", ".png")
            out_png = os.path.join(tempfile.gettempdir(), f"ideogram_edit_{uuid.uuid4().hex}.png")
            try:
                cmd = [_ideogram_bin(load_config()), prompt, "-W", str(w), "-H", str(h), "-o", out_png, "--idle-timeout", "300"]
                if img_bytes:
                    open(src_png, "wb").write(img_bytes)
                    cmd.extend(["-r", src_png])
                run_ideogram(cmd)
                raw = open(out_png, "rb").read()
                out = json.dumps({"created": int(time.time()), "data": [{"b64_json": base64.b64encode(raw).decode("ascii")}]}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(out)))
                self.end_headers()
                self.wfile.write(out)
            except IdeogramBusyError as e:
                _send_json_error(self, 503, e, (("Retry-After", "30"),))
            except Exception as e:
                _send_json_error(self, 500, e)
            finally:
                for f in (src_png, out_png):
                    if os.path.exists(f): os.remove(f)
            return

        if self.path.rstrip("/") == "/v1/chat/completions":
            raw_body = _read_body(self)
            if raw_body is None:
                _send_json_error(self, 400, "invalid Content-Length"); return
            try:
                rj = json.loads(raw_body.decode("utf-8"))
                msgs = rj.get("messages", [])
                last_user = next((m for m in reversed(msgs) if m.get("role") == "user"), {})
                c = last_user.get("content", "")
                img_urls, t_parts = [], []
                if isinstance(c, list):
                    for part in c:
                        if part.get("type") == "text": t_parts.append(part.get("text", ""))
                        elif part.get("type") == "image_url": img_urls.append(part.get("image_url", {}).get("url", ""))
                else:
                    t_parts.append(str(c))
                user_txt = " ".join(t_parts).strip()
                is_task = user_txt.startswith("### Task:")
                if img_urls and not is_task and (user_txt.lower().startswith("/edit") or rj.get("model") in ("ideogram-4.6", "qwen4-strata", "auto-code")):
                    import base64, subprocess, time, tempfile, os, shutil
                    import re as _re
                    clean_prompt = _re.sub(r"<attached_files>.*?</attached_files>", "", user_txt, flags=_re.DOTALL).strip()
                    if clean_prompt.lower().startswith("/edit"):
                        clean_prompt = clean_prompt[5:].strip()
                    src_files = []
                    out_name = f"edit_{uuid.uuid4().hex}.png"
                    cfg_ed = load_config()
                    out_png = os.path.join(_comfy_out_dir(cfg_ed), out_name)
                    try:
                        cmd = [_ideogram_bin(cfg_ed), clean_prompt or "Edit image as requested", "-o", out_png, "--idle-timeout", "300"]
                        for u in img_urls[-2:]:
                            if u.startswith("data:image") and "," in u:
                                sp = secure_temp_path("ideogram_ref_", ".png")
                                src_files.append(sp)  # register first: cleanup must cover decode errors too
                                open(sp, "wb").write(base64.b64decode(u.split(",", 1)[1]))
                                cmd.extend(["-r", sp])
                        run_ideogram(cmd)
                        img_url = f"http://127.0.0.1:{cfg_ed['ports'].get('router', 8085)}/ideogram-out/{out_name}"
                        md_reply = f"![Ideogram 4.6 Edit]({img_url})"
                        cid = f"chatcmpl-{int(time.time())}"
                        if rj.get("stream"):
                            c1 = json.dumps({"id": cid, "object": "chat.completion.chunk", "created": int(time.time()), "model": "ideogram-4.6", "choices": [{"index": 0, "delta": {"role": "assistant", "content": md_reply}, "finish_reason": None}]})
                            c2 = json.dumps({"id": cid, "object": "chat.completion.chunk", "created": int(time.time()), "model": "ideogram-4.6", "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]})
                            sse = f"data: {c1}\n\ndata: {c2}\n\ndata: [DONE]\n\n".encode("utf-8")
                            self.send_response(200)
                            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                            self.send_header("Cache-Control", "no-cache")
                            self.send_header("Content-Length", str(len(sse)))
                            self.end_headers()
                            self.wfile.write(sse)
                        else:
                            resp_obj = {"id": cid, "object": "chat.completion", "created": int(time.time()), "model": "ideogram-4.6", "choices": [{"index": 0, "message": {"role": "assistant", "content": md_reply}, "finish_reason": "stop"}]}
                            out = json.dumps(resp_obj).encode("utf-8")
                            self.send_response(200)
                            self.send_header("Content-Type", "application/json")
                            self.send_header("Content-Length", str(len(out)))
                            self.end_headers()
                            self.wfile.write(out)
                    except IdeogramBusyError as e:
                        try: _send_json_error(self, 503, e, (("Retry-After", "30"),))
                        except Exception: pass
                    except Exception as e:  # never fall through to the LLM path (model switch + image blocks to a text backend)
                        try: _send_json_error(self, 500, f"image edit failed: {e}")
                        except Exception: pass
                    finally:
                        for f in src_files:
                            if os.path.exists(f): os.remove(f)
                    return
                # Für alle normalen Text-/Task-Requests an Strata: image_url-Blöcke entfernen, damit kein 400 entsteht
                for m in msgs:
                    if isinstance(m.get("content"), list):
                        m["content"] = " ".join(p.get("text", "") for p in m["content"] if p.get("type") == "text").strip() or "[Image attached]"
                raw_body = json.dumps(rj).encode("utf-8")
            except Exception as e:
                print(f"[IDEOGRAM-CHAT-ERR] {e}", flush=True)
            import io
            self.rfile = io.BytesIO(raw_body)
            if "Content-Length" in self.headers: del self.headers["Content-Length"]
            self.headers["Content-Length"] = str(len(raw_body))

        # --- IDEOGRAM /v1/images/generations HOOK ---
        if self.path.rstrip("/") == "/v1/images/generations":
            import base64, subprocess, time, tempfile, os
            raw = _read_body(self)
            if raw is None:
                _send_json_error(self, 400, "invalid Content-Length"); return
            try: body = json.loads(raw.decode("utf-8")) if raw else {}
            except (ValueError, UnicodeDecodeError):
                _send_json_error(self, 400, "invalid JSON body"); return
            prompt = body.get("prompt", "")
            size = body.get("size", "2048x2048")
            resp_fmt = body.get("response_format", "b64_json")
            try:
                w, h = [int(x) for x in size.lower().split("x")]
                w, h = max(256, (w // 16) * 16), max(256, (h // 16) * 16)
            except Exception:
                w, h = 1024, 1024
            cfg_gen = load_config()
            out_name = f"ideogram_api_{uuid.uuid4().hex}.png"
            # url mode: write into the served output dir (like chat-edit); b64 mode stays in /tmp
            tmp_png = os.path.join(_comfy_out_dir(cfg_gen) if resp_fmt != "b64_json" else tempfile.gettempdir(), out_name)
            try:
                run_ideogram([_ideogram_bin(cfg_gen), prompt, "-W", str(w), "-H", str(h), "-o", tmp_png, "--idle-timeout", "300"])
                with open(tmp_png, "rb") as f:
                    raw = f.read()
                item = {"b64_json": base64.b64encode(raw).decode("ascii")} if resp_fmt == "b64_json" else {"url": f"http://127.0.0.1:{cfg_gen['ports'].get('router', 8085)}/ideogram-out/{out_name}"}
                if resp_fmt == "b64_json":
                    os.remove(tmp_png)
                out = json.dumps({"created": int(time.time()), "data": [item]}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(out)))
                self.end_headers()
                self.wfile.write(out)
            except IdeogramBusyError as e:
                if os.path.exists(tmp_png): os.remove(tmp_png)  # no orphan on failure
                _send_json_error(self, 503, e, (("Retry-After", "30"),))
            except Exception as e:
                if os.path.exists(tmp_png): os.remove(tmp_png)
                _send_json_error(self, 500, e)
            return
        self.forward("POST")
    def is_up(self, port):
        try: urllib.request.urlopen(f"http://localhost:{port}/v1/models", timeout=0.3); return True
        except Exception: return False

    def ensure_requested_model(self, cfg, body, force_restart=False, reason=""):
        """Ensure the target profile is running, switching or restarting via ai-switch if needed."""
        if not body or not cfg.get("automation", {}).get("auto_switch_on_request", True): return True, "", body
        try: payload_obj = json.loads(body.decode("utf-8", errors="ignore"))
        except Exception: return True, "", body
        req_model = payload_obj.get("model", "")
        target_prof, auto_reason = resolve_profile(cfg, req_model, payload_obj)
        if not target_prof and force_restart:
            target_prof, _ = resolve_profile(cfg, get_active_profile_id(cfg))
        if not target_prof: return True, "", body
        if target_prof.get("engine") == "comfyui":
            # C1: image-engine profiles cannot serve chat; reject clearly instead of
            # switching ComfyUI and then waiting on the llama.cpp port until timeout.
            return False, f"UNSUPPORTED-ENGINE: '{target_prof['id']}' is an image-engine profile — use /v1/images or switch back", body
        eff_reason = reason or auto_reason
        with SWITCH_LOCK:
            # Recovery cooldown: a crash-looping backend must not be force-restarted
            # by every client retry; at most one recovery per profile per window.
            if force_restart:
                # A thread ahead of us may already have recovered the backend while we waited for
                # the lock; restarting a healthy backend would kill its in-flight requests.
                if self.is_up(backend_port(cfg, target_prof)): return True, "", body
                cooldown = float(cfg.get("automation", {}).get("recovery_cooldown_sec", 30))
                last = LAST_RECOVERY.get(target_prof["id"])
                if last is not None and time.monotonic() - last < cooldown:
                    return False, f"Recovery cooldown active for {target_prof['id']}", body
                LAST_RECOVERY[target_prof["id"]] = time.monotonic()
            # Sticky guard runs INSIDE the switch lock (serialized with the switch)
            # and this request is already counted in ACTIVE_REQUESTS (registered
            # before switching), so threshold > 1 means "another chat is busy".
            if req_model.strip().lower() in ("auto", "auto-code") and not force_restart:
                with REQ_LOCK: busy_now = ACTIVE_REQUESTS > 1
                if busy_now:
                    active_id = (get_active_profile_id(cfg) or "").lower()
                    by_id_sticky = {p["id"].lower(): p for p in cfg.get("profiles", [])}
                    active_prof = by_id_sticky.get(active_id)
                    if active_prof and target_prof["id"] != active_prof["id"]:
                        target_prof = active_prof
                        auto_reason = "Sticky: laufendem Chat folgen (Modell bleibt)"
            if req_model.strip().lower() in ("auto", "auto-code") or auto_reason:
                payload_obj["model"] = target_prof["id"]
                body = json.dumps(payload_obj).encode("utf-8")
            if not force_restart and get_active_profile_id(cfg) == target_prof["id"]: return True, "", body
            prof_label = target_prof.get("label") or target_prof["id"]  # profiles may lack 'label' (e.g. ideogram46)
            label = f"{prof_label} ({eff_reason})" if eff_reason else prof_label
            notify_desktop(cfg, "AI-Router Auto-Switch", f"Lade {label}...")
            sw_timeout = float(cfg.get("automation", {}).get("switch_timeout_sec", 90))
            try: res = subprocess.run([os.path.join(cfg["paths"]["base_dir"], "ai-switch"), target_prof["id"], "--no-ide-sync"], capture_output=True, text=True, timeout=sw_timeout + 120)
            except subprocess.TimeoutExpired: res = None  # a hung ai-switch must not hold SWITCH_LOCK forever
            if res is None or res.returncode != 0:
                if force_restart: LAST_RECOVERY[target_prof["id"]] = time.monotonic()  # cooldown counts from the END of a failed attempt
                return False, "ai-switch timed out" if res is None else (res.stdout + res.stderr).strip() or "Auto-switch failed", body
            port = backend_port(cfg, target_prof)
            deadline = time.time() + sw_timeout
            while time.time() < deadline:
                if self.is_up(port): return True, "", body
                time.sleep(0.5)
            if force_restart: LAST_RECOVERY[target_prof["id"]] = time.monotonic()
            return False, f"Timeout waiting for {target_prof['id']} on port {port}", body

    def ensure_embedding_worker(self, cfg):
        """Ensure background CPU embedding server is running on ports.embedding (auto-starting if configured)."""
        emb = cfg.get("embeddings", {})
        if not emb.get("enabled", True): return False, "Embeddings disabled in config.json"
        port = int(cfg["ports"].get("embedding", 8082))
        if self.is_up(port): return True, ""
        if not emb.get("auto_start", True): return False, "Embedding worker offline and auto_start disabled"
        with SWITCH_LOCK:
            if self.is_up(port): return True, ""
            try:
                res = subprocess.run([os.path.join(cfg["paths"]["base_dir"], "ai-switch"), "embed-on", "--no-ide-sync"], capture_output=True, text=True, timeout=60)
            except subprocess.TimeoutExpired:
                return False, "ai-switch embed-on timed out (60 s)"  # B2: must not hold SWITCH_LOCK forever
            if res.returncode != 0: return False, (res.stdout + res.stderr).strip() or "Failed to start embedding worker"
            deadline = time.time() + 15.0
            while time.time() < deadline:
                if self.is_up(port): return True, ""
                time.sleep(0.3)
            return False, f"Timeout waiting for embedding worker on port {port}"

    def handle_whisper_transcription(self, cfg, body):
        """Transcribe uploaded audio bytes via local whisper.cpp binary on background CPU node."""
        wh = cfg.get("whisper", {})
        if not wh.get("enabled", False):
            return _send_json_error(self, 503, "Whisper disabled in config.json")  # T2a: structured JSON + Content-Length
        wbin, wmod = wh.get("bin_path", ""), wh.get("model_path", "")
        if not (os.path.exists(wbin) and os.path.exists(wmod)):
            return _send_json_error(self, 503, "Whisper binary or model not found")
        import tempfile, email
        ct = self.headers.get("Content-Type", "")
        if "multipart/form-data" in ct and body:  # T2c/F2: OpenAI clients upload multipart — transcribe the 'file' part, not the raw form
            msg = email.message_from_bytes(b"Content-Type: " + ct.encode() + b"\r\n\r\n" + body)
            body = next((q.get_payload(decode=True) for q in msg.walk() if 'name="file"' in q.get("Content-Disposition", "")), body)
        with tempfile.NamedTemporaryFile(suffix=".wav", delete=True) as tf:
            tf.write(body or b""); tf.flush()
            cmd = [wbin, "-m", wmod, "-f", tf.name, "-t", str(int(wh.get("threads", 4))), "-nt"]
            if cfg.get("hardware", {}).get("numa_enabled") and os.path.exists("/usr/bin/numactl"):
                bg = int(cfg["hardware"].get("bg_numa_node", 0))
                cmd = ["/usr/bin/numactl", f"--cpunodebind={bg}", f"--membind={bg}"] + cmd
            try: res = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
            except subprocess.TimeoutExpired: return _send_json_error(self, 504, "whisper transcription timed out (120 s)")  # T2b: no dropped connection
            except OSError as e: return _send_json_error(self, 502, f"whisper execution failed: {e}")
            if res.returncode != 0:  # T2c: a failed whisper run must not look like a successful empty transcript
                return _send_json_error(self, 502, f"whisper failed (rc={res.returncode}): {res.stderr.strip()[-300:]}")
            out = json.dumps({"text": res.stdout.strip()}).encode("utf-8")
            self.send_response(200); self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(out)))
            self.end_headers(); self.wfile.write(out)

    def forward(self, method):
        global LAST_ACTIVITY, ACTIVE_REQUESTS
        cfg, path = load_config(), self.path
        if method == "GET" and path.rstrip("/") == "/v1/status":
            payload = json.dumps({"active_model": get_active_profile_id(cfg), "active_requests": ACTIVE_REQUESTS, "idle_sec": round(time.time() - LAST_ACTIVITY, 1), "embedding_active": self.is_up(int(cfg["ports"].get("embedding", 8082)))}).encode()
            self.send_response(200); self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(payload)))
            self.end_headers(); self.wfile.write(payload); return
        if method == "GET" and path.rstrip("/") == "/v1/models":
            models = [{"id": p["id"], "object": "model", "owned_by": p.get("engine", "local"), "description": p.get("desc", "")} for p in cfg.get("profiles", [])]
            if cfg.get("automation", {}).get("smart_task_routing", True):
                models.insert(0, {"id": "auto-code", "object": "model", "owned_by": "ai-router", "description": "Smart Task & Context Auto-Router"})
            payload = json.dumps({"object": "list", "data": models}).encode("utf-8")
            self.send_response(200); self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(payload)))
            self.end_headers(); self.wfile.write(payload); return

        # Real traffic only: /v1/status and /v1/models polls must not reset the idle watchdog clock
        LAST_ACTIVITY = time.time()
        body = _read_body(self)
        if body is None:
            _send_json_error(self, 400, "invalid Content-Length"); return
        if not body: body = None
        if method == "POST" and path.rstrip("/") == "/v1/audio/transcriptions":
            self.handle_whisper_transcription(cfg, body); return
        if method == "POST" and path.rstrip("/") == "/v1/embeddings":
            ok_emb, err_emb = self.ensure_embedding_worker(cfg)
            if not ok_emb:
                payload = json.dumps({"error": {"message": err_emb, "type": "embedding_worker_error"}}).encode("utf-8")
                self.send_response(503); self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(payload))); self.end_headers(); self.wfile.write(payload); return
            self._proxy_request(cfg, method, path, body, False, override_port=int(cfg["ports"].get("embedding", 8082))); return
        is_anthropic = (method == "POST" and path.rstrip("/") == "/v1/messages")
        if is_anthropic and body:
            # Anthropic streaming is not implemented downstream: reject explicitly
            # with 501 instead of failing with a misleading 502 after the proxy read.
            try:
                if json.loads(body).get("stream"):
                    payload = json.dumps({"error": {"message": "Anthropic streaming is not supported", "type": "not_implemented"}}).encode()
                    self.send_response(501); self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(payload)))
                    self.end_headers(); self.wfile.write(payload); return
            except (ValueError, AttributeError): pass
        if is_anthropic and body: body, path = translate_anthropic_to_openai(body), "/v1/chat/completions"
        counted = False
        if method == "POST" and body:
            try:
                rj = json.loads(body.decode("utf-8"))
                if rj.get("stream") and "stream_options" not in rj:
                    rj["stream_options"] = {"include_usage": True}
                if rj.get("model") in ("qwen4-strata", "auto-code", "heretic-v3"):
                    ctk = rj.get("chat_template_kwargs")
                    if not isinstance(ctk, dict):
                        ctk = {}
                    ctk.setdefault("preserve_thinking", False)
                    rj["chat_template_kwargs"] = ctk
                if str(rj.get("model", "")).lower() in ("heretic-v3", "heretic", "qwen4-heretic", "qwen4-uncensored"):
                    rj.setdefault("temperature", 0.8)
                    rj.setdefault("top_p", 0.95)
                    rj.setdefault("top_k", 20)
                    rj.setdefault("min_p", 0.05)
                    lg = "Respond strictly in the user's language (German or English). Never mix in Chinese characters or foreign words."
                    msgs = rj.get("messages", [])
                    if msgs and msgs[0].get("role") == "system" and "Never mix in Chinese" not in msgs[0].get("content", ""):
                        msgs[0]["content"] += "\n" + lg
                    elif msgs and msgs[0].get("role") != "system":
                        msgs.insert(0, {"role": "system", "content": lg})
                body = json.dumps(rj).encode("utf-8")
            except Exception: pass
            # Register this request BEFORE model switching so the sticky guard
            # inside SWITCH_LOCK can see concurrent chats (threshold > 1).
            with REQ_LOCK: ACTIVE_REQUESTS += 1
            counted = True
            try:
                ok, err_msg, body = self.ensure_requested_model(cfg, body)
            except Exception:
                with REQ_LOCK: ACTIVE_REQUESTS = max(0, ACTIVE_REQUESTS - 1)
                raise
            if not ok:
                with REQ_LOCK: ACTIVE_REQUESTS = max(0, ACTIVE_REQUESTS - 1)
                unsupported = str(err_msg).startswith("UNSUPPORTED-ENGINE:")  # C1: client error -> 400, not 503
                payload = json.dumps({"error": {"message": str(err_msg).split(": ", 1)[-1] if unsupported else err_msg,
                                                "type": "unsupported_engine" if unsupported else "vram_or_switch_error"}}).encode("utf-8")
                code = 400 if unsupported else 503
                self.send_response(code); self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(payload))); self.end_headers(); self.wfile.write(payload); return

        if not counted:
            with REQ_LOCK: ACTIVE_REQUESTS += 1
        # Single source of truth: route by the profile resolved during ensure (the model in
        # `body` was already rewritten to a concrete id there); the is_up port heuristic in
        # _proxy_request stays only as fallback for unresolvable model names.
        route_port = None
        if method == "POST" and body:
            try:
                parsed_body = json.loads(body.decode("utf-8", errors="ignore"))
                rp, _ = resolve_profile(cfg, parsed_body.get("model", ""), parsed_body)  # N5: payload keeps budget routing equivalent (auto_switch-off edge)
                if rp: route_port = backend_port(cfg, rp)
            except (ValueError, AttributeError): pass
        try: self._proxy_request(cfg, method, path, body, is_anthropic, override_port=route_port)
        finally:
            with REQ_LOCK: ACTIVE_REQUESTS = max(0, ACTIVE_REQUESTS - 1)
            LAST_ACTIVITY = time.time()

    def _proxy_request(self, cfg, method, path, body, is_anthropic, override_port=None):
        headers = {k: v for k, v in self.headers.items() if k.lower() not in _HOP_HEADERS}
        p_strata, p_llama = cfg["ports"]["strata"], cfg["ports"]["llamacpp"]
        target_port = override_port if override_port else (p_strata if (cfg["hardware"].get("strata_enabled", True) and self.is_up(p_strata)) else p_llama)
        do_log = (method == "POST" and cfg["logging"].get("enabled") and cfg["logging"].get("log_dir"))
        t0, collected = time.perf_counter(), bytearray()
        response_started = False  # N2: set once proxy response headers go out
        tele_mark = strata_log_pos(cfg)  # attribution mark: only later log lines belong to this request
        def _send(port_num):
            r = urllib.request.Request(f"http://localhost:{port_num}{path}", data=body, headers=headers, method=method)
            return urllib.request.urlopen(r, timeout=600)
        def _pass_error(he, data):
            """Relay a backend HTTP error with its original status and body (no 502 masking)."""
            nonlocal response_started
            response_started = True
            self.send_response(he.code)
            for k, v in he.headers.items():
                if k.lower() not in ("transfer-encoding", "connection", "content-length"): self.send_header(k, v)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers(); self.wfile.write(data)
            if do_log: write_log(cfg, target_port, method, path, body, he.code, data, time.perf_counter() - t0, tele_mark)
        try:
            try: resp_ctx = _send(target_port)
            except urllib.error.HTTPError as he:
                err_body = he.read()
                fb = cfg.get("automation", {}).get("fallback_profile", "")
                fb_prof = resolve_profile(cfg, fb)[0] if fb else None
                # Fallback only if it can help: not already running on the fallback profile.
                if method == "POST" and fb_prof and get_active_profile_id(cfg) != fb_prof["id"] and any(k in err_body.decode("utf-8", errors="ignore").lower() for k in ("context", "exceed", "too long", "max_tokens")):
                    ok_fb, _, _ = self.ensure_requested_model(cfg, json.dumps({"model": fb}).encode(), reason="Context-Fallback")
                    if not ok_fb: return _pass_error(he, err_body)
                    target_port = backend_port(cfg, fb_prof)
                    try: resp_ctx = _send(target_port)
                    except urllib.error.HTTPError as he2: return _pass_error(he2, he2.read())
                else: return _pass_error(he, err_body)
            except urllib.error.URLError:
                ok_rc, err_rc, _ = self.ensure_requested_model(cfg, body, force_restart=True, reason="Auto-Recovery")
                if not ok_rc:
                    # Recovery refused (cooldown) or failed: honest 503 + Retry-After, not a text 502
                    _send_json_error(self, 503, err_rc or "backend recovery failed",
                                     (("Retry-After", str(int(cfg.get("automation", {}).get("recovery_cooldown_sec", 30)))),))
                    return
                # Recovery may have started a different profile/port: re-resolve.
                active_prof = next((p for p in cfg.get("profiles", []) if p["id"] == get_active_profile_id(cfg)), None)
                if active_prof: target_port = backend_port(cfg, active_prof)
                resp_ctx = _send(target_port)
            with resp_ctx as resp:
                if is_anthropic:
                    raw = resp.read(); collected.extend(raw)
                    oai = json.loads(raw.decode("utf-8", errors="ignore"))
                    txt = oai.get("choices", [{}])[0].get("message", {}).get("content", "")
                    out = json.dumps({"id": oai.get("id", "msg_local"), "type": "message", "role": "assistant", "content": [{"type": "text", "text": txt}], "model": oai.get("model", "local"), "stop_reason": "end_turn"}).encode()
                    response_started = True
                    self.send_response(200); self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(out)))
                    self.end_headers(); self.wfile.write(out)
                else:
                    response_started = True  # N2: mid-stream failures must not write a second response
                    self.send_response(resp.status)
                    for k, v in resp.getheaders():
                        if k.lower() not in ("transfer-encoding", "connection"): self.send_header(k, v)
                    self.end_headers()
                    while chunk := resp.read(4096):
                        self.wfile.write(chunk); self.wfile.flush()
                        if do_log: collected.extend(chunk)
                if do_log: write_log(cfg, target_port, method, path, body, resp.status, collected, time.perf_counter() - t0, tele_mark)
        except Exception as e:
            err = json.dumps({"error": {"message": str(e), "type": "bad_gateway"}}).encode("utf-8")
            if response_started:
                # N2: stream already began — closing the connection is the only clean option
                self.close_connection = True
                print(f"[PROXY-STREAM-ERR] {e}", flush=True)
            else:
                self.send_response(502); self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(err)))
                self.end_headers(); self.wfile.write(err)
            if do_log: write_log(cfg, target_port, method, path, body, 502, err, time.perf_counter() - t0, tele_mark)
    def log_message(self, *args): pass

class ThreadingHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    """Threaded server with a hard cap on concurrent requests (fast 503 when saturated)."""
    daemon_threads = True
    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self._req_sem = threading.BoundedSemaphore(max(1, int(MAX_INFLIGHT)))
    def process_request(self, request, client_address):
        if not self._req_sem.acquire(blocking=False):
            try:
                body = b'{"error":{"message":"router overloaded, retry later","type":"overloaded"}}'
                request.sendall(b"HTTP/1.1 503 Service Unavailable\r\nContent-Type: application/json\r\nContent-Length: "
                                + str(len(body)).encode() + b"\r\nConnection: close\r\n\r\n" + body)
            except Exception: pass
            finally:
                try: request.close()
                except Exception: pass
            return
        try: super().process_request(request, client_address)
        except Exception: self._req_sem.release(); raise
    def process_request_thread(self, request, client_address):
        try: super().process_request_thread(request, client_address)
        finally: self._req_sem.release()

if __name__ == "__main__":
    MAX_INFLIGHT = int(load_config().get("automation", {}).get("max_inflight_requests", 32))
    threading.Thread(target=idle_watchdog, daemon=True).start()
    ThreadingHTTPServer(("127.0.0.1", load_config()["ports"]["router"]), RouterHandler).serve_forever()
