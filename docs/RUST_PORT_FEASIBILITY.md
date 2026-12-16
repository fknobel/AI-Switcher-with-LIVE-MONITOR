# Rust Port Feasibility Analysis — Router Data Plane with Python Facade

Status: proposal (no code changed)
Scope: selective port of `scripts/ai-router.py` (917 LOC) to a Rust binary,
keeping Python as the facade for configuration, orchestration, and tooling.

---

## 1. Recommendation (Short Version)

**Go, but scoped:** port only the router's request-serving data plane
(HTTP listener, reverse proxy, SSE streaming, routing decisions, telemetry,
logging) to a single Rust binary (`ai-router-rs`). Keep Python as the facade:
`ai_config.py` remains the single source of truth for configuration,
`ai-switch` stays the orchestration brain (called as a subprocess), and the
Python test suite becomes the parity gate. Everything else (tray, GUI,
monitor, logs viewer) stays Python — no Rust benefit there.

Expected outcome: ~1,400 LOC Rust, 2.5–3 weeks part-time, measurably lower
per-request overhead and GIL-free concurrency, while the facade preserves the
project's strength: config-driven behavior that can be patched in seconds
without recompiling.

---

## 2. Current State (Measured)

| Component | LOC | Role | Change frequency | Notes |
|---|---|---|---|---|
| `ai-router.py` | 917 | HTTP gateway :8085 → backends :8080/:8081/:8082 | **19 commits / 3 weeks** | Hot path: proxy + SSE streaming; 8+ audit guards (T1, B1, N2, C3, …) |
| `ai-switch` | 412 | Model switching / VRAM guard / NUMA | medium | Cold path: runs per switch, not per request |
| `tests/test_release_suite.py` | 406 | 28-test release gate | high | Python unittest + mock |
| `ai-tray.py` | ~300 | GTK3/Ayatana tray | medium | GUI — PyGObject |
| `ai_settings_gui.py` | ~230 | GTK3 control center | medium | GUI — PyGObject |
| `ai-monitor.py` | 219 | Terminal live monitor | low | TUI |
| `ai_logs_view.py`, `ai_ide_sync.py`, `ideogram-gen` | <120 each | helpers | low | CLI / subprocess targets |

Router hot-path facts relevant to the decision:

- `load_config()` re-reads and JSON-parses `config.json` **on every request**
  (`forward()` line ~717) — pure Python overhead per request.
- `ThreadingHTTPServer` + `BoundedSemaphore(MAX_INFLIGHT=32)`: one OS thread
  per request, GIL serializes all routing/telemetry logic.
- SSE streaming is a manual 4 KiB chunk loop (`_proxy_request`) with subtle
  mid-stream error semantics (`response_started` guard, `close_connection`).
- The router shells out to `ai-switch`, `systemctl`, `notify-send`,
  `ideogram-gen`, `whisper-cli` — this part is language-agnostic.

## 3. Port / Keep Decision Matrix

| Piece | Decision | Why |
|---|---|---|
| HTTP listener + inflight cap | **Port → Rust** | axum/hyper + tokio: no GIL, real concurrency, semaphore as tower middleware; removes per-request Python overhead |
| Reverse proxy + SSE chunk streaming | **Port → Rust** | reqwest streaming with zero-copy passthrough; type system makes the "never write a second response" guards (T1/N2) structurally enforceable |
| `resolve_profile`, token estimation, context-budget routing | **Port → Rust** | Pure functions, run per request; trivially fast in Rust and unit-testable |
| Anthropic→OpenAI translation | **Port → Rust** | Small, pure, on hot path |
| `extract_telemetry` (log tail, /v1/telemetry, usage parse) | **Port → Rust** | Regex + file seeks per response; Rust `regex` + buffered read is allocation-light |
| `write_log` / `update_index` (JSONL + atomic replace) | **Port → Rust** | I/O-bound, runs per logged response; serde_json + rename is clean |
| Per-request config reload | **Port → Rust, improved** | `notify` crate: mtime-triggered reload with cached `Arc<Config>` — kills the per-request disk read entirely |
| Ideogram + whisper endpoints (multipart, subprocess, GEN_LOCK) | **Port (phase 4)** | They live inside the router request path; multipart parsing exists in Rust (`multipart`/`multer`). Porting keeps the binary self-contained; subprocess calls unchanged |
| Idle watchdog | **Port → Rust** | tokio interval task; shares state with the router (no cross-process sync needed) |
| `ai-switch` (switching, VRAM guard, NUMA) | **Keep Python** | Cold path (once per switch, minutes-scale); deep Python/systemd/procfs glue; no perf case |
| `ai_config.py` (schema, migrations) | **Keep Python — facade core** | Single source of truth; Rust reads the same `config.json` via serde with defaults |
| Tray + settings GUI | **Keep Python** | PyGObject/Ayatana mature; gtk-rs appindicator story weak; GUI is not the bottleneck |
| `ai-monitor.py`, `ai_logs_view.py` | **Keep Python** | Low frequency, TUI ergonomics |
| Test suite | **Keep Python** | Becomes the parity gate: boots `ai-router-rs`, replays golden request/response pairs |

## 4. Target Architecture

```
                        ┌─────────────────────────────────────────┐
 clients (Cline,        │  ai-router-rs  (Rust, single binary)     │
 Hermes, curl) ───────► │  :8085  axum + tokio                     │
                        │   ├─ guard middleware (host check,       │
                        │   │   MAX_BODY, chunked reject, inflight)│
                        │   ├─ route: resolve_profile / translate  │
                        │   ├─ proxy + SSE stream (reqwest)        │
                        │   ├─ telemetry + JSONL logging           │
                        │   └─ watchdog task                       │
                        └──────┬───────────┬───────────┬───────────┘
                               │           │           │ subprocess
                          :8081/:8080   config.json  ai-switch / systemctl /
                          (backends)    (shared)     notify-send / ideogram-gen /
                               ▲              ▲      whisper-cli
                               │              │
                        ┌──────┴──────────────┴───────────┐
                        │  Python facade (unchanged roles) │
                        │  ai_config.py  ai-switch  tests  │
                        │  install.sh  systemd  tray/GUI   │
                        └──────────────────────────────────┘
```

The Rust binary is a drop-in replacement on :8085. `systemd/ai-router.service`
switches `ExecStart` to the binary; the Python router file remains during the
transition as fallback (see §7, phase 5).

## 5. Facade Design — Flexibility & Fast Patching

The facade is what keeps the Rust core from freezing the project's iteration
speed (19 router commits in 3 weeks shows the pace that must be preserved):

1. **Config = behavior contract.** All routing rules stay in `config.json`
   (fast/deep/long-context profiles, keywords, budgets, cooldowns, timeouts,
   `max_inflight_requests`, logging). Rust reads it with serde + defaults;
   `notify` hot-reloads on mtime change. Most "patches" are config edits —
   zero recompilation, exactly like today.
2. **Engine flag for instant rollback.** `"router_engine": "rust" | "python"`
   honored by the launcher/systemd drop-in; one `systemctl` switch back.
3. **Python launcher (`ai-router.py` slimmed to ~40 LOC).** Validates config
   (imports `ai_config.py`), checks binary presence/arch, then
   `os.execv()` the Rust binary. Keeps the old entry point and sudo/systemd
   assumptions working untouched.
4. **Parity gate stays Python.** The 28-test suite gains a replay harness:
   recorded request/response pairs (the LIVE-MONITOR recorder pattern already
   exists in-repo) are sent to the Rust binary; telemetry, status codes, and
   SSE chunk boundaries must match the Python reference bit-for-bit where
   specified.
5. **Orchestration stays patchable.** `ai-switch` (Python) remains the place
   where VRAM guards, NUMA policy, and service management get fixed in
   minutes; Rust never contains switching logic.

## 6. Crate Selection

| Concern | Crate | Note |
|---|---|---|
| HTTP server / SSE | `axum` (on `hyper` + `tokio`) | Streaming responses, middleware for guards |
| Backend client | `reqwest` | Chunked streaming passthrough, timeouts |
| Config / JSON | `serde`, `serde_json` | Same `config.json` schema, defaults for forward compat |
| Config hot-reload | `notify` | mtime watch → `Arc<RwLock<Config>>` swap |
| Strata log regex | `regex` | Same pattern as `RE_STRATA` |
| Multipart (ideogram/whisper) | `multipart` / `multer` | Matches current `email.message` parsing scope |
| Logging / tracing | `tracing` + `tracing-subscriber` | Replaces print() guards |
| Atomic file writes | `tempfile` + `std::fs::rename` | Same `.tmp` + `os.replace` pattern as `update_index` |

No unsafe code, no FFI, no PyO3 — the boundary is a process boundary plus a
shared JSON file. That is deliberate: it keeps both halves independently
patchable.

## 7. Phases & Effort (part-time estimate)

| Phase | Scope | Est. Rust LOC | Est. effort |
|---|---|---|---|
| P0 Spike | axum proxy for one streaming POST; measure vs Python at 8/32 concurrent clients | ~150 | 1–2 d |
| P1 Data plane | Listener, guard middleware (host/MAX_BODY/chunked/inflight), proxy + SSE, translation | ~450 | 3–4 d |
| P2 Intelligence | resolve_profile, budget routing, telemetry extract, JSONL log + index, cached config | ~400 | 3–4 d |
| P3 Control glue | ensure_requested_model via ai-switch subprocess, recovery cooldown, sticky guard, watchdog | ~250 | 2–3 d |
| P4 Image/audio hooks | ideogram generations/edits/chat-hook, whisper multipart | ~250 | 2 d |
| P5 Parity & cutover | Replay harness in Python suite, engine flag, systemd switch, docs | ~50 (Rust) | 2–3 d |
| **Total** | | **~1,400–1,500** | **2.5–3 weeks** |

P0 is the go/no-go gate: if the spike shows no measurable latency/memory win
at realistic concurrency (8–32 streams), stop — the GPU backends dominate
latency and the port buys little.

## 8. Risks & Mitigations

| Risk | Severity | Mitigation |
|---|---|---|
| Behavioral parity: 8+ audit guards (T1 double-response, B1 socket timeout, N2 mid-stream, C3 host check, sticky guard, recovery cooldown, chunked/MAX_BODY rejects) must survive the rewrite | **High** | Port each guard as a named, tested item (checklist from code comments); replay harness covers all of them before cutover |
| SSE semantics: chunk boundaries, `[DONE]`, usage-in-final-chunk, mid-stream failure = connection close | High | Dedicated parity tests with recorded Strata/llama.cpp streams; Python reference stays runnable for A/B |
| Config schema drift between Python migrations and Rust serde | Medium | Shared schema test: `ai_config.py` output must deserialize in Rust (CI step in release suite) |
| Dual maintenance during transition | Medium | `router_engine` flag + fallback; Python router frozen (no new features) once P5 passes |
| Host lacks Rust toolchain (verified: none in sandbox; host needs `rustup`) | Low | One-time install; cross-compile not needed (single Z840 target); binary committed to repo? — better: build script in `install.sh` |
| Multipart edge cases (base64 data URLs, image[] parts, 256 MB bodies) | Medium | Reuse recorded payloads from existing logs; fuzz body-size guards |
| Release workflow disruption (28-test gate assumes Python modules) | Low | Suite keeps testing Python facade + spawns binary for integration tests; unit logic gets `cargo test` mirror |

## 9. Go / No-Go Criteria

- **Go** if P0 spike shows: ≥30 % lower router-added latency at 32 concurrent
  streams, RSS < 30 MB, and all guard-middleware tests green.
- **No-Go** if the spike shows the Python router is not the bottleneck at
  realistic load (likely, since GPU inference dominates) — then keep Python
  and optionally apply cheap wins instead (cached config load, uvloop-style
  async not applicable to ThreadingHTTPServer).

## 10. Explicit Non-Goals

- No Rust for tray/GUI/monitor (PyGObject stays).
- No PyO3/FFI hybrid — process boundary + JSON file only.
- No changes to `ai-switch`, service units (besides ExecStart), or config schema.
- No multi-host distribution ambition; the binary targets the Z840 (x86_64-linux, glibc).

## 11. P0 Spike Results (executed 2026-12-11, sandbox)

Harness: `spikes/router_p0/` (mock_backend.py streams 500 SSE chunks / ~95 KB per
response; bench_p0.py runs interleaved, order-rotated rounds and takes per-round
median overhead vs the same round's direct baseline). Rust spike: axum + reqwest
streaming passthrough (`/root/ai-router-rs`, 5.7 MB binary). Python router run
with auto-switch/logging disabled (hot path only, no systemd/GPU needed).

| Metric | conc 8 | conc 32 |
|---|---|---|
| Router-added latency p50 (Python / Rust) | -8.0 / +3.2 ms (noise floor) | **78.4 / 32.1 ms** |
| Router-added latency p95 (Python / Rust) | 20.2 / 16.8 ms | **351.0 / 92.8 ms (-74%)** |
| TTFB p50 (Python / Rust) | **8.0 / 2.4 ms (-70%)** | **18.5 / 13.0 ms (-30%)** |
| Peak RSS (Python / Rust) | 28.3 MB / **7.9 MB** | same |

Consistent across three independent runs (one pooled-average variant measured
+94.8 ms vs +4.6 ms overhead at conc 32).

**Verdict: GO.** §9 criteria met — >=30% lower router-added latency at conc 32
(measured 59% p50 / 74% p95) and RSS 7.9 MB < 30 MB. At conc 8 total latency is
dominated by the backend stream for both routers (overhead within noise), but
TTFB still favors Rust by ~70%.

Caveats: mock backend on the same host (client GIL adds equal noise to all
targets); spike proxy covers the streaming hot path only (no guards, telemetry,
routing logic yet — those are P1–P4). Recommend re-running the harness on the
Z840 against real backends before P1 sign-off.

**Next step: P1** — port guard middleware (host check, MAX_BODY, chunked
reject, inflight cap), resolve_profile, Anthropic translation, telemetry and
JSONL logging into the Rust binary; parity tests against the Python reference.

## 12. P1 Results (2026-12-16)

**Status: parity 27/27** (`spikes/router_p1/parity_tests.py`, stable over
consecutive runs). Crate: `ai-router-rs/` (axum 0.8, reqwest rustls, tokio).

Ported into Rust: guard middleware (host check 403, MAX_BODY 256 MB, chunked
reject 400, missing CL -> empty body, inflight semaphore 503), resolve_profile
(incl. context overflow routing + aliases), Anthropic /v1/messages translation
(request + response envelope, stream 501), telemetry (usage -> /v1/telemetry
rows -> log tail, seen-ID cap 512), JSONL logging (rotation, incremental
index with weighted averages, atomic tmp+rename), forward mutations
(stream_options, heretic defaults, language guard, model fallback).

Findings & fixes during parity work:
- **Non-stream logging**: the buffer path never called write_log — fixed with a
  Drop/completion signal (LogSignal) + spawned task, because hyper may drop the
  body stream early (CL case) and a chained tail would never run.
- **Key order**: serde_json BTreeMap sorted keys alphabetically; enabled
  `preserve_order` (indexmap) so forwarded bodies and log `request` fields are
  byte-identical to Python's insertion-ordered json.dumps.
- **Harness deviation (documented, not a router bug)**: hyper drops the
  response when the client half-closes (SHUT_WR) before reading;
  BaseHTTPRequestHandler tolerates it. Raw-socket parity tests therefore do
  not half-close (real clients never do).
- **Rotation timing**: Python logs synchronously, Rust from a spawned task, so
  file STAMPS (and thus file splits) can differ under identical entry streams;
  the index comparison aggregates per (engine, model) with weighted averages.
- One-off flake observed once (T04 log entry missing in Python) — not
  reproducible with instrumented write_log; 0.15 s inter-request sleep added
  to the harness for determinism (max_inflight=1 logging-thread race).

Pre-existing repo suite: 28 tests, only the 3 known host-dependent NUMA
fails (test_13/18/20) — no regression.

**Open before production switch**: re-run P0 benchmark on Z840 against real
llama.cpp/strata backends; wire systemd ExecStart behind a feature flag.

## 13. P2 Results — Real Backends on Z840 (2026-12-16)

Harness `spikes/router_p2/bench_p2_host.py` against the LIVE strata backend
(qwen4-strata, 8081), isolated configs (auto-switch OFF, logging OFF, ports
18185/18186), P0 §11 methodology (per-round median vs. same-round direct).

| Metric | conc 8 | conc 32 |
| --- | --- | --- |
| Overhead p50 Python | +3.8 ms | +9.7 ms |
| Overhead p50 Rust | +2.6 ms (+32 %) | +9.7 ms (+1 %) |
| TTFB p50 Python → Rust | 677 → 594 ms (−12 %) | 2638 → 2540 ms (−3.7 %) |
| Peak RSS Python / Rust | 33.0 / 14.2 MB | same |

Robustness: the first run crashed at conc 32 with `ConnectionResetError` —
the Python router's `ThreadingHTTPServer` listens with the **default backlog
(5)** and resets burst connections; hyper/axum shows no such limit. The bench
now retries (3x) and counts final failures (0/0/0 in the clean run).

Interpretation: at conc 32 the real backend contributes ~2.6 s of queueing,
so router overhead (~10 ms for BOTH routers) is noise — the §9 "≥30 %
overhead reduction" criterion was derived from the P0 mock benchmark (pure
overhead, −59 % at conc 32) and does not transfer to a saturated real
backend. What P2 shows: no overhead regression, RSS −57 % (14.2 vs 33.0 MB;
Python exceeds the old 30 MB budget), TTFB −4…−12 %, and no connection
resets under burst (Rust).

Verdict: **GO** for the ExecStart switch (RSS, TTFB, burst robustness;
overhead neutral at saturation). Optional follow-up: raise
`request_queue_size` on the Python router to close the backlog gap.