"""Real Seestar over ASCOM Alpaca. Telescope control uses alpyca (tested on hardware: connect, slew,
tracking, status). Camera and filter wheel use alpaca_camera.py (NEW, untested on hardware)."""
import os, threading, time, math, logging
log = logging.getLogger(__name__)

from alpaca_raw import DEVICE_LOCK

# Telephoto: user-measured field 2.4°×1.35°.
# Pass width to ASTAP -fov flag (ASTAP -fov = horizontal/width FOV).
FOV_DEG = (2.4, 1.35)          # telephoto (width, height) — user-measured field
FOV_DEG_WIDE = (58.5, 33.0)    # wide-angle: measured by ASTAP plate-solve (58.51°×32.9°, scale 54.9"/pix)

# Plate-solve-and-center defaults
SOLVE_MAX_ATTEMPTS = 4        # stop after this many correction slews
SOLVE_MAX_CORRECTION_DEG = 5.0  # refuse to send a correction larger than this (bad solve guard)
SOLVE_SETTLE_S = 5.0          # wait this long after a correction slew before re-solving


def discover(timeout=8):
    """Alpaca discovery. testers found ~8 s helped; keep adjustable."""
    from alpaca.discovery import search_ipv4
    return search_ipv4(timeout=timeout)


class Stopped(RuntimeError):
    """Abort slew was pressed before this move was sent."""
    def __init__(self):
        super().__init__("Stopped before the scope moved")


class AlpacaTelescope:
    """The real scope: talks to the Seestar over Alpaca (mount, cameras, focusers). It has the same methods as the simulator, so the rest of the app does not care which it is using."""
    kind = "alpaca"

    def __init__(self, address=None, discovery_timeout=8, capture_dir="captures"):
        """address is the scope's 'host:port' (or None to search the network), capture_dir where frames are saved."""
        self.address, self.discovery_timeout = address, discovery_timeout
        self.capture_dir = capture_dir
        self.tel, self.camera, self.focuser = None, None, None
        self._wide_camera, self._wide_focuser = None, None   # wide-angle camera (Camera #1) and its focuser
        self._active_camera_name = "telephoto"               # "telephoto" or "wide"
        self.target, self.target_pos = None, (None, None)
        self.camera_error = None
        self._status_cache = (0.0, None)  # (time, result); several parts of our app poll status every second
        self._lock = DEVICE_LOCK  # shared with every Alpaca HTTP call this app makes, so we never pile two onto the scope at once
        self._stops = 0                     # how many times Abort slew was pressed; a move begun before the last press is never sent
        self._move_lock = threading.Lock()  # held while a move is sent, so a stop always reaches the scope after it

    def connect(self):
        """Find (or resolve) the scope, connect the mount, then the telephoto camera, the wide camera (3 tries, the scope can be slow after boot) and the focusers. Camera or focuser trouble is recorded but does not stop mount control."""
        from alpaca.telescope import Telescope
        if not self.address:
            found = discover(self.discovery_timeout)
            if not found:
                raise RuntimeError("No Alpaca devices found; check station-mode Wi-Fi")
            self.address = found[0]
        else:
            from alpaca_addr import resolve  # accepts a bare IP or ip:port
            self.address = resolve(self.address)
        self.tel = Telescope(self.address, 0)
        self.tel.Connected = True
        self._survey_async()  # read-only look at everything the scope offers over Alpaca (for the dew heater)
        try:  # camera trouble should not block telescope control
            from alpaca_camera import SeestarCamera
            self.camera = SeestarCamera(self.address, self.capture_dir, camera_no=0)  # telephoto
            self.camera.connect()
            self.camera_error = None
        except Exception as e:
            self.camera, self.camera_error = None, f"camera: {e}"
        # Wide camera: retry a few times — scope sometimes isn't ready right after boot
        _wide_last_err = None
        for _w_attempt in range(3):
            try:
                from alpaca_camera import SeestarCamera
                self._wide_camera = SeestarCamera(self.address, self.capture_dir, camera_no=1)
                self._wide_camera.connect()
                _wide_last_err = None
                break
            except Exception as e:
                _wide_last_err = e
                self._wide_camera = None
                log.warning("wide camera connect attempt %d/3 failed: %s", _w_attempt + 1, e)
                if _w_attempt < 2:
                    time.sleep(5)
        if _wide_last_err is not None:
            self.camera_error = (self.camera_error + "; " if self.camera_error else "") + f"wide camera: {_wide_last_err}"
        self.focuser_errors = {}
        for attr, num, key in (("focuser", 0, "tele"), ("_wide_focuser", 1, "wide")):
            for attempt in range(2):   # a focuser that fails right after the cameras often answers on a second pass
                try:
                    from alpaca_focuser import SeestarFocuser
                    f = SeestarFocuser(self.address, number=num)
                    f.connect()
                    setattr(self, attr, f)
                    self.focuser_errors.pop(key, None)
                    break
                except Exception as e:
                    setattr(self, attr, None)
                    self.focuser_errors[key] = str(e)
                    log.warning("%s focuser connect attempt %d/2 failed: %s", key, attempt + 1, e)
                    if attempt == 0:
                        time.sleep(4)
        return True

    def _dew_switch(self):
        """The scope's Alpaca Switch device (#0), connected. Its switch 0 is named 'Dew heater'. A switch has to be connected before it will list or move anything."""
        from alpaca_raw import AlpacaDevice
        sw = getattr(self, "_sw", None)
        if sw is None:
            sw = AlpacaDevice(self.address, "switch", 0)
            sw.put("connected", Connected="true")
            self._sw = sw
        return sw

    def _dew_id(self, sw):
        """The id of the switch named like a dew heater (normally 0)."""
        n = int(sw.get("maxswitch") or 0)
        for i in range(n):
            if "dew" in str(sw.get("getswitchname", Id=i)).lower():
                return i
        raise RuntimeError("The scope's Switch device has no switch named 'Dew heater'")

    def dew_status(self):
        """{'supported': True, 'on': True/False, 'raw': the scope's own answer}."""
        try:
            sw = self._dew_switch()
            i = self._dew_id(sw)
            v = sw.get("getswitch", Id=i)
        except Exception:
            self._sw = None  # reconnect next time
            raise
        return {"supported": True, "on": str(v).lower() == "true" if not isinstance(v, bool) else v, "raw": str(v)}

    def dew_set(self, on):
        """Switch the dew heater on or off (Alpaca Switch, SetSwitch) and read it back to confirm. Raises if the reading does not change."""
        sw = self._dew_switch()
        i = self._dew_id(sw)
        sw.put("setswitch", Id=i, State="true" if on else "false")
        time.sleep(0.8)
        st = self.dew_status()
        if st["on"] != bool(on):
            raise RuntimeError(f"The scope accepted the command but the heater still reads {st['raw']!r}")
        return st

    def _survey_async(self):
        """In the background, ask the scope what it offers over Alpaca (read-only; nothing is switched or moved) and save the answer to captures/_alpaca_devices.json. Looks for a 'switch' device (where a dew heater would appear) and lists the supported actions of every device."""
        import threading
        threading.Thread(target=self._survey, daemon=True).start()

    def _survey(self):
        """The survey itself: management description and device list, each switch with its name, range and value, and each device's supported actions."""
        import json, os, urllib.request, urllib.parse
        from alpaca_raw import DEVICE_LOCK

        def get(path):
            with DEVICE_LOCK, urllib.request.urlopen(f"http://{self.address}{path}{'&' if '?' in path else '?'}ClientID=78&ClientTransactionID=3", timeout=8) as r:
                return json.loads(r.read().decode())

        out = {"address": self.address, "when": time.strftime("%Y-%m-%d %H:%M:%S")}
        try:
            out["description"] = get("/management/v1/description").get("Value")
            devs = get("/management/v1/configureddevices").get("Value") or []
            out["configured_devices"] = devs
            out["details"] = []
            for d in devs:
                t, n = str(d.get("DeviceType", "")).lower(), d.get("DeviceNumber", 0)
                one = {"type": t, "number": n, "name": d.get("DeviceName")}
                try:
                    one["supported_actions"] = get(f"/api/v1/{t}/{n}/supportedactions").get("Value")
                except Exception as e:
                    one["supported_actions_error"] = str(e)
                if t == "switch":
                    try:
                        urllib.request.urlopen(urllib.request.Request(f"http://{self.address}/api/v1/switch/{n}/connected", urllib.parse.urlencode({"Connected": "true", "ClientID": 78, "ClientTransactionID": 5}).encode(), method="PUT"), timeout=8).read()
                        one["maxswitch"] = get(f"/api/v1/switch/{n}/maxswitch").get("Value")
                        one["switches"] = []
                        for i in range(int(one["maxswitch"] or 0)):
                            sw = {"id": i}
                            for prop in ("getswitchname", "getswitchdescription", "canwrite", "getswitch", "getswitchvalue", "minswitchvalue", "maxswitchvalue", "switchstep"):
                                try:
                                    sw[prop] = get(f"/api/v1/switch/{n}/{prop}?Id={i}").get("Value")
                                except Exception as e:
                                    sw[prop] = f"error: {e}"
                            one["switches"].append(sw)
                    except Exception as e:
                        one["switch_error"] = str(e)
                out["details"].append(one)
            # read-only questions about the dew heater and fan, exactly as the scope answers them
            out["heater_probe"] = {}
            for cam_no in (0, 1):
                for action in ("GetCameraIsSupportDewHeater", "GetDewHeaterEnable", "GetFanSpeed"):
                    key = f"camera{cam_no}.{action}"
                    try:
                        data = urllib.parse.urlencode({"Action": action, "Parameters": "", "ClientID": 78, "ClientTransactionID": 4}).encode()
                        req = urllib.request.Request(f"http://{self.address}/api/v1/camera/{cam_no}/action", data, method="PUT")
                        with DEVICE_LOCK, urllib.request.urlopen(req, timeout=10) as r:
                            out["heater_probe"][key] = json.loads(r.read().decode())
                    except Exception as e:
                        out["heater_probe"][key] = f"error: {e}"
        except Exception as e:
            out["error"] = str(e)
        try:
            os.makedirs(self.capture_dir, exist_ok=True)
            json.dump(out, open(os.path.join(self.capture_dir, "_alpaca_devices.json"), "w"), indent=1)
        except Exception as e:
            log.warning("could not save the Alpaca device survey: %s", e)

    # ---- active camera helpers ----
    @property
    def _cam(self):
        """The currently active camera (telephoto or wide)."""
        if self._active_camera_name == "wide" and self._wide_camera:
            return self._wide_camera
        return self.camera

    @property
    def _foc(self):
        """The focuser matching the active camera."""
        if self._active_camera_name == "wide" and self._wide_focuser:
            return self._wide_focuser
        return self.focuser

    @property
    def _fov(self):
        """FOV tuple for the active camera."""
        return FOV_DEG_WIDE if self._active_camera_name == "wide" else FOV_DEG

    def select_camera(self, name):
        """Switch between 'telephoto' and 'wide'. Returns info dict."""
        if name not in ("telephoto", "wide"):
            raise ValueError(f"Unknown camera '{name}'. Use 'telephoto' or 'wide'.")
        if name == "wide" and not self._wide_camera:
            raise RuntimeError("Wide angle camera not connected")
        self._active_camera_name = name
        self._status_cache = (0.0, None)  # flush cached status so FOV etc. update immediately
        cam = self._cam
        foc = self._foc
        return {
            "camera": name,
            "fov": list(self._fov),
            "gain_range": [cam.info["gainmin"], cam.info["gainmax"]],
            "exposure_min": cam.info["exposuremin"],
            "exposure_max": cam.info["exposuremax"],
            "focuser_max": foc.max if foc else None,
            "focuser_position": foc.position() if foc else None,
        }

    def camera_info(self):
        """List of available cameras and which is active."""
        cameras = [{"name": "telephoto", "available": self.camera is not None}]
        if self._wide_camera:
            cameras.append({"name": "wide", "available": True})
        return {"cameras": cameras, "active": self._active_camera_name}

    def devices_info(self):
        """Return status of every Alpaca device the app knows about."""
        devices = []

        def _cam_facts(cam):
            """Sensor size, gain range and exposure range of a camera, for the Devices panel."""
            if cam is None:
                return {}
            info = cam.info or {}
            return {
                "sensor": f"{info.get('cameraYsize','?')}×{info.get('cameraXsize','?')}",
                "gain_range": f"{info.get('gainmin','?')}–{info.get('gainmax','?')}",
                "exp_range": f"{info.get('exposuremin','?')}–{info.get('exposuremax','?')} s",
            }

        def _foc_facts(foc):
            """Travel range and current position of a focuser, for the Devices panel."""
            if foc is None:
                return {}
            try:
                pos = foc.position()
            except Exception:
                pos = "?"
            return {"range": f"0–{foc.max}", "position": pos}

        # Telescope
        tel_ok = bool(self.tel and self.tel.Connected)
        devices.append({"id": "telescope", "label": "Telescope", "connected": tel_ok,
                        "error": None if tel_ok else "Not connected", "facts": {}})

        # Telephoto camera
        devices.append({"id": "camera_tele", "label": "Camera (telephoto)",
                        "connected": self.camera is not None,
                        "error": self.camera_error if not self.camera else None,
                        "facts": _cam_facts(self.camera)})

        # Wide camera
        wide_err = None
        if not self._wide_camera:
            # Pull wide-specific error from compound camera_error string
            if self.camera_error and "wide camera:" in self.camera_error:
                wide_err = self.camera_error.split("wide camera:")[-1].split(";")[0].strip()
            else:
                wide_err = "Not found" if tel_ok else "Not connected"
        devices.append({"id": "camera_wide", "label": "Camera (wide angle)",
                        "connected": self._wide_camera is not None,
                        "error": wide_err,
                        "facts": _cam_facts(self._wide_camera)})

        # Telephoto focuser
        foc_err = None if self.focuser else getattr(self, "focuser_errors", {}).get("tele")
        devices.append({"id": "focuser_tele", "label": "Focuser (telephoto)",
                        "connected": self.focuser is not None,
                        "error": foc_err,
                        "facts": _foc_facts(self.focuser)})

        # Wide focuser
        devices.append({"id": "focuser_wide", "label": "Focuser (wide angle)",
                        "connected": self._wide_focuser is not None,
                        "error": None if self._wide_focuser else getattr(self, "focuser_errors", {}).get("wide", "Not found"),
                        "facts": _foc_facts(self._wide_focuser)})

        # Dew heater (the scope's Alpaca Switch)
        if tel_ok:
            try:
                st = self.dew_status()
                devices.append({"id": "dew_heater", "label": "Dew heater (switch)", "connected": True, "error": None,
                                "facts": {"state": "on" if st["on"] else "off"}})
            except Exception as e:
                devices.append({"id": "dew_heater", "label": "Dew heater (switch)", "connected": False, "error": str(e), "facts": {}})
        else:
            devices.append({"id": "dew_heater", "label": "Dew heater (switch)", "connected": False, "error": "Not connected", "facts": {}})

        return devices

    def reconnect_device(self, device_id):
        """Attempt to reconnect a single device by its id. Returns updated device dict."""
        if not self.address:
            raise RuntimeError("Not connected to scope — connect first")
        try:
            if device_id == "camera_wide":
                from alpaca_camera import SeestarCamera
                cam = SeestarCamera(self.address, self.capture_dir, camera_no=1)
                cam.connect()
                self._wide_camera = cam
                # Update camera_error to remove any wide camera error
                if self.camera_error:
                    parts = [p for p in self.camera_error.split(";") if "wide camera" not in p]
                    self.camera_error = "; ".join(p.strip() for p in parts if p.strip()) or None
            elif device_id == "focuser_wide":
                from alpaca_focuser import SeestarFocuser
                foc = SeestarFocuser(self.address, number=1)
                foc.connect()
                self._wide_focuser = foc
            elif device_id == "camera_tele":
                from alpaca_camera import SeestarCamera
                cam = SeestarCamera(self.address, self.capture_dir, camera_no=0)
                cam.connect()
                self.camera = cam
                self.camera_error = None
            elif device_id == "focuser_tele":
                from alpaca_focuser import SeestarFocuser
                foc = SeestarFocuser(self.address, number=0)
                foc.connect()
                self.focuser = foc
            elif device_id == "telescope":
                from alpaca.telescope import Telescope
                self.tel = Telescope(self.address, 0)
                self.tel.Connected = True
            elif device_id == "dew_heater":
                self._sw = None  # connect the switch afresh; devices_info reads it
                self.dew_status()
            else:
                raise ValueError(f"Unknown device id: {device_id}")
            self._status_cache = (0.0, None)
        except Exception as e:
            raise RuntimeError(str(e))
        return next(d for d in self.devices_info() if d["id"] == device_id)

    def disconnect(self):
        """Release every device (camera, filter wheel, focuser, telescope) so the Seestar app gets control back."""
        if self.camera:
            self.camera.disconnect()
        if self._wide_camera:
            self._wide_camera.disconnect()
        if self._wide_focuser:
            try:
                self._wide_focuser.disconnect()
            except Exception:
                pass
        if self.focuser:
            self.focuser.disconnect()
        if self.tel:
            try:
                self.tel.Connected = False
            except Exception:
                pass
        self.camera, self.focuser = None, None
        self._wide_focuser = None

    LINK_GRACE_S = 45   # a failed status read shorter than this is a "hiccup", not a disconnect

    def status(self):
        """Scope state for the page (position, slewing, tracking, battery, capture phase, filter...). The answer is reused for 0.4 s because many parts of the app poll it, and while a long image download holds the device the last good reading is returned instead of waiting."""
        if not self.tel:
            return {"kind": self.kind, "connected": False}
        t, cached = self._status_cache
        if cached is not None and time.time() - t < 0.4:  # several things poll this every second; one real read is enough
            return cached
        last = getattr(self, "_last_good", None)
        # A long image download holds the device lock for many seconds. Don't make the status poll wait for it:
        # answer from the last good read, refreshed with the camera fields that need no Alpaca call, and say nothing
        # while that is the normal state of a download. Only complain if the scope has been unreachable for a while.
        if not self._lock.acquire(timeout=0.3):
            now = time.time()
            since = getattr(self, "_busy_since", None) or now
            self._busy_since = since
            c = self._cam
            if last:
                out = dict(last)
                if c:
                    out.update(frames=c.frames, capturing=bool(c.capturing), phase=c.phase, phase_t=c.phase_t,
                               quality=c.last_quality, last_file=c.last_path, error=c.error or self.camera_error)
                out["link_issue"] = None
                if now - since > 40:   # far longer than any frame download: something is actually stuck
                    out["link_issue"] = f"scope not answering for {now - since:.0f}s; showing last known state"
                return out
            return {"kind": self.kind, "connected": True, "link_issue": None}
        self._busy_since = None
        try:
            if not self.tel.Connected:
                self._link_fail_since = None
                return {"kind": self.kind, "connected": False}
            c = self._cam
            out = {"kind": self.kind, "connected": True, "link_issue": None,
                    "ra": self.tel.RightAscension * 15.0,  # Alpaca RA is in hours
                    "dec": self.tel.Declination, "slewing": self.tel.Slewing,
                    "tracking": self.tel.Tracking, "battery": None,  # not exposed over Alpaca
                    "frames": c.frames if c else None, "target": self.target,
                    "capturing": bool(c and c.capturing), "phase": c.phase if c else "", "phase_t": c.phase_t if c else 0,
                    "frame_limit": c.frame_limit if c else 0, "quality": c.last_quality if c else None,
                    "exposure_s": c.exposure_s if c else None, "gain": c.gain if c else None,
                    "gain_range": [c.info.get("gainmin"), c.info.get("gainmax")] if c else None,
                    "sensor_temp_c": c.temperature() if c else None,
                    "filter": c.filter_name() if c else None, "filters": c.filter_names if c else [],
                    "last_file": c.last_path if c else None,
                    "error": (c.error if c else None) or self.camera_error,
                    "fov": list(self._fov),
                    "active_camera": self._active_camera_name,
                    "wide_camera_available": self._wide_camera is not None}
            self._link_fail_since = None
            self._last_good = out
            self._status_cache = (time.time(), out)
            return out
        except Exception as e:
            now = time.time()
            since = getattr(self, "_link_fail_since", None) or now
            self._link_fail_since = since
            log.warning("status read failed (%.0fs of trouble): %s", now - since, e)
            if last and now - since < self.LINK_GRACE_S:   # brief hiccup: keep showing the scope as connected
                return {**last, "link_issue": f"connection hiccup ({now - since:.0f}s): {e}"}
            return {"kind": self.kind, "connected": False, "link_lost": True,
                    "error": f"lost contact with the scope for {now - since:.0f}s: {e}"}
        finally:
            self._lock.release()

    def slew(self, ra, dec, name=None, solve=True):
        """Slew to (ra, dec) in degrees. If solve=True and ASTAP is configured,
        plate-solve after the slew and correct until centred (up to SOLVE_MAX_ATTEMPTS)."""
        stops = self._stops
        if self.camera and self.camera.capturing:
            self.camera.stop_capture()
        self.target, self.target_pos = name, (ra, dec)
        # The scope sometimes refuses "tracking on" right after a calibration run or while it is still settling, with a
        # misleading "pointed below the horizon" error (0x4ff). That is transient: retry a few times, and if it still
        # refuses carry on, because the slew command below turns tracking on by itself.
        for attempt in range(4):
            if self._stops != stops:
                raise Stopped()
            try:
                with self._lock:
                    self.tel.Tracking = True
                break
            except Exception as e:
                log.warning("tracking on refused (try %d of 4): %s", attempt + 1, e)
                if attempt < 3:
                    time.sleep(1.5)
        self._send_slew(ra, dec, stops)
        # kick off the solve-and-center loop in a background thread so the HTTP call returns fast
        if solve and self._solver_enabled():
            # Cancel any previous solve thread still running (e.g. wide-camera 8s exposure)
            prev = getattr(self, "_solve_thread", None)
            if prev and prev.is_alive():
                self._solve_status["running"] = False  # signal it to exit at next check
            # mark the solve as running NOW, so a caller (the playlist) that checks right after slew() returns
            # can't see the previous, finished solve and start exposing before this one has even begun
            self._solve_status = {"running": True, "attempt": 0, "error": None, "offset_deg": None, "synced": False}
            t = threading.Thread(target=self._solve_and_center, args=(ra, dec, stops), daemon=True)
            self._solve_thread = t
            t.start()

    def _send_slew(self, ra, dec, stops):
        """Send the slew itself, unless Abort slew was pressed since `stops` was read."""
        with self._lock, self._move_lock:
            if self._stops != stops:
                raise Stopped()
            self.tel.SlewToCoordinatesAsync(ra / 15.0, dec)

    def _solver_enabled(self):
        """True if a PlateSolver is configured and usable."""
        return self._solver is not None and self._solver.available()

    @property
    def _solver(self):
        """Lazy-load the PlateSolver from config (server sets self._astap_exe)."""
        if not hasattr(self, "_ps"):
            astap = getattr(self, "_astap_exe", None)
            if astap:
                from plate_solve import PlateSolver
                self._ps = PlateSolver(astap_exe=astap)
            else:
                # auto-detect
                from plate_solve import PlateSolver, find_astap
                exe = find_astap()
                self._ps = PlateSolver(astap_exe=exe) if exe else None
        return self._ps

    def _solve_and_center(self, target_ra, target_dec, stops):
        """Background thread: wait for slew, solve, correct. Updates self._solve_status. Gives up when Abort slew is pressed."""
        import tempfile
        self._solve_status = {"running": True, "attempt": 0, "error": None, "offset_deg": None, "synced": False}
        cmd_ra, cmd_dec = target_ra, target_dec   # what we last told the mount to slew to
        try:
            for attempt in range(1, SOLVE_MAX_ATTEMPTS + 1):
                self._solve_status["attempt"] = attempt
                # wait for slew to finish (poll, max 120 s)
                for _ in range(240):
                    if self._stops != stops or not self._solve_status.get("running"):
                        return   # stopped, or superseded by a newer slew
                    time.sleep(0.5)
                    with self._lock:
                        if not self.tel.Slewing:
                            break
                # settle the mount
                time.sleep(SOLVE_SETTLE_S)
                # Check we haven't been superseded by a newer solve thread
                if self._stops != stops or not self._solve_status.get("running"):
                    return
                if not (self.camera and self.tel):
                    break
                # take a solve frame — wide camera needs longer exposure for enough stars
                _solve_exp = 8.0 if getattr(self, "_active_camera_name", "") == "wide" else 2.0
                try:
                    raw = self._cam.expose_raw(_solve_exp)
                except Exception as e:
                    self._solve_status["error"] = f"exposure failed: {e}"
                    break
                # save to a temp FITS
                with tempfile.NamedTemporaryFile(suffix=".fits", delete=False) as fh:
                    tmp_path = fh.name
                try:
                    from fits_util import write_fits
                    write_fits(tmp_path, raw, {"RA": target_ra, "DEC": target_dec})
                    fov = self._fov
                    # Mount can be 90°+ off on a wedge — use full-sky search for both cameras
                    solve_radius = 180.0
                    solved_ra, solved_dec, _ = self._solver.solve(
                        tmp_path, fov_deg=fov[0],
                        hint_ra=target_ra, hint_dec=target_dec,
                        search_radius_deg=solve_radius)
                except Exception as e:
                    self._solve_status["error"] = f"solve failed: {e}"
                    break
                finally:
                    try:
                        os.remove(tmp_path)
                    except OSError:
                        pass
                if self._stops != stops:
                    return
                # angular distance between solved centre and desired target
                offset_deg = _angular_sep(solved_ra, solved_dec, target_ra, target_dec)
                self._solve_status["offset_deg"] = round(offset_deg, 3)
                self._solve_status["solved_ra"] = round(solved_ra, 4)
                self._solve_status["solved_dec"] = round(solved_dec, 4)
                # converged? half a FOV diagonal is good enough
                half_diag = math.sqrt(fov[0]**2 + fov[1]**2) / 4
                tol = min(half_diag, max(0.25, fov[0] * 0.05))   # telephoto ~0.25°, wide ~2.9°
                if offset_deg < tol:
                    self._solve_status["error"] = None
                    break
                # too large a correction is likely a bad solve
                if offset_deg > SOLVE_MAX_CORRECTION_DEG:
                    self._solve_status["error"] = (
                        f"correction {offset_deg:.2f}° > {SOLVE_MAX_CORRECTION_DEG}° limit — solve may be bad")
                    break
                # The mount's own pointing model is off (e.g. wedge/alignment), so re-slewing to the same
                # coordinates lands in the same wrong spot. Tell the mount where it REALLY is (sync to the
                # plate-solved position), then slew to the target again. If the scope refuses sync, fall back
                # to shifting the commanded position by the measured error.
                cmd_ra, cmd_dec = self._sync_and_reslew(solved_ra, solved_dec, target_ra, target_dec, cmd_ra, cmd_dec, stops)
        except Stopped:
            pass
        except Exception as e:
            self._solve_status["error"] = str(e)
        finally:
            self._solve_status["running"] = False

    def _sync_and_reslew(self, solved_ra, solved_dec, target_ra, target_dec, cmd_ra, cmd_dec, stops):
        """Fix the mount's pointing error after a plate solve, then slew to the target again.
        Returns the (ra, dec) in degrees that was commanded."""
        synced = False
        try:
            with self._lock:
                if getattr(self.tel, "CanSync", True):
                    self.tel.SyncToCoordinates(solved_ra / 15.0, solved_dec)
                    synced = True
        except Exception as e:
            log.warning("mount sync refused (%s); falling back to offset compensation", e)
        self._solve_status["synced"] = synced
        if synced:
            new_ra, new_dec = target_ra, target_dec        # mount now knows where it is; plain slew is right
        else:
            # shift the command by (target - solved) so the real pointing moves onto the target
            d_ra = ((target_ra - solved_ra + 180.0) % 360.0) - 180.0
            d_dec = target_dec - solved_dec
            new_ra = (cmd_ra + d_ra) % 360.0
            new_dec = max(-90.0, min(90.0, cmd_dec + d_dec))
        self._send_slew(new_ra, new_dec, stops)
        return new_ra, new_dec

    def solve_status(self):
        """Current plate-solve status dict (or None if not started)."""
        return getattr(self, "_solve_status", None)

    def abort(self):
        """Stop the current slew, and the centring that would move the scope again. Does not wait for the device lock:
        an image download can hold that for up to a minute. Raises if the scope could not be reached."""
        self._stops += 1
        if not self.tel:
            raise RuntimeError("The telescope is not connected")
        with self._move_lock:
            try:
                self.tel.AbortSlew()
            except Exception as e:
                log.warning("stop failed, trying once more: %s", e)
                self.tel.AbortSlew()

    def set_filter(self, label):
        """Move the filter wheel to the named filter."""
        if self.camera:
            self.camera.set_filter(label)

    def start_capture(self, exposure_s=None, gain=None, frames=0, calib=None):
        """Start a capture on the active camera: exposure_s, gain, number of frames (0 = until stopped) and calib ('dark', 'bias', 'flat' or None). Each frame is tagged with the current target and position."""
        c = self._cam
        if not c:
            raise RuntimeError(self.camera_error or "Camera not connected")
        ra, dec = self.target_pos
        c.start_capture(exposure_s, gain, lambda: {"target": self.target, "ra": ra, "dec": dec, "calib": calib, "gain": gain}, frames)

    def exposure_limits(self):
        """(shortest, longest) exposure in seconds of the active camera."""
        c = self._cam
        if not c:
            raise RuntimeError(self.camera_error or "Camera not connected")
        return c.exposure_limits()

    def flat_median(self, exposure_s, gain=None):
        """Median raw value of one test exposure (for finding the flat-field exposure time)."""
        import numpy as np
        c = self._cam
        if not c:
            raise RuntimeError(self.camera_error or "Camera not connected")
        if gain is not None:
            c.set_gain(gain)
        return float(np.median(c.expose_raw(exposure_s)))

    def frame_png(self, r_gain=1.0, b_gain=1.0):
        """Latest frame as a PNG, with red and blue gains for colour balance."""
        c = self._cam
        if not c:
            raise NotImplementedError(self.camera_error or "Camera not connected")
        return c.frame_png(r_gain, b_gain)

    def stop_capture(self):
        # stop whichever camera is currently running
        """Stop capturing on both cameras."""
        if self.camera:
            self.camera.stop_capture()
        if self._wide_camera:
            self._wide_camera.stop_capture()

    def preview_png(self, r_gain=1.0, b_gain=1.0):
        """Colour preview of the latest frame as PNG."""
        c = self._cam
        if not c:
            raise NotImplementedError(self.camera_error or "Camera not connected")
        return c.preview_png(r_gain, b_gain)

    def set_target_name(self, name, ra, dec):
        """Remember the target's name and position so saved frames are labelled with it."""
        self.target, self.target_pos = name, (ra, dec)

    # ---- focuser ----
    def focus_status(self):
        """Focuser position, range, temperature and whether it is moving."""
        f = self._foc
        if not f:
            raise RuntimeError("Focuser not connected")
        return {"position": f.position(), "max": f.max, "temp_c": f.temperature(), "moving": f.moving()}

    def focus_move(self, pos):
        """Move the focuser to a position. Refused while a capture is running."""
        c = self._cam
        if c and c.capturing:
            raise RuntimeError("Stop the capture before moving the focuser")
        f = self._foc
        if not f:
            raise RuntimeError("Focuser not connected")
        return f.move(pos)

    def focus_halt(self):
        """Stop the focuser."""
        f = self._foc
        if f:
            f.halt()

    def live_png(self, exposure_s, timing=None):
        """One short exposure as a display PNG (not saved). Used by the live view loop."""
        from pngutil import debayer_preview, png_rgb
        c = self._cam
        raw = c.expose_raw(exposure_s, timing=timing)
        t0 = time.time()
        png = png_rgb(debayer_preview(raw, c.info["bayeroffsetx"], c.info["bayeroffsety"]))
        if timing is not None:
            timing["render_s"] = round(time.time() - t0, 2)
        return png

    def set_gain(self, gain):
        """Set the active camera's gain."""
        self._cam.set_gain(gain)

    def focus_grab(self, exposure_s=2):
        """Take one quick frame on the active camera for focusing and return it as an array."""
        return self._cam.expose_once(exposure_s)

    def configure_solver(self, astap_exe):
        """Point the solver at a specific astap.exe path (called from server on startup/config change)."""
        self._astap_exe = astap_exe
        if hasattr(self, "_ps"):
            del self._ps  # force re-init next time


def _angular_sep(ra1, dec1, ra2, dec2):
    """Great-circle distance in degrees between two (RA, Dec) pairs in degrees."""
    r = math.pi / 180
    d1, d2 = dec1 * r, dec2 * r
    dra = (ra2 - ra1) * r
    return math.degrees(math.acos(
        max(-1.0, min(1.0,
            math.sin(d1) * math.sin(d2) + math.cos(d1) * math.cos(d2) * math.cos(dra)
        ))
    ))
