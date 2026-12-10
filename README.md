# AI-Switcher with LIVE-MONITOR

A lightweight, zero-overhead **Local AI Model Switcher, Smart Reverse-Proxy Router, System-Tray Applet, Modern GTK3 Control Center, VS Code Auto-Configurator, and Real-Time Terminal Monitor** built and tested on **Ubuntu 26.04 LTS** for Linux workstations running **llama.cpp** and **Strata Engine** side by side.

Designed and battle-tested on an **HP Z840 Dual-Xeon Workstation** with **256 GB ECC RAM** and an **NVIDIA RTX 3090 (24 GB VRAM)** for seamless agentic coding workflows (VS Code / Cline / Continue) at **210–350+ tokens/sec** — while remaining fully configurable for any single- or multi-socket Linux GPU workstation.

## Visual Preview

| System Tray Menu (`ai-tray.py`) | Dark-Card Control Center (`ai_settings_gui.py`) |
| :---: | :---: |
| ![System Tray Menu](docs/images/tray_menu.png) | ![Control Center](docs/images/control_center.png) |

### Real-Time Terminal Monitor (`ai-monitor.py`)
![Terminal Live Monitor](docs/images/terminal_monitor.png)

## Key Features

* **Modern GTK3 Control Center (`ai_config.py` & `ai_settings_gui.py`):** Sleek dark-card GTK3 interface (`HeaderBar` + `StackSwitcher`) launched directly from the tray (**⚙ Einstellungen & Setup...**) to manage model profiles, GGUF file paths, custom taskbar badges, ports, CPU threads, NUMA binding, IDE auto-sync, and logging settings in `~/.config/ai-switcher/config.json`.
* **Automatic VS Code IDE Sync (`ai_ide_sync.py`):** Automatically configures **Cline** (`state.vscdb` endpoint, active model ID, context window safety limit, and global `context-handoff.md` rule) and **Continue** (`~/.continue/config.yaml` with all configured profiles) on every profile switch or via 1-click in the Setup tab (with timestamped backups).
* **1-Click Installer (`install.sh`):** Automated setup script for new systems that installs dependencies, configures passwordless `sudo` for `ai-switch`, registers desktop autostart, and launches the visual Control Center.
* **Dynamic Profile Switching (`ai-switch`):** Switch between quantized LLMs (`Qwen4-35B-A3B`, `Gemma 4`, `DeepSeek-R1`, `Devstral`, `gpt-oss-120B`, or any custom GGUF added via the GUI) or unload all models (`off`) to free 100% of your VRAM.
* **Unified OpenAI-Compatible Endpoint & Auto-Rotating Session Logger (`ai-router.py` / `ai-router.service`):** Exposes `http://localhost:8085` and routes requests to **Strata (`:8081`)** or **llama.cpp (`:8080`)** with a 600s timeout. Features toggleable JSONL session logging with **4 MB auto-rotation**, timestamp + engine + model filenames (`ai_log_<YYYY-MM-DD_HH-MM-SS>_<engine>_<model>.jsonl`), and a central **`ai_logs_index.json`** with per-file **Min / Avg / Max** `TG`/`PP` speeds and token counts.
* **Desktop System-Tray Integration (`ai-tray.py`):** GTK3 / Ayatana AppIndicator applet with dynamic SVG badges, live & session **Min / Ø / Max** `TG` & `PP` (`Tok/s`), `In`/`Out` token totals, live menu reload, and integrated Control Center launcher.
* **Real-Time Terminal Monitor (`ai-monitor.py`):** Live CLI dashboard tracking GPU utilization, VRAM, temperature, **Min / Ø / Max** Prefill (`PP`) and Generation (`TG`), token totals (`In` new/reused & `Out`), and KV-cache hit rates across both backends.

## Reference Benchmarks (RTX 3090 24 GB @ 330W / 1800 MHz / P0 Mem)

| Profile | Engine | Quantization | Context | Prompt Prefill (PP) | Sustained TG | Peak TG (MTP) |
| :--- | :--- | :--- | :---: | ---: | ---: | ---: |
| `qwen4-strata` | Strata `q4_lite` | `UD-Q4_K_XL` | 256K (`k8v4`) | ~3,650 Tok/s | **210 – 262 Tok/s** | **353.8 Tok/s** |
| `qwen4` | `llama.cpp` | `UD-IQ4_XS` | 128K | ~488 Tok/s | **156.5 Tok/s** | — |
| `gemma4` | `llama.cpp` | `26B-A4B Q4_K_XL` | 128K | ~1,182 Tok/s | **127.5 Tok/s** | — |
| `gemma4-31b` | `llama.cpp` | `31B Dense` | 64K | ~476 Tok/s | **36.8 Tok/s** | — |
| `deepseek-r1` | `llama.cpp` | `32B Q4_K_M` | 16K | ~926 Tok/s | **37.5 Tok/s** | — |

## Quickstart & 1-Click Installation

```bash
# Option A: Automated 1-click setup & GUI configuration wizard
chmod +x scripts/install.sh
./scripts/install.sh

# Option B: Manual installation (Ubuntu/Debian)
sudo apt update && sudo apt install -y python3 python3-gi gir1.2-gtk-3.0 gir1.2-ayatanaappindicator3-0.1 numactl cmake ninja-build
sudo cp scripts/ai-switch /usr/local/bin/ai-switch
sudo chmod +x /usr/local/bin/ai-switch scripts/*.py scripts/*.sh
sudo cp systemd/ai-router.service /etc/systemd/system/ai-router.service
sudo systemctl daemon-reload && sudo systemctl enable --now ai-router.service
nohup python3 scripts/ai-tray.py >/dev/null 2>&1 &
```

## Usage

```bash
ai-switch qwen4-strata             # Activate Strata Qwen4 35B XL & sync VS Code (Port 8081)
ai-switch qwen4                    # Activate llama.cpp Qwen4 35B XS & sync VS Code (Port 8080)
ai-switch gemma4                   # Activate Gemma 4 26B-A4B & sync VS Code (Port 8080)
ai-switch off                      # Stop all AI services & free 24 GB VRAM
python3 scripts/ai-monitor.py      # Launch terminal live monitor
python3 scripts/ai_settings_gui.py # Open modern GTK3 Control Center
```

## License

Released under the [MIT License](LICENSE).

## What's New in v1.0
- **Zero-Click API Auto-Switching (`ai-router.py`):** Automatically switches the active backend model (`llama.cpp` or Strata) when an incoming `/v1/chat/completions` request specifies a different configured profile, waits for `/health`, and seamlessly forwards the request.
- **Unified `/v1/models` Endpoint:** Exposes all configured profiles on port `8085` for instant selection in Cline, Continue, or Open WebUI.
- **VRAM Pre-Flight Guard (`ai-switch`):** Checks available GPU VRAM (ignoring replaceable AI server allocations) before loading a model and blocks with a desktop alert (`notify-send`) if third-party workloads occupy too much memory.
- **Bidirectional GPU Power Hooks:** Automatically sets `330W` (`work`) when activating an AI profile and drops to `280W` (`silent`) on unload (`off` or idle timeout).
- **Automated Pre-Release Test Suite (`tests/test_release_suite.py`):** Verifies syntax, schema migration, VRAM guard logic, power hooks, router auto-switching, and 4 MB log-rotation telemetry.
