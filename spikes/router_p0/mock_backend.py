#!/usr/bin/env python3
"""Mock llama.cpp/Strata backend for the router P0 spike.

Streams a fixed-size SSE chat-completion response (500 chunks ~ 90 KB),
HTTP/1.0 style (EOF-terminated), one thread per connection. Port via argv[1].
"""
import json, sys, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

CHUNKS = 500

class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"  # EOF-terminated body, no keep-alive

    def log_message(self, *a): pass

    def do_GET(self):
        if self.path.rstrip("/").endswith("/v1/models"):
            body = json.dumps({"object": "list", "data": [{"id": "gemma4"}]}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        else:
            self.send_response(404); self.end_headers()

    def do_POST(self):
        n = int(self.headers.get("Content-Length", 0))
        if n: self.rfile.read(n)
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        try:
            for i in range(CHUNKS):
                chunk = {"id": "chatcmpl-mock", "object": "chat.completion.chunk", "created": int(time.time()),
                         "model": "gemma4", "choices": [{"index": 0, "delta": {"content": f"tok{i} "}, "finish_reason": None}]}
                self.wfile.write(b"data: " + json.dumps(chunk).encode() + b"\n\n")
                self.wfile.flush()
            self.wfile.write(b"data: [DONE]\n\n")
            self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            pass

if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 18080
    srv = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    srv.request_queue_size = 128  # survive 32+ concurrent client bursts
    srv.daemon_threads = True
    srv.serve_forever()