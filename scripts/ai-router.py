#!/usr/bin/env python3
import http.server, socketserver, urllib.request, urllib.error

class RouterHandler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.forward("GET")
    def do_POST(self):
        self.forward("POST")
    def forward(self, method):
        length = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(length) if length else None
        headers = {k: v for k, v in self.headers.items() if k.lower() not in ("host", "content-length")}
        # Prüfe zuerst Strata (8081), sonst llama.cpp (8080)
        target_port = 8081 if self.is_up(8081) else 8080
        url = f"http://127.0.0.1:{target_port}{self.path}"
        req = urllib.request.Request(url, data=body, headers=headers, method=method)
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
        except Exception as e:
            self.send_response(502)
            self.end_headers()
            self.wfile.write(str(e).encode())

    def is_up(self, port):
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/v1/models", timeout=0.3)
            return True
        except Exception:
            return False

    def log_message(self, *args):
        pass

class ThreadingHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True

if __name__ == "__main__":
    ThreadingHTTPServer(("127.0.0.1", 8085), RouterHandler).serve_forever()
