# v2.0.0 — Rust Router Production Cutover

Rust-Router übernimmt Port 8085 (ai-router.service): Parität 27/27 gegen den Python-Referenz-Router, P0/P2-Benchmarks mit GO, Deploy- und Rollback-Pfad auf dem Z840 verifiziert.

- **Rust router (`ai-router-rs/`):** hot path of `ai-router.py` ported to Rust (axum/hyper/tokio, reqwest+rustls) — guard middleware (host check 403, MAX_BODY 256 MB, chunked reject 400, inflight cap 503), `resolve_profile` incl. context-overflow routing and aliases, Anthropic `/v1/messages` translation, ID-correlated telemetry (usage → `/v1/telemetry` rows → log tail), JSONL logging with rotation and incremental index.
- **Parity (P1):** 27/27 checks against the Python reference (`spikes/router_p1/`) — status codes, forwarded body bytes, SSE relay, telemetry extraction, log entries and index aggregates; JSON key order matches Python's `json.dumps` (serde_json `preserve_order`).
- **Benchmarks (P0/P2):** mock proxy −59 % overhead p50 at conc 32, RSS 7.9 MB (§11). Live Strata backend: TTFB −12 %/−3.7 %, peak RSS 14.2 vs 33.0 MB, no connection resets under burst (§13).
- **Deploy/rollback:** `scripts/deploy_rust_router.sh {build|deploy|verify|rollback|status}` — unit backup, smoke tests, automatic rollback, ExecStart verification.
- **Docs:** `docs/RUST_PORT_FEASIBILITY.md` §11–§13.