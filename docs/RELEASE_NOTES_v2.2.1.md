# Release Notes – v2.2.1

## Bug Fixes & Improvements
- **Rust Router (`ai-router-rs`):** Added `"glimmerturbo"` to `routing::active_profile_id` and added `pub port: u16` to `config::Profile` — eliminates repeated `qwen4.service` restart loops between multi-turn requests in Cline/Hermes.
- **Live-Monitor v1.25 (`ai-monitor.py`):** Added `/health` + `/slots` fallback telemetry when `/metrics` returns HTTP `501` (preventing stuck `"Loading weights..."` status) and included `n_prompt_tokens` in KV-cache occupancy calculation.
