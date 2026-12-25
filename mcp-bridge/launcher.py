"""Seestar app launcher: a tiny background helper so Claude can start, stop and restart the app while you are away.

It does exactly three things and nothing else: start the app (in real scope mode), stop it, and say whether it is
running. It listens only on this PC (127.0.0.1:8766) and every command must carry the secret key in launcher_key.txt,
which is made the first time it runs. It cannot run any other program or command.

Install once (from the PC): double-click install-launcher.bat in this folder. It then starts by itself every time you sign in to Windows.
Remove with uninstall-launcher.bat.
"""
import hmac, json, os, secrets, socket, subprocess, sys, time, urllib.error, urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))    # the app folder
HOST, PORT = "127.0.0.1", 8766
sys.path.insert(0, os.path.join(ROOT, "backend"))
import settings  # noqa: E402
APP_PORT = int(settings.load().get("port", 8765))
KEY_FILE = os.path.join(ROOT, "launcher_key.txt")
LOG = os.path.join(ROOT, "launcher.log")


def _log(msg):
    try:
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + msg + "\n")
        if os.path.getsize(LOG) > 200_000:
            os.replace(LOG, LOG + ".old")
    except OSError:
        pass


def _key():
    if not os.path.exists(KEY_FILE):
        with open(KEY_FILE, "w") as f:
            f.write(secrets.token_hex(24))
    return open(KEY_FILE).read().strip()


KEY = _key()


def app_up():
    try:
        with socket.create_connection((HOST, APP_PORT), timeout=1):
            return True
    except OSError:
        return False


def _python():
    exe = sys.executable
    if os.path.basename(exe).lower() == "pythonw.exe":
        cand = os.path.join(os.path.dirname(exe), "python.exe")
        if os.path.exists(cand):
            return cand
    return exe


def start_app():
    if app_up():
        return {"ok": True, "message": "The app is already running."}
    env = dict(os.environ, SEESTAR_MODE="alpaca")
    flags = 0
    if os.name == "nt":
        flags = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
    subprocess.Popen([_python(), os.path.join(ROOT, "desktop.py")], cwd=ROOT, env=env, creationflags=flags, close_fds=True)
    for _ in range(40):
        time.sleep(0.5)
        if app_up():
            return {"ok": True, "message": "The app has started (real scope mode)."}
    return {"ok": False, "error": "Started it, but it is not answering yet. Check again in a few seconds."}


def _port_owner():
    if os.name != "nt":
        return None
    out = subprocess.run(["netstat", "-ano", "-p", "TCP"], capture_output=True, text=True,
                         creationflags=subprocess.CREATE_NO_WINDOW).stdout
    for line in out.splitlines():
        p = line.split()
        if len(p) >= 5 and p[3] == "LISTENING" and p[1].endswith(f"127.0.0.1:{APP_PORT}"):
            return p[4]
    return None


def stop_app(force):
    if not app_up():
        return {"ok": True, "message": "The app was not running."}
    try:   # polite way first: the app checks for a running playlist and releases the scope itself
        req = urllib.request.Request(f"http://{HOST}:{APP_PORT}/api/quit", data=json.dumps({"force": bool(force)}).encode(),
                                     headers={"Content-Type": "application/json"}, method="POST")
        urllib.request.urlopen(req, timeout=5).read()
    except urllib.error.HTTPError as e:
        if e.code == 409:
            return {"ok": False, "busy": True, "error": json.loads(e.read().decode() or "{}").get("error", "The app is busy.")}
    except Exception:
        pass
    for _ in range(20):
        time.sleep(0.5)
        if not app_up():
            return {"ok": True, "message": "The app has stopped."}
    pid = _port_owner()          # last resort: only the program that is listening on the app's own port
    if pid and force:
        subprocess.run(["taskkill", "/PID", pid, "/T", "/F"], capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW)
        time.sleep(1)
        return {"ok": not app_up(), "message": "The app was closed by force."}
    return {"ok": False, "error": "The app did not close. Ask again with force."}


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, obj):
        b = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def _handle(self):
        host = (self.headers.get("Host") or "").split(":")[0]
        if host not in ("127.0.0.1", "localhost"):
            return self._send(403, {"ok": False, "error": "no"})
        if not hmac.compare_digest(self.headers.get("X-Key", ""), KEY):
            _log(f"refused {self.command} {self.path} (wrong key)")
            return self._send(401, {"ok": False, "error": "wrong key"})
        n = int(self.headers.get("Content-Length") or 0)
        try:
            body = json.loads(self.rfile.read(n) or b"{}") if n else {}
        except ValueError:
            body = {}
        force = bool(body.get("force"))
        path = self.path.split("?")[0]
        _log(f"{self.command} {path} force={force}")
        try:
            if path == "/status":
                return self._send(200, {"ok": True, "app_running": app_up(), "launcher": "ok"})
            if path == "/start":
                return self._send(200, start_app())
            if path == "/stop":
                return self._send(200, stop_app(force))
            if path == "/restart":
                r = stop_app(force)
                if not r.get("ok"):
                    return self._send(200, r)
                time.sleep(1)
                return self._send(200, start_app())
        except Exception as e:
            _log(f"error {e!r}")
            return self._send(500, {"ok": False, "error": str(e)})
        self._send(404, {"ok": False, "error": "unknown command"})

    do_GET = do_POST = _handle


if __name__ == "__main__":
    srv = ThreadingHTTPServer((HOST, PORT), H)
    _log(f"launcher listening on {HOST}:{PORT}")
    srv.serve_forever()
