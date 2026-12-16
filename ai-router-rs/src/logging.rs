//! JSONL request logging + index maintenance (Python parity: write_log,
//! update_index). Same entry schema, same file naming, same rotation.
use crate::config::Config;
use crate::routing::{active_profile_id, slugify};
use serde_json::{json, Value};
use std::io::Write;
use std::path::{Path, PathBuf};
use std::sync::Mutex;

/// One active log file per (dir, engine, model) triple (Python ACTIVE_LOG).
struct ActiveLog { dir: String, key: String, path: PathBuf }
static ACTIVE_LOG: Mutex<Option<ActiveLog>> = Mutex::new(None);
/// N2: serializes the whole update_index read-modify-write. Without it two
/// concurrent loggers read the same aggregates, both write them back (lost
/// update) and race on the shared ai_logs_index.json.tmp name.
static INDEX_LOCK: Mutex<()> = Mutex::new(());

fn now_ts() -> String {
    // %Y-%m-%d %H:%M:%S — chrono-free, from SystemTime (UTC like Python local? Python
    // uses local time; tests compare structure not wall clock, local is fine via libc-free path).
    use std::time::{SystemTime, UNIX_EPOCH};
    let s = SystemTime::now().duration_since(UNIX_EPOCH).unwrap().as_secs();
    // UTC breakdown (Python uses localtime; parity tests normalize timestamps)
    let days = s / 86400; let secs = s % 86400;
    let (y, m, d) = civil_from_days(days as i64);
    format!("{y:04}-{m:02}-{d:02} {:02}:{:02}:{:02}", secs / 3600, (secs % 3600) / 60, secs % 60)
}

fn stamp_ts() -> String { now_ts().replace(' ', "_").replace(':', "-") }

/// Days-from-epoch -> (year, month, day) — Howard Hinnant's civil_from_days.
fn civil_from_days(z: i64) -> (i64, u32, u32) {
    let z = z + 719468;
    let era = if z >= 0 { z } else { z - 146096 } / 146097;
    let doe = (z - era * 146097) as u64;
    let yoe = (doe - doe / 1460 + doe / 36524 - doe / 146096) / 365;
    let y = yoe as i64 + era * 400;
    let doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
    let mp = (5 * doy + 2) / 153;
    let d = (doy - (153 * mp + 2) / 5 + 1) as u32;
    let m = if mp < 10 { mp + 3 } else { mp - 9 } as u32;
    (if m <= 2 { y + 1 } else { y }, m, d)
}

/// Detect engine/model for the log filename (Python detect_engine_model parity):
/// active profile ID, else basename(model) with every '.gguf' stripped.
pub async fn detect_engine_model(cfg: &Config, target_port: u16, body: Option<&Value>) -> (String, String) {
    let engine = if target_port == cfg.ports.strata { "strata" } else { "llamacpp" };
    let mut model = active_profile_id(cfg).await.unwrap_or_default();
    if model.is_empty() {
        model = body.and_then(|b| b.get("model")).and_then(|v| v.as_str()).unwrap_or("").to_string();
        model = model.rsplit('/').next().unwrap_or("").replace(".gguf", "");
    }
    if model.is_empty() { model = if engine == "strata" { "qwen4-35xl".into() } else { "model".into() }; }
    (engine.to_string(), slugify(&model))
}

/// Append one JSONL line and refresh the index (Python write_log parity).
pub async fn write_log(cfg: &Config, target_port: u16, method: &str, path: &str, req_body: Option<&[u8]>,
                       status: u16, resp_body: Option<&[u8]>, duration: f64, tele_since: i64,
                       tele: Option<Value>) {
    let dir = PathBuf::from(&cfg.logging.log_dir);
    if dir.as_os_str().is_empty() { return; }
    let _ = std::fs::create_dir_all(&dir);
    let max_bytes = cfg.logging.max_file_mb.saturating_mul(1024 * 1024).max(1024 * 1024);

    let (engine, model) = detect_engine_model(cfg, target_port, req_body.and_then(|b| serde_json::from_slice::<Value>(b).ok()).as_ref()).await;
    let key = format!("{engine}_{model}");

    // Select (and rotate) the active file.
    let mut active = ACTIVE_LOG.lock().unwrap();
    let mut cur_path = match active.as_ref() {
        Some(a) if a.dir == dir.to_string_lossy() && a.key == key => a.path.clone(),
        _ => {
            let fname = format!("ai_log_{}_{}.jsonl", stamp_ts(), slugify(&key));
            let p = dir.join(&fname);
            *active = Some(ActiveLog { dir: dir.to_string_lossy().to_string(), key: key.clone(), path: p.clone() });
            p
        }
    };
    let size = std::fs::metadata(&cur_path).map(|m| m.len()).unwrap_or(0);
    let missing = !cur_path.exists();
    if missing || size >= max_bytes {
        cur_path = dir.join(format!("ai_log_{}_{}.jsonl", stamp_ts(), slugify(&key)));
        active.as_mut().unwrap().path = cur_path.clone();
    }

    let mut entry = json!({
        "timestamp": now_ts(),
        "engine": engine, "model": model,
        "method": method, "path": path, "status": status,
        "duration_sec": (duration * 1000.0).round() / 1000.0,
        "telemetry": tele,
        // Python decodes with errors=replace -> lossy UTF-8 is the parity match.
        "request": req_body.map(|b| Value::String(String::from_utf8_lossy(b).to_string())),
        "response": resp_body.map(|b| Value::String(String::from_utf8_lossy(b).to_string())),
    });
    if let Ok(mut f) = std::fs::OpenOptions::new().create(true).append(true).open(&cur_path) {
        let mut line = serde_json::to_string(&entry).unwrap_or_default();
        line.push('\n');
        let _ = f.write_all(line.as_bytes());
    }
    drop(active);
    update_index(&dir, cur_path.file_name().unwrap().to_string_lossy().as_ref(), &cur_path,
                 &engine, &model, &entry["timestamp"].as_str().unwrap_or("").to_string(), tele.as_ref());
}

/// Incremental aggregate update of ai_logs_index.json — exact Python update_index parity:
/// per-file record with tokens, tg/pp min/max, token-weighted averages, atomic tmp+rename.
fn update_index(dir: &Path, filename: &str, log_path: &Path, engine: &str, model: &str, ts: &str, tele: Option<&Value>) {
    let _idx_guard = INDEX_LOCK.lock().unwrap(); // N2: no lost aggregates under concurrency
    let idx_path = dir.join("ai_logs_index.json");
    let mut idx: Value = std::fs::read_to_string(&idx_path).ok()
        .and_then(|s| serde_json::from_str(&s).ok())
        .unwrap_or_else(|| json!({"version": "1.0", "files": {}}));
    if !idx["files"].is_object() { idx["files"] = json!({}); }
    let r1 = |v: f64| (v * 10.0).round() / 10.0;
    let r2 = |v: f64| (v * 100.0).round() / 100.0;
    let mut rec = idx["files"].get(filename).cloned().unwrap_or_else(|| json!({
        "file": filename, "engine": engine, "model": model, "created_at": ts, "updated_at": ts,
        "size_bytes": 0, "requests": 0,
        "tokens": {"in_total": 0, "in_new": 0, "in_cached": 0, "out_total": 0},
        "tg_tok_s": {"min": null, "avg": null, "max": null}, "pp_tok_s": {"min": null, "avg": null, "max": null},
        "_tg_ms": 0.0, "_pp_ms": 0.0}));
    rec["updated_at"] = json!(ts);
    rec["requests"] = json!(rec["requests"].as_i64().unwrap_or(0) + 1);
    rec["size_bytes"] = json!(std::fs::metadata(log_path).map(|m| m.len()).unwrap_or(0));
    if let Some(t) = tele {
        let num = |k: &str| t.get(k).and_then(|x| x.as_i64()).unwrap_or(0);
        let flt = |k: &str| t.get(k).and_then(|x| x.as_f64()).unwrap_or(0.0);
        let in_new = rec["tokens"]["in_new"].as_i64().unwrap_or(0) + num("in_new");
        let in_cached = rec["tokens"]["in_cached"].as_i64().unwrap_or(0) + num("in_cached");
        let out_total = rec["tokens"]["out_total"].as_i64().unwrap_or(0) + num("out_tok");
        rec["tokens"] = json!({"in_total": in_new + in_cached, "in_new": in_new, "in_cached": in_cached, "out_total": out_total});
        let tg_ms = r1(rec["_tg_ms"].as_f64().unwrap_or(0.0) + flt("tg_ms"));
        let pp_ms = r1(rec["_pp_ms"].as_f64().unwrap_or(0.0) + flt("pp_ms"));
        rec["_tg_ms"] = json!(tg_ms); rec["_pp_ms"] = json!(pp_ms);
        for k in ["tg_tok_s", "pp_tok_s"] {
            let v = flt(k);
            if v > 0.0 {
                let mut sub = rec[k].as_object_mut().unwrap();
                let mn = sub["min"].as_f64().map(|m| m.min(v)).unwrap_or(v);
                let mx = sub["max"].as_f64().map(|m| m.max(v)).unwrap_or(v);
                sub["min"] = json!(r2(mn)); sub["max"] = json!(r2(mx));
            }
        }
        if tg_ms > 0.0 { rec["tg_tok_s"]["avg"] = json!(r2(out_total as f64 / (tg_ms / 1000.0))); }
        if pp_ms > 0.0 && in_new > 0 { rec["pp_tok_s"]["avg"] = json!(r2(in_new as f64 / (pp_ms / 1000.0))); }
    }
    idx["files"].as_object_mut().unwrap().insert(filename.to_string(), rec);
    idx["updated_at"] = json!(ts);
    let tmp = dir.join("ai_logs_index.json.tmp");
    if let Ok(data) = serde_json::to_string_pretty(&idx) {
        if std::fs::write(&tmp, data).is_ok() {
            let _ = std::fs::rename(&tmp, &idx_path);
        }
    }
}