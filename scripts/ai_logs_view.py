#!/usr/bin/env python3
"""
CLI log index viewer and payload inspector for AI-Switcher (v1.6).
Displays aggregated token counts, token-weighted speeds, and estimated energy efficiency (Wh, Tok/Wh).
"""
import os, sys, json, glob
from ai_config import load_config

def _extract_reply(raw_resp):
    """Reconstruct assistant text and tool calls from SSE streaming or standard JSON responses."""
    if not raw_resp: return "", []
    text_parts, tools = [], []
    for line in raw_resp.splitlines():
        s = line[6:].strip() if line.startswith("data: ") else line.strip()
        if not s or s == "[DONE]" or not s.startswith("{"): continue
        try:
            obj = json.loads(s)
            for ch in obj.get("choices", []):
                msg = ch.get("delta") or ch.get("message") or {}
                if msg.get("reasoning_content"): text_parts.append(msg["reasoning_content"])
                if msg.get("content"): text_parts.append(msg["content"])
                for tc in msg.get("tool_calls", []):
                    fn = tc.get("function", {})
                    if fn.get("name") or fn.get("arguments"):
                        tools.append(f"{fn.get('name', '')}{fn.get('arguments', '')}")
        except Exception:
            pass
    return "".join(text_parts).strip(), tools

def estimate_energy_wh(rec, nominal_watts=330.0):
    """Estimate energy consumption (Wh) and efficiency (Tok/Wh) from active generation/prefill time."""
    active_sec = (float(rec.get("_tg_ms", 0.0)) + float(rec.get("_pp_ms", 0.0))) / 1000.0
    wh = round((active_sec / 3600.0) * nominal_watts, 3)
    out_tok = int(rec.get("tokens", {}).get("out_total", 0))
    tok_per_wh = round(out_tok / wh, 1) if wh > 0 else 0.0
    return wh, tok_per_wh

def inspect_last(log_dir, offset=1):
    """Print human-readable details of the most recent logged request/response."""
    files = sorted(glob.glob(os.path.join(log_dir, "ai_log_*.jsonl")), key=os.path.getmtime)
    if not files:
        print(f"No JSONL log chunks found in: {log_dir}"); return
    with open(files[-1], encoding="utf-8") as f:
        lines = [l for l in f.read().splitlines() if l.strip()]
    if not lines:
        print("Latest log file is empty."); return
    entry = json.loads(lines[-min(offset, len(lines))])
    print(f"=== LAST LOG ENTRY ({entry.get('timestamp')} | {entry.get('engine')}:{entry.get('model')} | HTTP {entry.get('status')} | {entry.get('duration_sec')}s) ===")
    if entry.get("telemetry"):
        t = entry["telemetry"]
        print(f"Telemetry: TG={t.get('tg_tok_s')} Tok/s | PP={t.get('pp_tok_s')} Tok/s | In={t.get('in_new')}+{t.get('in_cached')} cached | Out={t.get('out_tok')}")
    try:
        req = json.loads(entry.get("request") or "{}")
        msgs = req.get("messages", [])
        last_u = next((m.get("content", "") for m in reversed(msgs) if m.get("role") == "user"), "")
        print(f"\n--- USER PROMPT (last message, {len(msgs)} total) ---\n{str(last_u)[:800]}")
    except Exception:
        pass
    reply, tools = _extract_reply(entry.get("response", ""))
    if tools:
        print(f"\n--- TOOL CALLS ({len(tools)}) ---\n" + "\n".join(tools)[:1200])
    print(f"\n--- ASSISTANT RESPONSE ---\n{reply[:2000] if reply else (entry.get('response') or '')[:800]}")

def main():
    cfg = load_config()
    log_dir = cfg["logging"]["log_dir"]
    if any(a in sys.argv[1:] for a in ("--last", "--inspect")):
        inspect_last(log_dir)
        return
    idx_path = os.path.join(log_dir, "ai_logs_index.json")
    if not os.path.exists(idx_path):
        print(f"No index file found at: {idx_path}"); return
    with open(idx_path, encoding="utf-8") as f:
        data = json.load(f).get("files", {})
    print(f"{'File':42s} | {'Req':>4s} | {'In Tok':>8s} | {'Out Tok':>8s} | {'TG Min/Avg/Max':>16s} | {'Est. Wh':>7s} | {'Tok/Wh':>7s}")
    print("-" * 110)
    for fn, r in data.items():
        tg, tk = r.get("tg_tok_s", {}), r.get("tokens", {})
        tg_s = f"{tg.get('min') or 0:.0f}/{tg.get('avg') or 0:.1f}/{tg.get('max') or 0:.0f}"
        wh, twh = estimate_energy_wh(r)
        print(f"{fn[:42]:42s} | {r.get('requests',0):4d} | {tk.get('in_total',0):8d} | {tk.get('out_total',0):8d} | {tg_s:>16s} | {wh:7.3f} | {twh:7.1f}")

if __name__ == "__main__":
    main()
