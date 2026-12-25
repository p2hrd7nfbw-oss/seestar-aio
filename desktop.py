"""Opens the app in its own native desktop window (Edge WebView2 on Windows).
Run:  py desktop.py"""
import os, sys, threading, time, urllib.request

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "backend"))
import server  # noqa: E402
import webview  # noqa: E402  (pip install pywebview)

PORT = server.CFG.get("port", 8765)
URL = f"http://127.0.0.1:{PORT}/"

if os.environ.get("SEESTAR_RESTARTED"):
    # We were started by the old copy of the app as it closed: wait until it has let go of the port.
    import socket
    for _ in range(100):
        with socket.socket() as _s:
            _s.settimeout(0.3)
            if _s.connect_ex(("127.0.0.1", PORT)) != 0:
                break
        time.sleep(0.2)
    os.environ.pop("SEESTAR_RESTARTED", None)


class Api:
    """Exposed to the page as window.pywebview.api"""
    def open_live(self):
        webview.create_window("Seestar live view", URL + "live.html", width=960, height=600)


threading.Thread(target=lambda: server.app.run(host="127.0.0.1", port=PORT, use_reloader=False),
                 daemon=True).start()
for _ in range(50):  # wait for the server before opening the window
    try:
        urllib.request.urlopen(URL, timeout=0.5)
        break
    except Exception:
        time.sleep(0.2)

webview.create_window("All-in-One Seestar", URL, width=1500, height=900, min_size=(1100, 700), js_api=Api())
try:
    webview.start()  # returns when the window is closed
finally:
    server.shutdown_devices()  # release the Seestar so its own app can take over again
