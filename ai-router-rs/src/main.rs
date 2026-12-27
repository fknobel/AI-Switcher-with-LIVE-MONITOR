//! ai-router-rs P1: guard middleware, hot-path proxy with body-mutation parity,
//! Anthropic translation, telemetry and JSONL logging.
//! Python reference: scripts/ai-router.py. Config: ~/.config/ai-switcher/config.json.
mod anthropic;
mod config;
mod ideogram;
mod logging;
mod proxy;
mod routing;
mod switching;
mod telemetry;

use axum::body::Body;
use axum::extract::Request;
use axum::http::StatusCode;
use axum::response::{IntoResponse, Response};
use axum::Router;
use config::Config;
use proxy::AppState;
use serde_json::{json, Value};
use std::sync::atomic::{AtomicI64, AtomicU64, Ordering};
use std::sync::Arc;

const MAX_BODY: usize = 256 * 1024 * 1024;
const OVERLOAD_BODY: &str = r#"{"error":{"message":"router overloaded, retry later","type":"overloaded"}}"#;

pub(crate) fn epoch_ms() -> u64 {
    std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).map(|d| d.as_millis() as u64).unwrap_or(0)
}

fn json_response(status: StatusCode, body: &str) -> Response {
    Response::builder().status(status)
        .header("Content-Type", "application/json")
        .header("Connection", "close")
        .header("Content-Length", body.len().to_string())
        .body(Body::from(body.to_string()))
        .unwrap()
}

/// C3 guard: only loopback Host headers are served (Python _host_ok parity,
/// including the split(':') quirk for bracketed IPv6).
fn host_ok(headers: &axum::http::HeaderMap) -> bool {
    let host = headers.get("host").and_then(|h| h.to_str().ok()).unwrap_or("")
        .split(':').next().unwrap_or("").to_lowercase();
    matches!(host.as_str(), "" | "localhost" | "127.0.0.1" | "::1" | "[::1]")
}

/// Chat-body mutation block (Python forward() parity): stream_options injection,
/// preserve_thinking for Strata/heretic models, heretic sampling defaults +
/// language guard. Re-serialized Python-style so token estimates match.
fn mutate_chat_body(body: Option<Vec<u8>>) -> Option<Vec<u8>> {
    let body = body?;
    let mut v: Value = match serde_json::from_slice(&body) { Ok(v) => v, Err(_) => return Some(body) };
    let model = v.get("model").and_then(|m| m.as_str()).unwrap_or("").to_string();
    if v.get("stream").and_then(|s| s.as_bool()).unwrap_or(false) && v.get("stream_options").is_none() {
        v["stream_options"] = json!({"include_usage": true});
    }
    if ["qwen4-strata", "auto-code", "heretic-v3", "seppia"].contains(&model.as_str()) {
        let mut ctk = v.get("chat_template_kwargs").and_then(|c| c.as_object()).cloned().unwrap_or_default();
        ctk.entry("preserve_thinking".to_string()).or_insert(json!(false));
        v["chat_template_kwargs"] = Value::Object(ctk);
    }
    let ml = model.to_lowercase();
    if ["heretic-v3", "heretic", "qwen4-uncensored", "qwen4-heretic"].contains(&ml.as_str()) {
        let obj = v.as_object_mut().unwrap();
        obj.entry("temperature".to_string()).or_insert(json!(0.8));
        obj.entry("top_p".to_string()).or_insert(json!(0.95));
        obj.entry("top_k".to_string()).or_insert(json!(20));
        obj.entry("min_p".to_string()).or_insert(json!(0.05));
        if let Some(msgs) = v.get_mut("messages").and_then(|m| m.as_array_mut()) {
            const LG: &str = "Respond strictly in the user's language (German or English). Never mix in Chinese characters or foreign words.";
            let first_is_system = msgs.first().and_then(|m| m.get("role")).and_then(|r| r.as_str()) == Some("system");
            if first_is_system {
                let c = msgs[0].get("content").and_then(|c| c.as_str()).unwrap_or("").to_string();
                if !c.contains("Never mix in Chinese") {
                    msgs[0]["content"] = json!(format!("{c}\n{LG}"));
                }
            } else if !msgs.is_empty() {
                msgs.insert(0, json!({"role": "system", "content": LG}));
            }
        }
    }
    Some(routing::py_dumps(&v).into_bytes())
}

async fn status_response(st: &Arc<AppState>) -> Response {
    let cfg = st.cfg.get();
    let active_model = routing::active_profile_id(&cfg).await.map(Value::String).unwrap_or(Value::Null);
    let emb = proxy::is_up(&st.client, cfg.ports.embedding).await;
    let idle = (epoch_ms().saturating_sub(st.last_activity.load(Ordering::Relaxed))) as f64 / 1000.0;
    json_response(StatusCode::OK, &serde_json::to_string(&json!({
        "active_model": active_model,
        "active_requests": st.active.load(Ordering::Relaxed),
        "idle_sec": (idle * 10.0).round() / 10.0,
        "embedding_active": emb,
    })).unwrap())
}

fn models_response(st: &Arc<AppState>) -> Response {
    let cfg = st.cfg.get();
    let mut data: Vec<Value> = cfg.profiles.iter()
        .map(|p| json!({"id": p.id, "object": "model", "owned_by": if p.engine.is_empty() { "local".to_string() } else { p.engine.clone() }, "description": p.desc}))
        .collect();
    if cfg.automation.smart_task_routing {
        data.insert(0, json!({"id": "auto-code", "object": "model", "owned_by": "ai-router", "description": "Smart Task & Context Auto-Router"}));
    }
    data.insert(0, json!({"id": "active", "object": "model", "owned_by": "ai-router", "description": "Follow active AI-Switcher model"}));
    json_response(StatusCode::OK, &serde_json::to_string(&json!({"object": "list", "data": data})).unwrap())
}

async fn handle_post(st: &Arc<AppState>, path: &str, body: Option<Vec<u8>>, hdrs: &axum::http::HeaderMap, guard: proxy::StreamGuard) -> Response {
    let cfg = st.cfg.get();
    match path {
        "/v1/messages" => {
            let parsed = body.as_deref().and_then(|b| serde_json::from_slice::<Value>(b).ok());
            // Python: truthiness of body.stream (501 before any proxying).
            let stream_flag = parsed.as_ref().and_then(|v| v.get("stream")).map(|s| !s.is_null() && !(s.is_boolean() && !s.as_bool().unwrap())).unwrap_or(false);
            if stream_flag {
                return json_response(StatusCode::NOT_IMPLEMENTED,
                    r#"{"error":{"message":"Anthropic streaming is not supported","type":"not_implemented"}}"#);
            }
            match parsed.as_ref().and_then(anthropic::translate_request) {
                Some(oai) => {
                    let translated = Some(routing::py_dumps(&oai).into_bytes());
                    let final_body = mutate_chat_body(translated);
                    // Python parity: ensure the target backend is running (ai-switch).
                    match switching::ensure_requested_model(st, final_body, false, "").await {
                        (true, _, b) => proxy::forward(st, "POST", "/v1/chat/completions", b, true, None, Some(hdrs), Some(guard)).await,
                        (false, err, _) => switching::switch_error_response(&err),
                    }
                }
                // Python: path switches to /v1/chat/completions whenever a body is
                // present (even if translation fails); empty body keeps /v1/messages.
                None => {
                    let fwd_path = if body.is_some() { "/v1/chat/completions" } else { path };
                    match switching::ensure_requested_model(st, body, false, "").await {
                        (true, _, b) => proxy::forward(st, "POST", fwd_path, b, true, None, Some(hdrs), Some(guard)).await,
                        (false, err, _) => switching::switch_error_response(&err),
                    }
                },
            }
        }
        "/v1/chat/completions" => {
            let final_body = mutate_chat_body(body);
            // Python parity: ensure the target backend is running (ai-switch).
            match switching::ensure_requested_model(st, final_body, false, "").await {
                (true, _, b) => proxy::forward(st, "POST", path, b, false, None, Some(hdrs), Some(guard)).await,
                (false, err, _) => switching::switch_error_response(&err),
            }
        }
        "/v1/images/generations" => {
            // Ideogram hook (Python parity): exclusive ideogram-gen run.
            // /v1/images/edits + chat-edit hooks are P2, not ported yet (501).
            ideogram::handle_generations(st, body).await
        }
        "/v1/embeddings" => {
            // Python parity: ensure the embedding worker (ai-switch embed-on) first.
            match switching::ensure_embedding_worker(st).await {
                (true, _) => proxy::forward(st, "POST", path, body, false, Some(cfg.ports.embedding), Some(hdrs), Some(guard)).await,
                (false, err) => json_response(StatusCode::SERVICE_UNAVAILABLE,
                    &serde_json::to_string(&json!({"error": {"message": err, "type": "embedding_worker_error"}})).unwrap()),
            }
        }
        _ => json_response(StatusCode::NOT_IMPLEMENTED,
            &format!(r#"{{"error":{{"message":"{path} not implemented in ai-router-rs (P1)","type":"not_implemented"}}}}"#)),
    }
}

async fn handle_all(st: Arc<AppState>, req: Request) -> Response {
    // B5/inflight guard (Python process_request semaphore): 503 before parsing.
    let permit = match st.sem.clone().try_acquire_owned() {
        Ok(p) => p,
        Err(_) => return json_response(StatusCode::SERVICE_UNAVAILABLE, OVERLOAD_BODY),
    };

    let method = req.method().clone();
    if method != axum::http::Method::GET && method != axum::http::Method::POST {
        return json_response(StatusCode::NOT_IMPLEMENTED, r#"{"error":{"message":"unsupported method"}}"#);
    }
    // C3 host guard.
    if !host_ok(req.headers()) {
        return json_response(StatusCode::FORBIDDEN, r#"{"error":{"message":"host not allowed"}}"#);
    }
    // S5: client headers ride along to the backend (hop headers stripped in forward()).
    let hdrs = req.headers().clone();
    // N1: keep the query string (Python parity: self.path includes ?query).
    let path = req.uri().path_and_query().map(|q| q.as_str().to_string()).unwrap_or_else(|| "/".to_string());

    if method == axum::http::Method::GET {
        // Status/model listings do not count as real traffic (Python parity).
        match path.as_str() {
            "/v1/status" => return status_response(&st).await,
            "/v1/models" => return models_response(&st),
            _ => {}
        }
        // Ideogram output serving (Python parity: checked before generic GET proxying).
        if path.starts_with("/ideogram-out/") {
            if let Some(r) = ideogram::serve_out(&st, &path).await {
                return r;
            }
        }
        st.last_activity.store(epoch_ms(), Ordering::Relaxed);
        // S4: permit lives until the GET response body ends/drops (Python:
        // handler-level semaphore releases in its finally).
        let guard = proxy::StreamGuard { _permit: permit, active: None };
        return proxy::forward(&st, "GET", &path, None, false, None, Some(&hdrs), Some(guard)).await;
    }

    // POST body guards (Python _read_body): chunked -> 400; unparseable, negative
    // or oversized Content-Length -> 400; MISSING Content-Length parses as 0 ->
    // empty body (NOT an error — Python: int(headers.get("Content-Length", 0))).
    if req.headers().contains_key("transfer-encoding") {
        return json_response(StatusCode::BAD_REQUEST, r#"{"error":{"message":"invalid Content-Length"}}"#);
    }
    let cl: i64 = match req.headers().get("content-length").and_then(|v| v.to_str().ok()) {
        None => 0,
        Some(s) => match s.trim().parse() {
            Ok(n) => n,
            Err(_) => return json_response(StatusCode::BAD_REQUEST, r#"{"error":{"message":"invalid Content-Length"}}"#),
        },
    };
    if cl < 0 || cl > MAX_BODY as i64 {
        return json_response(StatusCode::BAD_REQUEST, r#"{"error":{"message":"invalid Content-Length"}}"#);
    }
    let raw = match axum::body::to_bytes(req.into_body(), MAX_BODY).await {
        Ok(b) => b,
        Err(_) => return json_response(StatusCode::BAD_REQUEST, r#"{"error":{"message":"invalid Content-Length"}}"#),
    };
    let body = if raw.is_empty() { None } else { Some(raw.to_vec()) };

    // Counted real traffic (Python: every POST increments ACTIVE_REQUESTS).
    // S4: the guard carries permit + count into the response body — released
    // exactly once when the stream ends or is dropped (Python: forward()'s
    // finally runs after the proxy loop, incl. streaming).
    st.active.fetch_add(1, Ordering::Relaxed);
    st.last_activity.store(epoch_ms(), Ordering::Relaxed);
    let guard = proxy::StreamGuard { _permit: permit, active: Some(st.clone()) };
    handle_post(&st, &path, body, &hdrs, guard).await
}

#[tokio::main]
async fn main() {
    let cache = config::ConfigCache::new();
    let cfg = cache.get();
    // AI_RS_PORT overrides the configured router port (sandbox/bench parity runs).
    let port: u16 = std::env::var("AI_RS_PORT").ok().and_then(|p| p.parse().ok()).unwrap_or(cfg.ports.router);
    let max_inflight = cfg.automation.max_inflight_requests.max(1);
    let st = Arc::new(AppState {
        client: reqwest::Client::new(),
        cfg: cache,
        sem: Arc::new(tokio::sync::Semaphore::new(max_inflight)),
        active: AtomicI64::new(0),
        last_activity: AtomicU64::new(crate::proxy::epoch_ms()),
        gen_lock: Arc::new(tokio::sync::Semaphore::new(1)),
        switch_lock: Arc::new(tokio::sync::Mutex::new(())),
        last_recovery: Arc::new(std::sync::Mutex::new(std::collections::HashMap::new())),
    });
    let app = Router::new().fallback({
        let st2 = st.clone();
        move |req: Request| {
            let st2 = st2.clone();
            async move {
                // B1 socket timeout parity: 300 s per request.
                match tokio::time::timeout(std::time::Duration::from_secs(300), handle_all(st2, req)).await {
                    Ok(r) => r,
                    Err(_) => json_response(StatusCode::SERVICE_UNAVAILABLE, r#"{"error":{"message":"request timeout"}}"#),
                }
            }
        }
    });
    let listener = tokio::net::TcpListener::bind(("127.0.0.1", port)).await.unwrap();
    println!("ai-router-rs P1 listening on 127.0.0.1:{port} (max_inflight={max_inflight})", port = port);
    axum::serve(listener, app).await.unwrap();
}