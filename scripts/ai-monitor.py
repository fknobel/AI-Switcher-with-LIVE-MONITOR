#!/usr/bin/env python3
import time, urllib.request, subprocess, os, re

STRATA_LOG = "/mnt/programme/Local_Ai/strata/repo/terminal/strata-qwen4-35b-a3b-ud-q4_k_xl.log"

def get_llama_metrics(port=8080):
    try:
        with urllib.request.urlopen(f"http://localhost:{port}/metrics", timeout=0.3) as r:
            txt = r.read().decode()
            gen_tok, gen_sec = 0.0, 0.0
            for line in txt.splitlines():
                if line.startswith("llamacpp:tokens_predicted_total"):
                    gen_tok = float(line.split()[-1])
                elif line.startswith("llamacpp:tokens_predicted_seconds_total"):
                    gen_sec = float(line.split()[-1])
            return gen_tok, gen_sec
    except Exception:
        return None

def is_port_open(port):
    try:
        urllib.request.urlopen(f"http://localhost:{port}/v1/models", timeout=0.3)
        return True
    except Exception:
        return False

def get_strata_last_stats():
    if not os.path.exists(STRATA_LOG):
        return "Log nicht gefunden"
    try:
        with open(STRATA_LOG, "rb") as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            f.seek(max(0, size - 32768))
            lines = f.read().decode(errors="ignore").splitlines()
        tg_info, cache_info = None, ""
        for line in reversed(lines):
            if cache_info == "" and "decode expert cache hit rate:" in line:
                mc = re.search(r'hit rate:\s*(\d+(?:\.\d+)?%)', line)
                if mc:
                    cache_info = f" | Cache: {mc.group(1)}"
            if tg_info is None and "generated in" in line:
                m = re.search(r'in \d+ ms \((\d+(?:\.\d+)?) tok/s\),\s*(\d+) generated in \d+ ms \((\d+(?:\.\d+)?) tok/s\)', line)
                if m:
                    pp_tps, gen_n, tg_tps = float(m.group(1)), int(m.group(2)), float(m.group(3))
                    tg_info = f"TG: {tg_tps:5.1f} Tok/s ({gen_n} Tok) | PP: {pp_tps:6.1f} Tok/s"
            if tg_info and cache_info:
                break
        return (tg_info + cache_info) if tg_info else "Bereit (warte auf ersten Run)"
    except Exception:
        return "Log nicht lesbar"

prev_tok, prev_t = 0.0, 0.0
try:
    while True:
        os.system("clear")
        gpu = subprocess.check_output(
            ["nvidia-smi", "--query-gpu=utilization.gpu,memory.used,temperature.gpu", "--format=csv,noheader"],
            text=True
        ).strip()
        gpu_util = int(gpu.split(",")[0].replace("%", "").strip())
        now_str = time.strftime("%H:%M:%S")
        print(f"=== HP Z840 AI LIVE-MONITOR ({now_str}) ===")
        print(f"RTX 3090: {gpu}\n")

        if is_port_open(8081):
            st_info = get_strata_last_stats()
            state = "GENERIERT GERADE..." if gpu_util > 25 else "Bereit (Idle)"
            print(f"  Strata (XL)   : {state:<22} | {st_info}")
        else:
            print(f"  Strata (XL)   : [offline]")

        m = get_llama_metrics(8080)
        if m is None:
            print(f"  llama.cpp     : [offline]")
            prev_tok = 0.0
        else:
            tok, sec = m
            now = time.time()
            live_tps = 0.0
            if prev_tok > 0 and tok > prev_tok:
                dt = now - prev_t
                live_tps = (tok - prev_tok) / dt if dt > 0 else 0.0
            avg_tps = (tok / sec) if sec > 0 else 0.0
            prev_tok, prev_t = tok, now
            status = f"AKTIV: {live_tps:6.1f} Tok/s" if live_tps > 0.5 else "Bereit (Idle)"
            print(f"  llama.cpp     : {status:<22} | Ø Gesamt: {avg_tps:5.1f} Tok/s ({int(tok)} Tokens)")

        time.sleep(0.8)
except KeyboardInterrupt:
    print("\nMonitor beendet.")
