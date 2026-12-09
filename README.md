# AI-Switcher with LIVE-MONITOR

A lightweight, zero-overhead **Local AI Model Switcher, Smart Reverse-Proxy Router, System-Tray Applet, and Real-Time Terminal Monitor** built for Linux workstations running **llama.cpp** and **Strata Engine** side by side.

Designed and battle-tested on an **HP Z840 Dual-Xeon Workstation** with **256 GB ECC RAM** and an **NVIDIA RTX 3090 (24 GB VRAM)** for seamless agentic coding workflows (VS Code / Cline / Continue) at **210–350+ tokens/sec**.

## Key Features

* **Instant Profile Switching (`ai-switch`):** Switch between multiple quantized LLMs (`Qwen4-35B-A3B`, `Gemma 4`, `DeepSeek-R1`, `Devstral`, `gpt-oss-120B`) or unload all models (`off`) to free 100% of your VRAM.
* **Unified OpenAI-Compatible Endpoint & Auto-Rotating Session Logger (`ai-router.py` / `ai-router.service`):** Exposes a single static endpoint (`http://localhost:8085`) for IDE extensions and automatically routes requests to **Strata (`:8081`)** or **llama.cpp (`:8080`)** with a 600s timeout. Includes toggleable JSONL session logging with **automatic 4 MB log rotation**, timestamp + engine + model filenames (`ai_log_<YYYY-MM-DD_HH-MM-SS>_<engine>_<model>.jsonl`), and a central **`ai_logs_index.json`** tracking per-file **Min / Avg / Max** `TG`/`PP` speeds and token counts.
* **Desktop System-Tray Integration (`ai-tray.py`):** GTK3 / Ayatana AppIndicator applet showing the active model badge, VRAM usage, GPU temperature, live & session **Min / Ø / Max** `TG` & `PP` (`Tok/s`), and `In`/`Out` token totals directly in your taskbar.
* **Real-Time Terminal Monitor (`ai-monitor.py`):** Live CLI dashboard tracking GPU utilization, VRAM, temperature, **Min / Ø / Max** Prefill (`PP`) and Generation (`TG`), token totals (`In` new/reused & `Out`), and KV-cache hit rates across both backends.
* **Automated CUDA Rebuild (`update_llama.sh`):** One-command pull and native CUDA compilation (`CMAKE_CUDA_ARCHITECTURES=86` + Flash Attention) for `llama.cpp` with automatic binary backup.

## Reference Benchmarks (RTX 3090 24 GB @ 330W / 1800 MHz / P0 Mem)

| Profile | Engine | Quantization | Context | Prompt Prefill (PP) | Sustained TG | Peak TG (MTP) |
| :--- | :--- | :--- | :---: | ---: | ---: | ---: |
| `qwen4-strata` | Strata `q4_lite` | `UD-Q4_K_XL` | 256K (`k8v4`) | ~3,650 Tok/s | **210 – 262 Tok/s** | **353.8 Tok/s** |
| `qwen4` | `llama.cpp` | `UD-IQ4_XS` | 128K | ~488 Tok/s | **156.5 Tok/s** | — |
| `gemma4` | `llama.cpp` | `26B-A4B Q4_K_XL` | 128K | ~1,182 Tok/s | **127.5 Tok/s** | — |
| `gemma4-31b` | `llama.cpp` | `31B Dense` | 64K | ~476 Tok/s | **36.8 Tok/s** | — |
| `deepseek-r1` | `llama.cpp` | `32B Q4_K_M` | 16K | ~926 Tok/s | **37.5 Tok/s** | — |

## Quickstart & Installation

```bash
# 1. Install system dependencies (Ubuntu/Debian)
sudo apt update && sudo apt install -y python3 python3-gi gir1.2-ayatanaappindicator3-0.1 numactl cmake ninja-build

# 2. Install CLI switcher & systemd router service
sudo cp scripts/ai-switch /usr/local/bin/ai-switch
sudo chmod +x /usr/local/bin/ai-switch scripts/*.py scripts/*.sh
sudo cp systemd/ai-router.service /etc/systemd/system/ai-router.service
sudo systemctl daemon-reload && sudo systemctl enable --now ai-router.service

# 3. Start Desktop Tray Applet
nohup python3 scripts/ai-tray.py >/dev/null 2>&1 &
```

## Usage

```bash
ai-switch qwen4-strata          # Activate Strata Qwen4 35B XL (Port 8081)
ai-switch qwen4                 # Activate llama.cpp Qwen4 35B XS (Port 8080)
ai-switch gemma4                # Activate Gemma 4 26B-A4B (Port 8080)
ai-switch off                   # Stop all AI services & free 24 GB VRAM
python3 scripts/ai-monitor.py   # Launch terminal live monitor
```
