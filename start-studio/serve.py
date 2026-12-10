#!/usr/bin/env python3
"""
Board Studio launcher.

Serves board-studio.html on localhost and stores custom effects as REAL FILES
in the ./effects folder, so they survive clearing browser data, can be backed
up or copied to another PC, and can be edited/deleted straight from Explorer.

Run it by double-clicking start-studio.bat (or: python serve.py).
Stdlib only - nothing to install.
"""
import http.server
import socketserver
import json
import os
import re
import threading
import urllib.parse
import webbrowser

ROOT = os.path.dirname(os.path.abspath(__file__))
FXDIR = os.path.join(ROOT, "effects")
PORT = 8770
PAGE = "board-studio.html"

# keep filenames safe; the real effect name is stored inside the json
UNSAFE = re.compile(r"[^A-Za-z0-9 _.()\-]+")


def fx_path(name):
    safe = UNSAFE.sub("_", name).strip() or "unnamed"
    return os.path.join(FXDIR, safe + ".json")


def read_all():
    out = []
    if not os.path.isdir(FXDIR):
        return out
    for fn in sorted(os.listdir(FXDIR)):
        if not fn.lower().endswith(".json"):
            continue
        try:
            with open(os.path.join(FXDIR, fn), encoding="utf-8") as f:
                r = json.load(f)
            out.append({k: r.get(k) for k in
                        ("name", "w", "h", "nFrames", "repeat", "speed")})
        except Exception:
            pass          # skip anything unreadable rather than failing the list
    return out


class Handler(http.server.SimpleHTTPRequestHandler):
    def __init__(self, *a, **kw):
        super().__init__(*a, directory=ROOT, **kw)

    def send_json(self, obj, code=200):
        body = json.dumps(obj).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def api_name(self, path):
        return urllib.parse.unquote(path[len("/api/effects/"):])

    def do_GET(self):
        path = urllib.parse.urlparse(self.path).path
        if path == "/api/effects":
            return self.send_json(read_all())
        if path.startswith("/api/effects/"):
            fp = fx_path(self.api_name(path))
            if not os.path.exists(fp):
                return self.send_json({"error": "not found"}, 404)
            try:
                with open(fp, encoding="utf-8") as f:
                    return self.send_json(json.load(f))
            except Exception as e:
                return self.send_json({"error": str(e)}, 500)
        return super().do_GET()

    def do_PUT(self):
        path = urllib.parse.urlparse(self.path).path
        if not path.startswith("/api/effects/"):
            return self.send_json({"error": "bad path"}, 400)
        name = self.api_name(path)
        try:
            n = int(self.headers.get("Content-Length", "0"))
            rec = json.loads(self.rfile.read(n) or b"{}")
        except Exception as e:
            return self.send_json({"error": str(e)}, 400)
        rec["name"] = name
        os.makedirs(FXDIR, exist_ok=True)
        try:
            with open(fx_path(name), "w", encoding="utf-8") as f:
                json.dump(rec, f)
        except Exception as e:
            return self.send_json({"error": str(e)}, 500)
        return self.send_json({"ok": True})

    def do_DELETE(self):
        path = urllib.parse.urlparse(self.path).path
        if not path.startswith("/api/effects/"):
            return self.send_json({"error": "bad path"}, 400)
        fp = fx_path(self.api_name(path))
        try:
            if os.path.exists(fp):
                os.remove(fp)
        except Exception as e:
            return self.send_json({"error": str(e)}, 500)
        return self.send_json({"ok": True})

    def log_message(self, *args):
        pass          # keep the console clean


if __name__ == "__main__":
    os.makedirs(FXDIR, exist_ok=True)
    socketserver.TCPServer.allow_reuse_address = True
    url = "http://127.0.0.1:%d/%s" % (PORT, PAGE)
    try:
        with socketserver.TCPServer(("127.0.0.1", PORT), Handler) as srv:
            print("=" * 58)
            print(" Board Studio is running")
            print("   " + url)
            print(" Effects are saved as files in:")
            print("   " + FXDIR)
            print(" Keep this window open. Close it to stop the studio.")
            print("=" * 58)
            threading.Timer(0.8, lambda: webbrowser.open(url)).start()
            srv.serve_forever()
    except OSError as e:
        print("Could not start on port %d: %s" % (PORT, e))
        print("The studio may already be running - check your browser at:")
        print("   " + url)
        input("Press Enter to close...")
    except KeyboardInterrupt:
        print("\nStopped.")
