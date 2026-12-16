//! Auto-switch control plane (Python parity: ensure_requested_model(),
//! ensure_embedding_worker(), notify_desktop() in ai-router.py 33ee74ef).
//! WebUI model selection relies on the router starting the right backend via
//! `ai-switch <profile> --no-ide-sync` — without this the Rust router 503s on
//! every model whose service is not already running.
use crate::proxy::{self, AppState};
use crate::routing;
use crate::config::Config;
use serde_json::{json, Value};
use std::sync::atomic::Ordering;
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

/// Monotonic seconds since first call (Python time.monotonic stand-in for cooldowns).
fn mono_f64() -> f64 {
    static START: std::sync::OnceLock<Instant> = std::sync::OnceLock::new();
    START.get_or_init(Instant::now).elapsed().as_secs_f64()
}

fn ai_switch_bin(cfg: &Config) -> String {
    if cfg.paths.base_dir.is_empty() { "ai-switch".to_string() } else { format!("{}/ai-switch", cfg.paths.base_dir) }
}

/// Desktop notification, best effort (Python notify_desktop: notify-send, non-blocking).
fn notify_desktop(cfg: &Config, title: &str, msg: &str) {
    if !cfg.automation.notify_on_switch { return; }
    let _ = tokio::process::Command::new("notify-send")
        .args(["-a", "AI-Router", "-i", "dialog-information", title, msg])
        .stdin(std::process::Stdio::null())
        .stdout(std::process::Stdio::null())
        .stderr(std::process::Stdio::null())
        .spawn();
}

fn record_recovery(st: &AppState, id: &str) {
    if let Ok(mut m) = st.last_recovery.lock() { m.insert(id.to_string(), mono_f64()); }
}

/// Ensure the requested model's backend is running; switch via ai-switch if needed.
/// Returns (ok, error_message, possibly-rewritten body). Python L607-665 parity:
/// - gate: body present && automation.auto_switch_on_request (default true)
/// - comfyui-engine profiles are rejected (C1: image engines cannot serve chat)
/// - force_restart: is_up re-check, per-profile recovery cooldown, LAST_RECOVERY
///   recorded even when the attempt fails (cooldown counts from the END)
/// - sticky guard for auto/auto-code while another chat is busy (ACTIVE > 1)
/// - payload model rewritten to the concrete profile id (auto aliases / auto_reason)
/// - ai-switch timeout = switch_timeout_sec + 120; then poll is_up(port) until
///   switch_timeout_sec (0.5 s cadence)
pub async fn ensure_requested_model(
    st: &Arc<AppState>,
    body: Option<Vec<u8>>,
    force_restart: bool,
    reason: &str,
) -> (bool, String, Option<Vec<u8>>) {
    let passthrough = || (true, String::new(), body.clone());
    let cfg = st.cfg.get();
    let Some(raw) = body.clone() else { return passthrough() };
    if raw.is_empty() || !cfg.automation.auto_switch_on_request { return passthrough() }
    let Ok(mut payload) = serde_json::from_slice::<Value>(&raw) else { return passthrough() };
    let req_model = payload.get("model").and_then(|m| m.as_str()).unwrap_or("").to_string();
    let (mut target, mut auto_reason) = routing::resolve_profile(&cfg, &req_model, Some(&payload));
    if target.is_none() && force_restart {
        if let Some(aid) = routing::active_profile_id(&cfg).await {
            target = routing::resolve_profile(&cfg, &aid, None).0;
        }
    }
    let mut prof = match target { Some(p) => p, None => return passthrough() };
    if prof.engine.to_lowercase() == "comfyui" {
        return (false,
            format!("UNSUPPORTED-ENGINE: '{}' is an image-engine profile — use /v1/images or switch back", prof.id),
            body);
    }
    let eff_reason = if reason.is_empty() { auto_reason.clone() } else { reason.to_string() };

    let _guard = st.switch_lock.lock().await;
    // Recovery cooldown: a crash-looping backend must not be force-restarted by
    // every client retry; at most one recovery per profile per window.
    if force_restart {
        // A concurrent recovery may have finished while we waited for the lock.
        if proxy::is_up(&st.client, routing::backend_port(&cfg, &prof)).await { return (true, String::new(), body) }
        let cooldown = cfg.automation.recovery_cooldown_sec as f64;
        let last = st.last_recovery.lock().ok().and_then(|m| m.get(&prof.id).copied());
        if let Some(l) = last {
            if mono_f64() - l < cooldown {
                return (false, format!("Recovery cooldown active for {}", prof.id), body);
            }
        }
        record_recovery(st, &prof.id);
    }
    // Sticky guard: inside the switch lock, this request already counted (ACTIVE > 1
    // means another chat is busy) — follow the running profile instead of thrashing.
    let rq = req_model.trim().to_lowercase();
    if (rq == "auto" || rq == "auto-code") && !force_restart && st.active.load(Ordering::Relaxed) > 1 {
        if let Some(aid) = routing::active_profile_id(&cfg).await {
            if let Some(ap) = cfg.profiles.iter().find(|p| p.id.to_lowercase() == aid.to_lowercase()) {
                if ap.id != prof.id {
                    prof = ap.clone();
                    auto_reason = "Sticky: laufendem Chat folgen (Modell bleibt)".to_string();
                }
            }
        }
    }
    // Auto aliases (or any routing reason) rewrite the payload model to the concrete id.
    let mut out_body = body.clone();
    if rq == "auto" || rq == "auto-code" || !auto_reason.is_empty() {
        payload["model"] = json!(prof.id);
        out_body = Some(routing::py_dumps(&payload).into_bytes());
    }
    if !force_restart && routing::active_profile_id(&cfg).await.as_deref() == Some(prof.id.as_str()) {
        return (true, String::new(), out_body);
    }
    let label = if prof.label.is_empty() { prof.id.clone() } else { prof.label.clone() };
    let full = if eff_reason.is_empty() { label } else { format!("{label} ({eff_reason})") };
    notify_desktop(&cfg, "AI-Router Auto-Switch", &format!("Lade {full}..."));

    let sw_timeout = cfg.automation.switch_timeout_sec.max(1);
    let bin = ai_switch_bin(&cfg);
    let res = tokio::time::timeout(
        Duration::from_secs(sw_timeout + 120),
        tokio::process::Command::new(&bin).args([prof.id.as_str(), "--no-ide-sync"]).output(),
    ).await;
    let out = match res { Ok(Ok(o)) => Some(o), _ => None };
    let Some(o) = out else {
        if force_restart { record_recovery(st, &prof.id); }
        return (false, "ai-switch timed out".to_string(), out_body);
    };
    if !o.status.success() {
        if force_restart { record_recovery(st, &prof.id); }
        let mut s = String::from_utf8_lossy(&o.stdout).to_string();
        s.push_str(&String::from_utf8_lossy(&o.stderr));
        let s = s.trim().to_string();
        return (false, if s.is_empty() { "Auto-switch failed".to_string() } else { s }, out_body);
    }
    let port = routing::backend_port(&cfg, &prof);
    let deadline = Instant::now() + Duration::from_secs(sw_timeout);
    while Instant::now() < deadline {
        if proxy::is_up(&st.client, port).await { return (true, String::new(), out_body) }
        tokio::time::sleep(Duration::from_millis(500)).await;
    }
    if force_restart { record_recovery(st, &prof.id); }
    (false, format!("Timeout waiting for {} on port {port}", prof.id), out_body)
}

/// Ensure the background embedding worker is running (Python L667-685 parity):
/// enabled-gate, TCP/HTTP up-check, ai-switch embed-on (60 s), 15 s poll (0.3 s).
pub async fn ensure_embedding_worker(st: &Arc<AppState>) -> (bool, String) {
    let cfg = st.cfg.get();
    if !cfg.embeddings.enabled { return (false, "Embeddings disabled in config.json".to_string()) }
    let port = cfg.ports.embedding;
    if proxy::is_up(&st.client, port).await { return (true, String::new()) }
    if !cfg.embeddings.auto_start { return (false, "Embedding worker offline and auto_start disabled".to_string()) }
    let _guard = st.switch_lock.lock().await;
    if proxy::is_up(&st.client, port).await { return (true, String::new()) }
    let res = tokio::time::timeout(
        Duration::from_secs(60),
        tokio::process::Command::new(ai_switch_bin(&cfg)).args(["embed-on", "--no-ide-sync"]).output(),
    ).await;
    match res {
        Ok(Ok(o)) if o.status.success() => {}
        Ok(Ok(o)) => {
            let mut s = String::from_utf8_lossy(&o.stdout).to_string();
            s.push_str(&String::from_utf8_lossy(&o.stderr));
            let s = s.trim().to_string();
            return (false, if s.is_empty() { "Failed to start embedding worker".to_string() } else { s });
        }
        // Python parity: spawn/exec errors (e.g. ai-switch missing -> FileNotFoundError)
        // escape ensure_embedding_worker BEFORE the poll loop and the caller forwards
        // anyway (200 + log entry) — skip polling, continue immediately.
        Ok(Err(_)) => return (true, String::new()),
        Err(_) => return (false, "ai-switch embed-on timed out (60 s)".to_string()),
    }
    let deadline = Instant::now() + Duration::from_secs(15);
    while Instant::now() < deadline {
        if proxy::is_up(&st.client, port).await { return (true, String::new()) }
        tokio::time::sleep(Duration::from_millis(300)).await;
    }
    (false, format!("Timeout waiting for embedding worker on port {port}"))
}

/// Build the C1/switch 503/400 error response (Python L789-795 parity):
/// UNSUPPORTED-ENGINE -> 400 unsupported_engine (prefix stripped), else 503 vram_or_switch_error.
pub fn switch_error_response(err: &str) -> axum::response::Response {
    let unsupported = err.starts_with("UNSUPPORTED-ENGINE:");
    let msg = if unsupported { err.splitn(2, ": ").nth(1).unwrap_or(err) } else { err };
    let code = if unsupported { axum::http::StatusCode::BAD_REQUEST } else { axum::http::StatusCode::SERVICE_UNAVAILABLE };
    let typ = if unsupported { "unsupported_engine" } else { "vram_or_switch_error" };
    let data = serde_json::to_vec(&json!({"error": {"message": msg, "type": typ}})).unwrap_or_default();
    axum::response::Response::builder()
        .status(code)
        .header("Content-Type", "application/json")
        .header("Connection", "close")
        .header("Content-Length", data.len().to_string())
        .body(axum::body::Body::from(data))
        .unwrap()
}