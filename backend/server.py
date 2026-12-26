"""Seestar app backend. Run:  python backend/server.py   (or py desktop.py for the window)"""
import atexit, json, os, re, sys, time, threading, urllib.request
from datetime import datetime, timezone, timedelta
from flask import Flask, jsonify, request, send_from_directory, Response

sys.path.insert(0, os.path.dirname(__file__))
import ephemeris, targets, catalog, session_log, quality, settings
import hips as _hips
from calibration import CalibrationRunner, library as cal_library
import horizon_pano
from horizon import HorizonScan, horizon_alt
from live import LiveView
from sim import SimTelescope

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CFG = settings.load()   # makes config.json on the first start
app = Flask(__name__, static_folder=os.path.join(ROOT, "frontend"), static_url_path="")

STATE_PATH = os.path.join(ROOT, "user_state.json")


def _saved_mode():
    """Mode ('alpaca' = real scope, otherwise simulator) saved in user_state.json, or None."""
    try:
        return json.load(open(STATE_PATH)).get("mode")
    except Exception:
        return None


# Mode at startup: SEESTAR_MODE (what the launcher sets), else the mode you last
# picked in the window, else config.json. You can also switch in the window (header dropdown).
CFG["mode"] = os.environ.get("SEESTAR_MODE") or _saved_mode() or CFG.get("mode", "simulator")
if CFG["mode"] not in ("alpaca", "simulator"):
    CFG["mode"] = "simulator"


def capdir_for(mode):  # simulator runs never mix with your real captures
    """Capture folder for a mode. Simulator runs use their own folder (captures_sim) so they never mix with real captures."""
    return os.path.join(ROOT, CFG.get("capture_dir", "captures") + ("" if mode == "alpaca" else "_sim"))


def build_scope(mode):
    """Make the scope object for a mode: the real Alpaca scope or the simulator."""
    if mode == "alpaca":
        from alpaca_link import AlpacaTelescope
        return AlpacaTelescope(CFG.get("alpaca_address"), CFG.get("discovery_timeout_s", 8), capdir_for("alpaca"))
    return SimTelescope()


class ScopeProxy:
    """Everything holds this one object; switching mode just swaps what is behind it."""
    def __init__(self, impl):
        """Wrap the current scope object."""
        object.__setattr__(self, "_impl", impl)

    def __getattr__(self, name):
        """Pass every attribute read on to the wrapped scope."""
        return getattr(object.__getattribute__(self, "_impl"), name)

    def __setattr__(self, name, value):
        """Pass every attribute write on to the wrapped scope."""
        setattr(object.__getattribute__(self, "_impl"), name, value)


scope = ScopeProxy(build_scope(CFG["mode"]))
# Pass ASTAP path from config to the scope (alpaca only; sim ignores it)
scope.configure_solver(CFG.get("astap_path"))

from focus import Autofocus, DaytimeFocus  # noqa: E402
CAPDIR = capdir_for(CFG["mode"])


def log(type_, **data):
    """Add an event to the session log (events.jsonl) of the current capture folder."""
    session_log.log_event(CAPDIR, type_, **data)


autofocus = Autofocus(scope, sat_level=58000 if CFG["mode"] == "alpaca" else None)
dayfocus = DaytimeFocus(scope)

SUN_SAFE_DEG = 5.0  # slews this close to the Sun need solar-filter confirmation
WIND_LIMIT_KMH = 19  # Beaufort Force 3 tops out near 19 km/h; manual says don't use above
queue = []           # [{name,ra,dec,exposure_s,gain,frames,filter}]
QUEUE_PATH = os.path.join(ROOT, "playlist.json")   # the playlist survives an app restart


def _load_queue():
    """Load the saved playlist (queue.json) at start-up, keeping only entries that have a position."""
    try:
        with open(QUEUE_PATH, encoding="utf-8") as f:
            q = json.load(f)
        if isinstance(q, list):
            queue[:] = [e for e in q if isinstance(e, dict) and "ra" in e and "dec" in e]
    except Exception:
        pass


def _save_queue():
    """Save the playlist to disk safely (temp file then replace)."""
    try:
        tmp = QUEUE_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(queue, f, indent=1)
        os.replace(tmp, QUEUE_PATH)
    except Exception:
        pass


_load_queue()


def loc():
    """Observing site as (latitude, longitude) from config.json."""
    return CFG["latitude"], CFG["longitude"]


def near_sun(ra, dec):
    """True if RA/Dec (degrees) is closer to the Sun than SUN_SAFE_DEG. The scope is never sent there without the solar filter confirmed."""
    sun = ephemeris.body_radec("sun", datetime.now(timezone.utc))
    return bool(sun) and ephemeris.angular_sep(ra, dec, *sun) < SUN_SAFE_DEG


# ---------------- pages ----------------
@app.get("/")
def index():
    """Serve the app's main page."""
    return send_from_directory(app.static_folder, "index.html")


# ---------------- live sync: the open window follows changes made from anywhere (Claude, another window) ----------------
_sync = {"rev": 0}


@app.after_request
def _sync_after(resp):
    """After every request: count successful changes (POST/PUT/DELETE) so open windows know to refresh, save the playlist to disk when it changed, and tell the browser to always check for newer page files."""
    p = request.path
    if request.method in ("POST", "PUT", "DELETE", "PATCH") and resp.status_code < 400:
        _sync["rev"] += 1                       # something changed; open windows re-read their data
        if p.startswith("/api/queue") or p.startswith("/api/mosaic"):
            _save_queue()                       # keep the playlist on disk
    if not p.startswith("/api/") and p.rsplit(".", 1)[-1] in ("html", "js", "css") or p == "/":
        resp.headers["Cache-Control"] = "no-cache"   # always check for a newer page, so a reload gets new code
    return resp


def _ui_stamp():
    """Time of the newest page file (html/js/css); the open window reloads itself when this changes."""
    d = app.static_folder
    try:
        return max(os.path.getmtime(os.path.join(d, f)) for f in os.listdir(d) if f.rsplit(".", 1)[-1] in ("html", "js", "css"))
    except Exception:
        return 0


@app.get("/api/rev")
def get_rev():
    """rev: bumps on every change made through the API. ui: newest page-file time, so the window can reload itself."""
    return jsonify(rev=_sync["rev"], ui=_ui_stamp())


@app.get("/api/config")
def config():
    """The app's configuration plus whether Skyfield is available."""
    return jsonify({**CFG, "have_skyfield": ephemeris.HAVE_SKYFIELD, "location_set": settings.location_set(CFG)})


@app.post("/api/site")
def set_site():
    """Save the observing location to config.json and use it at once. Body: {"latitude": .., "longitude": ..}."""
    d = request.get_json(force=True, silent=True) or {}
    try:
        lat, lon = settings.check_location(d.get("latitude"), d.get("longitude"))
    except ValueError as e:
        return jsonify(ok=False, error=str(e)), 400
    CFG["latitude"], CFG["longitude"] = lat, lon
    hscan.lat, hscan.lon = lat, lon
    _wx.update(t=0, data=None, grid=None)      # the forecast was for the old place
    settings.save({k: v for k, v in CFG.items() if v is not None})
    return jsonify(ok=True, latitude=lat, longitude=lon)


@app.get("/api/guide")
def guide():
    """The user guide (docs/GUIDE.md) as text, for the Guide button."""
    return send_from_directory(os.path.join(ROOT, "docs"), "GUIDE.md", mimetype="text/plain")


@app.post("/api/mode")
def set_mode():
    """Switch between the real telescope ('alpaca') and the simulator without editing config.json."""
    global CAPDIR
    mode = (request.get_json(force=True) or {}).get("mode")
    if mode not in ("alpaca", "simulator"):
        return jsonify(ok=False, error="mode must be alpaca or simulator"), 400
    if mode == CFG["mode"]:
        return jsonify(ok=True, mode=mode)
    st = scope.status()
    if st.get("capturing") or runner["running"] or autofocus.state["running"] or dayfocus.state["running"] or calib.state["running"] or hscan.state["running"]:
        return jsonify(ok=False, error="Stop the capture, queue, autofocus or calibration first"), 409
    try:
        scope.disconnect()
    except Exception:
        pass
    object.__setattr__(scope, "_impl", build_scope(mode))
    scope.configure_solver(CFG.get("astap_path"))
    CFG["mode"] = mode
    CAPDIR = capdir_for(mode)
    hscan.dir = CAPDIR
    autofocus.sat_level = 58000 if mode == "alpaca" else None
    with _state_lock:
        stt = load_state(); stt["mode"] = mode; json.dump(stt, open(STATE_PATH, "w"))
    return jsonify(ok=True, mode=mode)


# ---------------- telescope ----------------
@app.get("/api/status")
def status():
    """Scope status for the page, with altitude and azimuth added from the current position."""
    s = scope.status()
    s["time"] = datetime.now(timezone.utc).isoformat()
    # Add computed alt/az so the frontend can project horizon dots
    if s.get("ra") is not None and s.get("dec") is not None:
        try:
            from ephemeris import altaz as get_altaz
            lat, lon = CFG.get("latitude", CFG.get("lat", 51.5)), CFG.get("longitude", CFG.get("lon", -0.1))
            now = datetime.now(timezone.utc)
            alt, az = get_altaz(s["ra"], s["dec"], lat, lon, now)
            s["alt"] = round(alt, 3)
            s["az"]  = round(az, 3)
        except Exception:
            pass
    return jsonify(s)


_connect_progress = {"running": False, "phase": "", "elapsed": 0, "timeout": 0, "error": None}

@app.get("/api/connect/progress")
def connect_progress():
    """Progress of a connect attempt that is running in the background."""
    return jsonify(**_connect_progress)

@app.post("/api/connect")
def connect():
    """Start connecting to the scope in the background (progress is read with connect_progress)."""
    import time as _time
    timeout = CFG.get("discovery_timeout_s", 12)
    _connect_progress.update(running=True, phase="Discovering scope…", elapsed=0, timeout=timeout, error=None)
    def _run():
        """Background thread that does the connect and records the outcome in the progress state."""
        t0 = _time.time()
        try:
            _connect_progress["phase"] = "Discovering scope…"
            # tick elapsed while connecting
            def _ticker():
                while _connect_progress["running"]:
                    _connect_progress["elapsed"] = round(_time.time() - t0, 1)
                    _time.sleep(0.25)
            ticker = threading.Thread(target=_ticker, daemon=True)
            ticker.start()
            scope.connect()
            _connect_progress.update(running=False, phase="Connected", elapsed=round(_time.time() - t0, 1), error=None)
        except Exception as e:
            _connect_progress.update(running=False, phase="Failed", elapsed=round(_time.time() - t0, 1), error=str(e))
    t = threading.Thread(target=_run, daemon=True)
    t.start()
    t.join()  # still synchronous for the caller — but progress is readable mid-connect via polling
    if _connect_progress["error"]:
        return jsonify(ok=False, error=_connect_progress["error"]), 502
    return jsonify(ok=True)


@app.post("/api/slew")
def slew():
    """POST /api/slew: point the scope at RA/Dec. Refused with a 409 near the Sun unless the solar filter was confirmed, and with a clear message if the scope says the target is below its horizon limit."""
    d = request.get_json(force=True)
    ra, dec, name = float(d["ra"]), float(d["dec"]), d.get("name")
    if near_sun(ra, dec) and not d.get("solar_filter_confirmed"):
        return jsonify(ok=False, needs_solar_confirmation=True,
                       error="Target is near the Sun. Confirm the solar filter is installed."), 409
    # solve=True by default on the real scope; the simulator ignores it
    solve = d.get("solve", True)
    try:
        scope.slew(ra, dec, name, solve=solve)
    except Exception as exc:
        msg = str(exc)
        if "0x4ff" in msg.lower() or "below horizon" in msg.lower() or "0x4FF" in msg:
            hint = "Scope refused: target is below its horizon limit. Is the arm open and pointing at the sky?"
            return jsonify(ok=False, error=hint), 409
        return jsonify(ok=False, error=msg), 502
    return jsonify(ok=True)


@app.post("/api/nudge")
def nudge():
    """Nudge the scope by daz/dalt degrees (az/alt offsets) from current pointing.
    Used by the manual horizon mode to aim without picking a target."""
    from datetime import datetime, timezone
    d = request.get_json(force=True) or {}
    daz  = float(d.get("daz",  0.0))   # degrees east (positive) or west
    dalt = float(d.get("dalt", 0.0))   # degrees up   (positive) or down
    st = scope.status()
    if not st.get("connected"):
        return jsonify(ok=False, error="Not connected"), 409
    # Get current alt/az from status (server already has ephemeris helpers)
    try:
        from ephemeris import altaz as get_altaz
        from horizon import radec_from_altaz
        lat, lon = loc()
        now = datetime.now(timezone.utc)
        cur_alt, cur_az = get_altaz(st["ra"], st["dec"], lat, lon, now)
        new_alt = max(-5.0, min(85.0, cur_alt + dalt))
        new_az  = (cur_az + daz) % 360
        new_ra, new_dec = radec_from_altaz(new_alt, new_az, lat, lon, now)
        scope.slew(new_ra, new_dec, "Manual aim", solve=False)
    except Exception as exc:
        msg = str(exc)
        if "0x4ff" in msg.lower() or "below horizon" in msg.lower() or "0x4FF" in msg:
            return jsonify(ok=False, error="Scope refused: below horizon limit"), 409
        return jsonify(ok=False, error=msg), 502
    return jsonify(ok=True)


@app.post("/api/horizon/point")
def horizon_point():
    """Record a horizon point from a pixel click on the live/manual frame.
    Body: { px, py, img_w, img_h, rotation }  (rotation = CW degrees applied to displayed image)
    Uses current scope pointing + active camera FOV to convert pixel → alt/az."""
    import math
    from datetime import datetime, timezone
    d = request.get_json(force=True) or {}
    px, py = float(d["px"]), float(d["py"])
    img_w, img_h = float(d["img_w"]), float(d["img_h"])
    rotation = int(d.get("rotation", 0)) % 360   # 0, 90, 180, 270
    st = scope.status()
    if not st.get("connected"):
        return jsonify(ok=False, error="Not connected"), 409
    try:
        from ephemeris import altaz as get_altaz
        lat, lon = loc()
        now = datetime.now(timezone.utc)
        cur_alt, cur_az = get_altaz(st["ra"], st["dec"], lat, lon, now)
        fov = st.get("fov") or (2.8, 1.6)   # (w, h) degrees before rotation
        # Rotation swaps fov dimensions and remaps pixel coords
        if rotation == 0:
            fov_w, fov_h = fov[0], fov[1]
            nx = (px / img_w) - 0.5     # -0.5..0.5 left→right
            ny = 0.5 - (py / img_h)     # -0.5..0.5 bottom→top
        elif rotation == 90:            # CW 90: image top = sky left
            fov_w, fov_h = fov[1], fov[0]
            nx = 0.5 - (py / img_h)
            ny = 0.5 - (px / img_w)
        elif rotation == 180:
            fov_w, fov_h = fov[0], fov[1]
            nx = 0.5 - (px / img_w)
            ny = (py / img_h) - 0.5
        else:                           # 270
            fov_w, fov_h = fov[1], fov[0]
            nx = (py / img_h) - 0.5
            ny = (px / img_w) - 0.5
        # Convert fractional offsets to alt/az offsets
        cos_alt = math.cos(math.radians(cur_alt)) or 1e-6
        point_az  = (cur_az  + nx * fov_w / cos_alt) % 360
        point_alt = cur_alt + ny * fov_h
        return jsonify(ok=True, az=round(point_az, 2), alt=round(point_alt, 2))
    except Exception as exc:
        return jsonify(ok=False, error=str(exc)), 502


@app.get("/api/solve/status")
def solve_status():
    """Current plate-solve status (or null if not in progress / not applicable)."""
    st = scope.solve_status()
    return jsonify(st)


@app.get("/api/solve/config")
def solve_config():
    """Return current ASTAP config and whether the solver is usable."""
    from plate_solve import PlateSolver, find_astap
    exe = CFG.get("astap_path") or find_astap()
    ps = PlateSolver(astap_exe=exe)
    return jsonify(
        astap_path=exe,
        available=ps.available(),
        status=ps.test() if ps.available() else "not found",
    )


@app.post("/api/solve/config")
def set_solve_config():
    """Update astap_path in config.json."""
    d = request.get_json(force=True) or {}
    path = (d.get("astap_path") or "").strip()
    CFG["astap_path"] = path or None
    settings.save({k: v for k, v in CFG.items() if v is not None})
    scope.configure_solver(CFG.get("astap_path"))
    if hasattr(scope, "_ps"):
        del scope._ps
    from plate_solve import PlateSolver
    ps = PlateSolver(astap_exe=CFG.get("astap_path"))
    return jsonify(ok=True, available=ps.available(), status=ps.test() if ps.available() else "not found")


@app.post("/api/abort")
def abort():
    """POST /api/abort: stop the playlist, any horizon scan, centring and the slew."""
    runner["stop"] = _ctr["stop"] = True
    hscan.stop()
    try:
        scope.abort()
    except Exception as e:
        return jsonify(ok=False, error=f"The stop did not get through: {e}. If the scope is still moving, switch it "
                                       "off by hand"), 502
    return jsonify(ok=True)


@app.post("/api/tracking_rate")
def set_tracking_rate():
    """Set telescope tracking rate: 0=sidereal, 1=lunar, 2=solar."""
    d = request.get_json(force=True, silent=True) or {}
    rate = int(d.get("rate", 0))
    if rate not in (0, 1, 2):
        return jsonify(ok=False, error="rate must be 0, 1 or 2"), 400
    # Map to Alpaca DriveRates enum values: 0=driveSidereal,1=driveLunar,2=driveSolar
    names = {0: "sidereal", 1: "lunar", 2: "solar"}
    try:
        tel = getattr(scope._impl, "tel", None)
        if tel is None:
            return jsonify(ok=False, error="No telescope connected"), 503
        from alpaca_raw import DEVICE_LOCK as _DLOCK
        with _DLOCK:
            tel.TrackingRate = rate
        return jsonify(ok=True, rate=rate, name=names[rate])
    except Exception as e:
        return jsonify(ok=False, error=str(e)), 502


# ---------------- camera selection ----------------
@app.get("/api/camera")
def get_camera():
    """List cameras and which is active."""
    try:
        return jsonify(ok=True, **scope.camera_info())
    except Exception as e:
        return jsonify(ok=False, error=str(e)), 502


@app.post("/api/camera/select")
def select_camera():
    """Switch active camera: 'telephoto' or 'wide'."""
    d = request.get_json(force=True) or {}
    name = d.get("camera", "telephoto")
    st = scope.status()
    if st.get("capturing"):
        return jsonify(ok=False, error="Stop the capture before switching cameras"), 409
    if autofocus.state["running"] or dayfocus.state["running"]:
        return jsonify(ok=False, error="Stop the autofocus before switching cameras"), 409
    try:
        info = scope.select_camera(name)
        return jsonify(ok=True, **info)
    except Exception as e:
        return jsonify(ok=False, error=str(e)), 502


@app.get("/api/dew")
def dew_get():
    """GET /api/dew: whether the scope has a dew heater and whether it is on."""
    try:
        return jsonify(ok=True, **scope.dew_status())
    except Exception as e:
        return jsonify(ok=False, error=str(e)), 502


@app.post("/api/dew")
def dew_set():
    """POST /api/dew {on: true|false}: switch the dew heater, then read it back to confirm."""
    d = request.get_json(force=True) or {}
    if "on" not in d:
        return jsonify(ok=False, error="Missing 'on'"), 400
    try:
        return jsonify(ok=True, **scope.dew_set(bool(d["on"])))
    except Exception as e:
        return jsonify(ok=False, error=str(e)), 502


@app.get("/api/devices")
def get_devices():
    """List all Alpaca devices with connection status and key facts."""
    try:
        return jsonify(ok=True, devices=scope.devices_info())
    except Exception as e:
        return jsonify(ok=False, error=str(e)), 502


@app.post("/api/devices/reconnect")
def reconnect_device():
    """Reconnect a single device by id."""
    d = request.get_json(force=True) or {}
    device_id = d.get("id")
    if not device_id:
        return jsonify(ok=False, error="Missing device id"), 400
    try:
        updated = scope.reconnect_device(device_id)
        # If wide camera just connected, also refresh camera_info so UI knows
        return jsonify(ok=True, device=updated, camera_info=scope.camera_info())
    except Exception as e:
        return jsonify(ok=False, error=str(e)), 502


def _name_current_target():
    """If the scope was already pointing somewhere before we connected, name it from the catalog
    (nearest target within 2 degrees) so frames don't land in 'untargeted'."""
    s = scope.status()
    if s.get("target") or not s.get("connected"):
        return
    now = datetime.now(timezone.utc)
    cands = [(t[1], t[2], t[3]) for t in targets.DSO] + \
            [(b["name"], b["ra"], b["dec"]) for b in ephemeris.solar_system(*loc(), now)]
    best = min(((ephemeris.angular_sep(s["ra"], s["dec"], ra, dec), n) for n, ra, dec in cands), default=None)
    if best and best[0] < 2.0:
        scope.set_target_name(best[1], s["ra"], s["dec"])
    else:
        scope.set_target_name(None, s["ra"], s["dec"])


@app.post("/api/target-name")
def target_name():
    """POST /api/target-name: set the name that saved frames get, without moving the scope."""
    d = request.get_json(force=True)
    s = scope.status()
    scope.set_target_name((d.get("name") or "").strip() or None, s.get("ra"), s.get("dec"))
    return jsonify(ok=True)


def _wx_brief():
    """Short weather summary (cloud, wind, temperature) when the data came from the National Weather Service, else None."""
    w = _wx.get("data") or {}
    return {k: w.get(k) for k in ("cloud_pct", "wind_kmh", "temp_c")} if w.get("source") == "NWS" else None


def _color():
    """Colour gains for previews. Fixed at 1.0: colour is balanced automatically from star colours."""
    return 1.0, 1.0  # sliders removed; auto-balanced by star colors in pngutil


@app.post("/api/capture")
def capture():
    """POST /api/capture: start or stop capturing (refused while autofocus or a calibration run is using the camera)."""
    d = request.get_json(force=True)
    if autofocus.state["running"] and d.get("action") != "stop":
        return jsonify(ok=False, error="Autofocus is running"), 409
    if calib.state["running"] and d.get("action") != "stop":
        return jsonify(ok=False, error="A calibration run is going. Stop it first"), 409
    try:
        if d.get("action") == "stop":
            scope.stop_capture()
        else:
            _name_current_target()
            if d.get("filter") and hasattr(scope, "set_filter"):
                scope.set_filter(d["filter"])
            scope.start_capture(d.get("exposure_s"), d.get("gain"), int(d.get("frames") or 0))
            log("capture_start", target=scope.status().get("target"), exposure_s=d.get("exposure_s"), gain=d.get("gain"),
                frames=int(d.get("frames") or 0), filter=d.get("filter"), weather=_wx_brief())
        return jsonify(ok=True)
    except Exception as e:
        return jsonify(ok=False, error=str(e)), 502


@app.get("/api/frame.png")
def frame():
    """GET /api/frame.png: the latest frame as a PNG."""
    try:
        return Response(scope.frame_png(*_color()), mimetype="image/png", headers={"Cache-Control": "no-store"})
    except NotImplementedError as e:
        return jsonify(error=str(e)), 501


def shutdown_devices():
    """Stop everything that is running, then release the telescope, camera, filter wheel and focuser."""
    runner["stop"] = True
    autofocus.stop()
    dayfocus.stop()
    try:
        live.stop()
        hscan.stop()
        calib.stop()
    except Exception:
        pass
    try:
        scope.stop_capture()
    except Exception:
        pass
    end = time.time() + 10  # let a running autofocus put the focuser back before we let go
    while (autofocus.state["running"] or dayfocus.state["running"] or runner["running"] or calib.state["running"] or hscan.state["running"]) and time.time() < end:
        time.sleep(0.2)
    try:
        scope.disconnect()
    except Exception:
        pass


@app.post("/api/disconnect")
def disconnect():
    """POST /api/disconnect: release the scope and cameras."""
    shutdown_devices()
    return jsonify(ok=True)


atexit.register(shutdown_devices)  # also runs when you close the app or stop the server


@app.get("/api/preview.png")
def preview():
    """GET /api/preview.png: colour preview of the latest frame."""
    try:
        return Response(scope.preview_png(*_color()), mimetype="image/png", headers={"Cache-Control": "no-store"})
    except NotImplementedError as e:
        return jsonify(error=str(e)), 501


@app.post("/api/grab")
def grab():
    """Take a single short exposure on the active camera and return PNG.
    Used by Manual aim to get a fresh frame without starting a full capture."""
    d = request.get_json(force=True, silent=True) or {}
    exp = float(d.get("exposure_s", 0.1))
    cam_name = d.get("cam", "telephoto")
    try:
        # Select camera — AlpacaTelescope stores active index as _cam_idx
        if hasattr(scope, "_cam_idx"):
            scope._cam_idx = 1 if cam_name == "wide" else 0
        if not hasattr(scope, "_cam"):
            # The simulator has no separate camera object: serve its own latest frame.
            png_bytes = scope.preview_png(*_color())
            return Response(png_bytes, mimetype="image/png", headers={"Cache-Control": "no-store"})
        cam = scope._cam   # active camera after index switch
        # Take a raw exposure and store it so preview_png can serve it
        raw = cam.expose_raw(exp)
        cam.last_raw = raw
        png_bytes = cam.preview_png(*_color())
        return Response(png_bytes, mimetype="image/png", headers={"Cache-Control": "no-store"})
    except Exception as exc:
        return jsonify(ok=False, error=str(exc)), 502


# ---------------- focuser ----------------
def _focus_blocked():
    """A message saying why the focuser must not be moved right now (capture, playlist or horizon scan running), or None if it is free."""
    if scope.status().get("capturing"):
        return "Stop the capture before moving the focuser"
    if runner["running"]:
        return "Stop the queue before moving the focuser"
    if hscan.state["running"]:
        return "A horizon scan is running"
    return None


@app.get("/api/focus")
def focus():
    """GET /api/focus: focuser position, range, temperature and autofocus state."""
    try:
        fs = scope.focus_status()
    except Exception as e:
        return jsonify(available=False, error=str(e), autofocus=autofocus.state)
    return jsonify(available=True, **fs, autofocus=autofocus.state)


@app.post("/api/focus/move")
def focus_move():
    """POST /api/focus/move: move the focuser to a position (refused while capturing or autofocusing)."""
    d = request.get_json(force=True)
    msg = _focus_blocked() or ("Autofocus is running" if autofocus.state["running"] else None)
    if msg:
        return jsonify(ok=False, error=msg), 409
    try:
        fs = scope.focus_status()
        target = int(d["position"]) if "position" in d else fs["position"] + int(d["delta"])
        pos = scope.focus_move(max(0, min(fs["max"], target)))
        return jsonify(ok=True, position=pos)
    except Exception as e:
        return jsonify(ok=False, error=str(e)), 502


@app.post("/api/focus/halt")
def focus_halt():
    """POST /api/focus/halt: stop autofocus and the focuser."""
    autofocus.stop()
    scope.focus_halt()
    return jsonify(ok=True)


@app.post("/api/autofocus/start")
def autofocus_start():
    """POST /api/autofocus/start: start a star-size autofocus sweep."""
    d = request.get_json(force=True)
    msg = _focus_blocked()
    if msg:
        return jsonify(ok=False, error=msg), 409
    try:
        autofocus.start(d.get("step", 10), d.get("count", 6), d.get("exposure_s", 2), bool(d.get("wide", False)))
        return jsonify(ok=True)
    except Exception as e:
        return jsonify(ok=False, error=str(e)), 409


@app.post("/api/autofocus/stop")
def autofocus_stop():
    """POST /api/autofocus/stop: stop the autofocus sweep."""
    autofocus.stop()
    return jsonify(ok=True)


@app.get("/api/dayfocus")
def dayfocus_state():
    """GET /api/dayfocus: state of the daytime contrast focus."""
    return jsonify(**dayfocus.state)


@app.post("/api/dayfocus/start")
def dayfocus_start():
    """POST /api/dayfocus/start: start the daytime contrast focus sweep."""
    d = request.get_json(force=True) or {}
    msg = _focus_blocked() or ("Autofocus is running" if autofocus.state["running"] else None)
    if msg:
        return jsonify(ok=False, error=msg), 409
    try:
        dayfocus.start(
            step=int(d.get("step", 30)),
            count=int(d.get("count", 8)),
            exposure_s=d.get("exposure_s"),
        )
        return jsonify(ok=True)
    except Exception as e:
        return jsonify(ok=False, error=str(e)), 409


@app.post("/api/dayfocus/stop")
def dayfocus_stop():
    """POST /api/dayfocus/stop: stop the daytime focus sweep."""
    dayfocus.stop()
    return jsonify(ok=True)


# ---------------- sky ----------------
@app.get("/api/solar-system")
def solar_system():
    """GET /api/solar-system: Sun, Moon and planets with positions for the site."""
    return jsonify(ephemeris.solar_system(*loc()))


STATE_DEFAULT = {"favorites": [], "layout": None, "max_mag": 11.0, "min_size": 0.0, "types": None, "show_dso": True, "show_stars": True,
                 "show_grid": True, "sv_mode": "dome", "sv_eq": True, "sv_grid": False, "sv_names": False, "horizon": [], "mode": None, "auto_reject": 0, "guide_seen": False}
_state_lock = threading.Lock()


def load_state():
    """Saved user settings (user_state.json) over the defaults."""
    try:
        return {**STATE_DEFAULT, **json.load(open(STATE_PATH))}
    except Exception:
        return dict(STATE_DEFAULT)


@app.get("/api/state")
def get_state():
    """GET /api/state: the saved user settings."""
    return jsonify(load_state())


@app.put("/api/state")
def put_state():
    """Merge the given keys into user_state.json (favorites, layout, map filters)."""
    d = request.get_json(force=True)
    with _state_lock:
        st = load_state()
        for k in STATE_DEFAULT:
            if k in d:
                st[k] = d[k]
        json.dump(st, open(STATE_PATH, "w"))
    quality.settings["auto_reject"] = int(st.get("auto_reject") or 0)
    return jsonify(ok=True)


@app.get("/api/catalog")
def get_catalog():
    """Static catalog for the sky map: Messier + showpiece NGC/IC objects, and bright named stars."""
    return jsonify({"dso": catalog.DSO_OBJECTS, "stars": catalog.STARS})


@app.get("/api/targets")
def get_targets():
    """GET /api/targets: the target list for tonight, filtered by the saved magnitude/size/type settings and the horizon (manual line plus the automatic skyline)."""
    st = load_state()
    return jsonify(targets.targets(*loc(), horizon_min=CFG.get("min_altitude_deg", 20),
                                   max_mag=st["max_mag"], min_size=st["min_size"], favorites=st["favorites"], types=st.get("types"),
                                   horizon=_horizon_all(st)))


# ---------------- weather (NWS gridpoint data, US locations) ----------------
_wx = {"t": 0, "data": None, "grid": None}


def _nws(url):
    """Fetch JSON from the US National Weather Service API."""
    req = urllib.request.Request(url, headers={"User-Agent": "seestar-app (personal use)", "Accept": "application/geo+json"})
    with urllib.request.urlopen(req, timeout=8) as r:
        return json.loads(r.read().decode())


def _dur(s):
    """Length of an ISO-8601 duration like 'PT3H' as a timedelta (1 hour if it cannot be read)."""
    m = re.fullmatch(r"P(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?)?", s)
    d, h, mi = (int(x or 0) for x in m.groups()) if m else (0, 1, 0)
    return timedelta(days=d, hours=h, minutes=mi)


def _now_value(layer, now):
    """Pick the value whose validTime window contains `now` (else the nearest earlier one)."""
    best = None
    for v in layer.get("values", []):
        start_s, dur_s = v["validTime"].split("/")
        start = datetime.fromisoformat(start_s.replace("Z", "+00:00"))
        if start <= now:
            best = v["value"]
            if now < start + _dur(dur_s):
                return v["value"]
    return best


def _value_at(layer, t):
    """Value of a NWS gridpoint layer at time t (None if the layer has nothing for that time)."""
    for v in layer.get("values", []):
        start_s, dur_s = v["validTime"].split("/")
        start = datetime.fromisoformat(start_s.replace("Z", "+00:00"))
        if start <= t < start + _dur(dur_s):
            return v["value"]
    return None


def rate_hour(cloud, wind, gust, precip):
    """Simple imaging verdict (my rule of thumb, not a standard): poor / fair / good."""
    w = max(wind or 0, gust or 0)
    if (cloud is not None and cloud > 70) or w > WIND_LIMIT_KMH or (precip or 0) >= 30:
        return "poor"
    if (cloud is not None and cloud > 30) or w > 0.7 * WIND_LIMIT_KMH:
        return "fair"
    return "good"


def _fetch_weather():
    """Download the forecast grid for the site (the grid address is looked up once) and turn it into the weather summary."""
    lat, lon = loc()
    if not _wx["grid"]:
        _wx["grid"] = _nws(f"https://api.weather.gov/points/{lat},{lon}")["properties"]["forecastGridData"]
    return weather_from_grid(_nws(_wx["grid"])["properties"], datetime.now(timezone.utc))


def weather_from_grid(p, now):
    """Build the weather summary (cloud, wind, gusts, temperature, hourly outlook and imaging verdict) from NWS forecast-grid data at time `now`."""
    r1 = lambda v: None if v is None else round(v, 1)
    w = {"source": "NWS", "cloud_pct": _now_value(p["skyCover"], now),
         "wind_kmh": r1(_now_value(p["windSpeed"], now)), "gust_kmh": r1(_now_value(p.get("windGust", {}), now)),
         "temp_c": r1(_now_value(p["temperature"], now))}
    w["temp_f"] = None if w["temp_c"] is None else round(w["temp_c"] * 9 / 5 + 32)
    hours = []
    top = now.replace(minute=0, second=0, microsecond=0)
    for k in range(0, 7):  # now, then each of the next 6 hours
        t = now if k == 0 else top + timedelta(hours=k)
        cloud, wind = _value_at(p["skyCover"], t), _value_at(p["windSpeed"], t)
        gust, temp = _value_at(p.get("windGust", {}), t), _value_at(p["temperature"], t)
        precip = _value_at(p.get("probabilityOfPrecipitation", {}), t)
        hours.append({"hour": t.astimezone().strftime("%-I %p") if os.name != "nt" else t.astimezone().strftime("%I %p").lstrip("0"),
                      "cloud_pct": cloud, "wind_kmh": r1(wind), "gust_kmh": r1(gust), "temp_c": r1(temp),
                      "precip_pct": precip, "verdict": rate_hour(cloud, wind, gust, precip)})
    w["hours"] = hours
    nxt = hours[1:7]
    avg = lambda k: (sum(h[k] or 0 for h in nxt) / len(nxt)) if nxt else None
    w["verdict_now"] = hours[0]["verdict"]
    w["verdict_6h"] = rate_hour(avg("cloud_pct"), avg("wind_kmh"), avg("gust_kmh"), max((h["precip_pct"] or 0) for h in nxt)) if nxt else None
    w["avg_6h"] = {"cloud_pct": round(avg("cloud_pct")), "wind_kmh": round(avg("wind_kmh"), 1)} if nxt else None
    return w


@app.get("/api/weather")
def weather():
    """GET /api/weather: weather summary, cached for 10 minutes; reports the error if the service cannot be reached."""
    if time.time() - _wx["t"] > 600:  # cache 10 min
        try:
            w = _fetch_weather()
        except Exception as e:
            w = {"source": "unavailable", "error": str(e)[:120], "cloud_pct": None, "wind_kmh": None,
                 "gust_kmh": None, "temp_c": None, "hours": []}
        _wx.update(t=time.time(), data=w)
    w = dict(_wx["data"])
    wind = max(w.get("wind_kmh") or 0, w.get("gust_kmh") or 0)
    w["wind_warning"] = wind > WIND_LIMIT_KMH
    return jsonify(w)


# ---------------- queue + runner ----------------
runner = {"running": False, "index": None, "phase": "", "error": None, "stop": False}


@app.get("/api/queue")
def get_queue():
    """GET /api/queue: the playlist."""
    return jsonify(queue)


@app.put("/api/queue")
def put_queue():
    """PUT /api/queue: replace the playlist."""
    queue[:] = request.get_json(force=True)
    return jsonify(ok=True)


def _wait(cond, poll=0.4, timeout=None):
    """Poll until cond() is true. False if the playlist was stopped; True otherwise (also on timeout)."""
    t_end = time.time() + timeout if timeout else None
    while not cond():
        if runner["stop"]:
            return False
        if t_end and time.time() > t_end:
            return True
        time.sleep(poll)
    return True


def _run_queue(entries):
    """The playlist runner (background thread). For each entry: refuse if near the Sun, slew, wait for the slew and the plate solve, set the filter, start the capture and check it began (two tries, otherwise the panel is skipped and logged), wait for all frames, and log the result. Stops cleanly when asked."""
    try:
        for i, q in enumerate(entries):
            if runner["stop"]:
                break
            if near_sun(q["ra"], q["dec"]):
                raise RuntimeError(f"{q['name']} is near the Sun. Queue stopped; slew there manually with the solar filter confirmed.")
            # Roofline skip: a panel that is behind your horizon right now (the line you painted or traced, the skyline found
            # from frames, or the minimum altitude in config) is skipped and logged, and the playlist moves on to the next one.
            try:
                alt_now, az_now = ephemeris.altaz(q["ra"], q["dec"], *loc(), datetime.now(timezone.utc))
                limit = max(float(CFG.get("min_altitude_deg", 20)), horizon_alt(_horizon_all(), az_now))
                low = alt_now - 1.0 < limit      # 1 degree of margin: the panel is 1.35 to 2.4 degrees tall
            except Exception:
                low = False                      # if the check itself fails, never skip a panel because of it
            if low:
                why = f"behind your horizon: {alt_now:.0f}° up toward azimuth {az_now:.0f}°, the horizon there is {limit:.0f}°"
                log("queue_panel_skipped", target=q["name"], reason=why, frames_wanted=int(q.get("frames", 1)))
                runner.setdefault("skipped", []).append(q["name"])
                continue
            if runner["stop"]:
                break
            runner.update(index=i, phase="slewing")
            scope.slew(q["ra"], q["dec"], q["name"])
            if not _wait(lambda: not scope.status().get("slewing")):
                break
            # Wait for the plate-solve and centring that slew() started, so frames are taken where the panel
            # is meant to be. Gives up after 6 minutes and carries on, noting why in the log.
            if hasattr(scope, "solve_status"):
                runner["phase"] = "plate solving"
                t_end = time.time() + 360
                solving = lambda: bool((scope.solve_status() or {}).get("running"))
                if not _wait(lambda: not solving() or time.time() > t_end):
                    break
                ss = scope.solve_status() or {}
                if solving():
                    log("queue_solve_warning", target=q["name"], error="plate solve still running after 6 minutes; capturing anyway")
                elif ss.get("error"):
                    log("queue_solve_warning", target=q["name"], error=ss["error"])
                elif ss.get("solved_ra") is not None:
                    log("queue_solve_ok", target=q["name"], attempt=ss.get("attempt"), offset_deg=ss.get("offset_deg"))
            runner["phase"] = "capturing"
            if q.get("filter") and hasattr(scope, "set_filter"):
                scope.set_filter(q["filter"])
            want = int(q.get("frames", 1))
            # The camera ignores a start request while the previous capture is still winding down, and a stale frame
            # count from the last panel would then look like "done". Wait for it to be idle, start, and check it began.
            _wait(lambda: not scope.status().get("capturing"), poll=0.5, timeout=20)
            started = False
            for attempt in (1, 2):
                if runner["stop"]:
                    break
                scope.start_capture(q.get("exposure_s"), q.get("gain"), want)
                t_chk = time.time() + 20
                while time.time() < t_chk and not runner["stop"]:
                    st = scope.status()
                    if st.get("capturing") and (st.get("frames") or 0) < want:
                        started = True
                        break
                    if st.get("error"):
                        break
                    time.sleep(0.5)
                if started:
                    break
                try:
                    scope.stop_capture()
                except Exception:
                    pass
                time.sleep(3)
            if runner["stop"]:
                break
            if not started:
                log("queue_panel_skipped", target=q["name"], reason=scope.status().get("error") or "the camera did not start the exposures", frames_wanted=want)
                runner.setdefault("skipped", []).append(q["name"])
                continue
            ok = _wait(lambda: (scope.status().get("frames") or 0) >= want
                       or (not scope.status().get("capturing") and scope.status().get("error")))
            err = scope.status().get("error")
            got = scope.status().get("frames") or 0
            if err:
                raise RuntimeError(f"Capture failed: {err}")
            scope.stop_capture()
            if not ok:
                break
            log("queue_panel_done" if got >= want else "queue_panel_short", target=q["name"], frames=got, frames_wanted=want)
    except Exception as e:
        runner["error"] = str(e)
        try:
            scope.stop_capture()
        except Exception:
            pass
    finally:
        log("queue_end", error=runner.get("error"), stopped=bool(runner.get("stop")))
        runner.update(running=False, phase="", index=None)


@app.post("/api/queue/run")
def queue_run():
    """POST /api/queue/run: start the playlist (needs a connected scope and a non-empty playlist)."""
    if runner["running"]:
        return jsonify(ok=False, error="Already running"), 409
    if not queue:
        return jsonify(ok=False, error="Queue is empty"), 400
    if not scope.status().get("connected"):
        return jsonify(ok=False, error="Connect to the telescope first"), 400
    if autofocus.state["running"] or calib.state["running"] or hscan.state["running"]:
        return jsonify(ok=False, error="Autofocus, a horizon scan or a calibration run is going"), 409
    runner.update(running=True, stop=False, error=None, index=0, phase="starting", skipped=[])
    log("queue_start", targets=[q["name"] for q in queue], weather=_wx_brief())
    threading.Thread(target=_run_queue, args=(list(queue),), daemon=True).start()
    return jsonify(ok=True)


@app.post("/api/queue/stop")
def queue_stop():
    """POST /api/queue/stop: stop the playlist and the capture."""
    runner["stop"] = True
    try:
        scope.stop_capture()
    except Exception:
        pass
    return jsonify(ok=True)


@app.get("/api/queue/state")
def queue_state():
    """GET /api/queue/state: which entry the playlist is on and what it is doing."""
    return jsonify(runner)



# ---------------- live stacking (aligns + averages frames as they arrive; display and optional save only) ----------------
import stacker as _stacker_mod
import alpaca_camera as _alpaca_camera_mod
import skyline as _skyline


def _horizon_all(st=None):
    """The horizon you traced by hand plus the skyline found automatically from light frames."""
    st = st or load_state()
    try:
        auto = _skyline.points(CAPDIR)
    except Exception:
        auto = []
    return list(st.get("horizon") or []) + auto


def _skyline_frame(path, lum, hdr=None):
    """Find blockers in one light frame and fold them into the saved skyline. Returns bins changed."""
    from fits_util import read_header
    hdr = hdr or read_header(path)
    ra, dec, t = hdr.get("RA"), hdr.get("DEC"), hdr.get("DATE-OBS")
    if ra is None or dec is None or not t:
        return 0
    try:
        fov = scope.status().get("fov") or (2.4, 1.35)  # (tall, wide) as the scope reports it
    except Exception:
        fov = (2.4, 1.35)
    fov_h, fov_w = max(fov), min(fov)
    lat, lon = loc()
    alt, az = ephemeris.altaz(float(ra), float(dec), lat, lon, datetime.fromisoformat(str(t)).replace(tzinfo=timezone.utc))
    blocked, clear_alt = _skyline.detect(lum, alt, az, fov_w, fov_h)
    return _skyline.update(CAPDIR, blocked, clear_alt, az, fov_w)


_alpaca_camera_mod.SKYLINE_HOOK = _skyline_frame
stack = _stacker_mod.LiveStacker()
stack.capture_dir = lambda: capdir_for(CFG["mode"])
stack.calibrate = bool(CFG.get("calibrate_stack", True))
_alpaca_camera_mod.FRAME_HOOK = lambda raw, meta, info, filt, exp: stack.submit(raw, meta, info, filt, exp)


@app.get("/api/stack/status")
def stack_status():
    """GET /api/stack/status: live stack counts and last message."""
    return jsonify(stack.status())


@app.get("/api/stack.png")
def stack_png():
    """GET /api/stack.png: the live stack as a PNG (full=1 for full size, plus stretch options)."""
    try:
        return Response(stack.png(full=request.args.get("full") == "1", opts=_stacker_mod.parse_opts(request.args)),
                        mimetype="image/png", headers={"Cache-Control": "no-store"})
    except NotImplementedError as e:
        return jsonify(error=str(e)), 501


@app.get("/api/stack/hist")
def stack_hist():
    """GET /api/stack/hist: histogram of the live stack for the levels display."""
    try:
        return jsonify(ok=True, counts=stack.histogram(_stacker_mod.parse_opts(request.args)))
    except NotImplementedError as e:
        return jsonify(ok=False, error=str(e)), 501


@app.get("/api/stack/auto-levels")
def stack_auto_levels():
    """GET /api/stack/auto-levels: automatic black/mid/white levels for the live stack."""
    try:
        return jsonify(ok=True, **stack.auto_levels(_stacker_mod.parse_opts(request.args)))
    except NotImplementedError as e:
        return jsonify(ok=False, error=str(e)), 501


@app.post("/api/stack/reset")
def stack_reset():
    """POST /api/stack/reset: clear the live stack."""
    stack.reset("you reset it")
    return jsonify(ok=True)


@app.post("/api/stack/enable")
def stack_enable():
    """POST /api/stack/enable: turn live stacking on or off."""
    d = request.get_json(force=True, silent=True) or {}
    stack.set_enabled(d.get("enabled", True))
    return jsonify(ok=True, enabled=stack.enabled)


@app.post("/api/stack/reject")
def stack_reject():
    """POST /api/stack/reject: turn outlier rejection on or off."""
    d = request.get_json(force=True, silent=True) or {}
    stack.set_reject(d.get("enabled", True))
    return jsonify(ok=True, reject=stack.reject)


@app.post("/api/stack/calibrate")
def stack_calibrate():
    """POST /api/stack/calibrate: turn dark/flat calibration on or off."""
    d = request.get_json(force=True, silent=True) or {}
    stack.set_calibrate(d.get("enabled", True))
    return jsonify(ok=True, calibrate=stack.calibrate)


@app.post("/api/stack/save")
def stack_save():
    """POST /api/stack/save: save the live stack to the target's stacks folder."""
    try:
        d = request.get_json(force=True, silent=True) or {}
        return jsonify(ok=True, **stack.save(capdir_for(CFG["mode"]), _stacker_mod.parse_opts(d)))
    except Exception as e:
        return jsonify(ok=False, error=str(e)), 400


# ---------------- re-stack: stack a target's saved lights again with the current stacker ----------------
import restack as _restack
_rs = {"running": False, "target": None, "total": 0, "done": 0, "msg": "", "error": None, "result": None}


@app.post("/api/stack/restack")
def stack_restack():
    """Body: target (the folder name from the Library, e.g. "Orion_Nebula"), optional exposure_s. Writes a NEW stack
    next to the old ones; nothing is deleted. Runs in the background; watch /api/stack/restack/state."""
    d = request.get_json(force=True, silent=True) or {}
    tgt = os.path.basename(str(d.get("target") or "").strip())
    if not tgt:
        return jsonify(ok=False, error="Say which target"), 400
    if _rs["running"]:
        return jsonify(ok=False, error="A re-stack is already running"), 409
    try:
        p = _restack.plan(capdir_for(CFG["mode"]), tgt, d.get("exposure_s"))
    except Exception as e:
        return jsonify(ok=False, error=str(e)), 400
    _rs.update(running=True, target=tgt, total=len(p["files"]), done=0, msg="starting", error=None, result=None)

    def job():
        """Background job: re-stack the target's saved frames and log the result."""
        try:
            _restack.run(capdir_for(CFG["mode"]), tgt, d.get("exposure_s"), state=_rs, calibrate=bool(CFG.get("calibrate_stack", True)))
            log("restack", target=tgt, **{k: _rs["result"][k] for k in ("stacked", "of", "exposure_s")})
        except Exception as e:
            _rs["error"] = str(e)
        finally:
            _rs["running"] = False
    threading.Thread(target=job, daemon=True).start()
    return jsonify(ok=True, frames=len(p["files"]), exposure_s=p["exposure_s"], left_out=p["skipped"])


@app.get("/api/stack/restack/state")
def stack_restack_state():
    """GET /api/stack/restack/state: progress of a re-stack."""
    return jsonify(_rs)


# ---------------- stack every target that has no stack yet ----------------
_ra = {"running": False, "stop": False, "target": None, "phase": "", "total": 0, "done": 0, "error": None, "result": None}


def _capture_folder():
    """Name of the target folder being captured into (also between frames of a running playlist), or None."""
    st = scope.status()
    if not (st.get("capturing") or runner["running"]):
        return None
    name = getattr(getattr(scope, "_cam", None), "_target_label", None) or st.get("target")
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", name).strip("_") if name else None


@app.post("/api/stack/restack_missing")
def stack_restack_missing():
    """Look through every target folder and re-stack those with no stack of their main exposure. Nothing is deleted.
    Runs in the background; watch /api/stack/restack_missing/state."""
    if _rs["running"]:
        return jsonify(ok=False, error="A re-stack is already running"), 409
    _rs.update(running=True, target=None, total=0, done=0, msg="", error=None, result=None)   # also holds off the single Re-stack
    _ra.update(running=True, stop=False, target=None, phase="starting", total=0, done=0, error=None, result=None)

    def job():
        """Background job: check every target, stack the missing ones and log each new stack."""
        try:
            _restack.run_missing(capdir_for(CFG["mode"]), _ra, frame_state=_rs, calibrate=bool(CFG.get("calibrate_stack", True)), busy=_capture_folder,
                                 on_done=lambda t, r: log("restack", target=t, **{k: r[k] for k in ("stacked", "of", "exposure_s")}))
        except Exception as e:
            _ra["error"] = str(e)
        finally:
            _ra["running"] = _rs["running"] = False
    threading.Thread(target=job, daemon=True).start()
    return jsonify(ok=True)


@app.post("/api/stack/restack_missing/stop")
def stack_restack_missing_stop():
    """POST: stop after the target being stacked now. Stacks already saved are kept."""
    _ra["stop"] = True
    return jsonify(ok=True)


@app.get("/api/stack/restack_missing/state")
def stack_restack_missing_state():
    """GET: progress over all targets, the frame counts of the current one ("frames"), and the summary when done."""
    return jsonify({**_ra, "frames": {"total": _rs["total"], "done": _rs["done"]}})


# ---------------- delete a target's folder for good ----------------
import delete_target as _delete


@app.get("/api/library/targets")
def library_targets():
    """GET: every target folder with its frame and stack counts and size. ?target=NAME gives just that one."""
    cd, name = capdir_for(CFG["mode"]), request.args.get("target")
    return jsonify(targets=[t for t in _delete.folders(cd) if not name or t["name"] == name])


@app.post("/api/library/delete_target")
def library_delete_target():
    """Body: target (folder name), files (the file count the user confirmed). Permanently deletes that folder; there is
    no undo. Refused while its files are in use or if the count has changed. The body must be sent as JSON, which stops
    other web pages from calling this."""
    d = request.get_json(silent=True)
    if not isinstance(d, dict) or not isinstance(d.get("target"), str) or not isinstance(d.get("files"), int):
        return jsonify(ok=False, error="target and files are required"), 400
    tgt = d["target"]
    if _capture_folder() == tgt:
        return jsonify(ok=False, error=f"{tgt} is being captured right now. Stop the capture first."), 409
    if _rs["running"] or _pl["running"] or atlas_jobs.status()["running"]:
        return jsonify(ok=False, error="Wait until stacking and the Atlas have finished, then try again."), 409
    try:
        got = _delete.delete(capdir_for(CFG["mode"]), tgt, d["files"])
    except FileNotFoundError as e:
        return jsonify(ok=False, error=str(e)), 404
    except _delete.Changed as e:
        return jsonify(ok=False, error=str(e)), 409
    except RuntimeError as e:
        return jsonify(ok=False, error=str(e)), 500
    log("target_deleted", target=tgt, frames=got["frames"], stacks=got["stacks"])
    return jsonify(ok=True, deleted=got)


# ---------------- centre the Moon, a planet or the Sun in the frame (the plate solver can't, it needs stars) ----------------
_ctr = {"running": False, "stop": False, "msg": "", "result": None, "error": None}


def _disc_centre(exp_s):
    """Take a short frame and find the bright disc. Returns (cx, cy, w, h, exposure used) in raw pixels, or None if no disc."""
    import planetary
    for e in (exp_s, exp_s * 3, exp_s / 3, exp_s * 10):
        raw = scope._cam.expose_raw(float(e))
        lum = planetary._super(raw)
        m, box = planetary._disc(lum)
        if m is not None:
            y0, y1, x0, x1 = box
            return ((x0 + x1) / 2.0 * 2, (y0 + y1) / 2.0 * 2, lum.shape[1] * 2, lum.shape[0] * 2, e)
    return None


def _wait_still(limit=40):
    """Wait for the scope to stop slewing, then a second for the mount to settle."""
    import time as _t
    _t.sleep(1.5)
    t0 = _t.time()
    while _t.time() - t0 < limit and scope.status().get("slewing"):
        _t.sleep(0.5)
    _t.sleep(1.5)


def _move_altaz(daz, dalt, name):
    """Move by daz/dalt degrees from where the scope points now, keeping the target name (so the mode does not change)."""
    from datetime import datetime, timezone
    from ephemeris import altaz as get_altaz
    from horizon import radec_from_altaz
    st = scope.status()
    lat, lon = loc()
    now = datetime.now(timezone.utc)
    a, z = get_altaz(st["ra"], st["dec"], lat, lon, now)
    ra, dec = radec_from_altaz(max(-5.0, min(85.0, a + dalt)), (z + daz) % 360, lat, lon, now)
    if _ctr["stop"]:
        raise RuntimeError("Stopped")
    scope.slew(ra, dec, name, solve=False)
    _wait_still()


@app.post("/api/center_disc")
def center_disc():
    """Body: exposure_s (default 0.01). Finds the Moon / planet / Sun disc in a short frame and nudges the scope until it sits in
    the middle. Learns which way the picture moves by making two small test moves, then makes one correction and checks it.
    Real scope only. Runs in the background; watch /api/center_disc/state."""
    d = request.get_json(force=True, silent=True) or {}
    exp = min(max(float(d.get("exposure_s", 0.01)), 0.0002), 1.0)
    st = scope.status()
    if not st.get("connected"):
        return jsonify(ok=False, error="Not connected"), 409
    if not hasattr(scope, "_cam"):
        return jsonify(ok=False, error="Centring needs the real scope"), 400
    if st.get("capturing") or runner["running"] or _ctr["running"]:
        return jsonify(ok=False, error="Wait for the capture, playlist or earlier centring to finish"), 409
    _ctr.update(running=True, stop=False, msg="looking for the disc", result=None, error=None)

    def job():
        """Background job: measure, two test moves, one correction, check."""
        try:
            name = st.get("target") or "Centred"
            scope._cam_idx = 0
            p0 = _disc_centre(exp)
            if p0 is None:
                raise RuntimeError("Could not see the disc. Check the exposure (a blank or all-white frame hides it) and that the scope is pointing at it.")
            cx, cy, W, H, e = p0
            tx, ty = W / 2.0, H / 2.0
            off0 = ((cx - tx) ** 2 + (cy - ty) ** 2) ** 0.5
            if off0 < 25:
                _ctr.update(msg="already centred", result={"offset_px": round(off0), "moved": False}); return
            step = 0.12
            _ctr["msg"] = "learning which way the picture moves"
            _move_altaz(step, 0.0, name)
            p1 = _disc_centre(e)
            _move_altaz(0.0, step, name)
            p2 = _disc_centre(e)
            if p1 is None or p2 is None:
                raise RuntimeError("Lost the disc during the test moves.")
            ja = ((p1[0] - cx) / step, (p1[1] - cy) / step)      # pixels per degree of azimuth
            jl = ((p2[0] - p1[0]) / step, (p2[1] - p1[1]) / step)  # pixels per degree of altitude
            det = ja[0] * jl[1] - ja[1] * jl[0]
            if abs(det) < 1e-6:
                raise RuntimeError("The picture did not move when the scope did. Is tracking or the arm stuck?")
            dx, dy = tx - p2[0], ty - p2[1]
            daz = (dx * jl[1] - dy * jl[0]) / det
            dalt = (ja[0] * dy - ja[1] * dx) / det
            if abs(daz) > 2.0 or abs(dalt) > 2.0:
                raise RuntimeError("The correction came out too large to trust. Try again with the Moon nearer the middle.")
            _ctr["msg"] = f"moving {daz:+.2f} azimuth, {dalt:+.2f} altitude"
            _move_altaz(daz, dalt, name)
            p3 = _disc_centre(e)
            off1 = None if p3 is None else ((p3[0] - tx) ** 2 + (p3[1] - ty) ** 2) ** 0.5
            _ctr.update(msg="centred" if off1 is not None and off1 < 60 else "moved closer", result={"offset_px_before": round(off0), "offset_px_after": None if off1 is None else round(off1), "moved": True})
            log("center_disc", target=name, before_px=round(off0), after_px=None if off1 is None else round(off1))
        except Exception as ex:
            _ctr["error"] = str(ex)
        finally:
            _ctr["running"] = False
    threading.Thread(target=job, daemon=True).start()
    return jsonify(ok=True)


@app.get("/api/center_disc/state")
def center_disc_state():
    """GET /api/center_disc/state: progress of Centre on disc."""
    return jsonify(_ctr)


# ---------------- Moon / planet / Sun stacking (lucky imaging) ----------------
import planetary as _planetary
_pl = {"running": False, "target": None, "total": 0, "done": 0, "msg": "", "error": None, "result": None}


@app.post("/api/planetary/stack")
def planetary_stack():
    """Body: target (Library folder name), keep (percent of best frames, default 30), sharpen (0-3, default 2).
    Only for the Sun, Moon and planets (or frames shorter than 1 s). Saves planetary_* files in the target's stacks folder."""
    d = request.get_json(force=True, silent=True) or {}
    tgt = os.path.basename(str(d.get("target") or "").strip())
    if not tgt:
        return jsonify(ok=False, error="Say which target"), 400
    if _pl["running"]:
        return jsonify(ok=False, error="A planetary stack is already running"), 409
    cd = capdir_for(CFG["mode"])
    c = _planetary.check(cd, tgt)
    if not c["ok"]:
        return jsonify(ok=False, error=c["reason"]), 400
    keep, sharp = d.get("keep", 30), d.get("sharpen", 2)
    _pl.update(running=True, target=tgt, total=c["frames"] * 2, done=0, msg="starting", error=None, result=None)

    def job():
        """Background job: score, pick, align, add and sharpen."""
        try:
            r = _planetary.run(cd, tgt, keep, sharp, state=_pl)
            log("planetary_stack", target=tgt, stacked=r["stacked"], of=r["of"], keep_pct=r["keep_pct"], sharpen=r["sharpen"])
        except Exception as e:
            _pl["error"] = str(e)
        finally:
            _pl["running"] = False
    threading.Thread(target=job, daemon=True).start()
    return jsonify(ok=True, frames=c["frames"])


@app.get("/api/planetary/state")
def planetary_state():
    """GET /api/planetary/state: progress of a planetary stack."""
    return jsonify(_pl)


@app.get("/api/planetary/check")
def planetary_check():
    """GET /api/planetary/check?target=NAME: can this target use the Moon/planet/Sun stacker?"""
    return jsonify(_planetary.check(capdir_for(CFG["mode"]), os.path.basename(request.args.get("target", ""))))


# ---------------- sky atlas (v66): your saved stacks blended into one tiled sky map ----------------
import atlas as _atlas_mod


def _atlas_solve(mono_path, hint):
    """Plate solve for the atlas; returns every WCS key ASTAP wrote (scale and rotation included)."""
    from plate_solve import PlateSolver
    ps = PlateSolver(astap_exe=CFG.get("astap_path"), timeout_s=120)
    h = hint or (None, None)
    return ps.solve_wcs(mono_path, fov_deg=CFG.get("atlas_fov_deg", 2.8), hint_ra=h[0], hint_dec=h[1])


atlas = _atlas_mod.Atlas(os.path.join(ROOT, CFG.get("atlas_dir", "atlas")))
atlas_jobs = _atlas_mod.AtlasBuilder(atlas, _atlas_solve, flatten=int(CFG.get("atlas_flatten", 1)))


@app.get("/api/atlas/info")
def atlas_info():
    """GET /api/atlas/info: atlas summary (size, tiles, stacks)."""
    return jsonify(atlas.info())


@app.get("/api/atlas/stacks")
def atlas_stacks():
    """Saved stacks on disk, and which of them are already in the atlas."""
    out = []
    for st in _atlas_mod.find_saved_stacks(capdir_for(CFG["mode"])):
        out.append({**st, "in_atlas": _atlas_mod.stack_id(st["path"]) in atlas.stacks})
    return jsonify(stacks=out)


@app.get("/api/atlas/state")
def atlas_state():
    """GET /api/atlas/state: progress of the atlas build, plus the atlas revision number."""
    return jsonify({**atlas_jobs.status(), "rev": atlas.rev})


@app.post("/api/atlas/add")
def atlas_add():
    """Solve and add saved stacks. Body: {"all": true} for every stack not yet added, or {"files": [paths]}.
    Optional {"hint_ra": deg, "hint_dec": deg} narrows the solve, {"force": true} re-adds."""
    d = request.get_json(force=True, silent=True) or {}
    root = os.path.realpath(capdir_for(CFG["mode"]))
    if d.get("all"):
        paths = [st["path"] for st in _atlas_mod.find_saved_stacks(root) if d.get("force") or _atlas_mod.stack_id(st["path"]) not in atlas.stacks]
    else:
        paths = []
        for f in d.get("files") or []:
            rp = os.path.realpath(f)
            if os.path.commonpath([rp, root]) != root or not rp.lower().endswith(".fits") or not os.path.isfile(rp):
                return jsonify(ok=False, error="Only saved stacks under the captures folder can be added."), 400
            paths.append(rp)
    if not paths:
        return jsonify(ok=False, error="No new stacks to add. Save a stack from the Observe tab first."), 400
    hint = (float(d["hint_ra"]), float(d["hint_dec"])) if d.get("hint_ra") is not None and d.get("hint_dec") is not None else None
    if not atlas_jobs.start(paths, hint, bool(d.get("force"))):
        return jsonify(ok=False, error="The atlas is already adding stacks."), 409
    return jsonify(ok=True, queued=len(paths))


@app.post("/api/atlas/reset")
def atlas_reset():
    """POST /api/atlas/reset: empty the atlas. Needs {"confirm": true} and no build running."""
    d = request.get_json(force=True, silent=True) or {}
    if d.get("confirm") is not True:
        return jsonify(ok=False, error="Send {\"confirm\": true} to clear the atlas."), 400
    if atlas_jobs.status()["running"]:
        return jsonify(ok=False, error="Wait for the current job to finish."), 409
    atlas.reset()
    return jsonify(ok=True)


@app.get("/api/atlas/tile/<int:z>/<int:x>/<int:y>.png")
def atlas_tile(z, x, y):
    """GET /api/atlas/tile/<z>/<x>/<y>.png: one map tile for the viewer (optional gain = brightness)."""
    try:
        gain = float(request.args.get("gain", 1.0))
    except ValueError:
        gain = 1.0
    png = atlas.render_tile(z, x, y, gain)
    return Response(png, mimetype="image/png", headers={"Cache-Control": "private, max-age=3600"})


# ---- export a part of the atlas as a picture or a FITS file, at the atlas's own full resolution ----
EXPORT_DIR = os.path.join(ROOT, "exports")
MAX_IMAGE_PX = 120_000_000
MAX_FITS_PX = 40_000_000


def _export_box(d):
    """Atlas pixel box from {x0,y0,x1,y1} or from a sky box {ra,dec,width_deg,height_deg}. Returns ints x0,y0,x1,y1."""
    if "ra" in d and "dec" in d:
        wd, hd = float(d.get("width_deg", 1.0)), float(d.get("height_deg", 1.0))
        cx, cy = _atlas_mod.sky_to_atlas(float(d["ra"]), float(d["dec"]))
        cx, cy = float(cx), float(cy)
        hw, hh = wd * _atlas_mod.PPD / 2.0, hd * _atlas_mod.PPD / 2.0
        x0, y0, x1, y1 = cx - hw, cy - hh, cx + hw, cy + hh
    else:
        x0, y0, x1, y1 = (float(d[k]) for k in ("x0", "y0", "x1", "y1"))
    x0, x1 = sorted((x0, x1))
    y0, y1 = sorted((y0, y1))
    y0, y1 = max(0.0, y0), min(float(_atlas_mod.NTY * _atlas_mod.TILE), y1)
    return int(round(x0)), int(round(y0)), int(round(x1)), int(round(y1))


def _export_name(x0, y0, x1, y1, ext):
    """File name for an atlas export: centre of the box, its size and a timestamp, with a counter so two exports in the same second never overwrite each other."""
    ra, dec = _atlas_mod.atlas_to_sky((x0 + x1) / 2.0, (y0 + y1) / 2.0)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    base = os.path.join(EXPORT_DIR, f"Atlas_RA{float(ra):.2f}_Dec{float(dec):+.2f}_{x1 - x0}x{y1 - y0}_{stamp}")
    path, n = f"{base}.{ext}", 1
    while os.path.exists(path):          # never overwrite an earlier export made in the same second
        n += 1
        path = f"{base}_{n}.{ext}"
    return path


@app.get("/api/atlas/region.png")
def atlas_region_png():
    """The picture of an atlas pixel box at full resolution (RGB PNG). Used by the page to make a JPEG."""
    try:
        x0, y0, x1, y1 = _export_box({k: request.args[k] for k in ("x0", "y0", "x1", "y1")})
        gain = float(request.args.get("gain", 1.0))
    except (KeyError, ValueError):
        return jsonify(ok=False, error="Give x0, y0, x1, y1 (atlas pixels)"), 400
    if x1 <= x0 or y1 <= y0:
        return jsonify(ok=False, error="The box is empty"), 400
    if (x1 - x0) * (y1 - y0) > MAX_IMAGE_PX:
        return jsonify(ok=False, error="That area is too big for one picture (over 120 million pixels). Select less."), 400
    from pngutil import png_rgb
    png = png_rgb(atlas.region_rgb(x0, y0, x1, y1, gain))
    return Response(png, mimetype="image/png", headers={"Cache-Control": "no-store"})


@app.post("/api/atlas/export")
def atlas_export():
    """Save part of the atlas to the exports folder. Body: a box as x0,y0,x1,y1 (atlas pixels) or as ra, dec, width_deg,
    height_deg; format = png, fits or jpeg (jpeg needs Pillow here; the Atlas tab makes JPEGs itself); gain = brightness."""
    d = request.get_json(force=True, silent=True) or {}
    fmt = str(d.get("format", "png")).lower().replace("jpg", "jpeg")
    try:
        x0, y0, x1, y1 = _export_box(d)
        gain = float(d.get("gain", 1.0))
    except (KeyError, ValueError):
        return jsonify(ok=False, error="Give a box: x0,y0,x1,y1 or ra,dec,width_deg,height_deg"), 400
    w, h = x1 - x0, y1 - y0
    if w <= 0 or h <= 0:
        return jsonify(ok=False, error="The box is empty"), 400
    if not atlas.tiles:
        return jsonify(ok=False, error="The atlas is empty"), 400
    os.makedirs(EXPORT_DIR, exist_ok=True)
    if fmt == "fits":
        if w * h > MAX_FITS_PX:
            return jsonify(ok=False, error="That area is too big for a FITS file (over 40 million pixels). Select less."), 400
        path = _export_name(x0, y0, x1, y1, "fits")
        cube, cov = atlas.region_linear(x0, y0, x1, y1)
        _atlas_mod.write_cube_fits(path, cube[:, ::-1, :], x0, y1, {"OBJECT": "Atlas export"})
    elif fmt in ("png", "jpeg"):
        if w * h > MAX_IMAGE_PX:
            return jsonify(ok=False, error="That area is too big for one picture (over 120 million pixels). Select less."), 400
        img = atlas.region_rgb(x0, y0, x1, y1, gain)
        path = _export_name(x0, y0, x1, y1, "png" if fmt == "png" else "jpg")
        if fmt == "png":
            from pngutil import png_rgb
            open(path, "wb").write(png_rgb(img))
        else:
            try:
                from PIL import Image
            except ImportError:
                return jsonify(ok=False, error="JPEG from here needs the Pillow package. Use Export on the Atlas tab (it makes the JPEG in the page), or ask for a PNG."), 501
            Image.fromarray(img).save(path, quality=95, subsampling=0)
    else:
        return jsonify(ok=False, error="format must be jpeg, png or fits"), 400
    return jsonify(ok=True, path=path, width=w, height=h, bytes=os.path.getsize(path), format=fmt)


@app.post("/api/atlas/save-image")
def atlas_save_image():
    """The Atlas tab makes a JPEG in the page and sends it here to be saved. Query: x0,y0,x1,y1 (for the file name)."""
    try:
        x0, y0, x1, y1 = _export_box({k: request.args[k] for k in ("x0", "y0", "x1", "y1")})
    except (KeyError, ValueError):
        return jsonify(ok=False, error="Missing box"), 400
    data = request.get_data()
    if not data.startswith(b"\xff\xd8"):
        return jsonify(ok=False, error="That was not a JPEG"), 400
    os.makedirs(EXPORT_DIR, exist_ok=True)
    path = _export_name(x0, y0, x1, y1, "jpg")
    open(path, "wb").write(data)
    return jsonify(ok=True, path=path, width=x1 - x0, height=y1 - y0, bytes=len(data), format="jpeg")


@app.get("/api/screenshot")
def screenshot_api():
    """A picture of the app's own window (?window=main or live), so you can be shown exactly what is on screen."""
    import screenshot as _shot
    try:
        png = _shot.capture(request.args.get("window", "main"))
    except Exception as e:
        return jsonify(ok=False, error=str(e) or e.__class__.__name__), 500
    return Response(png, mimetype="image/png", headers={"Cache-Control": "no-store"})


# ---------------- live view (fast loop of short exposures, nothing saved) ----------------
live = LiveView(scope)
_STOPS_LIVE = ("/api/capture", "/api/queue/run", "/api/autofocus/start", "/api/calibration/start", "/api/horizon/scan",
               "/api/disconnect", "/api/mode", "/api/focus/move")


@app.before_request
def _live_yields():
    """Anything that needs the camera stops the live view first, so you never get a 'busy' error from it."""
    if request.method == "POST" and request.path in _STOPS_LIVE and live.state["running"]:
        live.stop()


@app.post("/api/live/start")
def live_start():
    """POST /api/live/start: start live view (refused while the playlist, autofocus, a horizon scan or a calibration run uses the camera)."""
    err = None
    if runner["running"] or autofocus.state["running"] or calib.state["running"] or hscan.state["running"]:
        err = "The queue, autofocus, a horizon scan or a calibration run is using the camera"
    d = request.get_json(force=True, silent=True) or {}
    try:
        if err:
            raise RuntimeError(err)
        live.start(d.get("exposure_s", 1.0), d.get("gain"))
    except Exception as e:
        return jsonify(ok=False, error=str(e)), 409
    return jsonify(ok=True)


@app.post("/api/live/stop")
def live_stop():
    """POST /api/live/stop: stop live view."""
    live.stop()
    return jsonify(ok=True)


@app.get("/api/live/state")
def live_state():
    """GET /api/live/state: live view state and the age of the latest picture."""
    return jsonify({**live.state, "seq": live.seq, "age_s": (time.time() - live.png_t) if live.png else None})


@app.get("/api/live.png")
def live_png():
    """GET /api/live.png: the latest live view picture."""
    if not live.png:
        return jsonify(error="No live frame yet"), 404
    return Response(live.png, mimetype="image/png", headers={"Cache-Control": "no-store"})


# ---------------- frame rating ----------------
quality.settings["auto_reject"] = int(load_state().get("auto_reject") or 0)


def _target_dir(name):
    """Folder of a target inside the capture folder (name made file-safe)."""
    return os.path.join(CAPDIR, re.sub(r"[^\w.-]+", "_", name or "untargeted").strip("_") or "untargeted")


@app.get("/api/frames")
def frames_list():
    """Rated frames for a target (default: the one the scope is on, else the most recently written)."""
    name = request.args.get("target") or scope.status().get("target")
    d = _target_dir(name) if name else None
    if not d or not os.path.exists(os.path.join(d, "frames.jsonl")):
        cands = [p for p in __import__("glob").glob(os.path.join(CAPDIR, "*", "frames.jsonl"))]
        if not cands:
            return jsonify(target=None, targets=[], frames=[], alarm=None, auto_reject=quality.settings["auto_reject"])
        d = os.path.dirname(max(cands, key=os.path.getmtime))
    fr = quality.frames_for(d)
    targets_ = sorted(os.path.basename(os.path.dirname(p)) for p in __import__("glob").glob(os.path.join(CAPDIR, "*", "frames.jsonl")))
    return jsonify(target=os.path.basename(d), targets=targets_, frames=fr, alarm=quality.alarm(d), auto_reject=quality.settings["auto_reject"])


@app.post("/api/frames/reject")
def frames_reject():
    """POST /api/frames/reject: reject or restore a light frame (moves it between lights and rejected)."""
    d = request.get_json(force=True)
    td = os.path.join(CAPDIR, os.path.basename(d["target"]))
    ok = quality.set_rejected(td, os.path.basename(d["file"]), bool(d.get("reject", True)), d.get("reason") or "rejected by you")
    return jsonify(ok=ok)


@app.post("/api/frames/measure")
def frames_measure():
    """Rate FITS files that exist on disk but have no record in frames.jsonl yet, and re-rate older records that lack the
    star-trail measurement or the uncapped star count.
    Use this after updating to v19+ when you already have saved frames from earlier sessions."""
    d = request.get_json(force=True, silent=True) or {}
    name = d.get("target") or scope.status().get("target")
    if not name:
        return jsonify(ok=False, error="No target specified"), 400
    td = _target_dir(name)
    lights_dir = os.path.join(td, "lights")
    if not os.path.isdir(lights_dir):
        return jsonify(ok=False, error=f"No lights folder for {name}"), 404
    recs0 = quality.read_records(td)
    existing = {r["file"] for r in recs0}
    have_shape = {r["file"] for r in recs0 if r.get("elong") is not None and r.get("stars_all") is not None}  # older records lack the star-trail measurement or the uncapped star count
    fits_files = sorted(f for f in os.listdir(lights_dir) if f.lower().endswith(".fits") and f not in have_shape)
    if not fits_files:
        return jsonify(ok=True, measured=0, message="All frames already measured")
    from pngutil import luminance_half
    from fits_util import read_fits
    measured = 0
    for fn in fits_files:
        try:
            raw, hdr = read_fits(os.path.join(lights_dir, fn))
            lum = luminance_half(raw, 1, 0)  # Seestar GRBG: offsets (1,0)
            a = quality.analyze(lum)
            if fn in existing:
                quality.update_record(td, fn, a)
            else:
                rec = {"file": fn, "t": hdr.get("DATE-OBS") or datetime.now(timezone.utc).isoformat(timespec="seconds"),
                       "exp": hdr.get("EXPTIME"), "filter": hdr.get("FILTER"), **a}
                quality.add_record(td, rec)
            measured += 1
        except Exception:
            pass
    return jsonify(ok=True, measured=measured)


# ---------------- what is happening right now ----------------
@app.get("/api/activity")
def activity():
    """One line for the header: what the scope is doing, with a progress fraction when we know one."""
    st = scope.status()
    out = {"text": "Idle", "progress": None, "busy": False}
    if not st.get("connected"):
        return jsonify(text="Not connected", progress=None, busy=False)
    name = st.get("target") or "target"
    if hscan.state["running"]:
        h = hscan.state
        return jsonify(text=f"Horizon scan: {h['phase']} ({h['index'] + 1} of {h['total']})", progress=h["index"] / max(h["total"], 1), busy=True)
    if autofocus.state["running"]:
        a = autofocus.state
        return jsonify(text=f"Autofocus: {a['phase']}" + (f" (image {a['index']} of {a['total']})" if a.get("total") else ""),
                       progress=(a["index"] / a["total"]) if a.get("total") else None, busy=True)
    if live.state["running"]:
        return jsonify(text=f"Live view: {live.state['exposure_s']:g} s exposures" + (f", {live.state['fps']:g} frames/s" if live.state["fps"] else ""), progress=None, busy=True)
    prefix = ""
    if calib.state["running"]:
        c = calib.state
        prefix = f"Calibration ({c['kind']}, {c['done']} of {c['total']}): "
    elif runner["running"]:
        i = runner.get("index") or 0
        prefix = f"Queue {i + 1} of {len(queue)}: "
    if st.get("slewing"):
        return jsonify(text=f"{prefix}Slewing to {name}", progress=None, busy=True)
    if st.get("capturing"):
        ph, n, lim = st.get("phase") or "exposing", (st.get("frames") or 0), st.get("frame_limit") or 0
        exp = st.get("exposure_s") or 0
        frame = f"frame {n + 1}" + (f" of {lim}" if lim else "")
        if ph == "exposing" and exp:
            el = max(0.0, time.time() - (st.get("phase_t") or time.time()))
            return jsonify(text=f"{prefix}Exposing {frame}, {min(el, exp):.0f} of {exp:g} s", progress=min(1.0, el / exp), busy=True)
        if ph == "downloading":
            return jsonify(text=f"{prefix}Downloading {frame}", progress=None, busy=True)
        if ph == "saving":
            return jsonify(text=f"{prefix}Saving {frame}", progress=None, busy=True)
        return jsonify(text=f"{prefix}Capturing {frame}", progress=None, busy=True)
    if prefix:
        return jsonify(text=prefix.rstrip(": ") + " working", progress=None, busy=True)
    out["text"] = f"Idle, tracking {name}" if st.get("tracking") and st.get("target") else "Idle"
    return jsonify(out)


# ---------------- calibration frames + session log ----------------
calib = CalibrationRunner(scope, on_event=log)
autofocus.on_done = lambda st: log("autofocus", best=st.get("best"), hfr=st.get("final_hfr"), error=st.get("error"), phase=st.get("phase"))


hscan = HorizonScan(scope, CAPDIR, CFG["latitude"], CFG["longitude"], near_sun, on_event=log)


@app.post("/api/horizon/scan")
def horizon_scan_start():
    """POST /api/horizon/scan: start an automatic horizon scan (refused if the scope is busy)."""
    err = _busy()
    if err:
        return jsonify(ok=False, error=err), 409
    d = request.get_json(force=True, silent=True) or {}
    try:
        scan = hscan.start(d.get("step_deg", 30), d.get("alt_deg", 8), d.get("exposure_s", 0.05),
                           camera=d.get("camera", "telephoto"), new_session=bool(d.get("new_session")))
    except Exception as e:
        return jsonify(ok=False, error=str(e)), 409
    return jsonify(ok=True, scan=scan)


@app.post("/api/horizon/stop")
def horizon_scan_stop():
    """POST /api/horizon/stop: stop the horizon scan."""
    hscan.stop()
    return jsonify(ok=True)


@app.post("/api/restart")
def restart_api():
    """Close the app and start it again with the same settings. Body: {"force": true} to restart even while the scope is
    taking pictures or the playlist is running (otherwise it refuses, so a night's work is not cut short by accident)."""
    force = bool((request.get_json(force=True, silent=True) or {}).get("force"))
    busy = []
    if runner["running"]:
        busy.append("the playlist is running")
    try:
        if scope.status().get("capturing"):
            busy.append("the scope is taking pictures")
    except Exception:
        pass
    if busy and not force:
        return jsonify(ok=False, busy=True, error="Not restarting because " + " and ".join(busy) +
                       ". Stop it first, or ask again with force."), 409
    threading.Thread(target=_restart_now, daemon=True).start()
    return jsonify(ok=True, message="Restarting. The app closes in a moment and opens again by itself.")

# ------------------------------------------------------------------ sky map tiles kept on this PC (hips.py)
HIPS = _hips.Cache(os.path.join(ROOT, "hips_cache"))
ALADIN_JS = "https://aladin.cds.unistra.fr/AladinLite/api/v3/latest/aladin.js"
_MIME = {"jpg": "image/jpeg", "jpeg": "image/jpeg", "png": "image/png", "fits": "application/fits", "json": "application/json"}


@app.get("/hips/<key>/<path:rest>")
def hips_tile(key, rest):
    """GET /hips/<survey>/<path>: a sky-map tile or file, from the local cache or downloaded and saved on first use."""
    sid = _hips.sid_of(key)
    data = HIPS.fetch(sid, rest)
    if data is None:
        return Response(status=404)
    ext = rest.rsplit(".", 1)[-1].lower() if "." in rest.rsplit("/", 1)[-1] else ""
    r = Response(data, mimetype=_MIME.get(ext, "text/plain" if rest.endswith("properties") else "application/octet-stream"))
    r.headers["Cache-Control"] = "public, max-age=86400"
    r.headers["Access-Control-Allow-Origin"] = "*"
    return r


@app.get("/lib/aladin.js")
def lib_aladin():
    """Aladin Lite itself, saved after the first download so the Sky tab also starts with no internet."""
    p = os.path.join(HIPS.root, "_aladin.js")
    if not os.path.exists(p):
        try:
            data = _hips._get(ALADIN_JS, 30)
            open(p, "wb").write(data)
        except Exception:
            return Response(status=404)
    return send_from_directory(HIPS.root, "_aladin.js", mimetype="application/javascript")


@app.get("/api/hips/status")
def hips_status():
    """GET /api/hips/status: tile download progress and the size of the cache."""
    n, b = HIPS.size_on_disk()
    return jsonify(job=HIPS.job, files=n, bytes=b, folder=HIPS.root)


@app.post("/api/hips/prefetch")
def hips_prefetch():
    """POST /api/hips/prefetch: download sky-map tiles in the background (whole sky at low detail plus fine detail around given positions)."""
    d = request.get_json(silent=True) or {}
    sid = d.get("survey") or "P/Mellinger/color"
    regions = [(float(r["ra"]), float(r["dec"]), float(r.get("radius", 15))) for r in d.get("regions", [])]
    ok = HIPS.prefetch(sid, max_order=int(d.get("max_order", 5)), regions=regions,
                       region_orders=[int(o) for o in d.get("region_orders", [6, 7, 8])])
    return jsonify(ok=ok, message="Downloading in the background." if ok else "A download is already running.")


@app.post("/api/hips/stop")
def hips_stop():
    """POST /api/hips/stop: stop the tile download."""
    HIPS.stop()
    return jsonify(ok=True)



@app.post("/api/quit")
def quit_api():
    """Close the app for good (the launcher uses this for 'stop'). Same busy check as restart; {"force": true} overrides."""
    force = bool((request.get_json(force=True, silent=True) or {}).get("force"))
    busy = []
    if runner["running"]:
        busy.append("the playlist is running")
    try:
        if scope.status().get("capturing"):
            busy.append("the scope is taking pictures")
    except Exception:
        pass
    if busy and not force:
        return jsonify(ok=False, busy=True, error="Not closing because " + " and ".join(busy) + ". Stop it first, or ask again with force."), 409

    def _quit():
        """Wait a moment so the answer is sent, release the devices and end the program."""
        time.sleep(0.8)
        try:
            shutdown_devices()
        except Exception:
            pass
        os._exit(0)
    threading.Thread(target=_quit, daemon=True).start()
    return jsonify(ok=True, message="Closing the app.")


def _restart_now():
    """Release the devices, start a fresh copy of the app (marked SEESTAR_RESTARTED so it waits for the port) and end this one."""
    import subprocess
    time.sleep(1.0)                      # let the answer reach whoever asked
    try:
        shutdown_devices()               # release the scope cleanly, same as closing the window
    except Exception:
        pass
    env = dict(os.environ, SEESTAR_RESTARTED="1")
    script = os.path.abspath(sys.argv[0])
    flags = 0
    if os.name == "nt":
        flags = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
    subprocess.Popen([sys.executable, script, *sys.argv[1:]], cwd=os.path.dirname(script) or None, env=env,
                     creationflags=flags, close_fds=True)
    time.sleep(0.5)
    os._exit(0)


@app.get("/api/horizon/auto")
def horizon_auto():
    """The skyline found automatically (compass bins with the height of whatever blocks the sky there)."""
    data = _skyline.load(CAPDIR)
    return jsonify(ok=True, bins=data.get("bins", {}), points=_skyline.points(CAPDIR), min_frames=_skyline.MIN_BIN_SEEN)


@app.post("/api/horizon/auto/scan")
def horizon_auto_scan():
    """Body: target (folder name, or omit for every target), every (use every Nth frame, default 3), limit (most frames).
    Looks through light frames already on disk for roofs and trees. Runs in the background."""
    b = request.get_json(force=True, silent=True) or {}
    if _autoscan["running"]:
        return jsonify(ok=False, error="A skyline scan is already running"), 409
    names = [b["target"]] if b.get("target") else [d for d in sorted(os.listdir(CAPDIR)) if not d.startswith("_")]
    files = []
    every, limit = max(1, int(b.get("every", 3))), max(1, int(b.get("limit", 400)))
    for n in names:
        ld = os.path.join(_target_dir(n), "lights")
        if os.path.isdir(ld):
            files += [os.path.join(ld, f) for f in sorted(os.listdir(ld)) if f.lower().endswith(".fits")][::every]
    files = files[:limit]
    _autoscan.update(running=True, done=0, total=len(files), changed=0, error=None)
    threading.Thread(target=_autoscan_run, args=(files,), daemon=True).start()
    return jsonify(ok=True, total=len(files))


_autoscan = {"running": False, "done": 0, "total": 0, "changed": 0, "error": None}


def _autoscan_run(files):
    """Background job: run the skyline detector over the given frame files and count how many horizon bins changed."""
    from fits_util import read_fits
    from pngutil import luminance_half
    try:
        for p in files:
            try:
                raw, hdr = read_fits(p)
                lum = luminance_half(raw, 1, 0)
                _autoscan["changed"] += _skyline_frame(p, lum, hdr)
            except Exception:
                pass
            _autoscan["done"] += 1
    finally:
        _autoscan["running"] = False


@app.get("/api/horizon/auto/scan")
def horizon_auto_scan_state():
    """GET /api/horizon/auto/scan: progress of the scan of saved frames for the automatic skyline."""
    return jsonify(ok=True, **_autoscan)


@app.get("/api/horizon/state")
def horizon_state():
    """GET /api/horizon/state: horizon scan progress and every scan, newest first, each with the session it belongs to."""
    return jsonify(state=hscan.state, scans=horizon_pano.scans(CAPDIR)[::-1])


@app.get("/api/horizon/pano")
def horizon_pano_get():
    """GET /api/horizon/pano?session=ID&mount=equatorial|altaz: the stitched picture of one horizon session, used by the paint
    tool. It is made here the first time, which takes some seconds. session: see horizon_pano.pick (empty = the newest)."""
    mount = request.args.get("mount") or CFG.get("mount_mode", "equatorial")
    try:
        path = horizon_pano.pano(CAPDIR, request.args.get("session"), loc()[0], mount)
    except Exception as e:
        return jsonify(error=f"The pictures could not be stitched: {e}"), 500
    if not path:
        return jsonify(error="There are no horizon scan pictures yet. Run a scan first, under Photograph it (auto)."), 404
    return send_from_directory(os.path.dirname(path), os.path.basename(path), mimetype="image/jpeg")


@app.get("/api/horizon/mask")
def horizon_mask_get():
    """GET /api/horizon/mask?session=ID: the obstructions you painted on that session's stitched picture (a PNG), so the painting survives a restart."""
    try:
        path = horizon_pano.mask_path(CAPDIR, request.args.get("session", ""))
    except ValueError as e:
        return jsonify(error=str(e)), 400
    if not os.path.exists(path):
        return jsonify(error="nothing painted yet"), 404
    return send_from_directory(os.path.dirname(path), os.path.basename(path), mimetype="image/png")


@app.put("/api/horizon/mask")
def horizon_mask_put():
    """PUT /api/horizon/mask?session=ID: save the painted obstructions (a PNG sent as the request body)."""
    data = request.get_data()
    if not data.startswith(b"\x89PNG") or len(data) > 8_000_000:
        return jsonify(ok=False, error="expected a PNG under 8 MB"), 400
    try:
        path = horizon_pano.mask_path(CAPDIR, request.args.get("session", ""), write=True)
    except ValueError as e:
        return jsonify(ok=False, error=str(e)), 400
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(data)
    return jsonify(ok=True)


@app.get("/api/horizon/image/<scan>/<fn>")
def horizon_image(scan, fn):
    """GET /api/horizon/image/<scan>/<file>: one picture from a horizon scan."""
    return send_from_directory(os.path.join(CAPDIR, "_horizon", os.path.basename(scan)), os.path.basename(fn), mimetype="image/png")


def _busy():
    """A message saying why the camera is not free (not connected, capturing, or the playlist/autofocus/horizon scan/calibration running), or None if it is free."""
    if not scope.status().get("connected"):
        return "Connect to the telescope first"
    if scope.status().get("capturing"):
        return "A capture is running. Stop it first"
    if runner["running"] or autofocus.state["running"] or calib.state["running"] or hscan.state["running"]:
        return "The queue, autofocus, a horizon scan or a calibration run is busy"
    return None


@app.post("/api/calibration/start")
def calibration_start():
    """POST /api/calibration/start: start shooting darks, bias or flats (flats need light_source_ready; frames 1-500)."""
    d = request.get_json(force=True)
    msg = _busy()
    if msg:
        return jsonify(ok=False, error=msg), 409
    try:
        kind = d["kind"]
        frames = max(1, min(int(d.get("frames") or 30), 500))
        if kind == "flat" and not d.get("light_source_ready"):
            return jsonify(ok=False, error="Confirm the light source is in place over the lens first"), 400
        calib.start(kind, float(d.get("exposure_s") or 0) or None, int(d.get("gain") if d.get("gain") is not None else 80), frames, d.get("filter"))
        return jsonify(ok=True)
    except Exception as e:
        return jsonify(ok=False, error=str(e)), 400


@app.post("/api/calibration/stop")
def calibration_stop():
    """POST /api/calibration/stop: stop the calibration run."""
    calib.stop()
    return jsonify(ok=True)


@app.get("/api/calibration/state")
def calibration_state():
    """GET /api/calibration/state: progress of the calibration run."""
    return jsonify(calib.state)


@app.get("/api/calibration/library")
def calibration_library():
    """GET /api/calibration/library: which calibration frames exist and whether your light frames have matching ones."""
    return jsonify(cal_library(CAPDIR))


@app.get("/api/log")
def get_log():
    """GET /api/log: the nightly session log."""
    return jsonify(session_log.nights(CAPDIR))


# ---------------- library browser: every exposure, stack and calibration frame on disk (read-only) ----------------
import browse as _browse


@app.get("/api/browse/groups")
def browse_groups():
    """GET /api/browse/groups: the folders of the library browser."""
    return jsonify(groups=_browse.groups(CAPDIR))


@app.get("/api/browse/list")
def browse_list():
    """GET /api/browse/list: images in a library group (optionally one night)."""
    items, truncated, nights = _browse.list_items(CAPDIR, request.args.get("group") or "*", request.args.get("night") or None)
    return jsonify(items=items, truncated=truncated, nights=nights)


@app.get("/api/browse/image")
def browse_image():
    """GET /api/browse/image: a PNG preview of one library file (full=1 for full size)."""
    try:
        png = _browse.preview(CAPDIR, request.args.get("path", ""), full=request.args.get("full") == "1")
        return Response(png, mimetype="image/png", headers={"Cache-Control": "max-age=3600"})
    except FileNotFoundError:
        return jsonify(error="No such file"), 404
    except Exception as e:
        return jsonify(error=str(e)), 500


# ---------------- mosaic planner: split a patch of sky into overlapping panels, optionally queue them ----------------
import mosaic as _mosaic


@app.post("/api/mosaic/plan")
def mosaic_plan():
    """Body: ra, dec (degrees), width, height (degrees), overlap (0.05-0.6), name, exposure_s, gain, frames, filter,
    add (true appends the panels to the playlist, replace (true) empties the playlist first). Plans only unless add."""
    b = request.get_json(force=True, silent=True) or {}
    try:
        res = _mosaic.plan(b["ra"], b["dec"], b["width"], b["height"], b.get("overlap", 0.2),
                           name=(str(b.get("name") or "Mosaic").strip() or "Mosaic"))
        exp, gain, frames = float(b.get("exposure_s", 10)), int(b.get("gain", 80)), int(b.get("frames", 30))
    except (KeyError, ValueError, TypeError) as e:
        return jsonify(ok=False, error=str(e) if not isinstance(e, KeyError) else f"Missing {e}"), 400
    n = len(res["panels"])
    res["ok"] = True
    res["total_s"] = round(n * frames * exp)
    if b.get("add"):
        if runner["running"]:
            return jsonify(ok=False, error="Stop the playlist before changing it"), 409
        entries = _mosaic.queue_entries(res["panels"], exp, gain, frames, b.get("filter") or "IR (UV/IR cut)")
        if b.get("replace"):
            queue[:] = entries
        else:
            queue.extend(entries)
        res["added"] = len(entries)
        log("mosaic_planned", name=b.get("name") or "Mosaic", panels=n, frames=frames, exposure_s=exp)
    return jsonify(res)


@app.post("/api/mosaic/auto")
def mosaic_auto():
    """Automatic mosaic. Body: ra, dec (the starting spot), then either panels (a count) or hours (a time budget),
    plus overlap, name, exposure_s, gain, frames, filter, add, replace like /api/mosaic/plan. Panels spiral outward
    from the start. Stop the playlist whenever you want; the panels not yet shot just stay in the playlist."""
    b = request.get_json(force=True, silent=True) or {}
    try:
        exp, gain, frames = float(b.get("exposure_s", 10)), int(b.get("gain", 80)), int(b.get("frames", 30))
        res = _mosaic.auto_plan(b["ra"], b["dec"], b.get("panels"), b.get("hours"), exp, frames,
                                overlap=b.get("overlap", 0.2), name=(str(b.get("name") or "Auto Mosaic").strip() or "Auto Mosaic"))
    except (KeyError, ValueError, TypeError) as e:
        return jsonify(ok=False, error=str(e) if not isinstance(e, KeyError) else f"Missing {e}"), 400
    n = len(res["panels"])
    res["ok"] = True
    if b.get("add"):
        if runner["running"]:
            return jsonify(ok=False, error="Stop the playlist before changing it"), 409
        entries = _mosaic.queue_entries(res["panels"], exp, gain, frames, b.get("filter") or "IR (UV/IR cut)")
        if b.get("replace"):
            queue[:] = entries
        else:
            queue.extend(entries)
        res["added"] = len(entries)
        log("mosaic_planned", name=b.get("name") or "Auto Mosaic", panels=n, frames=frames, exposure_s=exp, auto=True)
    return jsonify(res)


@app.post("/api/mosaic/strip")
def mosaic_strip():
    """A line of panels between two points. Body: ra1, dec1, ra2, dec2 (degrees), width (panels across, 1 to 5),
    overlap, name, exposure_s, gain, frames, filter, add, replace, like /api/mosaic/plan."""
    b = request.get_json(force=True, silent=True) or {}
    try:
        exp, gain, frames = float(b.get("exposure_s", 10)), int(b.get("gain", 80)), int(b.get("frames", 30))
        res = _mosaic.strip_plan(b["ra1"], b["dec1"], b["ra2"], b["dec2"], b.get("width", 1), b.get("overlap", 0.2),
                                 name=(str(b.get("name") or "Strip").strip() or "Strip"))
    except (KeyError, ValueError, TypeError) as e:
        return jsonify(ok=False, error=str(e) if not isinstance(e, KeyError) else f"Missing {e}"), 400
    n = len(res["panels"])
    res["ok"] = True
    res["total_s"] = round(n * (frames * exp * 1.08 + 75))
    if b.get("add"):
        if runner["running"]:
            return jsonify(ok=False, error="Stop the playlist before changing it"), 409
        entries = _mosaic.queue_entries(res["panels"], exp, gain, frames, b.get("filter") or "IR (UV/IR cut)")
        if b.get("replace"):
            queue[:] = entries
        else:
            queue.extend(entries)
        res["added"] = len(entries)
        log("mosaic_planned", name=b.get("name") or "Strip", panels=n, frames=frames, exposure_s=exp, strip=True)
    return jsonify(res)


@app.errorhandler(Exception)
def _json_errors(exc):
    """Any API call with a missing or badly shaped body answers with a JSON 400 (not a bare HTML 500), so the page can show the reason. Real faults still answer 500 as JSON, and normal HTTP errors (404 and so on) pass through unchanged."""
    from werkzeug.exceptions import HTTPException
    if isinstance(exc, HTTPException):
        return exc
    if not request.path.startswith("/api/"):
        raise exc
    app.logger.exception("Error in %s", request.path)
    if isinstance(exc, (KeyError, ValueError, TypeError, AttributeError, IndexError)):
        what = f"missing {exc}" if isinstance(exc, KeyError) else str(exc)
        return jsonify(ok=False, error=f"Bad request: {what}"), 400
    return jsonify(ok=False, error=str(exc)), 500



if __name__ == "__main__":
    app.run(host="127.0.0.1", port=CFG.get("port", 8765), debug=False)
