#!/usr/bin/env python3
"""Deterministic mock backend for the router P1 parity tests.

Modes: llamacpp | strata | embedding. Port via argv[1], mode argv[2],
record file (JSONL, one entry per request) argv[3].

The responses are byte-stable (no timestamps) so two routers replaying the
same mock produce identical relayed bytes and identical telemetry extraction.
llamacpp mode emits a timings chunk; strata mode emits NO usage chunk (forces
the /v1/telemetry row path in the routers) and serves constant finished rows
with per-request-unique IDs. A 'slow-model' delays 0.8 s (overload test).
"""
import json, sys, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PORT = int(sys.argv[1]) if len(sys.argv) > 1 else 18180
MODE = sys.argv[2] if len(sys.argv) > 2 else "llamacpp"
REC = sys.argv[3] if len(sys.argv) > 3 else "/tmp/p1_parity/rec.jsonl"

ROW_SEQ = [0]
ROW_LOCK = threading.Lock()

TIMINGS = {"prompt_n": 120, "cache_n": 80, "predicted_n": 45,
           "prompt_ms": 25.0, "predicted_ms": 900.0,
           "prompt_per_second": 4000.0, "predicted_per_second": 50.0}

USAGE = {"prompt_tokens": 500, "completion_tokens": 45,
         "prompt_tokens_details": {"cached_tokens": 400}}


def sse(pairs):
    out = b""
    for obj in pairs:
        out += b"data: " + json.dumps(obj).encode() + b"\n\n"
    return out + b"data: [DONE]\n\n"


def stream_body(model):
    chunks = [{"id": "chatcmpl-mock", "object": "chat.completion.chunk",
               "model": model, "choices": [{"index": 0,
               "delta": {"content": "Hello world"}, "finish_reason": None}]}]
    if MODE == "llamacpp":
        chunks.append({"id": "chatcmpl-mock", "object": "chat.completion.chunk",
                       "model": model, "choices": [], "timings": TIMINGS})
    else:
        chunks.append({"id": "chatcmpl-mock", "object": "chat.completion.chunk",
                       "model": model, "choices": [], "usage": USAGE})
    return sse(chunks)


def json_body(model):
    obj = {"id": "chatcmpl-mock", "object": "chat.completion", "model": model,
           "choices": [{"index": 0, "message": {"role": "assistant", "content": "Hello world"},
                        "finish_reason": "stop"}]}
    if MODE == "llamacpp":
        obj["timings"] = TIMINGS
    # strata mode: NO usage block — forces the deterministic /v1/telemetry row
    # path in the routers (usage-based tg would be duration-dependent).
    return json.dumps(obj).encode()


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"

    def log_message(self, *a):
        pass

    def do_GET(self):
        p = self.path.rstrip("/")
        if p.endswith("/v1/models"):
            self._reply(200, "application/json",
                        json.dumps({"object": "list", "data": [{"id": "mock"}]}).encode())
        elif p.endswith("/v1/telemetry"):
            with ROW_LOCK:
                ROW_SEQ[0] += 1
                rid = f"row-{ROW_SEQ[0]}"
            row = {"id": rid, "elapsed_s": 0.9, "prompt_tokens": 500,
                   "prompt_read": 100, "generated": 45, "tok_s": 50.0}
            self._reply(200, "application/json", json.dumps({"recent": [row]}).encode())
        else:
            self.send_response(404)
            self.end_headers()

    def do_POST(self):
        n = int(self.headers.get("Content-Length", 0))
        raw = self.rfile.read(n) if n else b""
        with open(REC, "a", encoding="utf-8") as f:
            f.write(json.dumps({"port": PORT, "mode": MODE, "path": self.path,
                                "body": raw.decode("utf-8", errors="replace")}) + "\n")
        try:
            req = json.loads(raw) if raw else {}
        except Exception:
            req = {}
        model = str(req.get("model", "mock"))
        if model == "slow-model":
            time.sleep(0.8)
        if self.path.rstrip("/").endswith("/v1/embeddings"):
            emb = {"object": "list", "data": [{"object": "embedding",
                   "index": 0, "embedding": [0.1, 0.2, 0.3]}], "model": model}
            self._reply(200, "application/json", json.dumps(emb).encode())
            return
        if req.get("stream"):
            self._reply(200, "text/event-stream", stream_body(model), stream=True)
        else:
            self._reply(200, "application/json", json_body(model))

    def _reply(self, code, ctype, body, stream=False):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        if not stream:
            self.send_header("Content-Length", str(len(body)))
        else:
            self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass


if __name__ == "__main__":
    srv = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    srv.request_queue_size = 64
    srv.daemon_threads = True
    srv.serve_forever()