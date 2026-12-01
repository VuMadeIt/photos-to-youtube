"""A tiny stand-in for the Google Photos website, enough to exercise the delete bot."""
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import unquote

PHOTO_PAGE = """<!doctype html><html><body>
<button aria-label="Share">s</button><button aria-label="Delete">🗑</button>
<aside id="info" hidden><h2>Info</h2><div>%(date)s</div><div class="name">%(name)s</div></aside>
<div role="dialog" hidden><button>Move to trash</button></div>
<div id="dlg" role="dialog" hidden><p>Move to trash?</p><button>Cancel</button><button id="ok">Move to trash</button></div>
<script>
document.addEventListener('keydown', e => { if (e.key === 'i') info.hidden = !info.hidden; });
document.querySelector('[aria-label=Delete]').onclick = () => { dlg.hidden = false; };
ok.onclick = async () => { await fetch('/api/delete/%(id)s', {method: 'POST'}); location.href = '/'; };
</script></body></html>"""

TRASH_PAGE = """<!doctype html><html><body><button id="e">Empty trash</button>
<div id="dlg" role="dialog" hidden><button>Cancel</button><button id="ok">Empty trash</button></div>
<script>e.onclick = () => dlg.hidden = false;
ok.onclick = async () => { await fetch('/api/empty', {method:'POST'}); dlg.hidden = true; };</script></body></html>"""


class FakePhotos:
    def __init__(self, items):
        self.items = dict(items)  # id -> filename
        self.unsearchable: set[str] = set()
        self.trash = {}
        self.emptied = False
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, body, ctype="text/html"):
                data = body.encode()
                self.send_response(200)
                self.send_header("Content-Type", ctype + "; charset=utf-8")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                path = unquote(self.path)
                if "/photo/" in path and not path.startswith("/search/search/"):
                    pid = path.rsplit("/", 1)[1]
                    if pid not in fake.items:
                        return self._send("<html>gone</html>")
                    return self._send(PHOTO_PAGE % {"id": pid, "name": fake.items[pid], "date": "Jul 14, 2023"})
                if path.startswith("/search/"):
                    q = path[len("/search/"):].lower()
                    # like the real site: a root <base href> and links relative to it
                    links = "".join(f'<a href="./search/{q}/photo/{i}">x</a>' for i, n in fake.items.items()
                                    if q in n.lower() and i not in fake.unsearchable)
                    return self._send(f'<html><head><base href="/"></head><body>{links}</body></html>')
                if path == "/trash":
                    return self._send(TRASH_PAGE)
                return self._send("<html><body>Photos</body></html>")

            def do_POST(self):
                if self.path.startswith("/api/delete/"):
                    pid = self.path.rsplit("/", 1)[1]
                    fake.trash[pid] = fake.items.pop(pid, None)
                elif self.path == "/api/empty":
                    fake.emptied = True
                self._send(json.dumps({"ok": True}), "application/json")

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
