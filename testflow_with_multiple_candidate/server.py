from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from urllib.parse import unquote, urlsplit
import mimetypes

ROOT = Path(__file__).resolve().parents[1]
CSP = "default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; font-src 'self' data:; connect-src 'self'; form-action 'self'; frame-src 'none'; base-uri 'none'"


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_GET(self):
        name = unquote(urlsplit(self.path).path).lstrip('/') or 'start.html'
        base = ROOT / 'fixtures'
        path = base / 'fixture.js' if name == 'fixture.js' else base / 'pages' / name
        path = path.resolve()
        if not path.is_relative_to(base.resolve()) or not path.is_file():
            self.send_error(404)
            return
        if path.suffix.lower() not in ['.html', '.js', '.css', '.png', '.gif', '.jpg', '.jpeg', '.svg', '.woff', '.woff2', '.ttf']:
            self.send_error(404)
            return
        self.respond(path.read_bytes(), mimetypes.guess_type(path.name)[0] or 'application/octet-stream')

    def do_POST(self):
        self.send_error(405)

    def respond(self, content, kind):
        self.send_response(200)
        self.send_header('Content-Type', kind)
        self.send_header('Content-Length', str(len(content)))
        self.send_header('Content-Security-Policy', CSP)
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.end_headers()
        self.wfile.write(content)


@contextmanager
def serve(port=0):
    server = ThreadingHTTPServer(('127.0.0.1', port), Handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f'http://127.0.0.1:{server.server_port}'
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
