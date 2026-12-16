//! Telemetry extraction (Python parity: extract_telemetry and friends).
//! Strata: usage from response -> ID-correlated /v1/telemetry rows -> log tail.
//! llama.cpp: last 'timings'/'usage' line in the (streamed) response.
use crate::config::Config;
use regex::Regex;
use serde_json::{json, Value};
use std::collections::{HashMap, VecDeque};
use std::sync::{Mutex, OnceLock};

pub fn re_strata() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        Regex::new(r"prompt (\d+) tokens = (\d+) reused \+ (\d+) read in (\d+) ms \((\d+(?:\.\d+)?) tok/s\),\s*(\d+) generated in (\d+) ms \((\d+(?:\.\d+)?) tok/s\)").unwrap()
    })
}

/// Bounded, insertion-ordered set of already-attributed Strata telemetry row IDs
/// (Python TELEM_SEEN: dict capped at 512, oldest popped first).
struct SeenSet {
    ids: VecDeque<String>,
    map: HashMap<String, bool>,
}

impl SeenSet {
    fn new() -> Self { Self { ids: VecDeque::new(), map: HashMap::new() } }
    fn insert_unseen(&mut self, rid: &str) -> bool {
        if self.map.contains_key(rid) { return false; }
        self.map.insert(rid.to_string(), true);
        self.ids.push_back(rid.to_string());
        while self.ids.len() > 512 {
            if let Some(old) = self.ids.pop_front() { self.map.remove(&old); }
        }
        true
    }
}

static TELEM_SEEN: OnceLock<Mutex<SeenSet>> = OnceLock::new();

fn seen() -> &'static Mutex<SeenSet> { TELEM_SEEN.get_or_init(|| Mutex::new(SeenSet::new())) }

/// Pull per-request rows from Strata's read-only /v1/telemetry contract:
/// finished rows only (elapsed > 0), unseen IDs, last 8 (Python fetch_strata_telemetry).
async fn fetch_strata_telemetry(client: &reqwest::Client, cfg: &Config) -> Option<Vec<Value>> {
    let url = format!("http://localhost:{}/v1/telemetry", cfg.ports.strata);
    let resp = client.get(&url).timeout(std::time::Duration::from_millis(500)).send().await.ok()?;
    let v: Value = resp.json().await.ok()?;
    let rows: Vec<Value> = v.get("recent").and_then(|r| r.as_array()).cloned().unwrap_or_default()
        .into_iter().rev().take(8).rev().collect();
    let fresh: Vec<Value> = rows.into_iter()
        .filter(|r| {
            let el = r.get("elapsed_s").or_else(|| r.get("duration_s"))
                .and_then(|x| x.as_f64()).unwrap_or(0.0);
            el > 0.0
        })
        .filter(|r| {
            let rid = r.get("id").and_then(|x| x.as_str()).unwrap_or("").to_string();
            !rid.is_empty() && seen().lock().unwrap().insert_unseen(&rid)
        })
        .collect();
    Some(fresh)
}

/// Usage block from a streaming or plain response (Python _usage_from_response).
fn usage_from_response(resp: &[u8]) -> Option<Value> {
    let text = String::from_utf8_lossy(resp);
    for line in text.lines().rev() {
        let s = line.strip_prefix("data: ").map(|s| s.trim()).unwrap_or_else(|| line.trim());
        if !s.starts_with('{') { continue; }
        let v: Value = serde_json::from_str(s).ok()?;
        if let Some(u) = v.get("usage").filter(|u| u.is_object() && u.get("prompt_tokens").is_some()) {
            let pt = u.get("prompt_tokens").and_then(|v| v.as_i64()).unwrap_or(0);
            let cached = u.pointer("/prompt_tokens_details/cached_tokens").and_then(|v| v.as_i64()).unwrap_or(0);
            return Some(json!({
                "in_cached": cached.min(pt),
                "in_new": (pt - cached).max(0),
                "out_tok": u.get("completion_tokens").and_then(|v| v.as_i64()).unwrap_or(0),
            }));
        }
    }
    None
}

/// End-of-file offset captured before a request as attribution mark (Python strata_log_pos).
pub fn strata_log_pos(cfg: &Config) -> i64 {
    std::fs::metadata(&cfg.paths.strata_log).map(|m| m.len() as i64).unwrap_or(0)
}

/// Newest finished 'prompt/generated' row in the Strata log tail (pp-speed source).
fn strata_log_tele(cfg: &Config, since: i64) -> Option<Value> {
    use std::io::{Read, Seek, SeekFrom};
    let mut f = std::fs::File::open(&cfg.paths.strata_log).ok()?;
    let end = f.seek(SeekFrom::End(0)).ok()? as i64;
    let base = end.saturating_sub(16384);
    let start = if since > base { since.min(end).max(0) } else { base };
    f.seek(SeekFrom::Start(start as u64)).ok()?;
    let mut buf = Vec::new();
    f.read_to_end(&mut buf).ok()?;
    let text = String::from_utf8_lossy(&buf);
    for line in text.lines().rev() {
        if line.contains("generated in") {
            if let Some(caps) = re_strata().captures(line) {
                // groups: prompt_tok, reused, read, pp_ms, pp_tok_s, gen_tok, tg_ms, tg_tok_s
                let g = |i: usize| -> f64 { caps.get(i + 1).map(|m| m.as_str().parse().unwrap_or(0.0)).unwrap_or(0.0) };
                return Some(json!({
                    "tg_tok_s": g(7), "pp_tok_s": g(4), "in_cached": g(1) as i64, "in_new": g(2) as i64,
                    "out_tok": g(5) as i64, "tg_ms": g(6), "pp_ms": g(3),
                }));
            }
        }
    }
    None
}

/// Last 'timings'/'usage' line of an SSE/JSON response (llama.cpp path).
fn llama_usage(resp: &[u8]) -> Option<Value> {
    let text = String::from_utf8_lossy(resp);
    for line in text.lines().rev() {
        let s = line.strip_prefix("data: ").map(|s| s.trim()).unwrap_or_else(|| line.trim());
        if !s.starts_with('{') { continue; }
        let v: Value = serde_json::from_str(s).ok()?;
        if let Some(tm) = v.get("timings").filter(|t| t.is_object()).filter(|t| t.get("predicted_per_second").is_some()) {
            let f = |k: &str| tm.get(k).and_then(|x| x.as_f64()).unwrap_or(0.0);
            let i = |k: &str| tm.get(k).and_then(|x| x.as_i64()).unwrap_or(0);
            return Some(json!({
                "tg_tok_s": (f("predicted_per_second") * 100.0).round() / 100.0,
                "pp_tok_s": (f("prompt_per_second") * 100.0).round() / 100.0,
                "in_cached": i("cache_n"), "in_new": i("prompt_n"), "out_tok": i("predicted_n"),
                "tg_ms": (f("predicted_ms") * 10.0).round() / 10.0, "pp_ms": (f("prompt_ms") * 10.0).round() / 10.0,
            }));
        }
        if let Some(u) = v.get("usage").filter(|u| u.is_object()) {
            let i = |k: &str| u.get(k).and_then(|x| x.as_i64()).unwrap_or(0);
            return Some(json!({
                "tg_tok_s": 0.0, "pp_tok_s": 0.0, "in_cached": 0,
                "in_new": i("prompt_tokens"), "out_tok": i("completion_tokens"), "tg_ms": 0.0, "pp_ms": 0.0,
            }));
        }
    }
    None
}

/// Full telemetry extraction for the JSONL log entry (status 200 only).
/// Order (Python parity): usage from response -> telemetry row -> log tail.
pub async fn extract_telemetry(client: &reqwest::Client, cfg: &Config, target_port: u16, resp: Option<&[u8]>, since: i64, duration_s: f64) -> Option<Value> {
    let round2 = |v: f64| (v * 100.0).round() / 100.0;
    let round1 = |v: f64| (v * 10.0).round() / 10.0;
    if target_port == cfg.ports.strata {
        // 1) usage from this response (exact, race-free, incl. cached_tokens);
        // 2) finished /v1/telemetry row (ID-correlated, adds true tok_s); 3) log tail.
        let u = resp.and_then(usage_from_response);
        let mut row: Option<Value> = None;
        if u.is_none() {
            if let Some(fresh) = fetch_strata_telemetry(client, cfg).await {
                row = fresh.last().cloned();
            }
        }
        if u.is_some() || row.is_some() {
            let lg = strata_log_tele(cfg, since).unwrap_or(json!({}));
            let lg_pp = lg.get("pp_tok_s").and_then(|v| v.as_f64()).unwrap_or(0.0);
            let lg_pp_ms = lg.get("pp_ms").and_then(|v| v.as_f64()).unwrap_or(0.0);
            if let Some(r) = row {
                let pt = r.get("prompt_tokens").and_then(|v| v.as_i64()).unwrap_or(0);
                let pr = r.get("prompt_read").and_then(|v| v.as_i64()).unwrap_or(0);
                let el = r.get("elapsed_s").and_then(|v| v.as_f64()).unwrap_or(0.0);
                return Some(json!({
                    "tg_tok_s": round2(r.get("tok_s").and_then(|v| v.as_f64()).unwrap_or(0.0)),
                    "pp_tok_s": lg_pp,
                    "in_cached": pr.min(pt), "in_new": (pt - pr).max(0),
                    "out_tok": r.get("generated").and_then(|v| v.as_i64()).unwrap_or(0),
                    "tg_ms": round1(el * 1000.0), "pp_ms": lg_pp_ms,
                }));
            }
            let u = u.unwrap();
            let out = u["out_tok"].as_f64().unwrap_or(0.0);
            let tg = if out > 0.0 && duration_s > 0.0 { round2(out / duration_s) } else { 0.0 };
            return Some(json!({
                "tg_tok_s": tg, "pp_tok_s": lg_pp,
                "in_cached": u["in_cached"], "in_new": u["in_new"], "out_tok": u["out_tok"],
                "tg_ms": round1(duration_s * 1000.0), "pp_ms": lg_pp_ms,
            }));
        }
        return strata_log_tele(cfg, since);
    }
    resp.and_then(llama_usage)
}