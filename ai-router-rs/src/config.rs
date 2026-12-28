//! Config loading with mtime-based cache — mirrors ai_config.load_config()
//! for the fields the router actually uses. Same config.json, same schema.
use serde::{Deserialize, Serialize};
use std::path::{Path, PathBuf};
use std::time::SystemTime;

#[derive(Clone, Debug, Default, Deserialize, Serialize)]
pub struct Profile {
    #[serde(default)] pub id: String,
    #[serde(default)] pub aliases: Vec<String>,
    #[serde(default)] pub label: String,
    #[serde(default)] pub badge: String,
    #[serde(default)] pub engine: String,
    #[serde(default)] pub min_vram_mb: u64,
    #[serde(default = "default_max_context")] pub max_context: u64,
    #[serde(default)] pub pattern: String,
    #[serde(default)] pub desc: String,
    #[serde(default)] pub flags: String,
    #[serde(default)] pub port: u16,
}

#[derive(Clone, Debug, Default, Deserialize, Serialize)]
pub struct Ports {
    #[serde(default = "d_router")] pub router: u16,
    #[serde(default = "d_llamacpp")] pub llamacpp: u16,
    #[serde(default = "d_strata")] pub strata: u16,
    #[serde(default = "d_embedding")] pub embedding: u16,
}
fn d_router() -> u16 { 8085 } fn d_llamacpp() -> u16 { 8080 }
fn d_strata() -> u16 { 8081 } fn d_embedding() -> u16 { 8082 }

#[derive(Clone, Debug, Default, Deserialize, Serialize)]
pub struct Automation {
    #[serde(default = "d_true")] pub smart_task_routing: bool,
    #[serde(default = "d_true")] pub auto_route_context_enabled: bool,
    #[serde(default = "d_true")] pub auto_switch_on_request: bool,
    #[serde(default = "d_true")] pub notify_on_switch: bool,
    #[serde(default)] pub fallback_profile: String,
    #[serde(default = "d_fast")] pub fast_profile: String,
    #[serde(default = "d_deep")] pub deep_profile: String,
    #[serde(default)] pub long_context_profile: String,
    #[serde(default = "d_switch_timeout")] pub switch_timeout_sec: u64,
    #[serde(default = "d_inflight")] pub max_inflight_requests: usize,
    #[serde(default = "d_cooldown")] pub recovery_cooldown_sec: u64,
}
fn d_true() -> bool { true }
fn d_fast() -> String { "qwen4-strata".into() }
fn d_deep() -> String { "gemma4-31b".into() }
fn d_inflight() -> usize { 32 }
fn d_cooldown() -> u64 { 30 }
fn d_switch_timeout() -> u64 { 90 }

#[derive(Clone, Debug, Deserialize, Serialize)]
pub struct EmbeddingsCfg {
    #[serde(default = "d_true")] pub enabled: bool,
    #[serde(default = "d_true")] pub auto_start: bool,
}

// Python parity: cfg.get("embeddings", {}).get("enabled", True) — a MISSING block
// must default to enabled/auto_start true, not derive(Default)'s false.
impl Default for EmbeddingsCfg {
    fn default() -> Self { Self { enabled: true, auto_start: true } }
}

#[derive(Clone, Debug, Default, Deserialize, Serialize)]
pub struct Hardware {
    #[serde(default = "d_true")] pub strata_enabled: bool,
    #[serde(default)] pub numa_enabled: bool,
    #[serde(default)] pub bg_numa_node: u32,
}

#[derive(Clone, Debug, Default, Deserialize, Serialize)]
pub struct LoggingCfg {
    #[serde(default)] pub enabled: bool,
    #[serde(default)] pub log_dir: String,
    #[serde(default = "d_mb4")] pub max_file_mb: u64,
}
fn d_mb4() -> u64 {
    4
}
fn default_max_context() -> u64 {
    32768
}

#[derive(Clone, Debug, Default, Deserialize, Serialize)]
pub struct PathsCfg {
    #[serde(default)] pub base_dir: String,
    #[serde(default)] pub strata_log: String,
    #[serde(default)] pub ideogram_gen: String,
    #[serde(default)] pub comfy_output_dir: String,
    #[serde(default)] pub comfyui_dir: String,
}

#[derive(Clone, Debug, Default, Deserialize, Serialize)]
pub struct Services(pub std::collections::HashMap<String, String>);

#[derive(Clone, Debug, Default, Deserialize, Serialize)]
pub struct Config {
    #[serde(default)] pub ports: Ports,
    #[serde(default)] pub automation: Automation,
    #[serde(default)] pub hardware: Hardware,
    #[serde(default)] pub logging: LoggingCfg,
    #[serde(default)] pub paths: PathsCfg,
    #[serde(default)] pub services: Services,
    #[serde(default)] pub profiles: Vec<Profile>,
    #[serde(default)] pub embeddings: EmbeddingsCfg,
}

/// Config cache keyed on file mtime — one stat() per request, reload on change.
/// Mirrors the Python router's per-request load_config() without the JSON re-parse.
pub struct ConfigCache {
    path: PathBuf,
    last_mtime: std::sync::Mutex<Option<SystemTime>>,
    pub current: std::sync::RwLock<Config>,
}

impl ConfigCache {
    pub fn new() -> Self {
        let home = std::env::var("HOME").unwrap_or_else(|_| "/root".into());
        Self {
            path: Path::new(&home).join(".config/ai-switcher/config.json"),
            last_mtime: std::sync::Mutex::new(None),
            current: std::sync::RwLock::new(Config::default()),
        }
    }

    /// Load (or reload on mtime change) and return a snapshot handle.
    pub fn get(&self) -> Config {
        let mtime = std::fs::metadata(&self.path).and_then(|m| m.modified()).ok();
        let changed = {
            let mut g = self.last_mtime.lock().unwrap();
            if *g != mtime { *g = mtime; true } else { false }
        };
        if changed {
            if let Ok(raw) = std::fs::read_to_string(&self.path) {
                if let Ok(cfg) = serde_json::from_str::<Config>(&raw) {
                    *self.current.write().unwrap() = cfg;
                }
            }
        }
        self.current.read().unwrap().clone()
    }
}