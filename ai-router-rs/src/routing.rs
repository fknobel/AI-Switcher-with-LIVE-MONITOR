//! Profile resolution, token estimation, and Python-compatible JSON dumps.
//! Parity targets: resolve_profile(), estimate_prompt_tokens(), slugify(),
//! backend_port(), get_active_profile_id() in ai-router.py.
use crate::config::{Config, Profile};
use regex::Regex;
use serde_json::Value;
use std::sync::OnceLock;

/// Serialize a Value the way Python's json.dumps(v, ensure_ascii=False) does:
/// default separators (", ", ": "), raw non-ASCII, same escaping. Used for
/// token-length parity (estimate_prompt_tokens) and body re-serialization.
pub fn py_dumps(v: &Value) -> String {
    let mut s = String::new();
    py_write(v, &mut s);
    s
}

fn py_write(v: &Value, out: &mut String) {
    match v {
        Value::Null => out.push_str("null"),
        Value::Bool(true) => out.push_str("true"),
        Value::Bool(false) => out.push_str("false"),
        Value::Number(n) => out.push_str(&n.to_string()),
        Value::String(s) => write_py_string(s, out),
        Value::Array(a) => {
            out.push('[');
            for (i, x) in a.iter().enumerate() {
                if i > 0 { out.push_str(", "); }
                py_write(x, out);
            }
            out.push(']');
        }
        Value::Object(m) => {
            out.push('{');
            for (i, (k, x)) in m.iter().enumerate() {
                if i > 0 { out.push_str(", "); }
                write_py_string(k, out);
                out.push_str(": ");
                py_write(x, out);
            }
            out.push('}');
        }
    }
}

fn write_py_string(s: &str, out: &mut String) {
    out.push('"');
    for c in s.chars() {
        match c {
            '"' => out.push_str("\\\""),
            '\\' => out.push_str("\\\\"),
            '\n' => out.push_str("\\n"),
            '\r' => out.push_str("\\r"),
            '\t' => out.push_str("\\t"),
            c if (c as u32) < 0x20 => out.push_str(&format!("\\u{:04x}", c as u32)),
            c => out.push(c),
        }
    }
    out.push('"');
}

/// Python len() counts characters, not bytes (ensure_ascii=False keeps raw UTF-8).
pub fn py_len(s: &str) -> usize { s.chars().count() }

pub fn slugify(txt: &str) -> String {
    static RE: OnceLock<Regex> = OnceLock::new();
    let re = RE.get_or_init(|| Regex::new(r"[^a-zA-Z0-9._-]+").unwrap());
    let cleaned = re.replace_all(txt.trim(), "-").trim_matches('-').to_lowercase();
    let head: String = cleaned.chars().take(48).collect();
    if head.is_empty() { "unknown".to_string() } else { head }
}

/// Backend port for a profile; any 'strata*' engine shares the Strata port.
pub fn backend_port(cfg: &Config, profile: &Profile) -> u16 {
    if profile.port > 0 { profile.port }
    else if profile.engine.to_lowercase().starts_with("strata") { cfg.ports.strata } else { cfg.ports.llamacpp }
}

/// ~3.5 chars per token over the serialized messages + tools (Python parity).
pub fn estimate_prompt_tokens(payload: &Value) -> i64 {
    let msgs = payload.get("messages").cloned().unwrap_or(Value::Array(vec![]));
    let tools = payload.get("tools").cloned().unwrap_or(Value::Array(vec![]));
    let raw_len = py_len(&py_dumps(&msgs)) + py_len(&py_dumps(&tools));
    (raw_len as f64 / 3.5) as i64
}

/// Resolve requested model string/alias to a concrete profile (Python parity):
/// 1. virtual 'auto'/'auto-code' smart task routing
/// 2. direct id/label/desc/alias lookup (case-insensitive)
/// 3. proactive context-overflow routing with response budget
pub fn resolve_profile(cfg: &Config, model_name: &str, payload: Option<&Value>) -> (Option<Profile>, String) {
    if model_name.is_empty() { return (None, String::new()); }
    let q = model_name.trim().to_lowercase();
    let auto = &cfg.automation;
    let by_id: Vec<(String, &Profile)> = cfg.profiles.iter().map(|p| (p.id.to_lowercase(), p)).collect();
    let mut target: Option<Profile> = None;
    let mut reason = String::new();

    // 0. Virtual 'active' / 'current' alias: follow whatever model AI-Switcher currently has loaded.
    if q == "active" || q == "current" {
        let mut active_id: Option<String> = None;
        for p in cfg.profiles.iter().filter(|p| p.engine == "seppia" && p.port > 0) {
            if tcp_up(p.port, 50) { active_id = Some(p.id.clone()); break; }
        }
        if active_id.is_none() {
            let p_strata = cfg.ports.strata;
            let p_llama = cfg.ports.llamacpp;
            if tcp_up(p_strata, 50) {
                if let Ok(o) = std::process::Command::new("systemctl").args(["is-active", cfg.services.0.get("strata_heretic").map(|s| s.as_str()).unwrap_or("heretic-strata")]).output() {
                    if String::from_utf8_lossy(&o.stdout).trim() == "active" { active_id = Some("heretic-v3-strata".to_string()); }
                }
                if active_id.is_none() { active_id = Some("qwen4-strata".to_string()); }
            } else if tcp_up(p_llama, 50) {
                if let Ok(o) = std::process::Command::new("systemctl").args(["show", "-p", "Description", "--value", cfg.services.0.get("llamacpp").map(|s| s.as_str()).unwrap_or("qwen4")]).output() {
                    let desc = String::from_utf8_lossy(&o.stdout).trim().to_string();
                    for p in &cfg.profiles {
                        if matches!(p.engine.as_str(), "llamacpp" | "llamampere" | "glimmerturbo") && ((!p.desc.is_empty() && desc.contains(&p.desc)) || desc.to_lowercase().contains(&p.id.to_lowercase())) {
                            active_id = Some(p.id.clone());
                            break;
                        }
                    }
                }
            }
        }
        let chosen_id = active_id.unwrap_or_else(|| auto.fallback_profile.clone());
        target = by_id.iter().find(|(id, _)| *id == chosen_id.to_lowercase()).map(|(_, p)| (*p).clone());
        reason = "Follow active AI-Switcher model".to_string();
    }

    // 1. Virtual smart-routing aliases: depth from explicit task keywords only.
    if (q == "auto" || q == "auto-code") && auto.smart_task_routing {
        let mut last_txt = String::new();
        if let Some(msgs) = payload.and_then(|p| p.get("messages")).and_then(|m| m.as_array()) {
            for m in msgs.iter().rev() {
                if m.get("role").and_then(|r| r.as_str()) == Some("user") {
                    let c = m.get("content").and_then(|c| c.as_str()).unwrap_or("");
                    last_txt = c.chars().take(1000).collect::<String>().to_lowercase();
                    break;
                }
            }
        }
        static PLAN_RE: OnceLock<Regex> = OnceLock::new();
        let plan_re = PLAN_RE.get_or_init(|| Regex::new(r"\bplan(s|ned|ning)?\b").unwrap());
        let keywords = ["architect", "refactor", "debug", "analyze", "step by step"];
        let is_deep = keywords.iter().any(|k| last_txt.contains(k)) || plan_re.is_match(&last_txt);
        let chosen = if is_deep { &auto.deep_profile } else { &auto.fast_profile };
        target = by_id.iter().find(|(id, _)| *id == chosen.to_lowercase()).map(|(_, p)| (*p).clone());
        reason = format!("Smart-Route ({})", if is_deep { "deep" } else { "fast" });
    }

    // 2. Direct profile ID, label, description, or alias lookup.
    if target.is_none() {
        target = cfg.profiles.iter().find(|p| {
            let mut keys = vec![p.id.to_lowercase(), p.label.to_lowercase(), p.desc.to_lowercase()];
            keys.extend(p.aliases.iter().map(|a| a.trim().to_lowercase()));
            keys.iter().any(|k| *k == q)
        }).cloned();
    }

    // 3. Proactive context-length routing if prompt + response budget exceeds max_context.
    if let (Some(t), Some(pl)) = (target.clone(), payload) {
        if auto.auto_route_context_enabled {
            let est_tok = estimate_prompt_tokens(pl);
            let max_ctx = t.max_context as i64;
            let want_out = pl.get("max_tokens").and_then(|v| v.as_i64())
                .or_else(|| pl.get("max_completion_tokens").and_then(|v| v.as_i64()))
                .unwrap_or(2048);
            let want_out = want_out.min((2048).max(max_ctx / 4)); // B4: cap absurd max_tokens
            if (est_tok + want_out) * 11 / 10 > max_ctx {
                let lc_id = auto.long_context_profile.to_lowercase();
                if let Some(lc) = by_id.iter().find(|(id, _)| *id == lc_id).map(|(_, p)| *p) {
                    if lc.id != t.id && (lc.max_context as i64) > max_ctx {
                        reason = format!("Context-Auto-Route (~{}+{} tok > {})", est_tok, want_out, max_ctx);
                        target = Some(lc.clone());
                    }
                }
            }
        }
    }
    (target, reason)
}

/// Cheap listening check (no HTTP round-trip) — Python _tcp_up().
fn tcp_up(port: u16, timeout_ms: u64) -> bool {
    std::net::TcpStream::connect_timeout(
        &format!("127.0.0.1:{port}").parse().unwrap(),
        std::time::Duration::from_millis(timeout_ms),
    ).is_ok()
}

/// Identify the running profile ID (Python get_active_profile_id parity):
/// TCP pre-check, then systemctl only for services whose port is listening.
/// Missing service / failed query -> continue with the next candidate.
pub async fn active_profile_id(cfg: &Config) -> Option<String> {
    let strata_up = tcp_up(cfg.ports.strata, 50);
    let llama_up = tcp_up(cfg.ports.llamacpp, 50);
    // Seppia runs as systemd user unit(s) on dedicated port(s) — port up means
    // active. Check EVERY seppia profile port so heretic-on-seppia reports its
    // own id instead of the first seppia profile's.
    for p in cfg.profiles.iter().filter(|p| p.engine == "seppia" && p.port > 0) {
        if tcp_up(p.port, 50) { return Some(p.id.clone()); }
    }
    if !strata_up && !llama_up { return None; }
    let run = |args: Vec<String>| async move {
        tokio::time::timeout(std::time::Duration::from_millis(500), tokio::process::Command::new("systemctl").args(&args).output()).await.ok()
            .and_then(|o| o.ok()).map(|o| String::from_utf8_lossy(&o.stdout).trim().to_string()).unwrap_or_default()
    };
    for (svc_key, eng) in [("strata_heretic", "heretic"), ("strata", "strata"), ("llamacpp", "llamacpp")] {
        let up = if eng == "llamacpp" { llama_up } else { strata_up };
        if !up { continue; }
        let Some(svc) = cfg.services.0.get(svc_key).cloned() else { continue };
        let active = run(vec!["is-active".into(), svc.clone()]).await;
        if active != "active" { continue; }
        if eng == "strata_heretic" { return Some("heretic-v3".into()); }
        if eng == "strata" { return Some("qwen4-strata".into()); }
        // llamacpp: match the service Description against profile desc/id
        let desc = run(vec!["show".into(), "-p".into(), "Description".into(), "--value".into(), svc]).await;
        for p in &cfg.profiles {
            if matches!(p.engine.as_str(), "llamacpp" | "llamampere" | "glimmerturbo") && (!p.desc.is_empty() && desc.contains(&p.desc) || desc.to_lowercase().contains(&p.id.to_lowercase())) {
                return Some(p.id.clone());
            }
        }
    }
    None
}