#!/usr/bin/env python3
import json
import re
import subprocess
import time
import urllib.request
from datetime import datetime

PROFILES = [
    "qwen4-strata",
    "qwen4",
    "gemma4",
    "gemma4-31b",
    "deepseek-r1",
    "devstral",
    "gpt120b",
]

BASE_URL = "http://127.0.0.1:8085"
OUT_MD = "/mnt/programme/Local_Ai/Basic_Config/Benchmark/HP_Z840_AiSwitch_Benchmark.md"

WARMUP_PROMPT = "Implement a thread-safe bounded queue in Rust using Mutex, Condvar, and VecDeque with push and pop methods:"
BENCH_PROMPT = (
    "Erkläre detailliert die Funktionsweise von NUMA-Architekturen auf Dual-Socket-Systemen, "
    "den Einfluss auf PCIe-Lanes sowie Strategien zur Vermeidung von Cross-Socket-Latenz bei "
    "speicherintensiven Workloads wie LLM-Inferenz. Gib anschließend ein kurzes Python-Beispiel "
    "für Thread-Pinning aus."
)

def wait_ready(timeout=240):
    t0 = time.time()
    while time.time() - t0 < timeout:
        try:
            with urllib.request.urlopen(f"{BASE_URL}/v1/models", timeout=2) as r:
                if r.status == 200:
                    models = json.loads(r.read().decode()).get("data", [])
                    if models:
                        return models[0].get("id", "default")
        except Exception:
            pass
        time.sleep(1.5)
    raise RuntimeError("Server nicht rechtzeitig bereit")

def query(model_id, text, max_tok):
    payload = {
        "model": model_id,
        "messages": [{"role": "user", "content": text}],
        "temperature": 0.0,
        "max_tokens": max_tok,
        "stream": False,
    }
    req = urllib.request.Request(
        f"{BASE_URL}/v1/chat/completions",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )
    t0 = time.perf_counter()
    with urllib.request.urlopen(req, timeout=300) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    return data, time.perf_counter() - t0

def get_vram():
    out = subprocess.check_output(
        ["nvidia-smi", "--query-gpu=memory.used,temperature.gpu", "--format=csv,noheader,nounits"],
        text=True,
    ).strip()
    used, temp = [x.strip() for x in out.split(",")]
    return f"{int(used)} MiB ({float(temp):.0f}°C)"

def get_extra_info(mode):
    if mode == "qwen4":
        log = subprocess.check_output(["journalctl", "-u", "qwen4", "-n", "15", "--no-pager"], text=True)
        m = re.findall(r"draft acceptance = ([0-9.]+).*mean len = ([0-9.]+)", log)
        if m:
            acc, mlen = m[-1]
            return f"MTP {float(acc)*100:.1f}% ({float(mlen):.2f}x)"
        return "2B-MTP aktiv"
    elif mode == "qwen4-strata":
        try:
            with open("/mnt/programme/Local_Ai/strata/repo/terminal/strata-qwen4-35b-a3b-ud-q4_k_xl.log") as f:
                tail = "".join(f.readlines()[-40:])
            hit = re.findall(r"hit[ _-]?rate[^0-9]*([0-9.]+)\s*%", tail, re.I)
            if hit:
                return f"Strata Cache {hit[-1]}%"
        except Exception:
            pass
        return "2B-MTP + VRAM-Cache"
    return "ai-switch Default"

def main():
    lines = [
        "# HP Z840 Live-Benchmark (via ai-switch & Smart-Router :8085)",
        f"**Datum:** {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
        "**Hardware:** Dual Xeon E5-2699A v4 | 256 GB ECC RAM | RTX 3090 24 GB (`gpu-unlock/2.0.0`, NUMA Node 1)",
        "",
        "| Profil | Modell-ID | Prompt (PP) | Ausgabe (TG) | Tokens (P/G) | Details | VRAM (Temp) |",
        "| :--- | :--- | ---: | ---: | :---: | :--- | ---: |",
    ]
    for line in lines:
        print(line)

    for mode in PROFILES:
        subprocess.run(["/usr/local/bin/ai-switch", mode], check=True, stdout=subprocess.DEVNULL)
        mid = wait_ready()
        time.sleep(2)

        query(mid, WARMUP_PROMPT, 64)

        data, wall = query(mid, BENCH_PROMPT, 256)
        timings = data.get("timings", {})
        usage = data.get("usage", {})

        in_tok = timings.get("prompt_n") or usage.get("prompt_tokens") or 0
        out_tok = timings.get("predicted_n") or usage.get("completion_tokens") or 256

        pp_tps = timings.get("prompt_per_second")
        tg_tps = timings.get("predicted_per_second") or (out_tok / wall)

        pp_str = f"{pp_tps:.1f} Tok/s" if pp_tps else "—"
        tg_str = f"**{tg_tps:.1f} Tok/s**"
        row = f"| `{mode}` | `{mid}` | {pp_str} | {tg_str} | {in_tok}/{out_tok} | {get_extra_info(mode)} | {get_vram()} |"
        print(row)
        lines.append(row)

    subprocess.run(["/usr/local/bin/ai-switch", "off"], check=True, stdout=subprocess.DEVNULL)
    with open(OUT_MD, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    print(f"\n[OK] Bericht gespeichert unter: {OUT_MD}")

if __name__ == "__main__":
    main()
