"""Seestar camera + filter wheel over Alpaca: exposure loop, FITS saving, live preview."""
import os, re, threading, time
from datetime import datetime, timezone

from alpaca_raw import AlpacaDevice, AlpacaError
from fits_util import write_fits, read_fits
from pngutil import debayer_preview, png_rgb, luminance_half
import quality


# Set by the server: called with every saved light frame so the live stacker can add it.
FRAME_HOOK = None
# Set by the server: called with (path, luminance picture) after a light frame is rated, to look for roofs and trees.
SKYLINE_HOOK = None


def _safe(name):
    """Turn a target name into a safe file/folder name (letters, digits, _ . - only); 'untargeted' if empty."""
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", name or "untargeted").strip("_") or "untargeted"


class SeestarCamera:
    """One of the scope's cameras (telephoto = 0, wide = 1) through Alpaca, with its filter wheel. Takes exposures in a background loop, saves each frame as FITS, hands it to the live stacker (FRAME_HOOK) and measures its quality (SKYLINE_HOOK also looks for roofs)."""
    def __init__(self, address, capture_dir, camera_no=0, filterwheel_no=0):
        # the wide camera is slower to answer than the telephoto, so it gets a longer per-call timeout
        """address is the scope's 'host:port', capture_dir where frames are saved. The wide camera gets a longer timeout because it answers more slowly."""
        self.cam = AlpacaDevice(address, "camera", camera_no, timeout=25 if camera_no == 1 else 10)
        self.fw = AlpacaDevice(address, "filterwheel", filterwheel_no)
        self.camera_no = camera_no
        self.capture_dir = capture_dir
        self.info = {}
        self.filter_names = []
        self.filter_index = None
        self.gain, self.exposure_s = None, 10.0
        self.frames, self.capturing, self.error = 0, False, None
        self.phase, self.phase_t, self.frame_limit = "", 0.0, 0
        self.last_quality = None
        self.last_path, self._preview, self._stop = None, None, threading.Event()
        self.last_raw, self.frame_limit = None, 0
        self._subframe, self._subframe_ok, self.subframe_error = None, None, None  # live-view crop (see ensure_live_subframe)
        self._temp = (0, None)
        self._thread = None
        self._target_label = None  # this session's folder/filename stem, resolved once in start_capture (see _resolve_target)

    # ---- setup ----
    def _step(self, label, fn, tries=3):
        """Run one connect step, retrying a slow/flaky call; on final failure say exactly which step and how long it waited."""
        last, t0 = None, time.time()
        for i in range(tries):
            try:
                return fn()
            except Exception as e:
                last = e
                if i < tries - 1:
                    time.sleep(1.5)
        raise RuntimeError(f"{label} failed after {tries} tries ({time.time() - t0:.0f}s): {last}")

    def connect(self):
        """Connect the camera, read its size, gain/exposure limits and Bayer pattern, then connect the filter wheel and read its filter names (a filter wheel problem does not stop the camera working)."""
        cam_name = "wide" if self.camera_no == 1 else "telephoto"
        self._step(f"{cam_name} camera 'connected'", lambda: self.cam.put("connected", Connected="true"))
        for p in ("cameraxsize", "cameraysize", "gain", "gainmin", "gainmax", "exposuremin", "exposuremax",
                  "bayeroffsetx", "bayeroffsety"):
            self.info[p] = self._step(f"{cam_name} camera property '{p}'", lambda p=p: self.cam.get(p))
        self.gain = self.info["gain"]
        try:
            self.fw.put("connected", Connected="true")
            self.filter_names = list(self.fw.get("names"))
            self.filter_index = self.fw.get("position")
        except Exception as e:  # filter wheel is optional
            self.error = f"filter wheel: {e}"

    # ---- dew heater (the scope offers it as camera "actions") ----
    @staticmethod
    def _truthy(v):
        """Turn whatever the scope sends back (True, 'true', '1', 1, a small JSON text) into True or False, or None if it is not clear."""
        if isinstance(v, bool):
            return v
        if isinstance(v, (int, float)):
            return bool(v)
        t = str(v).strip().strip('"').lower()
        if t in ("true", "1", "on", "yes", "enabled"):
            return True
        if t in ("false", "0", "off", "no", "disabled"):
            return False
        for key in ("enable", "enabled", "value", "result", "heater"):  # e.g. {"enable": true}
            if key in t:
                try:
                    import json
                    j = json.loads(str(v))
                    if isinstance(j, dict) and key in j:
                        return SeestarCamera._truthy(j[key])
                except Exception:
                    pass
        return None

    def dew_supported(self):
        """True if this scope has a dew heater (asks the scope: GetCameraIsSupportDewHeater)."""
        return self._truthy(self.cam.put("action", Action="GetCameraIsSupportDewHeater", Parameters=""))

    def dew_get(self):
        """Raw answer of GetDewHeaterEnable plus its on/off reading (None if unclear)."""
        raw = self.cam.put("action", Action="GetDewHeaterEnable", Parameters="")
        return raw, self._truthy(raw)

    def dew_send(self, param):
        """Send SetDewHeaterEnable with the given parameter text."""
        return self.cam.put("action", Action="SetDewHeaterEnable", Parameters=param)

    def temperature(self):
        """Sensor temperature in °C, or None. Cached for 10 seconds so status polling does not load the scope."""
        if time.time() - self._temp[0] > 10:  # cache so status polling doesn't hammer the telescope
            try:
                self._temp = (time.time(), self.cam.get("ccdtemperature"))
            except Exception:
                self._temp = (time.time(), None)
        return self._temp[1]

    def filter_name(self):
        """Name of the filter currently in the beam, or None if unknown."""
        if self.filter_index is None or not self.filter_names:
            return None
        return self.filter_names[self.filter_index] if 0 <= self.filter_index < len(self.filter_names) else None

    def set_filter(self, label):
        """label like 'LP (dual-band)', 'IR (UV/IR cut)', 'Dark'; matched on its first word."""
        key = (label or "").split()[0].lower()
        for i, n in enumerate(self.filter_names):
            if n.lower() == key:
                if i != self.filter_index:
                    self.fw.put("position", Position=i)
                    for _ in range(60):  # wheel reports -1 while moving
                        pos = self.fw.get("position")
                        if pos == i:
                            break
                        time.sleep(0.25)
                    self.filter_index = i
                return
        raise AlpacaError(f"No filter called '{label}'. Available: {self.filter_names}")

    # ---- single exposure for focusing / flat metering (not saved to disk) ----
    def expose_raw(self, duration, timing=None):
        """Take one exposure and return the raw sensor array. If `timing` (a dict) is given, fill it in
        with how long each step took: put_s (sending startexposure), wait_s (polling imageready, with
        poll_n polls), image_s (fetching the array). Useful for seeing where time actually goes."""
        if self.capturing:
            raise RuntimeError("Stop the capture first")
        duration = float(min(max(duration, self.info["exposuremin"]), self.info["exposuremax"]))
        t0 = time.time()
        self.cam.put("startexposure", Duration=duration, Light="true")
        t1 = time.time()
        end = t1 + duration + 30
        polls = 0
        while not self.cam.get("imageready"):
            polls += 1
            if time.time() > end:
                raise AlpacaError("Timed out waiting for the exposure")
            time.sleep(0.2)
        t2 = time.time()
        raw = self.cam.image()
        t3 = time.time()
        if timing is not None:
            timing.update(put_s=round(t1 - t0, 2), wait_s=round(t2 - t1, 2), poll_n=polls, image_s=round(t3 - t2, 2), total_s=round(t3 - t0, 2))
        return raw

    def expose_once(self, duration):
        """Take one exposure and return a half-resolution luminance array (float32)."""
        return luminance_half(self.expose_raw(duration), self.info["bayeroffsetx"], self.info["bayeroffsety"])

    # ---- subframe (sensor crop), used only to speed up live view ----
    # Confirmed on hardware: fetching the full-resolution image (~16 MB) is what made live view slow
    # (~28-33 s per frame regardless of exposure length), not the exposure or the network contention
    # fix from the previous build. Reading a smaller crop of the sensor should cut that in proportion
    # to its area. This is a new attempt and has NOT been confirmed on hardware yet: the Seestar's
    # Alpaca bridge may not support subframes at all, in which case we fall back to full frames.
    def _goto_full(self):
        """Set the camera to read the whole sensor."""
        w, h = int(self.info["cameraxsize"]), int(self.info["cameraysize"])
        self.cam.put("startx", StartX=0)
        self.cam.put("starty", StartY=0)
        self.cam.put("numx", NumX=w)
        self.cam.put("numy", NumY=h)
        self._subframe = (0, 0, w, h)

    def _goto_crop(self, w, h):
        """Set the camera to read a centred w x h crop (used for quick focus and live frames). Sets the size back to zero offset first, because the scope only accepts the change in that order."""
        x, y = (int(self.info["cameraxsize"]) - w) // 2, (int(self.info["cameraysize"]) - h) // 2
        # shrink first (valid from any prior offset only once startx/starty are back at 0), then offset
        self.cam.put("startx", StartX=0)
        self.cam.put("starty", StartY=0)
        self.cam.put("numx", NumX=w)
        self.cam.put("numy", NumY=h)
        self.cam.put("startx", StartX=x)
        self.cam.put("starty", StartY=y)
        self._subframe = (x, y, w, h)

    def ensure_live_subframe(self, frac=0.4):
        """Shrink the sensor readout to a centered crop, `frac` of each dimension, for live view.
        Returns True if a crop is in effect (new or already set), False if the camera refused it
        (we remember that and do not keep retrying every frame)."""
        if self._subframe_ok is False:
            return False
        w = (int(int(self.info["cameraxsize"]) * frac) // 2) * 2
        h = (int(int(self.info["cameraysize"]) * frac) // 2) * 2
        x, y = (int(self.info["cameraxsize"]) - w) // 2, (int(self.info["cameraysize"]) - h) // 2
        if self._subframe == (x, y, w, h):
            return True
        try:
            self._goto_crop(w, h)
            self._subframe_ok = True
            return True
        except Exception as e:
            self._subframe_ok, self.subframe_error = False, str(e)
            return False

    def ensure_full_subframe(self):
        """Restore the full sensor, e.g. before an ordinary capture or when live view stops."""
        full = (0, 0, int(self.info["cameraxsize"]), int(self.info["cameraysize"]))
        if self._subframe in (None, full):
            return
        try:
            self._goto_full()
        except Exception:
            pass

    def expose_live(self, duration, timing=None):
        """Like expose_raw, but tries the sensor crop above first. Falls back to a full-frame
        exposure if the camera does not support it."""
        cropped = self.ensure_live_subframe()
        raw = self.expose_raw(duration, timing=timing)
        if timing is not None:
            timing["cropped"] = cropped
            timing["pixels"] = int(raw.size)
            if not cropped and self.subframe_error:
                timing["crop_error"] = self.subframe_error
        return raw

    def exposure_limits(self):
        """(shortest, longest) exposure in seconds the camera accepts."""
        return float(self.info["exposuremin"]), float(self.info["exposuremax"])

    def set_gain(self, gain):
        """Set the gain, clamped to the camera's allowed range."""
        g = int(min(max(gain, self.info["gainmin"]), self.info["gainmax"]))
        self.cam.put("gain", Gain=g)
        self.gain = g

    def _resolve_target(self, name, ra, dec):
        """Pick the folder/filename stem for this target's lights: normally just the sanitised name, but if
        a folder with that name already holds frames shot at a clearly different RA/Dec, use name_2, name_3,
        ... instead of silently mixing two different pointings under one name (this is what let an old test
        called "Mosaic P01" and a brand-new mosaic panel of the same name end up in the same folder)."""
        base = _safe(name)
        if ra is None or dec is None:
            return base
        tol = 0.3  # degrees: comfortably smaller than the narrow camera's FOV, enough to catch a different field
        n, cand = 1, base
        while True:
            folder = os.path.join(self.capture_dir, cand, "lights")
            try:
                fits_files = sorted(f for f in os.listdir(folder) if f.lower().endswith(".fits")) if os.path.isdir(folder) else []
            except Exception:
                fits_files = []
            if fits_files:
                try:
                    _, hdr = read_fits(os.path.join(folder, fits_files[0]))
                    hra, hdec = float(hdr.get("RA")), float(hdr.get("DEC"))
                    if abs(hra - ra) > tol or abs(hdec - dec) > tol:
                        n += 1
                        cand = f"{base}_{n}"
                        continue
                except Exception:
                    pass  # unreadable header: don't let that block capture, just reuse the folder as named
            return cand

    # ---- capture ----
    def start_capture(self, exposure_s, gain, meta, frames=0):
        """frames=0 means keep going until stop_capture(); otherwise stop by itself after that many."""
        if self.capturing:
            return
        self.frame_limit = int(frames or 0)
        lo, hi = self.info["exposuremin"], self.info["exposuremax"]
        self.exposure_s = float(min(max(exposure_s or self.exposure_s, lo), hi))
        if gain is not None:
            g = int(min(max(gain, self.info["gainmin"]), self.info["gainmax"]))
            self.cam.put("gain", Gain=g)
            self.gain = g
        try:
            m0 = meta()
            self._target_label = None if m0.get("calib") else self._resolve_target(m0.get("target"), m0.get("ra"), m0.get("dec"))
        except Exception:
            self._target_label = None
        self.frames, self.error, self.capturing = 0, None, True
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, args=(meta,), daemon=True)
        self._thread.start()

    def stop_capture(self):
        """Stop the capture loop and abort the exposure in progress."""
        self._stop.set()
        try:
            self.cam.put("abortexposure")
        except Exception:
            pass

    def _wait_ready(self, timeout):
        """Wait until the camera says the image is ready. Returns False if the capture was stopped; raises AlpacaError on timeout (seconds)."""
        end = time.time() + timeout
        while time.time() < end:
            if self._stop.is_set():
                return False
            if self.cam.get("imageready"):
                return True
            time.sleep(0.2)
        raise AlpacaError("Timed out waiting for the exposure")

    def _loop(self, meta):
        """The capture loop (background thread): expose, wait, download, save, rate, repeat until stopped or frame_limit is reached. A frame that hits a link error is retried (up to 3 times in a row) before the capture gives up."""
        fails = 0   # consecutive frames that hit a link error; a single hiccup should not end a long capture
        try:
            while not self._stop.is_set():
                try:
                    m = meta()
                    self._set_phase("exposing")
                    self.cam.put("startexposure", Duration=self.exposure_s, Light="true")
                    if not self._wait_ready(self.exposure_s + 30):
                        break
                    self._set_phase("downloading")
                    raw = self.cam.image()
                except Exception as e:
                    fails += 1
                    if fails >= 4 or self._stop.is_set():
                        raise
                    self.error = f"link hiccup, retrying frame ({fails}/3): {e}"
                    try:
                        self.cam.put("abortexposure")
                    except Exception:
                        pass
                    self._set_phase("retrying")
                    time.sleep(3)
                    continue
                fails = 0
                if self.error and self.error.startswith("link hiccup"):
                    self.error = None
                self._set_phase("saving")
                self.frames += 1
                self._preview = None  # rendered on request so the color sliders apply
                self.last_raw = raw
                self.last_path = self._save(raw, m)
                if FRAME_HOOK:
                    try:
                        FRAME_HOOK(raw, m, self.info, self.filter_name(), self.exposure_s)
                    except Exception:   # stacking must never interfere with capturing
                        pass
                if not m.get("calib") and (self.filter_name() or "").lower() != "dark":
                    threading.Thread(target=self._rate, args=(self.last_path, raw, self.exposure_s, self.filter_name()), daemon=True).start()
                if self.frame_limit and self.frames >= self.frame_limit:
                    break
        except Exception as e:
            self.error = str(e)
        finally:
            self.capturing = False
            self._set_phase("")

    def _rate(self, path, raw, exp, filt):
        """Measure the saved light frame (stars, star size, background) and, if you turned auto-reject on, set bad ones aside."""
        try:
            lum = luminance_half(raw, self.info["bayeroffsetx"], self.info["bayeroffsety"])
            a = quality.analyze(lum)
            tdir, fname = os.path.dirname(os.path.dirname(path)), os.path.basename(path)
            rec = {"file": fname, "t": datetime.now(timezone.utc).isoformat(timespec="seconds"), "exp": exp, "filter": filt, **a}
            rating, reason, rej = quality.judge_new(tdir, rec, quality.settings["auto_reject"])
            quality.add_record(tdir, rec)
            if SKYLINE_HOOK:
                try:
                    SKYLINE_HOOK(path, lum)
                except Exception:       # looking for roofs must never disturb a capture
                    pass
            if rej:
                quality.set_rejected(tdir, fname, True, reason)
            self.last_quality = {"file": fname, "rating": rating, "reason": reason, "rejected": rej, **a}
        except Exception as e:  # rating must never break a capture
            self.last_quality = {"error": str(e)}

    def _set_phase(self, name):
        """Record what the camera is doing now (exposing, downloading, saving...) and when it started, for the progress display."""
        self.phase, self.phase_t = name, time.time()

    def _save(self, raw, m):
        """Write one frame to disk as FITS with its header (type, target, exposure, gain, time, filter, temperature, RA/Dec). Calibration frames go to _calibration/<kind>/<settings>/, lights to <target>/lights/ (darks to <target>/darks/). Returns the path."""
        calib = m.get("calib")  # "dark", "bias" or "flat": goes into the shared calibration library
        is_dark = (self.filter_name() or "").lower() == "dark"
        now = datetime.now(timezone.utc)
        if calib:
            temp = self.temperature()
            fname = _safe(self.filter_name())
            sub = {"dark": f"{self.exposure_s:g}s_g{self.gain}", "bias": f"g{self.gain}", "flat": f"{fname}_g{self.gain}"}[calib]
            folder = os.path.join(self.capture_dir, "_calibration", calib + ("s" if calib != "bias" else ""), sub)
            tt = f"_t{temp:.1f}C" if temp is not None else ""
            name = f"{calib}_{self.exposure_s:g}s_g{self.gain}{tt}_{now:%Y%m%d-%H%M%S}_{self.frames:04d}.fits"
        else:
            label = self._target_label or _safe(m.get("target"))  # resolved once in start_capture; falls back if start_capture wasn't the caller
            folder = os.path.join(self.capture_dir, label, "darks" if is_dark else "lights")
            name = f"{label}_{now:%Y%m%d-%H%M%S}_{self.exposure_s:g}s_g{self.gain}_{self.frames:04d}.fits"
        os.makedirs(folder, exist_ok=True)
        path = os.path.join(folder, name)
        write_fits(path, raw, {
            "IMAGETYP": {"dark": "Dark", "bias": "Bias", "flat": "Flat"}.get(calib) or ("Dark" if is_dark else "Light"), "OBJECT": None if calib else m.get("target"), "EXPTIME": float(self.exposure_s),
            "GAIN": self.gain, "DATE-OBS": now.strftime("%Y-%m-%dT%H:%M:%S"), "INSTRUME": "Seestar S50 Pro",
            "FILTER": self.filter_name(), "BAYERPAT": "GRBG" if (self.info["bayeroffsetx"], self.info["bayeroffsety"]) == (1, 0) else None,
            "CCD-TEMP": self.temperature(), "RA": m.get("ra"), "DEC": m.get("dec")})
        return path

    def preview_png(self, r_gain=1.0, b_gain=1.0):
        """Colour preview of the last frame as PNG (cached until the frame or the colour gains change). Raises NotImplementedError if no frame has been taken."""
        raw = self.last_raw
        if raw is None:
            raise NotImplementedError("No frame yet. Start a capture.")
        key = (id(raw), round(r_gain, 3), round(b_gain, 3))
        if self._preview is None or self._preview[0] != key:
            png = png_rgb(debayer_preview(raw, self.info["bayeroffsetx"], self.info["bayeroffsety"], r_gain=r_gain, b_gain=b_gain))
            self._preview = (key, png)
        return self._preview[1]

    def frame_png(self, r_gain=1.0, b_gain=1.0):
        """Larger version of the latest frame for the zoom view: one RGB pixel per 2x2 Bayer cell
        (1080 x 1920 on the telephoto camera), same balanced stretch as the preview."""
        raw = self.last_raw
        if raw is None:
            raise NotImplementedError("No frame yet. Start a capture.")
        return png_rgb(debayer_preview(raw, self.info["bayeroffsetx"], self.info["bayeroffsety"], shrink=1, r_gain=r_gain, b_gain=b_gain))

    def disconnect(self):
        """Release the camera and filter wheel so the Seestar app can use them again."""
        self.stop_capture()
        if self._thread:
            self._thread.join(timeout=5)
        for dev in (self.cam, self.fw):
            try:
                dev.put("connected", Connected="false")
            except Exception:
                pass
