#!/usr/bin/env python3
import http.server, socketserver, urllib.request, os, json, time

CONFIG_FILE = os.path.expanduser("~/.config/ai-switcher/tray_config.json")

def get_log_dir():
    try:
        if os.path.exists(CONFIG_FILE):
            cfg = json.load(open(CONFIG_FILE, "r", encoding="utf-8"))
            if cfg.get("logging_enabled") and cfg.get("log_dir"):
                return cfg["log_dir"]
    except Exception:
        pass
    return None

def write_log(log_dir, target_port, method, path, req_body, status, resp_bytes, duration_s):
    try:
        os.makedirs(log_dir, exist_ok=True)
        day_str = time.strftime("%Y-%m-%d")
        log_path = os.path.join(log_dir, f"ai_router_{day_str}.jsonl")
        engine = "strata (8081)" if target_port == 8081 else "llama.cpp (8080)"
        entry = {
            "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
            "engine": engine,
            "method": method,
            "path": path,
            "status": status,
            "duration_sec": round(duration_s, 3),
            "request": req_body.decode("utf-8", errors="replace") if req_body else None,
            "response": resp_bytes.decode("utf-8", errors="replace") if resp_bytes else None,
        }
        with open(log_path, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except Exception:
        pass

class RouterHandler(http.server.BaseHTTPRequestHandler):
    def do_GET(self): self.forward("GET")
    def do_POST(self): self.forward("POST")

    def forward(self, method):
        length = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(length) if length else None
        headers = {k: v for k, v in self.headers.items() if k.lower() not in ("host", "content-length")}
        target_port = 8081 if self.is_up(8081) else 8080
        url = f"http://localhost:{target_port}{self.path}"
        req = urllib.request.Request(url, data=body, headers=headers, method=method)
        log_dir = get_log_dir() if method == "POST" else None
        t0 = time.perf_counter()
        collected = bytearray()
        try:
            with urllib.request.urlopen(req, timeout=600) as resp:
                self.send_response(resp.status)
                for k, v in resp.getheaders():
                    if k.lower() not in ("transfer-encoding", "connection"):
                        self.send_header(k, v)
                self.end_headers()
                while chunk := resp.read(4096):
                    self.wfile.write(chunk)
                    self.wfile.flush()
                    if log_dir is not None:
                        collected.extend(chunk)
                if log_dir is not None:
                    write_log(log_dir, target_port, method, self.path, body, resp.status, collected, time.perf_counter() - t0)
        except Exception as e:
            self.send_response(502)
            self.end_headers()
            err_bytes = str(e).encode()
            self.wfile.write(err_bytes)
            if log_dir is not None:
                write_log(log_dir, target_port, method, self.path, body, 502, err_bytes, time.perf_counter() - t0)

    def is_up(self, port):
        try:
            urllib.request.urlopen(f"http://localhost:{port}/v1/models", timeout=0.3)
            return True
        except Exception:
            return False

    def log_message(self, *args):
        pass

class ThreadingHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True

if __name__ == "__main__":
    ThreadingHTTPServer(("127.0.0.1", 8085), RouterHandler).serve_forever()
