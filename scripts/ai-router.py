#!/usr/bin/env python3
"""
Unified OpenAI/Anthropic local AI gateway with automatic model switching,
proactive context-length routing, task-based routing, SSE telemetry, and auto-recovery.
"""
import http.server, socketserver, urllib.request, urllib.error, os, re, json, time, subprocess, threading
from ai_config import load_config

LOG_LOCK, SWITCH_LOCK, REQ_LOCK = threading.Lock(), threading.Lock(), threading.Lock()
ACTIVE_LOG = {"dir": None, "key": None, "path": None}
LAST_ACTIVITY, ACTIVE_REQUESTS = time.time(), 0
RE_STRATA = re.compile(r'prompt (\d+) tokens = (\d+) reused \+ (\d+) read in (\d+) ms \((\d+(?:\.\d+)?) tok/s\),\s*(\d+) generated in (\d+) ms \((\d+(?:\.\d+)?) tok/s\)')

def notify_desktop(cfg, title, msg):
    """Send non-blocking desktop notification if notifications are enabled."""
    if not cfg.get("automation", {}).get("notify_on_switch", True): return
    try: subprocess.Popen(["notify-send", "-a", "AI-Router", "-i", "dialog-information", title, msg], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    except Exception: pass

def slugify(txt):
    """Normalize arbitrary strings into filesystem-safe log identifiers."""
    return re.sub(r'[^a-zA-Z0-9._-]+', '-', (txt or "unknown").strip()).strip('-').lower()[:48] or "unknown"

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
        is_deep = any(k in last_txt for k in ("architect", "refactor", "debug", "analyze", "step by step", "plan"))
        chosen_id = auto.get("deep_profile" if is_deep else "fast_profile", "qwen4-strata").lower()
        target = by_id.get(chosen_id)
        reason = f"Smart-Route ({'deep' if is_deep else 'fast'})"

    # 2. Direct profile ID, label, description, or alias lookup
    if not target:
        for p in profiles:
            aliases = [str(a).strip().lower() for a in p.get("aliases", [])]
            if q in (p["id"].lower(), p["label"].lower(), p["desc"].lower(), *aliases):
                target = p
                break

    # 3. Proactive context-length routing if prompt exceeds profile max_context
    if target and payload_obj and auto.get("auto_route_context_enabled", True):
        est_tok = estimate_prompt_tokens(payload_obj)
        max_ctx = int(target.get("max_context", 32768))
        if est_tok > int(max_ctx * 0.90):
            lc_id = auto.get("long_context_profile", "").lower()
            lc_prof = by_id.get(lc_id)
            if lc_prof and lc_prof["id"] != target["id"] and int(lc_prof.get("max_context", 32768)) > max_ctx:
                target = lc_prof
                reason = f"Context-Auto-Route (~{est_tok} tok > {max_ctx})"

    return target, reason

def get_active_profile_id(cfg):
    """Query systemd to identify which profile ID is currently running."""
    for eng_key, svc_key in (("strata", "strata"), ("llamacpp", "llamacpp")):
        svc = cfg["services"][svc_key]
        try:
            if subprocess.check_output(["systemctl", "is-active", svc], text=True, stderr=subprocess.DEVNULL, timeout=0.5).strip() != "active": continue
            if eng_key == "strata": return "qwen4-strata"
            desc = subprocess.check_output(["systemctl", "show", "-p", "Description", "--value", svc], text=True, timeout=0.5).strip()
            for p in cfg.get("profiles", []):
                if p.get("engine") == "llamacpp" and (p["desc"] in desc or p["id"] in desc.lower()): return p["id"]
        except Exception: pass
    return None

def detect_engine_model(cfg, target_port, req_body):
    """Determine backend engine name and normalized model slug for JSONL logging."""
    engine = "strata" if target_port == cfg["ports"]["strata"] else "llamacpp"
    model = get_active_profile_id(cfg) or ""
    if not model and req_body:
        try:
            rj = json.loads(req_body.decode("utf-8", errors="ignore"))
            if rj.get("model"): model = os.path.basename(str(rj["model"])).replace(".gguf", "")
        except Exception: pass
    return engine, slugify(model or ("qwen4-35xl" if engine == "strata" else "model"))

def extract_telemetry(cfg, target_port, resp_bytes):
    """Parse token counts and tokens/sec speeds from Strata logs or llama.cpp SSE/JSON responses."""
    slog = cfg["paths"]["strata_log"]
    if target_port == cfg["ports"]["strata"] and os.path.exists(slog):
        try:
            with open(slog, "rb") as f:
                f.seek(0, os.SEEK_END); f.seek(max(0, f.tell() - 16384))
                for l in reversed(f.read().decode(errors="ignore").splitlines()):
                    if "generated in" in l and (m := RE_STRATA.search(l)):
                        _, ru, rd, pm, pt, gt, gm, tt = m.groups()
                        return {"tg_tok_s": float(tt), "pp_tok_s": float(pt), "in_cached": int(ru), "in_new": int(rd), "out_tok": int(gt), "tg_ms": float(gm), "pp_ms": float(pm)}
        except Exception: pass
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

def write_log(cfg, target_port, method, path, req_body, status, resp_bytes, duration_s):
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
            tele = extract_telemetry(cfg, target_port, resp_bytes) if status == 200 else None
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
        cfg = load_config()
        timeout_min = float(cfg.get("hardware", {}).get("idle_timeout_min", 0))
        if timeout_min > 0 and ACTIVE_REQUESTS == 0 and (time.time() - LAST_ACTIVITY) >= timeout_min * 60:
            if get_active_profile_id(cfg):
                subprocess.run([os.path.join(cfg["paths"]["base_dir"], "ai-switch"), "off"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

class RouterHandler(http.server.BaseHTTPRequestHandler):
    """HTTP request handler providing unified model endpoints, auto-switching, and streaming proxy."""
    def do_GET(self):
        if self.path.startswith("/ideogram-out/"):
            import os
            fname = os.path.basename(self.path.split("?", 1)[0])
            fpath = os.path.join("/mnt/programme/Local_Ai/ideogram-comfy/ComfyUI/output", fname)
            if os.path.isfile(fpath):
                data = open(fpath, "rb").read()
                self.send_response(200)
                self.send_header("Content-Type", "image/png")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
                return
        self.forward("GET")
    def do_POST(self):
        # --- IDEOGRAM /v1/images/edits & CHAT-EDIT HOOK ---
        if self.path.rstrip("/") == "/v1/images/edits":
            import base64, subprocess, time, tempfile, os, email
            length = int(self.headers.get("Content-Length", 0))
            raw_body = self.rfile.read(length) if length else b""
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
                body = json.loads(raw_body.decode("utf-8")) if raw_body else {}
                prompt = body.get("prompt", "")
                size = body.get("size", "2048x2048")
                b64_in = body.get("image", "")
                if b64_in:
                    img_bytes = base64.b64decode(b64_in.split(",", 1)[-1])
            try:
                w, h = [max(256, (int(x) // 16) * 16) for x in size.lower().split("x")]
            except Exception:
                w, h = 1024, 1024
            src_png = tempfile.mktemp(prefix="ideogram_src_", suffix=".png")
            out_png = tempfile.mktemp(prefix="ideogram_edit_", suffix=".png")
            try:
                cmd = ["ideogram-gen", prompt, "-W", str(w), "-H", str(h), "-o", out_png, "--idle-timeout", "300"]
                if img_bytes:
                    open(src_png, "wb").write(img_bytes)
                    cmd.extend(["-r", src_png])
                subprocess.run(cmd, check=True, timeout=660)
                raw = open(out_png, "rb").read()
                out = json.dumps({"created": int(time.time()), "data": [{"b64_json": base64.b64encode(raw).decode("ascii")}]}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(out)))
                self.end_headers()
                self.wfile.write(out)
            except Exception as e:
                err = json.dumps({"error": {"message": str(e)}}).encode("utf-8")
                self.send_response(500)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(err)))
                self.end_headers()
                self.wfile.write(err)
            finally:
                for f in (src_png, out_png):
                    if os.path.exists(f): os.remove(f)
            return

        if self.path.rstrip("/") == "/v1/chat/completions":
            length = int(self.headers.get("Content-Length", 0))
            raw_body = self.rfile.read(length) if length else b""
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
                    out_name = f"edit_{int(time.time())}.png"
                    out_png = os.path.join("/mnt/programme/Local_Ai/ideogram-comfy/ComfyUI/output", out_name)
                    try:
                        cmd = ["ideogram-gen", clean_prompt or "Edit image as requested", "-o", out_png, "--idle-timeout", "300"]
                        for u in img_urls[-2:]:
                            if u.startswith("data:image") and "," in u:
                                sp = tempfile.mktemp(prefix="ideogram_ref_", suffix=".png")
                                open(sp, "wb").write(base64.b64decode(u.split(",", 1)[1]))
                                src_files.append(sp)
                                cmd.extend(["-r", sp])
                        subprocess.run(cmd, check=True, timeout=660)
                        img_url = "http://127.0.0.1:" + f"8085/ideogram-out/{out_name}"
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
            length = int(self.headers.get("Content-Length", 0))
            body = json.loads(self.rfile.read(length).decode("utf-8")) if length else {}
            prompt = body.get("prompt", "")
            size = body.get("size", "2048x2048")
            resp_fmt = body.get("response_format", "b64_json")
            try:
                w, h = [int(x) for x in size.lower().split("x")]
                w, h = max(256, (w // 16) * 16), max(256, (h // 16) * 16)
            except Exception:
                w, h = 1024, 1024
            tmp_png = tempfile.mktemp(prefix="ideogram_api_", suffix=".png")
            try:
                subprocess.run(["ideogram-gen", prompt, "-W", str(w), "-H", str(h), "-o", tmp_png, "--idle-timeout", "300"], check=True, timeout=660)
                with open(tmp_png, "rb") as f:
                    raw = f.read()
                item = {"b64_json": base64.b64encode(raw).decode("ascii")} if resp_fmt == "b64_json" else {"url": f"file://{tmp_png}"}
                if resp_fmt == "b64_json":
                    os.remove(tmp_png)
                out = json.dumps({"created": int(time.time()), "data": [item]}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(out)))
                self.end_headers()
                self.wfile.write(out)
            except Exception as e:
                err = json.dumps({"error": {"message": str(e)}}).encode("utf-8")
                self.send_response(500)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(err)))
                self.end_headers()
                self.wfile.write(err)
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
        # Sticky guard: while another chat is actively generating on the running
        # model (ACTIVE_REQUESTS counts in-flight requests EXCLUDING this one --
        # it is incremented only after this call returns), follow that model
        # instead of switching. Prevents endless thrashing between chats.
        if req_model.strip().lower() in ("auto", "auto-code") and not force_restart:
            with REQ_LOCK: busy_now = ACTIVE_REQUESTS > 0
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
        eff_reason = reason or auto_reason
        with SWITCH_LOCK:
            if not force_restart and get_active_profile_id(cfg) == target_prof["id"]: return True, "", body
            label = f"{target_prof['label']} ({eff_reason})" if eff_reason else target_prof["label"]
            notify_desktop(cfg, "AI-Router Auto-Switch", f"Lade {label}...")
            res = subprocess.run([os.path.join(cfg["paths"]["base_dir"], "ai-switch"), target_prof["id"], "--no-ide-sync"], capture_output=True, text=True)
            if res.returncode != 0: return False, (res.stdout + res.stderr).strip() or "Auto-switch failed", body
            port = cfg["ports"]["strata" if target_prof.get("engine") == "strata" else "llamacpp"]
            deadline = time.time() + float(cfg.get("automation", {}).get("switch_timeout_sec", 90))
            while time.time() < deadline:
                if self.is_up(port): return True, "", body
                time.sleep(0.5)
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
            res = subprocess.run([os.path.join(cfg["paths"]["base_dir"], "ai-switch"), "embed-on", "--no-ide-sync"], capture_output=True, text=True)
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
            self.send_response(503); self.end_headers(); self.wfile.write(b'{"error":"Whisper disabled in config.json"}'); return
        wbin, wmod = wh.get("bin_path", ""), wh.get("model_path", "")
        if not (os.path.exists(wbin) and os.path.exists(wmod)):
            self.send_response(503); self.end_headers(); self.wfile.write(b'{"error":"Whisper binary or model not found"}'); return
        import tempfile
        with tempfile.NamedTemporaryFile(suffix=".wav", delete=True) as tf:
            tf.write(body or b""); tf.flush()
            cmd = [wbin, "-m", wmod, "-f", tf.name, "-t", str(int(wh.get("threads", 4))), "-nt"]
            if cfg.get("hardware", {}).get("numa_enabled") and os.path.exists("/usr/bin/numactl"):
                bg = int(cfg["hardware"].get("bg_numa_node", 0))
                cmd = ["/usr/bin/numactl", f"--cpunodebind={bg}", f"--membind={bg}"] + cmd
            res = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
            out = json.dumps({"text": res.stdout.strip()}).encode("utf-8")
            self.send_response(200); self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(out)))
            self.end_headers(); self.wfile.write(out)

    def forward(self, method):
        global LAST_ACTIVITY, ACTIVE_REQUESTS
        LAST_ACTIVITY = time.time()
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

        length = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(length) if length else None
        if method == "POST" and path.rstrip("/") == "/v1/audio/transcriptions":
            self.handle_whisper_transcription(cfg, body); return
        if method == "POST" and path.rstrip("/") == "/v1/embeddings":
            ok_emb, err_emb = self.ensure_embedding_worker(cfg)
            if not ok_emb:
                payload = json.dumps({"error": {"message": err_emb, "type": "embedding_worker_error"}}).encode("utf-8")
                self.send_response(503); self.send_header("Content-Type", "application/json"); self.end_headers(); self.wfile.write(payload); return
            self._proxy_request(cfg, method, path, body, False, override_port=int(cfg["ports"].get("embedding", 8082))); return
        is_anthropic = (method == "POST" and path.rstrip("/") == "/v1/messages")
        if is_anthropic and body: body, path = translate_anthropic_to_openai(body), "/v1/chat/completions"
        if method == "POST" and body:
            try:
                rj = json.loads(body.decode("utf-8"))
                if rj.get("stream") and "stream_options" not in rj:
                    rj["stream_options"] = {"include_usage": True}
                if rj.get("model") in ("qwen4-strata", "auto-code"):
                    ctk = rj.get("chat_template_kwargs")
                    if not isinstance(ctk, dict):
                        ctk = {}
                    ctk.setdefault("preserve_thinking", False)
                    rj["chat_template_kwargs"] = ctk
                body = json.dumps(rj).encode("utf-8")
            except Exception: pass
            ok, err_msg, body = self.ensure_requested_model(cfg, body)
            if not ok:
                payload = json.dumps({"error": {"message": err_msg, "type": "vram_or_switch_error"}}).encode("utf-8")
                self.send_response(503); self.send_header("Content-Type", "application/json"); self.end_headers(); self.wfile.write(payload); return

        with REQ_LOCK: ACTIVE_REQUESTS += 1
        try: self._proxy_request(cfg, method, path, body, is_anthropic)
        finally:
            with REQ_LOCK: ACTIVE_REQUESTS = max(0, ACTIVE_REQUESTS - 1)
            LAST_ACTIVITY = time.time()

    def _proxy_request(self, cfg, method, path, body, is_anthropic, override_port=None):
        headers = {k: v for k, v in self.headers.items() if k.lower() not in ("host", "content-length")}
        p_strata, p_llama = cfg["ports"]["strata"], cfg["ports"]["llamacpp"]
        target_port = override_port if override_port else (p_strata if (cfg["hardware"].get("strata_enabled", True) and self.is_up(p_strata)) else p_llama)
        do_log = (method == "POST" and cfg["logging"].get("enabled") and cfg["logging"].get("log_dir"))
        t0, collected = time.perf_counter(), bytearray()
        def _send(port_num):
            r = urllib.request.Request(f"http://localhost:{port_num}{path}", data=body, headers=headers, method=method)
            return urllib.request.urlopen(r, timeout=600)
        try:
            try: resp_ctx = _send(target_port)
            except urllib.error.HTTPError as he:
                err_txt = he.read().decode("utf-8", errors="ignore")
                fb = cfg.get("automation", {}).get("fallback_profile", "")
                if method == "POST" and fb and any(k in err_txt.lower() for k in ("context", "exceed", "too long", "max_tokens")):
                    ok_fb, _, _ = self.ensure_requested_model(cfg, json.dumps({"model": fb}).encode(), reason="Context-Fallback")
                    if not ok_fb: raise
                    target_port = p_strata if (fb == "qwen4-strata" and self.is_up(p_strata)) else p_llama
                    resp_ctx = _send(target_port)
                else: raise
            except urllib.error.URLError:
                ok_rc, _, _ = self.ensure_requested_model(cfg, body, force_restart=True, reason="Auto-Recovery")
                if not ok_rc: raise
                resp_ctx = _send(target_port)
            with resp_ctx as resp:
                if is_anthropic:
                    raw = resp.read(); collected.extend(raw)
                    oai = json.loads(raw.decode("utf-8", errors="ignore"))
                    txt = oai.get("choices", [{}])[0].get("message", {}).get("content", "")
                    out = json.dumps({"id": oai.get("id", "msg_local"), "type": "message", "role": "assistant", "content": [{"type": "text", "text": txt}], "model": oai.get("model", "local"), "stop_reason": "end_turn"}).encode()
                    self.send_response(200); self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(out)))
                    self.end_headers(); self.wfile.write(out)
                else:
                    self.send_response(resp.status)
                    for k, v in resp.getheaders():
                        if k.lower() not in ("transfer-encoding", "connection"): self.send_header(k, v)
                    self.end_headers()
                    while chunk := resp.read(4096):
                        self.wfile.write(chunk); self.wfile.flush()
                        if do_log: collected.extend(chunk)
                if do_log: write_log(cfg, target_port, method, path, body, resp.status, collected, time.perf_counter() - t0)
        except Exception as e:
            self.send_response(502); self.end_headers(); err = str(e).encode(); self.wfile.write(err)
            if do_log: write_log(cfg, target_port, method, path, body, 502, err, time.perf_counter() - t0)
    def log_message(self, *args): pass

class ThreadingHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer): daemon_threads = True

if __name__ == "__main__":
    threading.Thread(target=idle_watchdog, daemon=True).start()
    ThreadingHTTPServer(("127.0.0.1", load_config()["ports"]["router"]), RouterHandler).serve_forever()
