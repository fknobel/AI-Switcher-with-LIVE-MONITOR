//! Ideogram hooks (Python reference: scripts/ai-router.py, hook at "/v1/images/generations").
//! Runs the external `ideogram-gen` binary exclusively (single GPU) — Python parity:
//! GEN_QUEUE_TIMEOUT=120 s busy-wait -> 503 + Retry-After: 30; subprocess timeout 660 s;
//! output-dir cleanup (prefix-scoped, 24 h) before each job; /ideogram-out/ file serving.
//! NOTE: /v1/images/edits and the chat-edit hook are P2 and NOT ported yet (501 today).
use crate::config::Config;
use crate::proxy::AppState;
use axum::body::Body;
use axum::http::StatusCode;
use axum::response::Response;
use serde_json::{json, Value};
use std::path::{Path, PathBuf};
use std::sync::Arc;
use std::time::Duration;

const GEN_QUEUE_TIMEOUT_SECS: u64 = 120; // Python GEN_QUEUE_TIMEOUT
const GEN_SUBPROCESS_TIMEOUT_SECS: u64 = 660; // Python subprocess.run(timeout=660)
const CLEANUP_MAX_AGE_SECS: u64 = 86400; // Python cleanup_ideogram_outputs(max_age_sec=86400)

/// ComfyUI output dir: config key > project-root/ComfyUI/output > legacy fallback.
fn comfy_out_dir(cfg: &Config) -> PathBuf {
    let d = &cfg.paths.comfy_output_dir;
    if !d.is_empty() {
        return PathBuf::from(d);
    }
    let base = &cfg.paths.comfyui_dir;
    if !base.is_empty() {
        return Path::new(base).join("ComfyUI").join("output");
    }
    PathBuf::from("/mnt/programme/Local_Ai/ideogram-comfy/ComfyUI/output")
}

/// Absolute path for ideogram-gen: config key > base_dir > /usr/local/bin > PATH fallback.
fn ideogram_bin(cfg: &Config) -> String {
    use std::os::unix::fs::PermissionsExt;
    let base_dir = &cfg.paths.base_dir;
    let cands: [String; 3] = [
        cfg.paths.ideogram_gen.clone(),
        if base_dir.is_empty() { String::new() } else { format!("{}/ideogram-gen", base_dir) },
        "/usr/local/bin/ideogram-gen".to_string(),
    ];
    for cand in cands {
        if cand.is_empty() {
            continue;
        }
        let p = Path::new(&cand);
        if let Ok(md) = std::fs::metadata(p) {
            if md.is_file() && md.permissions().mode() & 0o111 != 0 {
                return cand;
            }
        }
    }
    "ideogram-gen".to_string()
}

/// Remove router-generated images older than 24 h. Prefix-scoped: foreign
/// ComfyUI files untouched. Symlinks and non-files skipped (Python parity).
fn cleanup_outputs(dir: &Path) {
    let now = std::time::SystemTime::now();
    let rd = match std::fs::read_dir(dir) {
        Ok(r) => r,
        Err(_) => return,
    };
    for ent in rd.flatten() {
        let name = ent.file_name().to_string_lossy().to_string();
        if !(name.starts_with("edit_") || name.starts_with("ideogram_api_")) || !name.ends_with(".png") {
            continue;
        }
        let path = ent.path();
        let md = match std::fs::symlink_metadata(&path) {
            Ok(m) => m,
            Err(_) => continue,
        };
        if md.file_type().is_symlink() || !md.is_file() {
            continue;
        }
        if let Ok(m) = md.modified() {
            if let Ok(age) = now.duration_since(m) {
                if age.as_secs() > CLEANUP_MAX_AGE_SECS {
                    let _ = std::fs::remove_file(&path);
                }
            }
        }
    }
}

enum GenErr {
    Busy,
    Fail(String),
}

/// Run ideogram-gen exclusively (Python run_ideogram parity): cleanup first,
/// 120 s queue wait -> Busy, 660 s subprocess cap, LAST_ACTIVITY on completion.
async fn run_ideogram(st: &Arc<AppState>, cmd: Vec<String>) -> Result<(), GenErr> {
    let od = comfy_out_dir(&st.cfg.get());
    let _ = tokio::task::spawn_blocking(move || cleanup_outputs(&od)).await;
    let permit = match tokio::time::timeout(
        Duration::from_secs(GEN_QUEUE_TIMEOUT_SECS),
        st.gen_lock.clone().acquire_owned(),
    )
    .await
    {
        Ok(Ok(p)) => p,
        _ => return Err(GenErr::Busy),
    };
    let res = tokio::time::timeout(
        Duration::from_secs(GEN_SUBPROCESS_TIMEOUT_SECS),
        tokio::process::Command::new(&cmd[0]).args(&cmd[1..]).output(),
    )
    .await;
    drop(permit);
    st.last_activity.store(crate::epoch_ms(), std::sync::atomic::Ordering::Relaxed);
    match res {
        Err(_) => Err(GenErr::Fail("ideogram-gen timed out after 660s".to_string())),
        Ok(Err(e)) => Err(GenErr::Fail(e.to_string())),
        Ok(Ok(o)) if !o.status.success() => Err(GenErr::Fail(format!(
            "ideogram-gen failed ({}): {}",
            o.status,
            String::from_utf8_lossy(&o.stderr).trim()
        ))),
        Ok(Ok(_)) => Ok(()),
    }
}

fn json_bytes(status: StatusCode, extra: &[(&str, String)], data: Vec<u8>) -> Response {
    let mut b = Response::builder()
        .status(status)
        .header("Content-Type", "application/json")
        .header("Connection", "close")
        .header("Content-Length", data.len().to_string());
    for (k, v) in extra {
        b = b.header(*k, v);
    }
    b.body(Body::from(data)).unwrap()
}

fn json_err(status: StatusCode, msg: &str, extra: &[(&str, String)]) -> Response {
    let data = serde_json::to_vec(&json!({"error": {"message": msg}})).unwrap_or_default();
    json_bytes(status, extra, data)
}

/// Standard base64 (no external crate — dependency surface stays minimal).
fn b64_encode(data: &[u8]) -> String {
    const T: &[u8; 64] = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
    let mut out = String::with_capacity((data.len() + 2) / 3 * 4);
    for chunk in data.chunks(3) {
        let b0 = chunk[0] as u32;
        let b1 = *chunk.get(1).unwrap_or(&0) as u32;
        let b2 = *chunk.get(2).unwrap_or(&0) as u32;
        let n = (b0 << 16) | (b1 << 8) | b2;
        out.push(T[(n >> 18) as usize & 63] as char);
        out.push(T[(n >> 12) as usize & 63] as char);
        out.push(if chunk.len() > 1 { T[(n >> 6) as usize & 63] as char } else { '=' });
        out.push(if chunk.len() > 2 { T[n as usize & 63] as char } else { '=' });
    }
    out
}

/// Size parse with Python parity: "WxH" -> clamp >=256, multiple of 16; bad -> 1024x1024.
fn parse_size(size: &str) -> (u32, u32) {
    let low = size.to_lowercase();
    let parts: Vec<&str> = low.split('x').collect();
    if parts.len() == 2 {
        if let (Ok(w), Ok(h)) = (parts[0].trim().parse::<i64>(), parts[1].trim().parse::<i64>()) {
            let clamp = |v: i64| (((v / 16) * 16).max(256)) as u32;
            return (clamp(w), clamp(h));
        }
    }
    (1024, 1024)
}

/// POST /v1/images/generations (Python hook parity, L561-601).
pub async fn handle_generations(st: &Arc<AppState>, body: Option<Vec<u8>>) -> Response {
    let v: Value = match body {
        None => json!({}),
        Some(b) => match serde_json::from_slice::<Value>(&b) {
            Ok(v) => v,
            Err(_) => return json_err(StatusCode::BAD_REQUEST, "invalid JSON body", &[]),
        },
    };
    let cfg = st.cfg.get();
    let prompt = v.get("prompt").and_then(|p| p.as_str()).unwrap_or("").to_string();
    let size = v.get("size").and_then(|p| p.as_str()).unwrap_or("2048x2048").to_string();
    let resp_fmt = v.get("response_format").and_then(|p| p.as_str()).unwrap_or("b64_json").to_string();
    let (w, h) = parse_size(&size);
    let out_name = format!("ideogram_api_{}.png", uuid::Uuid::new_v4().simple());
    // url mode writes into the served output dir (chat-edit parity); b64 mode stays in /tmp.
    let tmp_png = if resp_fmt != "b64_json" {
        comfy_out_dir(&cfg).join(&out_name)
    } else {
        std::env::temp_dir().join(&out_name)
    };
    let cmd = vec![
        ideogram_bin(&cfg),
        prompt,
        "-W".to_string(),
        w.to_string(),
        "-H".to_string(),
        h.to_string(),
        "-o".to_string(),
        tmp_png.to_string_lossy().into_owned(),
        "--idle-timeout".to_string(),
        "300".to_string(),
    ];
    match run_ideogram(st, cmd).await {
        Err(GenErr::Busy) => {
            let _ = std::fs::remove_file(&tmp_png); // no orphan on failure
            return json_err(
                StatusCode::SERVICE_UNAVAILABLE,
                "image generator busy, retry later",
                &[("Retry-After", "30".to_string())],
            );
        }
        Err(GenErr::Fail(m)) => {
            let _ = std::fs::remove_file(&tmp_png);
            return json_err(StatusCode::INTERNAL_SERVER_ERROR, &m, &[]);
        }
        Ok(()) => {}
    }
    let raw = match tokio::fs::read(&tmp_png).await {
        Ok(r) => r,
        Err(e) => {
            let _ = std::fs::remove_file(&tmp_png);
            return json_err(StatusCode::INTERNAL_SERVER_ERROR, &e.to_string(), &[]);
        }
    };
    let item = if resp_fmt == "b64_json" {
        let _ = std::fs::remove_file(&tmp_png);
        json!({"b64_json": b64_encode(&raw)})
    } else {
        json!({"url": format!("http://127.0.0.1:{}/ideogram-out/{}", cfg.ports.router, out_name)})
    };
    let now = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|d| d.as_secs() as i64)
        .unwrap_or(0);
    let data = serde_json::to_vec(&json!({"created": now, "data": [item]})).unwrap_or_default();
    json_bytes(StatusCode::OK, &[], data)
}

/// GET /ideogram-out/<file> serving (Python parity L409-421): basename only,
/// extension whitelist, no symlinks; None -> caller falls through to generic GET.
pub async fn serve_out(st: &Arc<AppState>, path: &str) -> Option<Response> {
    let cfg = st.cfg.get();
    let clean = path.split('?').next().unwrap_or(path);
    let fname = clean.rsplit('/').next().unwrap_or("");
    if fname.is_empty() {
        return None;
    }
    let lower = fname.to_lowercase();
    if !["png", "jpg", "jpeg", "webp", "gif"].iter().any(|e| lower.ends_with(e)) {
        return None;
    }
    let full = comfy_out_dir(&cfg).join(fname);
    let md = std::fs::symlink_metadata(&full).ok()?;
    if md.file_type().is_symlink() || !md.is_file() {
        return None;
    }
    let data = tokio::fs::read(&full).await.ok()?;
    let mut b = Response::builder()
        .status(StatusCode::OK)
        .header("Content-Type", "image/png")
        .header("Content-Length", data.len().to_string());
    b.body(Body::from(data)).ok()
}