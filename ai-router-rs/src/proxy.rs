//! Reverse-proxy core with SSE streaming, request-body mutation parity,
//! telemetry collection and JSONL logging (Python forward()/_proxy_request parity).
use crate::config::Config;
use crate::{anthropic, logging, routing, telemetry};
use axum::body::Body;
use axum::http::{HeaderMap, HeaderValue, StatusCode};
use axum::response::{IntoResponse, Response};
use serde_json::{json, Value};
use std::str::FromStr;
use std::sync::atomic::Ordering;
use std::sync::Arc;
use std::time::{Duration, Instant};

pub struct AppState {
    pub client: reqwest::Client,
    pub cfg: crate::config::ConfigCache,
    pub sem: Arc<tokio::sync::Semaphore>,
    pub active: std::sync::atomic::AtomicI64,
    /// Last real-traffic epoch millis (Python LAST_ACTIVITY).
    pub last_activity: std::sync::atomic::AtomicU64,
}

pub fn epoch_ms() -> u64 {
    std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).map(|d| d.as_millis() as u64).unwrap_or(0)
}

/// Cheap HTTP listening check (Python is_up: /v1/models within 0.3 s).
pub async fn is_up(client: &reqwest::Client, port: u16) -> bool {
    client.get(format!("http://localhost:{port}/v1/models"))
        .timeout(Duration::from_millis(300))
        .send().await.is_ok()
}

/// Copy relayable headers (Python: all but transfer-encoding/connection;
/// _pass_error additionally drops content-length).
fn copy_headers(dst: &mut HeaderMap, src: &HeaderMap, drop_cl: bool) {
    for (k, v) in src.iter() {
        let n = k.as_str().to_ascii_lowercase();
        if n == "transfer-encoding" || n == "connection" || (drop_cl && n == "content-length") { continue; }
        dst.insert(axum::http::HeaderName::try_from(n).unwrap(), v.clone());
    }
}


/// RAII guard: holds the inflight semaphore permit (and, for POST, the
/// active-request count) until the response body stream ends or is dropped.
/// Python parity: ACTIVE_REQUESTS decrements in forward()'s finally — after
/// the proxy loop, incl. streaming; LAST_ACTIVITY updates on completion; the
/// request semaphore releases in the server handler's finally.
pub struct StreamGuard {
    pub _permit: tokio::sync::OwnedSemaphorePermit,
    pub active: Option<Arc<AppState>>,
}
impl Drop for StreamGuard {
    fn drop(&mut self) {
        if let Some(st) = &self.active {
            st.active.fetch_sub(1, Ordering::Relaxed);
            st.last_activity.store(crate::epoch_ms(), Ordering::Relaxed);
        }
    }
}

/// S5: hop headers never forwarded to the backend (Python _HOP_HEADERS parity).
const HOP_HEADERS: [&str; 12] = ["host", "content-length", "connection", "proxy-connection",
    "proxy-authorization", "proxy-authenticate", "te", "trailer", "transfer-encoding",
    "upgrade", "keep-alive", "accept-encoding"];

/// Forward one request to the resolved backend; relay SSE unbuffered, collect
/// for logging when enabled, then log with telemetry (Python forward parity).
/// force_port overrides route resolution (embeddings direct proxy).
/// guard: StreamGuard carried to the response body (S4: permit + active count
/// live until the stream ends/drops); error/collect paths drop it on return.
pub async fn forward(st: &Arc<AppState>, method: &str, path: &str, body: Option<Vec<u8>>, is_anthropic: bool, force_port: Option<u16>, fwd: Option<&axum::http::HeaderMap>, guard: Option<StreamGuard>) -> Response {
    let cfg = st.cfg.get();
    let t0 = Instant::now();
    let do_log = method == "POST" && cfg.logging.enabled && !cfg.logging.log_dir.is_empty();
    let since = telemetry::strata_log_pos(&cfg);

    // Route resolution (N5): requested model -> profile -> backend port.
    let mut parsed: Option<Value> = None;
    if body.is_some() {
        parsed = serde_json::from_slice(body.as_deref().unwrap()).ok();
    }
    let model = parsed.as_ref().and_then(|v| v.get("model")).and_then(|m| m.as_str()).unwrap_or("").to_string();
    let route_port = force_port.or_else(|| if !model.is_empty() {
        routing::resolve_profile(&cfg, &model, parsed.as_ref()).0.map(|p| routing::backend_port(&cfg, &p))
    } else { None });
    let target_port = route_port.unwrap_or(if cfg.hardware.strata_enabled && is_up(&st.client, cfg.ports.strata).await {
        cfg.ports.strata
    } else { cfg.ports.llamacpp });

    // Backend request.
    let url = format!("http://localhost:{}{path}", target_port);
    let mut builder = st.client.request(method.parse().unwrap_or(reqwest::Method::GET), &url);
    if let Some(b) = &body { builder = builder.body(b.clone()); }
    // S5: relay client headers (minus hop headers); default content-type only if absent.
    if let Some(h) = fwd {
        for (k, v) in h.iter() {
            if HOP_HEADERS.contains(&k.as_str()) { continue; }
            if let Ok(hv) = axum::http::HeaderValue::from_bytes(v.as_bytes()) {
                builder = builder.header(k, hv);
            }
        }
    }
    if !fwd.map(|h| h.contains_key(axum::http::header::CONTENT_TYPE)).unwrap_or(false) {
        builder = builder.header("content-type", "application/json");
    }

    let up = match builder.send().await {
        Ok(u) => u,
        Err(_e) => {
            // S1: structured 503 + Retry-After (Python: recovery cooldown, default
            // 30 s) with an actionable hint. Auto-recovery (ai-switch) stays P3.
            let retry = cfg.automation.recovery_cooldown_sec.max(1).to_string();
            let msg = format!("backend offline (port {target_port}) — ai-router-rs does not auto-recover (P3); run: ai-switch <profile>");
            let data = serde_json::to_vec(&json!({"error": {"message": msg, "type": "backend_offline"}})).unwrap_or_default();
            return Response::builder().status(StatusCode::SERVICE_UNAVAILABLE)
                .header("Content-Type", "application/json")
                .header("Connection", "close")
                .header("Retry-After", retry)
                .header("Content-Length", data.len().to_string())
                .body(Body::from(data))
                .unwrap();
        }
    };
    let status = StatusCode::from_u16(up.status().as_u16()).unwrap_or(StatusCode::BAD_GATEWAY);
    let mut resp_headers = HeaderMap::new();
    copy_headers(&mut resp_headers, up.headers(), false);
    let stream = up.bytes_stream();

    if is_anthropic && !status.is_success() {
        // Python: non-2xx on /v1/messages passes the error through unchanged.
        let data = collect(stream).await;
        if do_log {
            let tele = if status.as_u16() == 200 { telemetry::extract_telemetry(&st.client, &cfg, target_port, Some(&data), since, t0.elapsed().as_secs_f64()).await } else { None };
            logging::write_log(&cfg, target_port, method, path, body.as_deref(), status.as_u16(), Some(&data), t0.elapsed().as_secs_f64(), since, tele).await;
        }
        let mut h = HeaderMap::new();
        copy_headers(&mut h, &resp_headers, true);
        h.insert(axum::http::header::CONTENT_LENGTH, HeaderValue::from_str(&data.len().to_string()).unwrap());
        return (status, h, Body::from(data)).into_response();
    }

    if is_anthropic {
        // Buffer, translate to Anthropic envelope, set Content-Length (Python parity).
        let data = collect(stream).await;
        let envelope = serde_json::to_vec(&anthropic::translate_response(&data)).unwrap_or_default();
        if do_log {
            let tele = if status.as_u16() == 200 { telemetry::extract_telemetry(&st.client, &cfg, target_port, Some(&data), since, t0.elapsed().as_secs_f64()).await } else { None };
            logging::write_log(&cfg, target_port, method, path, body.as_deref(), status.as_u16(), Some(&data), t0.elapsed().as_secs_f64(), since, tele).await;
        }
        let h = HeaderMap::from_iter([(axum::http::header::CONTENT_TYPE, HeaderValue::from_static("application/json")),
                                      (axum::http::header::CONNECTION, HeaderValue::from_static("close")),
                                      (axum::http::header::CONTENT_LENGTH, HeaderValue::from_str(&envelope.len().to_string()).unwrap())]);
        return (status, h, Body::from(envelope)).into_response();
    }

    // Streaming relay; tee into a buffer and log after the stream completes.
    // Hyper may DROP the body stream early (e.g. after Content-Length bytes are
    // written, or on client abort), so logging rides on a Drop/completion signal
    // plus a spawned task — not on a tail chained into the body stream.
    let mut hdrs = resp_headers;
    hdrs.remove("transfer-encoding");
    hdrs.remove("connection");
    if !do_log {
        return (status, hdrs, Body::from_stream(LogSignal { inner: stream, tx: None, _guard: guard })).into_response();
    }
    let buf = Arc::new(std::sync::Mutex::new(Vec::new()));
    let (buf2, st_c, cfg_c) = (buf.clone(), st.clone(), cfg.clone());
    let tp = target_port;
    let (m, p) = (method.to_string(), path.to_string());
    let rb = body.clone();
    let sc = status.as_u16();
    let dur0 = t0;
    use futures::StreamExt as _;
    let buf_tee = buf2.clone();
    let relay = stream.map(move |r| {
        let r = r.map_err(|e| std::io::Error::new(std::io::ErrorKind::Other, e));
        if let Ok(c) = &r { buf_tee.lock().unwrap().extend_from_slice(c); }
        r
    });
    let (tx, rx) = tokio::sync::oneshot::channel::<()>();
    let sig = LogSignal { inner: relay, tx: Some(tx), _guard: guard };
    tokio::spawn(async move {
        let _ = rx.await; // fires on stream end OR early drop of the body
        let data = buf2.lock().unwrap().clone();
        let tele = if sc == 200 {
            telemetry::extract_telemetry(&st_c.client, &cfg_c, tp, Some(&data), since, dur0.elapsed().as_secs_f64()).await
        } else { None };
        logging::write_log(&cfg_c, tp, &m, &p, rb.as_deref(), sc, Some(&data),
                            dur0.elapsed().as_secs_f64(), since, tele).await;
    });
    (status, hdrs, Body::from_stream(sig)).into_response()
}

/// Stream wrapper that signals completion (or early drop) exactly once, so the
/// logging task runs even when hyper drops the body without polling to None.
struct LogSignal<S> {
    inner: S,
    tx: Option<tokio::sync::oneshot::Sender<()>>,
    _guard: Option<StreamGuard>,
}

impl<S: futures::Stream + Unpin> futures::Stream for LogSignal<S> {
    type Item = S::Item;
    fn poll_next(mut self: std::pin::Pin<&mut Self>, cx: &mut std::task::Context<'_>) -> std::task::Poll<Option<Self::Item>> {
        let out = std::pin::Pin::new(&mut self.inner).poll_next(cx);
        if matches!(&out, std::task::Poll::Ready(None)) {
            if let Some(tx) = self.tx.take() { let _ = tx.send(()); }
        }
        out
    }
}

impl<S> Drop for LogSignal<S> {
    fn drop(&mut self) {
        if let Some(tx) = self.tx.take() { let _ = tx.send(()); }
    }
}

async fn collect<S, E>(stream: S) -> Vec<u8>
where S: futures::Stream<Item = Result<axum::body::Bytes, E>> + Unpin {
    use futures::StreamExt;
    let mut out = Vec::new();
    let mut s = stream;
    while let Some(c) = s.next().await { out.extend_from_slice(&c.unwrap_or_default()); }
    out
}