# AI-Switcher with LIVE-MONITOR (`v1.6`)

A lightweight, zero-overhead **Local AI Model Switcher, Smart Auto-Switching Reverse-Proxy Router, System-Tray Applet, Modern GTK3 Control Center, VS Code Auto-Configurator, and Real-Time Terminal Monitor** built and tested on **Ubuntu 26.04 LTS** for Linux workstations running **llama.cpp** and **Strata Engine** side by side.

Designed and battle-tested on an **HP Z840 Dual-Xeon Workstation** with **256 GB ECC RAM** and an **NVIDIA RTX 3090 (24 GB VRAM)** for seamless agentic coding workflows (VS Code / Cline / Continue) at **210–350+ tokens/sec** — while remaining fully configurable for any single- or multi-socket Linux GPU workstation.

## Visual Preview

| System Tray Menu (`ai-tray.py`) | Dark-Card Control Center (`ai_settings_gui.py`) |
| :---: | :---: |
| ![System Tray Menu](docs/images/tray_menu.png) | ![Control Center](docs/images/control_center.png) |

### Real-Time Terminal Monitor (`ai-monitor.py`)
![Terminal Live Monitor](docs/images/terminal_monitor.png)

## Architecture & Design Rationale (Why & How)

* **Dual-Engine Reverse Proxy (`ai-router.py`, Port ` 8085`):** Strata powers long-context MoE speed (210-350+ Tok/s), while `llama.cpp` supports dense and specialized GGUFs. The router exposes one stable OpenAI endpoint for Cline/Continue.
* **Api Auto-Switching & Model Aliases:** Maps OpenAI/Anthropic names (`gpt-4o`, `claude-3-7-sonnet`) to local profiles and hot-swaps the backend on demand with thread-locked `health` polling.
* **Context-Overflow Fallback (`fallback_profile`):** If a smaller-context model returns HTTP 400 (context exceeded), the router automatically escalates to `256K` `qwen4-strata` and retries seamlessly.
* **VRAM Pre-Flight Guard (`ai-switch`):** Queries `nvidia-smi` before loading a new model, ignoring replaceable AIservers, and blocks with `NOTIFIE_SEND` if DeVinci Resolve or games occupy too much VRAM.
* **NUMA Node Pinning (`ai_config.py`):** Binds memory and CPU execution via `numactl` to the GPU socket to avoid cross-socket QPI latency on dual-Xeon systems.
* **4 MB Rotating Logger & Payload Inspector (`ai_logs_view.py`):** Caps log chunks at 4 MB, maintains token-weighted Min/Avg/Max stats in `ai_logs_index.json`, and formats the last request/response via `--last`.

## Key Features

* **Zero-Click API Auto-Switching & Unified `/v1/models` (`ai-router.py`):** Exposes `http://127.0.0.1:8085`, lists all configured profiles under `GET /v1/models`, and automatically hot-swaps the active backend (`llama.cpp` or Strata) when an incoming `/v1/chat/completions` request targets another configured model ID.
* **VRAM Pre-Flight Guard (`ai-switch`):** Checks available GPU VRAM (ignoring replaceable AI server allocations) before loading a model and blocks with a desktop alert (`notify-send`) if third-party workloads (e.g., DaVinci Resolve or games) occupy too much VRAM.
* **Bidirectional GPU Power Hooks (`RTX_Linux_Tray` Integration):** Automatically sets `330W` (`work`) via `gpu-tray-helper` when activating an AI profile and drops to `280W` (`silent`) on `ai-switch preload gemma4        # Pre-warm GGUF weights into NUMA Node 1 RAM
ai-switch off` or idle timeout.
* **Modern GTK3 Control Center (`ai_config.py` & `ai_settings_gui.py`):** Dark-card GTK3 interface (`HeaderBar` + `StackSwitcher`) launched from the tray to manage model profiles, GGUF paths, custom taskbar badges, ports, CPU threads, NUMA binding, IDE auto-sync, and logging settings in `~/.config/ai-switcher/config.json`.
* **Automatic VS Code IDE Sync (`ai_ide_sync.py`):** Automatically configures **Cline** (`state.vscdb` endpoint, active model ID, context window safety limit, and global `context-handoff.md` rule) and **Continue** (`~/.continue/config.yaml` with all configured profiles) on manual profile switches (with timestamped backups).
* **4 MB Auto-Rotating Session Logger & Telemetry (`ai-router.py`):** Toggleable JSONL session logging with **4 MB auto-rotation** (`ai_log_<YYYY-MM-DD_HH-MM-SS>_<engine>_<model>.jsonl`) and an atomic **`ai_logs_index.json`** summary index tracking token-weighted **Min / Avg / Max** `TG` & `PP` speeds.
* **Desktop System-Tray & Live Terminal Monitor (`ai-tray.py` & `ai-monitor.py`):** Dynamic SVG taskbar badges, 2s live polling, and a 0.8s CLI dashboard for GPU metrics, token totals, and KV-cache hit rates.
* **Automated Pre-Release Test Suite (`tests/test_release_suite.py`):** Verifies Python syntax, v1.5 config migration, single/multi-socket topology detection, smart auto-code/context routing, KV-cache slot snapshots, and CPU embedding worker, VRAM guard logic, GPU power hooks, router auto-switching, IDE sync, and log-rotation telemetry.

* **Portable Hardware Topology Detection (`ai_config.py`):** Auto-detects single-socket desktops vs. multi-socket NUMA workstations, PCI-attached GPU nodes, and RAM/VRAM limits — safely bypassing `numactl` on single-socket systems.
* **Smart Task & Proactive Context Auto-Routing (`ai-router.py`):** Exposes virtual `auto-code` routing (fast vs. deep profile selection) and escalates oversized prompts to `long_context_profile` before hitting context limits.
* **KV-Cache Slot Snapshots & Zero-VRAM CPU Embeddings (`ai-switch`):** Saves/restores `llama.cpp` slot 0 states with LRU pruning and runs an isolated CPU embedding worker (`Port 8082`) on the background NUMA node (or single-socket CPU) for `/v1/embeddings`.
* **NUMA Locality / UMA Monitor, `Tok/W` Efficiency & 1-Click Workflow Presets:** Live NUMA hit-rate & `Tok/W` tracking in `ai-monitor.py`, session `Wh` / `Tok/Wh` analytics in `ai_logs_view.py`, and combined `Coding` / `Deep Research` / `Gaming` presets in `ai-tray.py`.

## Reference Benchmarks (RTX 3090 24 GB @ 330W / 1800 MHz / P0 Mem)

| Profile | Engine | Quantization | Context | Prompt Prefill (PP) | Sustained TG | Peak TG (MTP) |
| :--- | :--- | :--- | :---: | ---: | ---: | ---: |
| `qwen4-strata` | Strata `q4_lite` | `UD-Q4_K_XL` | 256K (`k8v4`) | ~3,650 Tok/s | **210 – 262 Tok/s** | **353.8 Tok/s** |
| `qwen4` | `llama.cpp` | `UD-IQ4_XS` | 128K | ~488 Tok/s | **156.5 Tok/s** | — |
| `gemma4` | `llama.cpp` | `26B-A4B Q4_K_XL` | 128K | ~1,182 Tok/s | **127.5 Tok/s** | — |
| `gemma4-31b` | `llama.cpp` | `31B Dense` | 64K | ~476 Tok/s | **36.8 Tok/s** | — |
| `deepseek-r1` | `llama.cpp` | `32B Q4_K_M` | 16K | ~926 Tok/s | **37.5 Tok/s** | — |

## Quickstart & Usage

```bash
# 1-Click setup & GUI configuration wizard
chmod +x scripts/install.sh && ./scripts/install.sh

# Switch models or manage services
ai-switch qwen4-strata              # Activate Strata Qwen4 35B XL & sync VS Code (Port 8081)
ai-switch gemma4                    # Activate Gemma 4 26B-A4B & sync VS Code (Port 8080)
ai-switch off                       # Stop all AI services, free 24 GB VRAM & set GPU Silent mode
python3 scripts/ai-monitor.py       # Launch terminal live monitor
python3 tests/test_release_suite.py # Run automated verification suite
```

## License

Released under the [MIT License](LICENSE).
