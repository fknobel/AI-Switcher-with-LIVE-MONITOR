#!/usr/bin/env python3
"""
Real-time terminal dashboard for AI-Switcher (v1.25).
Displays GPU metrics, live Tok/W efficiency, NUMA memory locality (or single-socket UMA),
KV-cache occupancy, active router/embedding states, model-switch events, and
Ideogram 4.6 / ComfyUI image-engine status (on-demand service, session tracking).
"""
import time, urllib.request, subprocess, os, re, json, socket
from ai_config import load_config, detect_hardware_topology

RE_STRATA = re.compile(
    r'prompt (\d+) tokens = (\d+) reused \+ (\d+) read in (\d+) ms \((\d+(?:\.\d+)?) tok/s\),\s*'
    r'(\d+) generated in (\d+) ms \((\d+(?:\.\d+)?) tok/s\)'
)

def fetch_json(url, timeout=0.3):
    """Fetch and decode JSON from a local HTTP endpoint."""
    try:
        with urllib.request.urlopen(url, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8", errors="ignore"))
    except Exception:
        return None

def get_numa_locality_status(cfg):
    """Compute NUMA local memory hit percentage on multi-socket hosts or UMA on single-socket."""
    topo = detect_hardware_topology()
    if not topo.get("is_multi_numa"):
        return "UMA / Single-Socket (100% Local)"
    node = int(cfg.get("hardware", {}).get("numa_node", topo.get("gpu_numa_node", 0)))
    stat_path = f"/sys/devices/system/node/node{node}/numastat"
    if not os.path.exists(stat_path):
        return f"Node {node} (numastat unavailable)"
    try:
        stats = {}
        with open(stat_path, "r", encoding="utf-8") as f:
            for line in f:
                parts = line.split()
                if len(parts) == 2:
                    stats[parts[0]] = int(parts[1])
        hit = stats.get("numa_hit", 0)
        miss = stats.get("numa_miss", 0) + stats.get("numa_foreign", 0)
        total = hit + miss
        pct = round((hit / total) * 100, 2) if total > 0 else 100.0
        warn = " [! High QPI Cross-Socket]" if pct < 95.0 else ""
        return f"Node {node} Locality: {pct}%{warn}"
    except Exception:
        return f"Node {node} (unknown)"

def parse_strata_session(slog):
    """Parse token generation and prompt processing metrics from Strata engine logs."""
    if not os.path.exists(slog): return None
    try:
        with open(slog, "rb") as f:
            f.seek(0, os.SEEK_END); f.seek(max(0, f.tell() - 262144))
            lines = f.read().decode(errors="ignore").splitlines()
        start_idx = next((i for i in range(len(lines) - 1, -1, -1) if "engine started:" in lines[i]), 0)
        tg_vals, pp_vals = [], []
        in_reused, in_read, out_tok, tg_ms, pp_ms, cache = 0, 0, 0, 0, 0, ""
        for l in lines[start_idx:]:
            if "decode expert cache hit rate:" in l and (mc := re.search(r'hit rate:\s*(\d+(?:\.\d+)?%)', l)):
                cache = mc.group(1)
            elif "generated in" in l and (m := RE_STRATA.search(l)):
                _, r_used, r_read, p_ms, p_tps, g_tok, g_ms, t_tps = m.groups()
                in_reused += int(r_used); in_read += int(r_read); out_tok += int(g_tok)
                pp_ms += int(p_ms); tg_ms += int(g_ms)
                pp_vals.append(float(p_tps)); tg_vals.append(float(t_tps))
        if not tg_vals: return {"ready": True, "cache": cache}
        return {"ready": False, "reqs": len(tg_vals), "cache": cache,
                "tg_last": tg_vals[-1], "tg_min": min(tg_vals), "tg_max": max(tg_vals),
                "tg_avg": (out_tok / (tg_ms / 1000.0)) if tg_ms > 0 else 0.0,
                "pp_last": pp_vals[-1], "pp_min": min(pp_vals), "pp_max": max(pp_vals),
                "pp_avg": (in_read / (pp_ms / 1000.0)) if pp_ms > 0 else 0.0,
                "in_reused": in_reused, "in_read": in_read, "out_tok": out_tok}
    except Exception: return None

def get_llama_metrics(port):
    """Scrape cumulative token and timing counters from llama.cpp Prometheus /metrics."""
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/metrics", timeout=0.3) as r:
            txt = r.read().decode()
            g_tok = g_sec = p_tok = p_sec = 0.0
            for l in txt.splitlines():
                if l.startswith("llamacpp:tokens_predicted_total"): g_tok = float(l.split()[-1])
                elif l.startswith("llamacpp:tokens_predicted_seconds_total"): g_sec = float(l.split()[-1])
                elif l.startswith("llamacpp:prompt_tokens_total"): p_tok = float(l.split()[-1])
                elif l.startswith("llamacpp:prompt_seconds_total"): p_sec = float(l.split()[-1])
            return g_tok, g_sec, p_tok, p_sec
    except Exception: return None

def get_llama_kv_info(port):
    """Query llama.cpp /slots and /props to calculate active KV-cache utilization."""
    slots = fetch_json(f"http://127.0.0.1:{port}/slots")
    if not isinstance(slots, list) or not slots: return None
    used = sum(int(s.get("n_past", 0) or s.get("n_prompt_tokens", 0) or len(s.get("cache_tokens", []))) for s in slots)
    total = sum(int(s.get("n_ctx", 0)) for s in slots)
    active = sum(1 for s in slots if s.get("is_processing"))
    if total <= 0:
        props = fetch_json(f"http://127.0.0.1:{port}/props") or {}
        total = int(props.get("default_generation_settings", {}).get("n_ctx", 0))
    pct = round((used / total) * 100, 1) if total > 0 else 0.0
    return {"used": used, "total": total, "pct": pct, "active_slots": active, "slots": len(slots)}

def is_port_open(port):
    try: urllib.request.urlopen(f"http://127.0.0.1:{port}/v1/models", timeout=0.3); return True
    except Exception: return False

def tcp_up(port, timeout=0.3):
    """TCP connect probe for non-OpenAI services (e.g. ComfyUI on 8188)."""
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=timeout):
            return True
    except Exception:
        return False

def get_comfy_status(cfg):
    """Ideogram 4.6 engine state: ComfyUI port reachability + on-demand service status."""
    port = int(cfg.get("ports", {}).get("comfyui", 8188))
    svc = cfg.get("services", {}).get("comfyui", "ai-comfyui")
    svc_active = False
    try:
        svc_active = subprocess.call(["systemctl", "is-active", "--quiet", svc]) == 0
    except Exception:
        pass
    return {"port": port, "up": tcp_up(port), "svc_active": svc_active}

def fmt_block(name, state, lines):
    """Uniform engine block: '  <Name>      : <state>' + aligned detail lines."""
    print(f"  {name:<10}: {state}")
    for l in lines:
        print(f"    {l}")


if __name__ == "__main__":
    prev_tok, prev_t, llama_samples = 0.0, 0.0, []
    prev_model, last_switch = None, None                         # model-switch flash tracking
    comfy_prev_up, comfy_up_since, comfy_last = False, None, None  # image-session tracking
    try:
        while True:
            cfg = load_config()
            p_router, p_llama, p_strata = cfg["ports"]["router"], cfg["ports"]["llamacpp"], cfg["ports"]["strata"]
            os.system("clear")
            gpu = subprocess.check_output(
                ["nvidia-smi", "--query-gpu=utilization.gpu,memory.used,temperature.gpu,power.draw", "--format=csv,noheader,nounits"], text=True
            ).strip()
            parts = [x.strip() for x in gpu.split(",")]
            gpu_util, mem_mb, temp_c, watts = int(float(parts[0])), int(float(parts[1])), int(float(parts[2])), float(parts[3])
            r_stat = fetch_json(f"http://127.0.0.1:{p_router}/v1/status")
            if r_stat and not r_stat.get("active_model") and is_port_open(p_strata):
                for _svc, _mid in ((cfg["services"].get("strata_heretic", "heretic-strata"), "heretic-v3-strata"), (cfg["services"].get("strata", "qwen4-strata"), "qwen4-strata")):
                    if subprocess.call(["systemctl", "is-active", "--quiet", _svc]) == 0:
                        r_stat["active_model"] = _mid
                        break
            emb_tag = " | Emb: ON" if (r_stat and r_stat.get("embedding_active")) else ""
            r_str = (f"Model: {r_stat.get('active_model') or 'none'} | Req: {r_stat.get('active_requests', 0)}{emb_tag}" if r_stat else "Router: offline")
            # Model-switch visibility: flash "old -> new" in the header for 60 s after a change
            cur_model = r_stat.get("active_model") if r_stat else None
            if prev_model and cur_model and cur_model != prev_model:
                last_switch = (time.time(), prev_model, cur_model)
            if cur_model:
                prev_model = cur_model
            sw_tag = ""
            if last_switch and time.time() - last_switch[0] < 60:
                sw_tag = f" | switch: {last_switch[1]} -> {last_switch[2]} ({time.time() - last_switch[0]:.0f}s ago)"
            print(f"=== AI LIVE-MONITOR v1.25 ({time.strftime('%H:%M:%S')}) [{r_str}{sw_tag}] ===")
            print(f"GPU: {gpu_util}% | VRAM: {mem_mb} MiB | {temp_c}°C | {watts:.0f}W | {get_numa_locality_status(cfg)}\n")

            if is_port_open(p_strata):
                st = parse_strata_session(cfg["paths"]["strata_log"])
                state = "⚡ GENERATING..." if gpu_util > 25 else "Ready (Idle)"
                lines = []
                if st and not st.get("ready"):
                    eff = f" ({st['tg_last']/watts:.2f} Tok/W)" if watts > 10 and gpu_util > 25 else ""
                    c_str = f" | Cache: {st['cache']}" if st["cache"] else ""
                    state += f" ({st['reqs']} Req{c_str})"
                    lines.append(f"TG Tok/s  : Last {st['tg_last']:5.1f}{eff} | Min {st['tg_min']:5.1f} | Avg {st['tg_avg']:5.1f} | Max {st['tg_max']:5.1f}")
                    lines.append(f"PP Tok/s  : Last {st['pp_last']:6.1f} | Min {st['pp_min']:6.1f} | Avg {st['pp_avg']:6.1f} | Max {st['pp_max']:6.1f}")
                    lines.append(f"Tokens    : In {st['in_reused']+st['in_read']:,} ({st['in_read']:,} new / {st['in_reused']:,} Cache) | Out {st['out_tok']:,}")
                else:
                    state += " (waiting for first request)"
                fmt_block("Strata", state, lines)
            else:
                fmt_block("Strata", "[offline]", [])

            # --- Seppia (on-demand bare-metal engine, user unit; base :8090, heretic :8091) ---
            print()
            sp = None
            seppia_label = "Seppia"
            seppia_targets = []
            seen_sp_ports = set()
            for p in cfg.get("profiles", []):
                if str(p.get("engine", "")).lower() == "seppia":
                    pt = int(p.get("port") or cfg.get("ports", {}).get("seppia", 8090))
                    if pt not in seen_sp_ports:
                        seen_sp_ports.add(pt)
                        seppia_targets.append((pt, f"Seppia ({p.get('badge') or p['id']})"))
            for pkey, lbl in (("seppia", "Seppia"), ("seppia_heretic", "Seppia·Heretic")):
                pt = int(cfg.get("ports", {}).get(pkey, 8090 if pkey == "seppia" else 8091))
                if pt not in seen_sp_ports:
                    seen_sp_ports.add(pt)
                    seppia_targets.append((pt, lbl))
            for pt, lbl in seppia_targets:
                cand = fetch_json(f"http://127.0.0.1:{pt}/v1/stats", timeout=0.5)
                if cand:
                    sp, seppia_label = cand, lbl
                    break
            if sp:
                q = sp.get("queue") or {}
                state = "⚡ GENERATING..." if (q.get("running") or gpu_util > 25) else "Ready (Idle)"
                lr = sp.get("last_request") or {}
                kv = sp.get("kv") or {}
                dk = (sp.get("drafter") or {}).get("kind") or "off"
                lines = []
                if lr.get("generated_tokens"):
                    lines.append(f"TG Tok/s  : Last {lr.get('decode_tok_s', 0):5.1f} | spec {lr.get('spec_tokens_per_round', 0):.2f}/rnd ({dk})")
                    lines.append(f"PP Tok/s  : Last {lr.get('prefill_tok_s', 0):6.1f} | TTFT {lr.get('ttft_s', 0):.2f}s")
                    pt, rt = int(lr.get("prompt_tokens") or 0), int(lr.get("reused_tokens") or 0)
                    lines.append(f"Tokens    : In {pt:,} ({pt - rt:,} new / {rt:,} Cache) | Out {int(lr.get('generated_tokens')):,}")
                if kv.get("max_tokens"):
                    lines.append(f"KV-Cache  : {int(kv.get('used_tokens') or 0):,} / {int(kv['max_tokens']):,} Tokens ({kv.get('format', '?')})")
                fmt_block(seppia_label, state, lines)
            else:
                fmt_block(seppia_label, "[offline]", [])

            print()
            active_id = (r_stat.get("active_model") if r_stat else "") or ""
            active_prof = next((p for p in cfg.get("profiles", []) if p.get("id") == active_id), {})
            active_eng = str(active_prof.get("engine", "")).lower()
            m = get_llama_metrics(p_llama)
            port_up = tcp_up(p_llama)
            svc_l = cfg.get("services", {}).get("llamacpp", "qwen4")
            oom_msg = "[offline]"
            if subprocess.call(["systemctl", "is-failed", "--quiet", svc_l]) == 0:
                try:
                    jl = subprocess.check_output(["journalctl", "-u", svc_l, "-n", "20", "--no-pager"], text=True, stderr=subprocess.DEVNULL)
                    if any(k in jl for k in ("cudaMalloc failed: out of memory", "failed to allocate CUDA", "failed to allocate buffer for kv cache")):
                        oom_msg = "[!] VRAM OOM (failed — reduce context -c or use kv_type=q4_0)"
                except Exception:
                    pass

            for eng_key, eng_title in (("llamacpp", "llama.cpp"), ("llamampere", "llamAmpere"), ("glimmerturbo", "glimmer-turbo")):
                is_selected = (active_eng == eng_key) or (eng_key == "llamacpp" and active_eng not in ("llamampere", "glimmerturbo", "seppia", "strata", "comfyui") and (m is not None or port_up))
                if not is_selected or (m is None and not port_up):
                    fmt_block(eng_title, oom_msg if is_selected else "[offline]", [])
                elif m is None and port_up:
                    h = fetch_json(f"http://127.0.0.1:{p_llama}/health")
                    if isinstance(h, dict) and h.get("status") == "ok":
                        kv = get_llama_kv_info(p_llama)
                        is_gen = (kv and kv["active_slots"] > 0) or gpu_util > 25
                        st_txt = "⚡ GENERATING..." if is_gen else "Ready (Idle)"
                        fb_lines = []
                        if kv and kv["total"] > 0:
                            warn = " [! >85% Context-Limit]" if kv["pct"] >= 85.0 else ""
                            fb_lines.append(f"KV-Cache  : {kv['used']:,} / {kv['total']:,} Tokens ({kv['pct']}%){warn} | Slots: {kv['active_slots']}/{kv['slots']}")
                        fmt_block(eng_title, st_txt, fb_lines)
                    else:
                        fmt_block(eng_title, "Loading weights...", [])
                else:
                    g_tok, g_sec, p_tok, p_sec = m
                    now = time.time()
                    live = (g_tok - prev_tok) / (now - prev_t) if prev_tok > 0 and g_tok > prev_tok and (now - prev_t) > 0 else 0.0
                    if live > 1.0: llama_samples.append(live)
                    prev_tok, prev_t = g_tok, now
                    tg_avg, pp_avg = (g_tok / g_sec) if g_sec > 0 else 0.0, (p_tok / p_sec) if p_sec > 0 else 0.0
                    tg_min, tg_max = (min(llama_samples), max(llama_samples)) if llama_samples else (tg_avg, tg_avg)
                    eff = f" ({live/watts:.2f} Tok/W)" if live > 0.5 and watts > 10 else ""
                    status = f"⚡ ACTIVE: {live:5.1f} Tok/s{eff}" if live > 0.5 else "Ready (Idle)"
                    lines = [f"TG Tok/s  : Min {tg_min:5.1f} | Avg {tg_avg:5.1f} | Max {tg_max:5.1f}",
                             f"PP Tok/s  : Avg {pp_avg:6.1f}",
                             f"Tokens    : In {int(p_tok):,} | Out {int(g_tok):,}"]
                    kv = get_llama_kv_info(p_llama)
                    if kv and kv["total"] > 0:
                        warn = " [! >85% Context-Limit]" if kv["pct"] >= 85.0 else ""
                        lines.append(f"KV-Cache  : {kv['used']:,} / {kv['total']:,} Tokens ({kv['pct']}%){warn} | Slots: {kv['active_slots']}/{kv['slots']}")
                    fmt_block(eng_title, status, lines)
                print()
            if m is None and not port_up:
                prev_tok, llama_samples = 0.0, []
            # --- Ideogram 4.6 / ComfyUI (on-demand): visible sessions + switch events ---
            print()
            c = get_comfy_status(cfg)
            now_t = time.time()
            if c["up"] and not comfy_prev_up:
                comfy_up_since = now_t
            if not c["up"] and comfy_prev_up and comfy_up_since:
                comfy_last = (now_t, now_t - comfy_up_since)
                comfy_up_since = None
            comfy_prev_up = c["up"]
            last_tag = f" | last run: {comfy_last[1]:.0f} s long" if comfy_last else ""
            if c["up"]:
                run_tag = f"RUNNING ({now_t - comfy_up_since:.0f}s)" if comfy_up_since else "ready (idle)"
                fmt_block("Ideogram", run_tag + last_tag, [])
            else:
                fmt_block("Ideogram", f"[offline] | service: {'active' if c['svc_active'] else 'inactive (on-demand)'}" + last_tag, [])
            time.sleep(0.8)
    except KeyboardInterrupt:
        print("\nMonitor stopped.")
