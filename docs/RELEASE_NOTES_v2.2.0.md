# Release Notes – v2.2.0

## Highlights
- **`glimmer-turbo` Engine Support:** Added native engine handling in `ai-switch` (custom binary path, `TREE` / `SPEC_TREE_*` environment injection, NUMA binding on `qwen4.service`) and live telemetry monitoring in `ai-monitor.py`.
- **Speculative Draft Flag Auto-Detection:** `ai-switch` now inspects `llama-server --help` automatically to select `--spec-draft-n-max` (current `llama.cpp` builds) or `--draft-max` (legacy builds).
- **Multi-Engine & Port Consistency:** Added `seppia_vision` (`8093`) port mapping, updated Seppia `v0.8.6` profile metadata (`mistral5-seppia`, `vision`), and aligned `test_release_suite.py` (29/29 passing tests) and `sync_github.sh`.
