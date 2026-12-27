#!/usr/bin/env python3
import os, sys, time, json, urllib.request, subprocess, threading

BASE_DIR = "/mnt/programme/Local_Ai/Basic_Config"
CFG_PATH = os.path.expanduser("~/.config/ai-switcher/config.json")
OUT_DIR = os.path.join(BASE_DIR, "Benchmark")
ROUTER = "http://127.0.0.1:8085"
TARGETS = sys.argv[1:] if len(sys.argv) > 1 else ["mistral5-seppia", "nemochonk-llamampere", "nemochonk-llamampere-uncensored"]

LONG_TXT = ("MoE routing telemetry across NUMA nodes with expert cache locality and 4-bit KV quantization. " * 140)
PROMPTS = [
    ("1_Short_Code", 256, "Write a thread-safe ring buffer in Python using threading.Lock (code only)."),
    ("2_Reasoning", 384, "Explain why 95B-A7B MoE models are memory-bandwidth bound in decode and compute-bound in long prefill."),
    ("3_Long_4k", 128, f"Summarize in 3 short bullet points:\n\n{LONG_TXT}")
]

def gpu_stats():
    try:
        out = subprocess.check_output(["nvidia-smi", "--query-gpu=memory.used,power.draw", "--format=csv,noheader,nounits"], text=True, timeout=3).strip()
        m, w = [float(x.strip()) for x in out.split(",")]
        return int(m), w
    except Exception:
        return 0, 0.0

def wait_ready(pid, timeout=180):
    end = time.time() + timeout
    while time.time() < end:
        try:
            st = json.loads(urllib.request.urlopen(f"{ROUTER}/v1/status", timeout=2).read())
            if st.get("active_model") == pid and urllib.request.urlopen(f"{ROUTER}/v1/models", timeout=3).status == 200:
                return True
        except Exception:
            pass
        time.sleep(1.5)
    return False

def run_stream(pid, prompt, max_tok):
    body = json.dumps({"model": pid, "messages": [{"role": "user", "content": prompt}], "max_tokens": max_tok, "temperature": 0.2, "stream": True, "stream_options": {"include_usage": True}}).encode()
    req = urllib.request.Request(f"{ROUTER}/v1/chat/completions", data=body, headers={"Content-Type": "application/json"}, method="POST")
    watts, stop = [], threading.Event()
    def poll():
        while not stop.is_set():
            _, w = gpu_stats()
            if w > 0: watts.append(w)
            time.sleep(0.25)
    tp = threading.Thread(target=poll, daemon=True); tp.start()
    t0, t1, chunks, p_tok, g_tok, timings = time.perf_counter(), None, 0, 0, 0, {}
    try:
        with urllib.request.urlopen(req, timeout=300) as r:
            for raw in r:
                s = raw.decode("utf-8", errors="ignore").strip()
                if not s.startswith("data: ") or s == "data: [DONE]": continue
                try: obj = json.loads(s[6:])
                except Exception: continue
                if obj.get("usage"):
                    p_tok = int(obj["usage"].get("prompt_tokens") or p_tok)
                    g_tok = int(obj["usage"].get("completion_tokens") or g_tok)
                if obj.get("timings"): timings = obj["timings"]
                d = ((obj.get("choices") or [{}])[0].get("delta") or {})
                if d.get("content") or d.get("reasoning_content"):
                    if t1 is None: t1 = time.perf_counter()
                    chunks += 1
    finally:
        stop.set(); tp.join(timeout=1)
    t2 = time.perf_counter()
    t1 = t1 or t2
    ttft, gdur = max(0.001, t1 - t0), max(0.001, t2 - t1)
    p_tok = int(timings.get("prompt_n") or p_tok or len(prompt) // 4)
    g_tok = int(timings.get("predicted_n") or g_tok or chunks)
    pp = float(timings.get("prompt_per_second") or (p_tok / ttft))
    tg = float(timings.get("predicted_per_second") or (g_tok / gdur))
    aw = sum(watts) / len(watts) if watts else 0.0
    return {"ttft": round(ttft, 3), "pp": round(pp, 1), "tg": round(tg, 2), "w": round(aw, 1)}

def main():
    cfg = json.load(open(CFG_PATH))
    profs = {p["id"]: p for p in cfg.get("profiles", [])}
    ids = [i for i in TARGETS if i in profs]
    rows = []
    for pid in ids:
        p = profs[pid]
        print(f"\n>>> [{pid}] ({p.get('engine')}) wird geladen (kann bei 95B-Modellen 60-90s dauern)...")
        if subprocess.run([f"{BASE_DIR}/ai-switch", pid, "--no-ide-sync"]).returncode != 0 or not wait_ready(pid):
            print(f"[SKIP] {pid} konnte nicht gestartet werden."); continue
        warm_ok = False
        for _ in range(60):
            try:
                run_stream(pid, "Say OK.", 8)
                warm_ok = True
                break
            except Exception as e:
                if "503" in str(e) or "Connection" in str(e):
                    time.sleep(2)
                    continue
                print(f"[SKIP] {pid} Warmup-Fehler: {e}")
                break
        if not warm_ok:
            print(f"[SKIP] {pid} wurde nicht rechtzeitig bereit (503)."); continue
        vram, _ = gpu_stats()
        res = []
        for name, mtok, pr in PROMPTS:
            try:
                r = run_stream(pid, pr, mtok); r["test"] = name; res.append(r)
                print(f"  {name:<14} | TTFT: {r['ttft']:>5.2f}s | PP: {r['pp']:>6.1f} tok/s | TG: {r['tg']:>5.2f} tok/s | {r['w']:>4.0f}W")
            except Exception as e:
                print(f"  {name:<14} | FEHLER: {e}")
        if res:
            tg_avg = round(sum(x["tg"] for x in res) / len(res), 2)
            w_avg = round(sum(x["w"] for x in res) / len(res), 1)
            rows.append({"id": pid, "eng": p.get("engine"), "vram": vram, "ttft": res[0]["ttft"], "pp4k": res[-1]["pp"], "tg_avg": tg_avg, "tg_max": max(x["tg"] for x in res), "w": w_avg, "tpw": round(tg_avg / w_avg, 3) if w_avg > 10 else 0.0, "runs": res})

    print("\n" + "=" * 98)
    print(f"{'Profil-ID':<25} {'Engine':<11} {'VRAM':>7} {'TTFT':>7} {'PP(4k)':>10} {'TG Avg':>9} {'TG Max':>9} {'Power':>6} {'Tok/W':>7}")
    print("-" * 98)
    for r in sorted(rows, key=lambda x: x["tg_avg"], reverse=True):
        print(f"{r['id']:<25} {r['eng']:<11} {r['vram']:>5}MB {r['ttft']:>6.2f}s {r['pp4k']:>8.1f}/s {r['tg_avg']:>7.2f}/s {r['tg_max']:>7.2f}/s {r['w']:>5.0f}W {r['tpw']:>7.3f}")
    print("=" * 98)
    os.makedirs(OUT_DIR, exist_ok=True)
    out = os.path.join(OUT_DIR, f"mistral5_nano_{time.strftime('%Y%m%d_%H%M%S')}.json")
    json.dump(rows, open(out, "w"), indent=2)
    print(f"[OK] Gespeichert: {out}")

if __name__ == "__main__":
    main()
