"""Serve the synthetic F09 sample and the project's installed Plotly bundle on loopback."""

from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
import sys

from plotly.offline import get_plotlyjs


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/":
            body = Path(__file__).with_name("index.html").read_bytes()
            mime = "text/html; charset=utf-8"
        elif self.path == "/plotly.js":
            body = get_plotlyjs().encode("utf-8")
            mime = "text/javascript; charset=utf-8"
        else:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


if __name__ == "__main__":
    with HTTPServer(("127.0.0.1", int(sys.argv[1]) if len(sys.argv) > 1 else 0), Handler) as server:
        print(f"http://127.0.0.1:{server.server_port}/", flush=True)
        server.serve_forever()
