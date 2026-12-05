"""
Local development server for VitalX Companion Web App.
Serving on http://localhost:8080 provides a browser Secure Context so
Chrome Web Bluetooth and Web Serial APIs work immediately for testing.
Optional --cert / --key flags enable HTTPS for LAN testing (e.g., iPhone Bluefy).
"""

import argparse
import http.server
import socketserver
import ssl
from pathlib import Path

PORT = 8080
WEBAPP_DIR = Path(__file__).resolve().parent


class Handler(http.server.SimpleHTTPRequestHandler):
    # Explicit MIME map prevents Windows Registry `text/plain` from breaking ES modules in Chrome
    extensions_map = {
        **http.server.SimpleHTTPRequestHandler.extensions_map,
        ".js": "application/javascript; charset=utf-8",
        ".mjs": "application/javascript; charset=utf-8",
        ".css": "text/css; charset=utf-8",
        ".html": "text/html; charset=utf-8",
    }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(WEBAPP_DIR), **kwargs)

    def end_headers(self):
        self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
        self.send_header("Pragma", "no-cache")
        super().end_headers()

    def do_GET(self):
        if self.path.split("?", 1)[0] == "/favicon.ico":
            self.send_response(204)
            self.end_headers()
            return
        super().do_GET()


class ReusableTCPServer(socketserver.TCPServer):
    allow_reuse_address = True


def main():
    parser = argparse.ArgumentParser(description="VitalX v2.2 Companion Web App local server")
    parser.add_argument("--host", default="127.0.0.1", help="Bind address (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=PORT, help=f"Listen port (default: {PORT})")
    parser.add_argument("--cert", type=str, default=None, help="Optional TLS certificate PEM path for HTTPS")
    parser.add_argument("--key", type=str, default=None, help="Optional TLS private key PEM path for HTTPS")
    args = parser.parse_args()

    if bool(args.cert) != bool(args.key):
        parser.error("--cert and --key must be provided together.")

    with ReusableTCPServer((args.host, args.port), Handler) as httpd:
        scheme = "http"
        if args.cert and args.key:
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            ctx.load_cert_chain(certfile=args.cert, keyfile=args.key)
            httpd.socket = ctx.wrap_socket(httpd.socket, server_side=True)
            scheme = "https"

        display_host = "localhost" if args.host == "127.0.0.1" else args.host
        print(f"VitalX Companion Web App serving at {scheme}://{display_host}:{args.port}")
        print("Press Ctrl+C to stop.")
        httpd.serve_forever()


if __name__ == "__main__":
    main()
