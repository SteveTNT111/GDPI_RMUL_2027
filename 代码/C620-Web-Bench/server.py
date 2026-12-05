"""Serve the C620 bench UI over loopback."""
import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
from threading import Thread
from urllib.parse import quote, urlsplit
import webbrowser

from bench import Bench, BenchError

WEB = Path(__file__).resolve().parent / "web"
MANUALS = {
    "/manuals/dm4310-v11.pdf": "DM-J4310-2EC V1.1 减速电机使用说明书 V1.3 2026-09-14.pdf",
    "/manuals/dm4310-v12.pdf": "DM-J4310-2EC V1.2 减速电机使用说明书 V1.4 2026-09-14.pdf",
}
ASSETS = {
    "/": ("index.html", "text/html"),
    "/app.css": ("app.css", "text/css"),
    "/app.js": ("app.js", "text/javascript"),
}


class Handler(BaseHTTPRequestHandler):
    def reply(self, status, content, mime="application/json"):
        self.send_response(status)
        self.send_header("Content-Type", mime if mime == "application/pdf" else f"{mime}; charset=utf-8")
        self.send_header("Content-Length", str(len(content)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'self'; frame-ancestors 'none'")
        self.end_headers()
        try:
            self.wfile.write(content)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def json(self, status, value):
        self.reply(status, json.dumps(value, ensure_ascii=False).encode("utf-8"))

    @property
    def path_only(self):
        return urlsplit(self.path).path

    def allowed_host(self):
        if self.headers.get("Host") == self.server.host_header:
            return True
        self.json(403, {"error": f"请使用 {self.server.origin} 打开测试台。"})
        return False

    def do_GET(self):
        if not self.allowed_host():
            return
        if self.path_only == "/api/status":
            self.json(200, self.server.bench.status())
        elif self.path_only in MANUALS:
            filename = MANUALS[self.path_only]
            manual = WEB.parent / "manuals" / filename
            if manual.is_file():
                self.reply(200, manual.read_bytes(), "application/pdf")
            else:
                self.send_response(302)
                upstream = "https://github.com/dmBots/DM-J4310-2EC/blob/master/manual/"
                self.send_header("Location", upstream + quote(filename))
                self.send_header("Content-Length", "0")
                self.end_headers()
        elif self.path_only in ASSETS:
            filename, mime = ASSETS[self.path_only]
            self.reply(200, (WEB / filename).read_bytes(), mime)
        else:
            self.json(404, {"error": "页面不存在。"})

    def do_POST(self):
        if not self.allowed_host():
            return
        if self.headers.get("Origin") != self.server.origin:
            self.json(403, {"error": "请从本机测试台页面操作。"})
            return
        if self.headers.get_content_type() != "application/json":
            self.json(415, {"error": "请求需为 JSON。"})
            return
        bench = self.server.bench
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 1024:
                raise ValueError
            data = json.loads(self.rfile.read(length))
            if not isinstance(data, dict):
                raise ValueError
        except (ValueError, UnicodeError):
            self.json(400, {"error": "请求参数无效。"})
            return
        try:
            if self.path_only == "/api/connect":
                bench.connect(data.get("channel"))
            elif self.path_only == "/api/disconnect":
                bench.disconnect()
            elif self.path_only == "/api/pulse":
                bench.start_pulse(data.get("id"), data.get("raw"), data.get("duration"))
            elif self.path_only == "/api/speed":
                bench.start_speed(data.get("id"), data.get("raw"), data.get("rpm"), data.get("owner"))
            elif self.path_only == "/api/keepalive":
                bench.keepalive(data.get("owner"))
                self.reply(204, b"")
                return
            elif self.path_only == "/api/zero":
                bench.stop(data.get("id"))
            else:
                self.json(404, {"error": "操作不存在。"})
                return
        except (BenchError, OSError) as exc:
            self.json(409, {"error": str(exc)})
            return
        self.json(200, bench.status())

    def log_message(self, fmt, *args):
        if self.path_only.startswith("/api/"):
            return
        super().log_message(fmt, *args)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=18765)
    parser.add_argument("--open", action="store_true", help="Open the bench in the default browser")
    args = parser.parse_args()
    try:
        server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    except OSError as exc:
        parser.exit(1, f"Could not start the local server: {exc}\n")
    with server:
        server.host_header = f"127.0.0.1:{server.server_port}"
        server.origin = f"http://{server.host_header}"
        server.bench = Bench()
        print(f"C620 web bench: {server.origin}/", flush=True)
        if args.open:
            Thread(target=webbrowser.open, args=(server.origin,), daemon=True).start()
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            server.bench.close()


if __name__ == "__main__":
    main()
