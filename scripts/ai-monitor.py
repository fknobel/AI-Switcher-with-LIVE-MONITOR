#!/usr/bin/env python3
import time, urllib.request, subprocess, os, re

STRATA_LOG = "/mnt/programme/Local_Ai/strata/repo/terminal/strata-qwen4-35b-a3b-ud-q4_k_xl.log"
RE_STRATA = re.compile(
    r'prompt (\d+) tokens = (\d+) reused \+ (\d+) read in (\d+) ms \((\d+(?:\.\d+)?) tok/s\),\s*'
    r'(\d+) generated in (\d+) ms \((\d+(?:\.\d+)?) tok/s\)'
)

def parse_strata_session():
    if not os.path.exists(STRATA_LOG):
        return None
    try:
        with open(STRATA_LOG, "rb") as f:
            f.seek(0, os.SEEK_END)
            f.seek(max(0, f.tell() - 262144))
            lines = f.read().decode(errors="ignore").splitlines()
        start_idx = 0
        for i in range(len(lines) - 1, -1, -1):
            if "engine started:" in lines[i]:
                start_idx = i
                break
        tg_vals, pp_vals = [], []
        in_reused, in_read, out_tok, tg_ms, pp_ms, cache = 0, 0, 0, 0, 0, ""
        for l in lines[start_idx:]:
            if "decode expert cache hit rate:" in l:
                mc = re.search(r'hit rate:\s*(\d+(?:\.\d+)?%)', l)
                if mc: cache = mc.group(1)
            elif "generated in" in l:
                m = RE_STRATA.search(l)
                if m:
                    _, r_used, r_read, p_ms, p_tps, g_tok, g_ms, t_tps = m.groups()
                    in_reused += int(r_used); in_read += int(r_read); out_tok += int(g_tok)
                    pp_ms += int(p_ms); tg_ms += int(g_ms)
                    pp_vals.append(float(p_tps)); tg_vals.append(float(t_tps))
        if not tg_vals:
            return {"ready": True, "cache": cache}
        return {
            "ready": False, "reqs": len(tg_vals), "cache": cache,
            "tg_last": tg_vals[-1], "tg_min": min(tg_vals), "tg_max": max(tg_vals),
            "tg_avg": (out_tok / (tg_ms / 1000.0)) if tg_ms > 0 else 0.0,
            "pp_last": pp_vals[-1], "pp_min": min(pp_vals), "pp_max": max(pp_vals),
            "pp_avg": (in_read / (pp_ms / 1000.0)) if pp_ms > 0 else 0.0,
            "in_reused": in_reused, "in_read": in_read, "out_tok": out_tok
        }
    except Exception:
        return None

def get_llama_metrics(port=8080):
    try:
        with urllib.request.urlopen(f"http://localhost:{port}/metrics", timeout=0.3) as r:
            txt = r.read().decode()
            g_tok = g_sec = p_tok = p_sec = 0.0
            for l in txt.splitlines():
                if l.startswith("llamacpp:tokens_predicted_total"): g_tok = float(l.split()[-1])
                elif l.startswith("llamacpp:tokens_predicted_seconds_total"): g_sec = float(l.split()[-1])
                elif l.startswith("llamacpp:prompt_tokens_total"): p_tok = float(l.split()[-1])
                elif l.startswith("llamacpp:prompt_seconds_total"): p_sec = float(l.split()[-1])
            return g_tok, g_sec, p_tok, p_sec
    except Exception:
        return None

def is_port_open(port):
    try:
        urllib.request.urlopen(f"http://localhost:{port}/v1/models", timeout=0.3)
        return True
    except Exception:
        return False

prev_tok, prev_t, llama_samples = 0.0, 0.0, []
try:
    while True:
        os.system("clear")
        gpu = subprocess.check_output(
            ["nvidia-smi", "--query-gpu=utilization.gpu,memory.used,temperature.gpu", "--format=csv,noheader"],
            text=True
        ).strip()
        gpu_util = int(gpu.split(",")[0].replace("%", "").strip())
        print(f"=== HP Z840 AI LIVE-MONITOR v0.3 ({time.strftime('%H:%M:%S')}) ===")
        print(f"RTX 3090: {gpu}\n")

        if is_port_open(8081):
            st = parse_strata_session()
            state = "⚡ GENERIERT..." if gpu_util > 25 else "Bereit (Idle)"
            if st and not st.get("ready"):
                c_str = f" | Cache: {st['cache']}" if st["cache"] else ""
                print(f"  Strata (XL) : {state} ({st['reqs']} Req{c_str})")
                print(f"    TG Tok/s  : Last {st['tg_last']:5.1f} | Min {st['tg_min']:5.1f} | Ø {st['tg_avg']:5.1f} | Max {st['tg_max']:5.1f}")
                print(f"    PP Tok/s  : Last {st['pp_last']:6.1f} | Min {st['pp_min']:6.1f} | Ø {st['pp_avg']:6.1f} | Max {st['pp_max']:6.1f}")
                print(f"    Tokens    : In {st['in_reused']+st['in_read']:,} ({st['in_read']:,} neu / {st['in_reused']:,} Cache) | Out {st['out_tok']:,}")
            else:
                print(f"  Strata (XL) : {state} (warte auf ersten Request)")
        else:
            print("  Strata (XL) : [offline]")

        m = get_llama_metrics(8080)
        if m is None:
            print("\n  llama.cpp   : [offline]")
            prev_tok, llama_samples = 0.0, []
        else:
            g_tok, g_sec, p_tok, p_sec = m
            now = time.time()
            live = (g_tok - prev_tok) / (now - prev_t) if prev_tok > 0 and g_tok > prev_tok and (now - prev_t) > 0 else 0.0
            if live > 1.0: llama_samples.append(live)
            prev_tok, prev_t = g_tok, now
            tg_avg = (g_tok / g_sec) if g_sec > 0 else 0.0
            pp_avg = (p_tok / p_sec) if p_sec > 0 else 0.0
            tg_min, tg_max = (min(llama_samples), max(llama_samples)) if llama_samples else (tg_avg, tg_avg)
            status = f"⚡ AKTIV: {live:5.1f} Tok/s" if live > 0.5 else "Bereit (Idle)"
            print(f"\n  llama.cpp   : {status}")
            print(f"    TG Tok/s  : Min {tg_min:5.1f} | Ø {tg_avg:5.1f} | Max {tg_max:5.1f}")
            print(f"    PP Tok/s  : Ø {pp_avg:6.1f}")
            print(f"    Tokens    : In {int(p_tok):,} | Out {int(g_tok):,}")

        time.sleep(0.8)
except KeyboardInterrupt:
    print("\nMonitor beendet.")
