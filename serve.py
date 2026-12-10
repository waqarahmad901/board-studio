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
import socket
import socketserver
import time
import json
import os
import re
import threading
import urllib.error
import urllib.parse
import urllib.request
import webbrowser

ROOT = os.path.dirname(os.path.abspath(__file__))
FXDIR = os.path.join(ROOT, "effects")
PORT = 8770
PAGE = "board-studio.html"

# --- AI assistant -----------------------------------------------------------
# The browser never sees API keys: it posts to /api/ai and this server forwards
# to the chosen provider. Providers (pick one in the AI bar, or force a default
# with AI_PROVIDER=anthropic|gemini|ollama):
#   gemini    key: GEMINI_API_KEY / GOOGLE_API_KEY env, or gemini_key.txt
#   groq      key: GROQ_API_KEY env, or groq_key.txt
#   anthropic key: ANTHROPIC_API_KEY env, or claude_key.txt
#   ollama    local, no key. Host: OLLAMA_HOST (default 127.0.0.1:11434)
# Models: BOARD_GEMINI_MODEL, BOARD_GROQ_MODEL, BOARD_ANTHROPIC_MODEL, BOARD_OLLAMA_MODEL.
# Other knobs: BOARD_AI_TIMEOUT (s; cloud default 240, Ollama 600),
# BOARD_AI_THINKING (Gemini), BOARD_AI_NUM_CTX (Ollama).
ANTHROPIC_URL = "https://api.anthropic.com/v1/messages"
GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/models/%s:generateContent"
GROQ_BASE = os.environ.get("GROQ_BASE", "https://api.groq.com/openai/v1").rstrip("/")
DEFAULT_MODEL = {"anthropic": "claude-sonnet-5-5", "gemini": "gemini-3.8-flash", "groq": "llama-3.3-70b-versatile", "ollama": ""}
UA = "board-studio/1.0"      # some providers (Cloudflare) reject urllib's default agent
LABEL = {"anthropic": "Claude", "gemini": "Gemini", "groq": "Groq", "ollama": "Ollama (local)"}
# Pixel-art commands need little reasoning; omit Gemini thinking by default.
# Set BOARD_AI_THINKING=low if more reasoning is useful for complex prompts.
AI_THINKING = os.environ.get("BOARD_AI_THINKING", "none").strip().lower()
# the system prompt + board state is ~5k tokens; Ollama's default 4096 would truncate it
NUM_CTX = int(os.environ.get("BOARD_AI_NUM_CTX", "16384"))


def _key(envs, fname):
    for e in envs:
        k = os.environ.get(e, "").strip()
        if k:
            return k
    p = os.path.join(ROOT, fname)
    if os.path.exists(p):
        with open(p, encoding="utf-8") as f:
            return f.read().strip()
    return ""


def api_key(provider):
    if provider == "anthropic":
        return _key(["ANTHROPIC_API_KEY"], "claude_key.txt")
    if provider == "gemini":
        return _key(["GEMINI_API_KEY", "GOOGLE_API_KEY"], "gemini_key.txt")
    if provider == "groq":
        return _key(["GROQ_API_KEY"], "groq_key.txt")
    return ""


def ollama_host():
    h = os.environ.get("OLLAMA_HOST", "").strip() or "127.0.0.1:11434"
    if "://" not in h:
        h = "http://" + h
    return h.replace("//0.0.0.0", "//127.0.0.1").rstrip("/")


def ollama_models():
    """installed model names, or None if Ollama isn't reachable"""
    try:
        with urllib.request.urlopen(ollama_host() + "/api/tags", timeout=0.8) as r:
            return [m.get("name", "") for m in json.load(r).get("models", [])]
    except Exception:
        return None


_groq_cache = {"t": 0, "models": None}
_GROQ_SKIP = ("whisper", "tts", "playai", "orpheus", "guard", "moderation", "embed", "safeguard", "compound")


def groq_models():
    """chat-capable model ids from Groq (cached 5 min); None if the lookup fails"""
    if time.time() - _groq_cache["t"] < 300 and _groq_cache["models"] is not None:
        return _groq_cache["models"]
    try:
        req = urllib.request.Request(GROQ_BASE + "/models", headers={
            "Authorization": "Bearer " + api_key("groq"), "User-Agent": UA})
        with urllib.request.urlopen(req, timeout=4) as r:
            ids = sorted(m["id"] for m in json.load(r).get("data", [])
                         if not any(x in m["id"].lower() for x in _GROQ_SKIP))
    except Exception as e:
        print("[AI] couldn't list Groq models:", e)
        return None
    _groq_cache.update(t=time.time(), models=ids)
    return ids


def ai_model(provider):
    m = os.environ.get("BOARD_%s_MODEL" % provider.upper(), "").strip() or DEFAULT_MODEL[provider]
    if provider == "ollama" and not m:
        have = [n for n in (ollama_models() or []) if "embed" not in n]
        m = have[0] if have else "smallthinker"
    return m


def ai_timeout(provider):
    v = os.environ.get("BOARD_AI_TIMEOUT", "").strip()
    return int(v) if v else (600 if provider == "ollama" else 240)


def ai_status():
    provs = []
    for p in ("gemini", "anthropic"):
        if api_key(p):
            provs.append({"id": p, "label": LABEL[p], "model": ai_model(p)})
    if api_key("groq"):
        dm = ai_model("groq")
        ms = groq_models() or [dm]
        for n in sorted(ms, key=lambda x: (x != dm, x)):
            provs.append({"id": "groq", "label": LABEL["groq"], "model": n})
    have = ollama_models()
    if have is not None:
        for n in have:
            if "embed" not in n:
                provs.append({"id": "ollama", "label": LABEL["ollama"], "model": n})
    want = os.environ.get("AI_PROVIDER", "").strip().lower()
    pick = next((p for p in provs if p["id"] == want), provs[0] if provs else None)
    if pick:                                                  # honour BOARD_<P>_MODEL if it's in the list
        pick = next((p for p in provs if p["id"] == pick["id"] and p["model"] == ai_model(pick["id"])), pick)
    return {"ready": bool(provs), "providers": provs,
            "default": {"id": pick["id"], "model": pick["model"]} if pick else {}}


def _post_json(url, headers, payload, timeout):
    req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"),
                                 method="POST", headers=dict(headers, **{"content-type": "application/json", "User-Agent": UA}))
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)


def _err_body(e):
    try:
        return json.loads(e.read() or b"{}")
    except Exception:
        return {}


def ai_call(system, messages, provider, model=None):
    model, to = model or ai_model(provider), ai_timeout(provider)
    if provider == "ollama":
        # reasoning models ("smallthinker", "deepseek-r1", "qwq"...) think out loud first, which a JSON
        # constraint would suppress -> let them write freely; the studio extracts the JSON afterwards.
        fmt = os.environ.get("BOARD_OLLAMA_FORMAT", "").strip().lower()
        thinker = re.search(r"think|r1|qwq|reason", model.lower()) is not None
        payload = {
            "model": model, "stream": False,
            "messages": [{"role": "system", "content": system}] +
                        [{"role": m.get("role", "user"), "content": m.get("content", "")} for m in messages],
            "options": {"num_ctx": NUM_CTX, "temperature": 0.4, "num_predict": 12000 if thinker else 8000}}
        if fmt == "json" or (fmt != "none" and not thinker):
            payload["format"] = "json"
        data = _post_json(ollama_host() + "/api/chat", {}, payload, to)
        return re.sub(r"<think>[\s\S]*?</think>", "", (data.get("message") or {}).get("content", ""))
    if provider == "gemini":
        cfg = {"maxOutputTokens": 16000, "responseMimeType": "application/json"}
        if AI_THINKING not in ("", "none"):
            cfg["thinkingConfig"] = {"thinkingLevel": AI_THINKING}
        body = {
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": [{"role": "model" if m.get("role") == "assistant" else "user",
                          "parts": [{"text": m.get("content", "")}]} for m in messages],
            "generationConfig": cfg}
        hdr = {"x-goog-api-key": api_key("gemini")}
        try:
            data = _post_json(GEMINI_URL % model, hdr, body, to)
        except urllib.error.HTTPError as e:
            if e.code == 400 and "thinkingConfig" in cfg:      # model doesn't take that field: retry plain
                print("[AI] model rejected thinkingConfig, retrying without it")
                del cfg["thinkingConfig"]
                data = _post_json(GEMINI_URL % model, hdr, body, to)
            else:
                raise
        cands = data.get("candidates") or []
        if not cands:
            why = (data.get("promptFeedback") or {}).get("blockReason", "empty response")
            raise RuntimeError("Gemini returned nothing (%s)" % why)
        parts = (cands[0].get("content") or {}).get("parts") or []
        return "".join(p.get("text", "") for p in parts if not p.get("thought"))
    if provider == "groq":
        body = {"model": model, "temperature": 0.4, "max_completion_tokens": 8000,
                "response_format": {"type": "json_object"},
                "messages": [{"role": "system", "content": system}] +
                            [{"role": m.get("role", "user"), "content": m.get("content", "")} for m in messages]}
        hdr = {"Authorization": "Bearer " + api_key("groq")}
        try:
            data = _post_json(GROQ_BASE + "/chat/completions", hdr, body, to)
        except urllib.error.HTTPError as e:
            if e.code == 400 and "response_format" in json.dumps(_err_body(e)):   # model has no JSON mode
                print("[AI] model has no JSON mode, retrying without it")
                del body["response_format"]
                data = _post_json(GROQ_BASE + "/chat/completions", hdr, body, to)
            else:
                raise
        txt = ((data.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
        return re.sub(r"<think>[\s\S]*?</think>", "", txt)
    data = _post_json(ANTHROPIC_URL, {"x-api-key": api_key("anthropic"), "anthropic-version": "2023-06-01"}, {
        "model": model, "max_tokens": 8000, "system": system, "messages": messages}, to)
    return "".join(b.get("text", "") for b in data.get("content", []) if b.get("type") == "text")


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
        if path == "/api/ai/status":
            return self.send_json(ai_status())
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

    def do_POST(self):
        path = urllib.parse.urlparse(self.path).path
        if path != "/api/ai":
            return self.send_json({"error": "bad path"}, 400)
        st = ai_status()
        if not st["ready"]:
            return self.send_json({"error": "No AI available. Put a Gemini key in gemini_key.txt (or Claude key in "
                                            "claude_key.txt) next to serve.py, or start Ollama, then restart."}, 400)
        p = "?"
        try:
            n = int(self.headers.get("Content-Length", "0"))
            if n < 0 or n > 20 * 1024 * 1024:
                return self.send_json({"error": "AI request is too large (maximum 20 MB)."}, 413)
            req = json.loads(self.rfile.read(n) or b"{}")
            ids = [x["id"] for x in st["providers"]]
            p = req.get("provider") if req.get("provider") in ("anthropic", "gemini", "groq", "ollama") else st["default"]["id"]
            if p not in ids:
                return self.send_json({"error": "%s isn't available (no API key / not running)." % LABEL.get(p, p)}, 400)
            m = req.get("model") if p in ("ollama", "groq") and re.fullmatch(r"[\w.:/-]{1,100}", req.get("model") or "") else None
            m = m or (st["default"]["model"] if p == st["default"].get("id") else ai_model(p))
            print("[AI] -> %s %s ..." % (p, m), flush=True)
            t0 = time.time()
            text = ai_call(req.get("system", ""), req.get("messages", []), p, m)
            print("[AI] ok in %.1fs" % (time.time() - t0), flush=True)
        except urllib.error.HTTPError as e:
            try:
                err = json.load(e).get("error", {})
                msg = err.get("message", "") if isinstance(err, dict) else str(err)
            except Exception:
                msg = ""
            if p == "ollama" and e.code == 404:
                msg += " — pull it first:  ollama pull <model>"
            print("[AI] HTTP %d: %s" % (e.code, msg), flush=True)
            return self.send_json({"error": "%s %d: %s" % (LABEL.get(p, p), e.code, msg)}, 502)
        except ValueError as e:
            print("[AI] invalid request:", str(e), flush=True)
            return self.send_json({"error": str(e)}, 400)
        except (socket.timeout, TimeoutError) as e:
            return self.ai_timeout_reply(p)
        except urllib.error.URLError as e:
            if isinstance(e.reason, (socket.timeout, TimeoutError)):
                return self.ai_timeout_reply(p)
            print("[AI] unreachable:", e.reason, flush=True)
            if p == "ollama":
                return self.send_json({"error": "Can't reach Ollama at %s — is it running? (start the Ollama app "
                                                "or run: ollama serve)" % ollama_host()}, 502)
            return self.send_json({"error": "Can't reach %s (%s). Check your internet/VPN/proxy."
                                            % (LABEL.get(p, p), e.reason)}, 502)
        except Exception as e:
            print("[AI] ERROR:", repr(e), flush=True)
            return self.send_json({"error": str(e)}, 502)
        return self.send_json({"text": text})

    def ai_timeout_reply(self, p):
        print("[AI] TIMEOUT after %ds" % ai_timeout(p), flush=True)
        tip = ("a bigger/slower local model may need BOARD_AI_TIMEOUT higher, or try a smaller model"
               if p == "ollama" else "check your internet/VPN/proxy can reach the provider")
        return self.send_json({"error": "No answer from %s within %d s — %s."
                                        % (LABEL.get(p, p), ai_timeout(p), tip)}, 504)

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
    class Srv(socketserver.ThreadingTCPServer):      # AI calls take seconds; don't block the UI
        allow_reuse_address = True
        daemon_threads = True
    url = "http://127.0.0.1:%d/%s" % (PORT, PAGE)
    try:
        with Srv(("127.0.0.1", PORT), Handler) as srv:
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
