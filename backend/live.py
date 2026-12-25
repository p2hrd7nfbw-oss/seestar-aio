"""Live view workaround: a loop of short exposures over Alpaca, each shown as soon as it arrives (nothing is saved).
This is not video. The camera works in discrete exposures, so the rate is roughly one frame per (exposure + readout)."""
import threading, time


class LiveView:
    """Live view: takes short exposures over and over on a background thread so you can frame and focus. Keeps the latest picture as a PNG for the page to fetch."""
    def __init__(self, scope):
        """scope is the connected scope object that takes the pictures."""
        self.scope = scope
        self.state = {"running": False, "exposure_s": 1.0, "gain": None, "frames": 0, "fps": 0.0, "error": None, "started": 0, "timing": None}
        self.png, self.png_t, self.seq = None, 0.0, 0
        self._stop = threading.Event()
        self._thread = None

    def start(self, exposure_s=1.0, gain=None):
        """Start taking live pictures (exposure in seconds, optional gain). Refuses if the scope is not connected or is busy capturing; restarts if already running."""
        if self.state["running"]:
            self.stop()
        st = self.scope.status()
        if not st.get("connected"):
            raise RuntimeError("Telescope not connected")
        if st.get("capturing"):
            raise RuntimeError("Stop the capture first")
        lo, hi = self.scope.exposure_limits()
        exposure_s = float(min(max(float(exposure_s), lo), min(hi, 10.0)))  # live view is for short exposures
        self._stop.clear()
        self.state.update(running=True, exposure_s=exposure_s, gain=gain, frames=0, fps=0.0, error=None, started=time.time())
        self._thread = threading.Thread(target=self._run, args=(exposure_s, gain), daemon=True)
        self._thread.start()

    def stop(self):
        """Stop the live loop and wait (up to 15 s) for its thread to finish."""
        self._stop.set()
        if self._thread and self._thread is not threading.current_thread():
            self._thread.join(timeout=15)
        self.state["running"] = False

    def _run(self, exposure_s, gain):
        """The live loop (runs on its own thread): expose, convert to a preview PNG, store it, update the frame counter and rate, until stopped or an error occurs."""
        t0, n = time.time(), 0
        try:
            if gain is not None:
                self.scope.set_gain(int(gain))
            while not self._stop.is_set():
                timing = {}
                png = self.scope.live_png(exposure_s, timing=timing)
                if self._stop.is_set():
                    break
                self.png, self.png_t = png, time.time()
                self.seq += 1
                n += 1
                self.state["frames"] = n
                self.state["timing"] = timing or None
                dt = time.time() - t0
                if dt > 3:
                    self.state["fps"] = round(n / dt, 2)
                    t0, n = time.time(), 0
        except Exception as e:
            self.state["error"] = str(e)
        finally:
            self.state["running"] = False
