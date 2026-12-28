# AI-Switcher with LIVE-MONITOR (`v2.1.0`)

## What's New in v2.2.1 (glimmer-turbo Router Detection & Live-Monitor v1.25)

- **Rust Router Engine Detection (`ai-router-rs`):** Added `"glimmerturbo"` to active backend detection and `pub port: u16` to `Profile`, preventing backend restart loops on consecutive Cline/Hermes turns.
- **Live-Monitor v1.25 (`ai-monitor.py`):** Added `/health` + `/slots` fallback when `/metrics` is disabled (`HTTP 501`) and `n_prompt_tokens` KV-cache parsing so `glimmer-turbo` reports `Ready (Idle)` / `⚡ GENERATING...` and live KV utilization immediately.

## What's New in v2.2.0 (glimmer-turbo Support, Draft-Flag Auto-Detection & Multi-Engine Sync)

- **glimmer-turbo Engine Support:** Native backend switching in `ai-switch` with custom binary path, environment variables (`TREE`, `SPEC_TREE_*`), and live telemetry in `ai-monitor.py`.
- **Draft-Flag Auto-Detection:** `ai-switch` checks `llama-server --help` automatically to choose between `--spec-draft-n-max` and `--draft-max`.
- **Multi-Engine & Port Consistency:** Added `seppia_vision` (`8093`), updated `Seppia v0.8.6` metadata, aligned `sync_github.sh`, and verified **29/29 automated tests**.

## What's New in v2.1.0 (Multi-Engine Support: llamAmpere + Seppia v0.8.5, Live-Monitor v1.24 & Tray Context Labels)
- **Multi-Engine Parity (`ai-router-rs`, `ai-switch`, `ai-router.py`):** Extended `routing::active_profile_id` in Rust (`ai-router-rs/src/routing.rs`) and Python fallback router to recognize `llamampere` alongside `llamacpp`, `strata`, and parallel `Seppia` versions (`v0.7.0` on `:8090`/`:8091` + isolated `v0.8.5` on `:8092`). Eliminates auto-recovery switch loops on `llamAmpere` profiles.
- **Switch & VRAM Guard Hardening (`ai-switch`):** Fixed `seppia.* serve` process matching (`seppia-v085`) and dynamic `seppia_units_stop()` multi-unit cleanup before VRAM checks; tightened switch polling (`0.25s`/`0.5s`) and restored `--draft-max` speculative flag handling.
- **Live-Monitor v1.24 (`ai-monitor.py`):** Displays all five engine blocks (`Strata`, `Seppia` multi-port, `llama.cpp`, `llamAmpere`, `Ideogram`) simultaneously with dedicated status, `Loading weights...` state, and live `TG`/`PP`/`KV-Cache` telemetry.
- **Tray Applet (`ai-tray.py`):** Fixed SVG XML namespace rendering, added dynamic multi-unit Seppia `/v1/stats` telemetry, distinct `llamAmpere` badge coloring, and automatic context-size labels (`(64k)`, `(128k)`, `(256k)`, `(384k)`) for all menu entries.
- **Dynamic `active` Alias & Hermes Config Sync (`ai-router-rs`, `ai-router.py`, `ai_ide_sync.py`):** Added virtual `active`/`current` model resolution (follows whichever model AI-Switcher currently has loaded without triggering a switch) and automatic `~/.hermes/config.yaml` (`default` + `context_length`) synchronization on switch.
- **Dynamic `active` Model & Hermes Config Sync (`ai-router-rs`, `ai-router.py`, `ai_ide_sync.py`):** Exposed `active` in `/v1/models` and `resolve_profile` (follows whichever model AI-Switcher currently has loaded without switching) and added automatic `~/.hermes/config.yaml` synchronization on switch.
- **Benchmark Suite (`scripts/bench_mistral5_nano.py`):** Added multi-engine streaming benchmark comparing TTFT, 4k prefill (`PP Tok/s`), decode (`TG Tok/s`), VRAM, and `Tok/W` efficiency across Seppia v0.8.5 (`76.7 Tok/s` avg, `828 Tok/s` PP), llamAmpere (`70.9 Tok/s` avg, `0.370 Tok/W`), and llama.cpp.

## What's New in v2.0.0 (Rust Router Production Cutover)

- **Rust router (`ai-router-rs/`):** the hot path of `ai-router.py` is ported to Rust (axum/hyper/tokio, reqwest+rustls) and serves port 8085 via `ai-router.service` — guard middleware (host check 403, MAX_BODY 256 MB, chunked reject 400, inflight cap 503), `resolve_profile` incl. context-overflow routing and aliases, Anthropic `/v1/messages` translation, ID-correlated telemetry (usage → `/v1/telemetry` rows → log tail), JSONL logging with rotation and incremental index.
- **Parity (P1):** 27/27 checks against the Python reference router (`spikes/router_p1/`) — status codes, forwarded body bytes, SSE relay, telemetry extraction, log entries and index aggregates; JSON key order matches Python's `json.dumps` (serde_json `preserve_order`).
- **Benchmarks (P0/P2):** mock proxy: −59 % overhead p50 at conc 32, RSS 7.9 MB (P0, §11). Live Strata backend (P2, §13): overhead neutral at saturation (backend queueing dominates), TTFB −12 %/−3.7 %, peak RSS 14.2 vs 33.0 MB, and no connection resets under burst (Python's `ThreadingHTTPServer` default listen backlog 5 resets them; hyper does not).
- **Deploy/rollback:** `scripts/deploy_rust_router.sh {build|deploy|verify|rollback|status}` — unit backup, smoke tests (`/v1/models` + `/v1/status`, no chat POST), automatic rollback on failure, ExecStart verification; both paths verified on the Z840 host.
- **Docs:** `docs/RUST_PORT_FEASIBILITY.md` — §11 P0 results, §12 P1 results, §13 P2 real-backend results.

## What's New in v1.20.11 (Router P1 Bundle: Sent-Guard, Whisper Errors & Multipart, Chunked Rejection)

- **Router (T1):** central sent-response guard — `send_response` marks the connection (`_started`) and `_send_json_error` refuses to write a second response once headers went out. All three ideogram hooks are covered by this single mechanism (no more protocol corruption on mid-response failures).
- **Router (T2):** whisper transcription gets a clean API contract: disabled/missing-binary now answer structured 503 JSON (Content-Type + Content-Length), process timeout answers 504, spawn errors and non-zero exit codes answer 502 with the stderr tail — a failed whisper run can no longer look like a successful empty transcript (HTTP 200).
- **Router (T2/F2):** multipart `form-data` uploads (what OpenAI clients send) now extract the `file` part before transcription — previously the raw form bytes were fed to whisper.cpp as audio.
- **Router (T9):** `_read_body` rejects `Transfer-Encoding: chunked` requests with a structured 400 instead of silently forwarding an empty body to the backend.
- md5 chain: v1.20.10 `bfd152a4` → v1.20.11 `33ee74ef`. Tests: suite 28/28, ad-hoc 22/22, r2 8/8, r3 6/6, r4 15/15, r5 18/18.


## What's New in v1.20.10 (Router Audit Round 4: Telemetry Merge, Timeouts & Request Guards)

- **Router (telemetry):** prefill throughput (`pp_tok_s`/`pp_ms`) is now merged from the Strata log tail into both the usage-first and the telemetry-row paths — usage-first requests previously reported prefill as 0 even when the backend log had the value.
- **Router (B1):** `RouterHandler.timeout = 300` — a stalled client can no longer hold an inflight slot (`MAX_INFLIGHT`) forever.
- **Router (B2):** `ai-switch embed-on` runs with a 60 s timeout while holding `SWITCH_LOCK` — a hung embedding start no longer blocks every chat request.
- **Router (B3):** active-profile detection guards a missing `desc` — a profile without `desc` no longer makes detection return `None` permanently (which triggered a switch on every request).
- **Router (B4):** context-budget routing caps the requested output (`want_out ≤ max(2048, max_ctx // 4)`) — clients sending a huge `max_tokens` are no longer always routed to the long-context profile.
- **Router (B5):** `_read_body` rejects negative and absurd `Content-Length` values (`MAX_BODY = 256 MiB`) with a structured 400 — never a blocking read.
- **Router (C1):** a chat request targeting a ComfyUI image-engine profile answers **400 `unsupported_engine`** instead of switching engines and then waiting on the llama.cpp port until timeout.
- **Router (C3):** the `Host` header must be loopback (DNS-rebinding defense) — anything else gets 403.
- **Router (C4):** the deep-routing keyword `plan` matches word forms only (`plan/plans/planned/planning`) — substrings like "explain" or "plant" no longer force the deep profile.
- md5 chain: v1.20.9 `f7f51b4f` → v1.20.10 `bfd152a4`. Tests: suite 28/28, ad-hoc 22/22, r2 8/8, r3 6/6, r4 15/15.


## What's New in v1.20.9 (Router Second-Opinion Round 3: Stream-Safety, Busy Semantics, Output Retention)

- **Router (N2):** the proxy now tracks `response_started` (set when stream headers go out and inside `_pass_error`): a backend failure mid-stream closes the connection (`close_connection=True` + `[PROXY-STREAM-ERR]` log) instead of appending a second status line to an already-begun HTTP response (protocol corruption).
- **Router (N3):** image-generator lock timeout raises the dedicated `IdeogramBusyError` — all three image hooks answer **503 + `Retry-After: 30`** instead of 500; the `/v1/images/generations` hook also removes its temp PNG on failure (no orphans).
- **Router (N1):** `cleanup_ideogram_outputs()` prunes router-generated images (`edit_*`, `ideogram_api_*.png`, older than 24 h) before each generation job — prefix-scoped, foreign ComfyUI outputs untouched. Bounds `/ideogram-out/` growth (round-2 side effect).
- **Router (N5):** `forward()` re-resolves the route with the parsed request payload, keeping context-budget routing equivalent when `auto_switch_on_request` is disabled.
- **Router (S5 follow-up):** `_comfy_out_dir` derives `<comfyui_dir>/ComfyUI/output` (`comfyui_dir` is the project root, not the ComfyUI dir) — fixes the round-2 path regression that would have broken image edit/url mode; docstring updated accordingly.
- md5 chain: v1.20.8 `cfdbdb52` → v1.20.9 `f7f51b4f`. Tests: suite 28/28, ad-hoc 22/22, r2 8/8, r3 6/6.


## What's New in v1.20.8 (Router Second-Opinion Round 2: Routing Truth & Boundary Errors)
- **Router (S4):** the proxy now routes by the profile resolved during `ensure_requested_model` (`route_port` override) instead of re-deriving the target from an `is_up` heuristic — fixes mis-routing to the wrong backend during the switch window; the heuristic remains only as fallback for unresolvable model names.
- **Router (S1):** defensive profile `label` access on the switch path (`target_prof.get("label") or target_prof["id"]`) — profiles without `label` (e.g. `ideogram46`) no longer raise KeyError → 500.
- **Router (S3/S8/S2):** `Content-Length`/JSON parse guards (`_read_body`) in all POST hooks and `forward()` → malformed input yields a structured 400 instead of a dropped connection; recovery cooldown now answers 503 + `Retry-After` instead of a text 502; all 502/503 responses are structured JSON with Content-Type/Content-Length.
- **Router (S9):** `LAST_ACTIVITY` resets only for real traffic — `/v1/status` and `/v1/models` polls no longer keep the idle watchdog from firing (live `idle_sec` now honest).
- **Router (S5/S6/S7):** image pipeline config-derived: `_comfy_out_dir()` (config key → `comfyui_dir/output` → legacy) and `_ideogram_bin()` (config key → base_dir → /usr/local/bin → PATH); `response_format=url` now writes into the served output dir and returns an `/ideogram-out/` URL instead of leaking `file://` server paths and filling /tmp; router port taken from config.
- Second-opinion round 2 synthesis accepted 8 findings, rejected the signature-breaking variant (suite unpacks the 3-tuple). Host verification: suite 28/28 + 8/8 round-2 ad-hoc tests after deploy.

## What's New in v1.20.7 (Router Review Cycle: Hardening, Performance & ID-Correlated Telemetry)
- **Sticky-Switch Race Fix:** Requests are counted BEFORE the model switch and stickiness follows the active profile under lock — concurrent `auto-code` requests can no longer thrash the backend (replaces the old count-after-return guard).
- **Image-Generation Serialization:** Dedicated generator lock with 120 s fail-fast (`image generator busy`); chat-edit failures return an explicit 500 instead of falling through to the LLM path; secure temp paths, UUID output names.
- **Recovery Hardening:** Backend recovery targets the profile port (not the router port), `ai-switch` calls get a timeout, the idle watchdog is exception-isolated, and crash-looping backends are rate-limited (30 s per profile).
- **Performance:** `load_config` mtime/size cache (~7x faster config reads) and a TCP pre-check that skips `systemctl` when no backend port is listening; heretic-aware active-profile detection.
- **Token-Budget Routing:** Estimated input + requested output budget (+10 % margin) must fit the profile context window — replaces the 0.90 prompt-only check.
- **Request Hardening:** Bounded inflight semaphore (default 32, `automation.max_inflight_requests`) with raw 503 `overloaded`, hop-by-hop header stripping toward backends, path-guarded `/ideogram-out/` serving (extension whitelist, symlink refusal).
- **ID-Correlated Telemetry:** Per-request stats from the response's own usage block (incl. `cached_tokens`), falling back to Strata's finished `/v1/telemetry` rows (unique IDs) and an offset-marked log tail; defensive profile field access (`label`/`desc`).
- **Anthropic Adapter:** Streaming requests on `/v1/messages` get an explicit 501 instead of a silent JSON-decode failure.
- **heretic-v3 Support:** `ai-switch` service handling (heretic in stop lists, per-profile target service), tray & monitor synced with workstation state.
- **Suite:** `test_16` derives the deep-profile expectation from config (config-drift-proof) — 28/28 green on host.

## What's New in v1.20.6 (Router Thinking-Flag Sync + swift Permanent Default)
- **Router:** `preserve_thinking=False` is now enforced for `qwen4-strata` / `auto-code`
  (`chat_template_kwargs` setdefault) — host-side change synced into the repo (shorter thinking
  time, higher accuracy; Strata Control 0.1.75.2).
- **ai_config:** swift is the permanent default: `strata_log` →
  `strata-swift-qwen4-35b-a3b-q4_k_xl.log`, `CONFIG_VERSION` → `1.11` (config.json migrates
  idempotently on next run).
- **Suite:** the host copy was stale (v1.20.1 generation, no test_27/28) — deploy script syncs
  the v1.22 suite.
- Test suite: 28 tests, 3 NUMA-baseline failures only (sandbox).

## What's New in v1.20.5 (AI Tray GPU Stats — Real Fix)

- **Root cause of the fake GPU values found:** this driver reports `temperature.gpu` with decimals (`48.28`); the tray parsed it with bare `int()` → `ValueError` on EVERY poll → the except branch showed fake zeros (`VRAM: 0.0/24.0 GB`) before v1.20.4 and an honest `--` since. All four fields are now parsed via `float()` (`int(float())` / `round(float())`).
- Verified against the live nvidia-smi line `3, 22815, 24576, 48.28` → tray shows `GPU: 3 % | VRAM: 22.3/24.0 GB | 48 °C`; `~/ai-tray-gpu-error.log` stays empty.
- Carries the v1.20.4 hardening: 8 s timeout, cached last-good reading, rate-limited error log.

## What's New in v1.20.4 (AI Tray GPU Stats Fix)

- **ai-tray.py GPU-stats hardening:** the `nvidia-smi` query now uses a 3 s timeout (was 1 s) and an absolute-path fallback (`shutil.which` → `/usr/bin/nvidia-smi`); on query failure the tray shows an honest `GPU: -- | VRAM: -- | --°C` instead of fake zeros. Root cause: under heavy GPU load `nvidia-smi` can exceed 1 s, so the tray displayed `VRAM: 0.0/24.0 GB` while VRAM was nearly full.

## What's New in v1.20.3 (Live-Monitor Ideogram Line Cleanup)

- **Live-Monitor v1.22:** the image-engine line drops the "4.6" suffix and the session-age tag — it now reads `Ideogram: ComfyUI ON/OFF …` and, after a session, appends `last run: Ns long` (was `Ideogram 4.6: … last session: Ns ago (Ns long)`).
- **test_28 needle updated** (`v1.21` → `v1.22`) to match the version bump — spec change, not a regression.

A lightweight, zero-overhead **Local AI Model Switcher, Smart Auto-Switching Reverse-Proxy Router, System-Tray Applet, Modern GTK3 Control Center, VS Code Auto-Configurator, and Real-Time Terminal Monitor** built and tested on **Ubuntu 26.04 LTS** for Linux workstations running **llama.cpp** and **Strata Engine** side by side.

Designed and battle-tested on an **HP Z840 Dual-Xeon Workstation** with **256 GB ECC RAM** and an **NVIDIA RTX 3090 (24 GB VRAM)** for seamless agentic coding workflows (VS Code / Cline / Continue) at **210–350+ tokens/sec** — while remaining fully portable and auto-configured for any **single-socket or multi-socket** Linux GPU workstation.


## What's New in v1.20.2 (Live-Monitor Ideogram Visibility)

- **Live-Monitor v1.21 committed** (was working-tree-only): new `Ideogram 4.6: ComfyUI ON/OFF` status line with on-demand session tracking (`RUNNING (Ns)` / `last session: Ns ago (Ns long)`), TCP port probe (`tcp_up`) + `systemctl is-active` service state (`get_comfy_status`), and a 60 s `old -> new` model-switch flash in the header.
- **New test_28 (monitor Ideogram switch):** suite now pins the monitor's Ideogram block (`v1.21`, `get_comfy_status`, `tcp_up`) so a stale `ai-monitor.py` (e.g. v1.8 without image-engine status) fails the suite.

## What's New in v1.20.1 (Test Suite Alignment & Ideogram Coverage)

- **test_16 aligned with the fix06 routing spec:** agentic tool catalogs no longer force deep-profile routing (depth = explicit task keywords only, because agent clients attach tool catalogs to every request). The suite now asserts `tools → fast` and `keyword → deep` instead of the removed `tools → deep` behavior.
- **New test_27 (Ideogram 4.6 integration):** offline functional test of `ideogram-gen` (`build_wf` graph with the bench-verified 12-step profile and ReferenceLatent edit chain), wrapper presence/exec-bit/compile guards, `/v1/images/generations` hook needles (16-px snap, b64_json default), and the ai-switch comfyui engine path.
- Suite docstring version bumped. No config-schema change — `CONFIG_VERSION` stays `1.10`.

## What's New in v1.20 (Ideogram 4.6 Dev Integration, `/v1/images` API & Stack Tuning)

* **Native Image Generation (`ideogram46`):** Seamless VRAM handoff and auto-loading for Ideogram 4.6 Dev alongside local LLM workflows.
* **OpenAI-Compatible `/v1/images` Endpoint:** Built directly into `ai-router.py` for standardized local image generation requests.
* **CLI Generator (`ideogram-gen`):** Fast terminal wrapper (`scripts/ideogram-gen`) for prompt-to-image generation with automatic model routing.
* **Stack & VRAM Tuning:** Improved model unloading, faster context switching, and tightened power-limit synchronization.

### Quickstart (Ideogram 4.6 Dev)
```bash
# Switch active backend to Ideogram 4.6 Dev
ai-switch ideogram46

# Generate an image directly from the terminal
ideogram-gen "cyberpunk workstation in a rainy neon alley, photorealistic"
```

## Visual Preview

### System Tray & Workflow Presets (`ai-tray.py` v1.9)
![System Tray Menu](docs/images/tray_menu.png)

### Dark-Card Control Center (`ai_settings_gui.py`)
![Control Center](docs/images/control_center.png)

### Real-Time Terminal Monitor (`ai-monitor.py`)
![Terminal Live Monitor](docs/images/terminal_monitor.png)

## Architecture & Design Rationale (Why & How)

* **Dual-Engine Reverse Proxy (`ai-router.py`, Port `8085`):** Strata powers long-context MoE speed (210–350+ Tok/s), while `llama.cpp` supports dense and specialized GGUFs. The router exposes one unified OpenAI & Anthropic (`/v1/messages`) endpoint for Cline and Continue.
* **Smart Task & Proactive Context Auto-Routing (`auto-code`):** Routes short prompts to `fast_profile` (`qwen4-strata`) and tool-calling / complex reasoning tasks to `deep_profile` (`gemma4-31b`), while proactively escalating oversized prompts to `long_context_profile` (`gpt120b`) before hitting backend context limits.
* **Portable Single- & Multi-Socket Topology (`ai_config.py`):** Auto-detects NUMA nodes, PCI-attached GPU locality, and RAM/VRAM capacity — binding memory via `numactl` on dual-socket workstations while cleanly bypassing `numactl` on single-socket desktops.
* **KV-Cache Slot Snapshots & Zero-VRAM CPU Embeddings (`ai-switch`):** Saves and restores `llama.cpp` slot 0 KV-cache snapshots (`/slots/0`) with LRU pruning and runs an isolated CPU embedding worker (`Port 8082`) on the background NUMA node (or single-socket CPU) for `/v1/embeddings`.
* **VRAM Pre-Flight Guard (`ai-switch`):** Queries `nvidia-smi` before loading a model, ignoring replaceable AI servers, and blocks with `notify-send` if DaVinci Resolve or games occupy too much VRAM.
* **4 MB Rotating Logger & Energy Analytics (`ai_logs_view.py`):** Caps JSONL log chunks at 4 MB, maintains token-weighted Min/Avg/Max stats in `ai_logs_index.json`, estimates energy consumption (`Wh` & `Tok/Wh`), and inspects payloads via `--last`.

## Key Features

* **Zero-Click API Auto-Switching & Unified `/v1/models` (`ai-router.py`):** Exposes `http://127.0.0.1:8085`, lists all profiles plus the virtual `auto-code` router under `GET /v1/models`, and hot-swaps backends on demand.
* **Zero-VRAM CPU Embedding Worker & Whisper Hook (`ai-switch` & `ai-router.py`):** Auto-starts `ai-embedding.service` (`llama-server --embedding -ngl 0` on Port `8082`) on `POST /v1/embeddings` and supports optional local speech-to-text via `POST /v1/audio/transcriptions` (`whisper.cpp`).
* **Bidirectional GPU Power Hooks (`RTX_Linux_Tray` Integration):** Automatically sets `330W` (`work`) via `gpu-tray-helper` when activating an AI profile and drops to `280W` (`silent`) on `ai-switch off` or idle timeout.
* **Modern GTK3 Control Center (`ai_config.py` & `ai_settings_gui.py`):** Dark-card GTK3 interface (`HeaderBar` + `StackSwitcher`) to manage model profiles, GGUF paths, badges, ports, CPU threads, NUMA binding, IDE auto-sync, and logging settings in `~/.config/ai-switcher/config.json`.
* **Automatic VS Code IDE Sync (`ai_ide_sync.py`):** Keeps **Cline** (`state.vscdb`) and **Continue** (`~/.continue/config.yaml`) synchronized with timestamped backups.
* **Desktop System-Tray & Live Terminal Monitor (`ai-tray.py` & `ai-monitor.py`):** 1-click **Workflow Presets** (`Coding Mode`, `Deep Research Mode`, `Gaming Mode`), dynamic SVG badges, and a 0.8s CLI dashboard showing live `Tok/W` efficiency, NUMA locality / single-socket UMA status, and KV-cache utilization.
* **Automated Pre-Release Test Suite (`tests/test_release_suite.py`):** **29/29 automated tests** covering syntax, schema migration, single/multi-socket topology detection, smart task/context routing, KV-cache slot snapshots, CPU embeddings, VRAM guard, and energy analytics.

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

# Switch models, preload RAM cache, or manage background embeddings
ai-switch qwen4-strata              # Activate Strata Qwen4 35B XL & sync VS Code (Port 8081)
ai-switch gemma4                    # Activate Gemma 4 26B-A4B & sync VS Code (Port 8080)
ai-switch preload gemma4            # Pre-warm GGUF weights into local RAM page cache
ai-switch embed-on                  # Start zero-VRAM CPU embedding worker (Port 8082)
ai-switch off                       # Stop all AI services, save KV slot & free 24 GB VRAM
python3 scripts/ai-monitor.py       # Launch terminal live monitor
python3 tests/test_release_suite.py # Run 26/26 automated verification tests
```

### Troubleshooting: VRAM Overflow (CUDA OOM) & Start/Stop Behavior
- **Why a model may start and stop repeatedly:** While the pre-flight VRAM guard checks static model weights, large context windows (`-c 65536`–`131072`) or background desktop GPU usage (browsers, video editors) can cause `llama-server` to hit `cudaMalloc failed: out of memory` when allocating KV-cache or compute buffers.
- **Automatic Restart-Loop Protection (`v1.8`):** Generated systemd units enforce `StartLimitIntervalSec=30` and `StartLimitBurst=2` so failed OOM startups halt cleanly after 2 attempts instead of looping indefinitely.
- **Direct GUI & Live-Monitor Alerting (`v1.8`):** Both `ai-tray.py` (red `OOM` tray badge + critical desktop notification) and `ai-monitor.py` (`[!] VRAM OOM`) detect `cudaMalloc` / KV-cache allocation errors in `journalctl` and display actionable guidance (`reduce context -c` or set `kv_type=q4_0`).

## License

Released under the [MIT License](LICENSE).

### What's New in v1.10 (Live-Audit Stability Fixes)
- **Config Version Regression Guard (`ai_config.py`):** `CONFIG_VERSION` is now a single source of truth; config migration no longer downgrades current configs to the legacy `"1.5"` stamp — a stale tray process reloading every 2 s used to flip every rewritten config back to `"1.5"` forever.
- **Embedding Unit `StartLimit` Placement (`ai-switch`):** generated `ai-embedding.service` units now put `StartLimitIntervalSec` / `StartLimitBurst` in `[Unit]` where systemd reads them; the previous `[Service]` placement was ignored with an "Unknown key" journal warning and left restart limiting ineffective.
- **Slot-Cache Empty-Slot Guard (`ai-switch`):** `save_slot_cache()` drops header-only snapshots (`n_saved == 0`, or unknown token count with < 4 KiB written) instead of caching junk files that restore to nothing; a persistent on-disk `slot_cache_dir` is recommended over tmpfs (which loses snapshots on reboot).
- **Tray Switching-State Hardening (`ai-tray.py`):** `ai-switch` is now spawned via `sys.executable` (works even when the exec bit is missing) and the worker clears the switching flag in a `finally` block — a spawn failure can no longer wedge the tray icon in the orange "Switching" state.

### What's New in v1.9 (Stability & Single-Instance Tray)
- **Tray Single-Instance Guard (`fcntl.flock`):** `ai-tray.py` now acquires an exclusive lock (`$XDG_RUNTIME_DIR/ai-tray-<uid>.lock`, `/tmp` fallback) at startup; a second launch exits immediately instead of spawning a duplicate tray icon.
- **Installer Autostart Cleanup:** `install.sh` removes stale duplicate autostart entries (`ai-tray.desktop` / `rtx-linux-tray.desktop`) from `~/.config/autostart/` before writing the canonical desktop file.
- **Regression Test:** `tests/test_release_suite.py` gains `test_26` verifying lock acquisition, duplicate refusal, and release (26/26 tests).

### What's New in v1.8 (Performance & I/O Tuning)
- **Parallel NUMA Preloader & `mincore` Residency Skip:** Multi-threaded shard preloading (`preload_workers`) with `POSIX_FADV_WILLNEED` + `POSIX_FADV_SEQUENTIAL` and instant skip when pages are already cached.
- **Smart NUMA Page-Cache Eviction:** Automatically drops stale GGUF shards (`POSIX_FADV_DONTNEED`) on switch when local NUMA node memory is tight.
- **Per-Profile KV-Cache Overrides & `tmpfs` Slot Snapshots:** Profile-level `kv_type` / `cache_ram_mb` / `flash_attn` overrides plus configurable `slot_cache_dir` (e.g., `/tmp/ai-slot-cache`).
- **High-Throughput CPU Embeddings & Draft-Model Hooks:** Continuous batching (`-b 2048 -ub 2048 -np 4`) for the background embedding worker and optional `-md` / `--draft-max` speculative decoding per profile.
