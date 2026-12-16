//! Anthropic <-> OpenAI translation (Python parity: translate_anthropic_to_openai
//! and the /v1/messages response envelope in _proxy_request).
use serde_json::{json, Value};

/// Translate an Anthropic /v1/messages payload into OpenAI chat/completions form.
/// On any shape mismatch the caller keeps the original body (Python: except -> return body).
pub fn translate_request(body: &Value) -> Option<Value> {
    let mut msgs: Vec<Value> = Vec::new();
    if let Some(sys) = body.get("system") {
        let sys_txt = if let Some(s) = sys.as_str() {
            s.to_string()
        } else if let Some(blocks) = sys.as_array() {
            // Python: "\n".join(b.get("text", "") for b in system if isinstance(b, dict))
            blocks.iter()
                .filter(|b| b.is_object())
                .map(|b| b.get("text").and_then(|t| t.as_str()).unwrap_or("").to_string())
                .collect::<Vec<_>>()
                .join("\n")
        } else { String::new() };
        if !sys_txt.is_empty() {
            msgs.push(json!({"role": "system", "content": sys_txt}));
        }
    }
    for m in body.get("messages")?.as_array()? {
        let role = m.get("role").and_then(|r| r.as_str()).unwrap_or("user");
        // Python: list -> join of b.get("text", json.dumps(b)) for dict blocks;
        // any other value passes through unchanged.
        let content = match m.get("content") {
            Some(Value::String(s)) => Value::String(s.clone()),
            Some(Value::Array(parts)) => Value::String(parts.iter()
                .filter(|b| b.is_object())
                .map(|b| match b.get("text") {
                    Some(Value::String(t)) => t.clone(),
                    other => crate::routing::py_dumps(other.unwrap_or(b)),
                })
                .collect::<Vec<_>>()
                .join("\n")),
            other => other.cloned().unwrap_or(Value::String(String::new())),
        };
        msgs.push(json!({"role": role, "content": content}));
    }
    let mut oai = json!({
        "model": body.get("model").and_then(|v| v.as_str()).unwrap_or(""),
        "messages": msgs,
        "stream": body.get("stream").and_then(|v| v.as_bool()).unwrap_or(false),
    });
    if let Some(t) = body.get("temperature") { oai["temperature"] = t.clone(); }
    if let Some(t) = body.get("max_tokens") { oai["max_tokens"] = t.clone(); }
    if let Some(tools) = body.get("tools").and_then(|t| t.as_array()) {
        let mut fn_tools = Vec::new();
        for t in tools {
            fn_tools.push(json!({
                "type": "function",
                "function": {
                    "name": t.get("name").and_then(|v| v.as_str()).unwrap_or(""),
                    "description": t.get("description").and_then(|v| v.as_str()).unwrap_or(""),
                    "parameters": t.get("input_schema").cloned().unwrap_or(json!({})),
                }
            }));
        }
        oai["tools"] = Value::Array(fn_tools);
    }
    Some(oai)
}

/// Wrap an OpenAI-style JSON response into the Anthropic envelope (Python parity).
pub fn translate_response(raw: &[u8]) -> Value {
    let oai: Value = serde_json::from_slice(raw).unwrap_or(json!({}));
    let txt = oai.pointer("/choices/0/message/content").and_then(|v| v.as_str()).unwrap_or("");
    json!({
        "id": oai.get("id").and_then(|v| v.as_str()).unwrap_or("msg_local"),
        "type": "message",
        "role": "assistant",
        "content": [{"type": "text", "text": txt}],
        "model": oai.get("model").and_then(|v| v.as_str()).unwrap_or("local"),
        "stop_reason": "end_turn",
    })
}