"""Simulated Seestar. Same interface as alpaca_link.AlpacaTelescope so the whole
app can be built and tested at a desk, in daylight or under clouds."""
import time, threading
from pngutil import synthetic_frame, auto_stretch, png_gray

SLEW_DEG_PER_S = 6.0
FOV_DEG = (2.8, 1.6)  # approx telephoto field (width, height)


class SimTelescope:
    """A pretend Seestar for trying the app with no hardware: it slews, tracks, focuses and makes synthetic star frames. Has the same methods as the real scope object."""
    kind = "simulator"

    def __init__(self):
        """Start disconnected, pointing at RA 10, Dec 40, with a full battery and 10 s exposures."""
        self.connected = False
        self.ra, self.dec = 10.0, 40.0
        self._goto = None
        self.tracking = False
        self.battery = 100.0
        self.frames = 0
        self.target = None
        self.exposure_s, self.gain = 10, 80
        self.frame_limit = 0
        self.capturing = False
        self._t = time.time()
        self._lock = threading.Lock()

    def _tick(self):
        """Advance the simulation to now: move the scope toward its slew target at SLEW_DEG_PER_S, drain the battery and count captured frames."""
        now = time.time()
        dt, self._t = now - self._t, now
        if self._goto:
            gra, gdec = self._goto
            dra, ddec = gra - self.ra, gdec - self.dec
            dist = (dra ** 2 + ddec ** 2) ** 0.5
            step = SLEW_DEG_PER_S * dt
            if dist <= step:
                self.ra, self.dec, self._goto, self.tracking = gra, gdec, None, True
            else:
                self.ra += dra / dist * step
                self.dec += ddec / dist * step
        if self.connected:
            self.battery = max(0.0, self.battery - dt * (100 / (9 * 3600)))  # ~9 h
            if self.capturing and not self._goto:
                self.frames = int(self.frames_base + (now - self.cap_start) / self.exposure_s)
                if self.frame_limit and self.frames >= self.frame_limit:
                    self.frames, self.capturing = self.frame_limit, False  # finished the requested count

    def connect(self):
        """Pretend to connect (always succeeds)."""
        self.connected = True
        return True

    def disconnect(self):
        """Disconnect and stop any slew or capture."""
        self.connected, self.capturing, self._goto = False, False, None

    def frame_png(self, r_gain=1.0, b_gain=1.0):
        """Latest preview picture (the simulator ignores the colour gains)."""
        return self.preview_png()

    def status(self):
        """Current state in the same shape the real scope reports: position, slewing, tracking, battery, frames, capture phase and so on."""
        with self._lock:
            self._tick()
            return {"kind": self.kind, "connected": self.connected, "ra": self.ra, "dec": self.dec,
                    "slewing": bool(self._goto), "tracking": self.tracking,
                    "battery": round(self.battery, 1), "frames": self.frames,
                    "target": self.target, "capturing": self.capturing,
                    "phase": "exposing" if self.capturing and not self._goto else "",
                    "phase_t": (getattr(self, "cap_start", 0) + (self.frames - getattr(self, "frames_base", 0)) * (self.exposure_s or 1)) if self.capturing else 0,
                    "frame_limit": self.frame_limit,
                    "exposure_s": self.exposure_s, "gain": self.gain, "fov": FOV_DEG}

    def slew(self, ra, dec, name=None, solve=False):
        """Start moving to RA/Dec (degrees). Stops tracking and capturing and resets the frame counter."""
        with self._lock:
            self._tick()
            self._goto, self.tracking, self.target = (ra, dec), False, name
            self.capturing, self.frames = False, 0

    def configure_solver(self, astap_exe):
        """Does nothing: the simulator does not plate-solve."""
        pass  # simulator doesn't plate-solve

    def solve_status(self):
        """Always None: the simulator never has a solve in progress."""
        return None  # simulator has no solve in progress

    def select_camera(self, name):
        """Simulator: acknowledge camera switch (always telephoto; wide not simulated)."""
        if name not in ("telephoto", "wide"):
            raise ValueError(f"Unknown camera '{name}'")
        return {"camera": name, "fov": list(FOV_DEG), "focuser_max": self.focus_max, "focuser_position": self.focus_pos}

    def camera_info(self):
        """The simulator only has the telephoto camera."""
        return {"cameras": [{"name": "telephoto", "available": True}], "active": "telephoto"}

    def devices_info(self):
        """Device list for the Devices panel: telescope, telephoto camera and focuser connected; the wide-angle ones reported unavailable."""
        return [
            {"id": "telescope",    "label": "Telescope",           "connected": True,  "error": None, "facts": {}},
            {"id": "camera_tele",  "label": "Camera (telephoto)",  "connected": True,  "error": None, "facts": {"sensor": "3840×2160", "gain_range": "0–600", "exp_range": "0.0001–60 s"}},
            {"id": "camera_wide",  "label": "Camera (wide angle)", "connected": False, "error": "Simulator: wide camera not available", "facts": {}},
            {"id": "focuser_tele", "label": "Focuser (telephoto)", "connected": True,  "error": None, "facts": {"range": f"0–{self.focus_max}", "position": self.focus_pos}},
            {"id": "focuser_wide", "label": "Focuser (wide angle)","connected": False, "error": "Simulator: wide focuser not available", "facts": {}},
            {"id": "dew_heater",   "label": "Dew heater (switch)", "connected": True,  "error": None, "facts": {"state": "on" if getattr(self, "_dew", False) else "off"}},
        ]

    def reconnect_device(self, device_id):
        """Not available in simulator mode (always raises)."""
        raise RuntimeError("Device reconnect is not available in simulator mode")

    def dew_status(self):
        """Simulated dew heater (just remembers on or off)."""
        return {"supported": True, "on": bool(getattr(self, "_dew", False)), "raw": "sim"}

    def dew_set(self, on):
        """Simulated dew heater switch."""
        self._dew = bool(on)
        return self.dew_status()

    def abort(self):
        """Stop the slew and any capture."""
        with self._lock:
            self._goto, self.capturing = None, False

    def set_filter(self, label):
        """Remember the chosen filter label."""
        self.filter = label

    def set_target_name(self, name, ra, dec):
        """Remember the target's name (position is ignored)."""
        self.target = name

    # ---- focuser (hidden best focus at 1350 so autofocus has something to find) ----
    BEST_FOCUS = 1350
    focus_pos, focus_max = 1000, 2600

    def focus_status(self):
        """Focuser position, range and a fixed temperature."""
        return {"position": self.focus_pos, "max": self.focus_max, "temp_c": 6.4, "moving": False}

    def focus_move(self, pos):
        """Move the focuser (clamped to its range) after a short delay and return the new position."""
        time.sleep(0.15)
        self.focus_pos = int(min(max(pos, 0), self.focus_max))
        return self.focus_pos

    def focus_halt(self):
        """Does nothing: simulated moves are instant."""
        pass

    def live_png(self, exposure_s, timing=None):
        """One live-view picture: waits about the exposure time, then returns a synthetic frame as PNG. `timing` (a dict) is filled with fake timings."""
        self._live_n = getattr(self, "_live_n", 0) + 1
        time.sleep(min(exposure_s, 2.0) + 0.1)
        if timing is not None:
            timing.update(put_s=0.0, wait_s=round(min(exposure_s, 2.0), 2), poll_n=1, image_s=0.1, render_s=0.0, total_s=round(min(exposure_s, 2.0) + 0.1, 2))
        return png_gray(auto_stretch(synthetic_frame(seed=self._live_n)))

    def set_gain(self, gain):
        """Set the camera gain."""
        self.gain = int(gain)

    def focus_grab(self, exposure_s=2):
        """A synthetic frame for focusing: blur grows with distance from BEST_FOCUS, so autofocus has something to find."""
        time.sleep(0.2)
        blur = 1.0 + abs(self.focus_pos - self.BEST_FOCUS) / 80.0
        return synthetic_frame(seed=42, blur=blur)

    def exposure_limits(self):
        """Shortest and longest exposure in seconds (0.0001 to 60)."""
        return 0.0001, 60.0

    def flat_median(self, exposure_s, gain=None):
        """Pretend light panel: brightness proportional to exposure (full scale at ~0.2 s)."""
        return min(65535.0, 2000 + exposure_s * 330000.0)

    def start_capture(self, exposure_s=None, gain=None, frames=0, calib=None):
        """Start capturing: sets exposure, gain and frame limit (0 = keep going). calib is 'dark', 'bias', 'flat' or None."""
        self.calib = calib
        with self._lock:
            self._tick()
            self.exposure_s = exposure_s or self.exposure_s
            self.gain = gain or self.gain
            self.frame_limit, self.frames, self.frames_base = int(frames or 0), 0, 0
            self.capturing, self.cap_start = True, time.time()

    def stop_capture(self):
        """Stop capturing."""
        with self._lock:
            self._tick()
            self.capturing = False

    def preview_png(self, r_gain=1.0, b_gain=1.0):
        """Latest frame, auto-stretched for display."""
        raw = synthetic_frame(seed=self.frames + 1)
        return png_gray(auto_stretch(raw))
