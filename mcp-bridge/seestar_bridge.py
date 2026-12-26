"""Claude Desktop bridge for the Seestar app, full access version (Dec 9, 2026).

Lets Claude read everything the app knows and operate it: scope status, devices, the sky and targets, the
playlist, the library (browse and look at any frame or stack), the live stack, the Sky Atlas, and also run the
telescope (slew, capture, autofocus, playlist, calibration frames, live view).

This wraps the app's existing local HTTP API (server.py); it adds no new control path. Every tool goes through
the same checks the app's own buttons use (busy checks, horizon limit, Sun check). Two things are deliberately
NOT in here:
  * Confirming the solar filter. A slew near the Sun is refused with the app's own message; only you can
    confirm that in the app, because it is a physical fact about the telescope.
  * Switching between simulator and real-scope mode (it restarts the app's state).

See README.md in this folder for setup. In short: pip install -r requirements.txt (pinned below mcp 2.0,
which renamed the FastMCP API this script uses), run the Seestar app, add this script to Claude Desktop's
config, and restart Claude Desktop.
"""
import base64
import os

import requests

BASE = os.environ.get("SEESTAR_APP_URL", "http://127.0.0.1:8765").rstrip("/")
TIMEOUT = 10


def _get(path, **params):
    # The app's own error responses are JSON too (e.g. {"ok": false, "error": "..."}), so return them as data
    # instead of raising; a connection failure (app not running) still raises on its own.
    params = {k: v for k, v in params.items() if v is not None}
    r = requests.get(BASE + path, params=params, timeout=TIMEOUT)
    return r.json()


def _post(path, payload=None, timeout=TIMEOUT + 5):
    r = requests.post(BASE + path, json=payload or {}, timeout=timeout)
    try:
        j = r.json()
    except ValueError:
        return {"ok": False, "error": f"HTTP {r.status_code}"}
    if r.status_code == 409 and isinstance(j, dict) and j.get("needs_solar_confirmation"):
        j["error"] = ("That target is near the Sun. This bridge cannot confirm the solar filter: check the filter is "
                      "installed and confirm in the app's own dialog (slew from the sky map or Targets list).")
    return j


def _put(path, payload):
    r = requests.put(BASE + path, json=payload, timeout=TIMEOUT)
    return r.json()


def _image(_endpoint, /, **params):
    from mcp.types import ImageContent
    params = {k: v for k, v in params.items() if v is not None}
    r = requests.get(BASE + _endpoint, params=params, timeout=TIMEOUT + 50)
    ctype = r.headers.get("content-type", "")
    if r.status_code != 200 or ctype.startswith("application/json"):
        try:
            msg = r.json().get("error", "No image available")
        except Exception:
            msg = f"No image available (HTTP {r.status_code})"
        return {"error": msg}
    return ImageContent(type="image", data=base64.b64encode(r.content).decode("ascii"), mimeType="image/png")


def _with_image(result, with_image):
    """When with_image is true, return [result, picture of the latest frame] so the answer carries image data too.
    If there is no frame to show, the answer comes back alone with a note saying why."""
    if not with_image:
        return result
    img = _image("/api/preview.png")
    if isinstance(img, dict):
        return {**result, "image": img.get("error", "no image available")} if isinstance(result, dict) else result
    return [result, img]


# ================================================================ READ: telescope and app state
def get_status(with_image: bool = False):
    """Current scope status: connected, pointing (RA/Dec and alt/az), tracking, slewing, what the active camera is
    doing (phase, frame count, exposure, gain), any error text, and the time. Read-only. with_image=True also
    sends a picture of the latest frame."""
    return _with_image(_get("/api/status"), with_image)


def get_devices():
    """Every Alpaca device the app knows about (telescope, telephoto and wide cameras, both focusers, filter
    wheel), each with whether it is connected and its own error text if not. Read-only."""
    return _get("/api/devices").get("devices", [])


def get_activity(with_image: bool = False):
    """One line describing what the app is doing right now (idle, slewing, exposing frame N, a horizon scan,
    autofocus, etc.), with a progress fraction when one is known. Read-only. with_image=True also sends a picture
    of the latest frame."""
    return _with_image(_get("/api/activity"), with_image)


def get_config():
    """The app's configuration: mode (simulator or alpaca), location, capture folder, port and so on. Read-only."""
    return _get("/api/config")


def get_camera_info():
    """Which cameras the scope has (telephoto, wide) and which one is active. Read-only."""
    return _get("/api/camera")


def get_focus_state():
    """Focuser position and range, plus autofocus progress and the last result. Read-only."""
    return _get("/api/focus")


def get_daytime_focus_state():
    """Progress and result of the daytime (landscape) focus routine. Read-only."""
    return _get("/api/dayfocus")


def get_solve_status():
    """The plate solver's state and last result, and whether ASTAP is configured. Read-only."""
    return {"status": _get("/api/solve/status"), "config": _get("/api/solve/config")}


def get_live_state():
    """Whether live view is running and how old its latest frame is. Read-only."""
    return _get("/api/live/state")


# ================================================================ READ: sky and planning
def get_targets(limit: int = 20):
    """Tonight's targets from the app's own list: each with altitude now, whether it is visible and a score,
    best first, honouring the app's magnitude and size filters. Read-only."""
    t = _get("/api/targets")
    return t[:limit] if isinstance(t, list) else t


def search_catalog(query: str, limit: int = 15):
    """Search the app's catalogue (Messier, NGC/IC showpieces and bright stars) by id or name, for example
    "M42", "orion" or "andromeda". Returns id, name, RA and Dec in degrees, magnitude and size. Read-only."""
    cat = _get("/api/catalog")
    q = query.strip().lower()
    hits = [o for o in cat.get("dso", []) + cat.get("stars", [])
            if q in str(o.get("id", "")).lower() or q in str(o.get("name", "")).lower()]
    return hits[:limit]


def get_weather():
    """The weather the app has for your location (cloud cover, wind, temperature, forecast). Read-only."""
    return _get("/api/weather")


def get_solar_system():
    """Where the Sun, Moon and planets are right now (RA/Dec, altitude). Read-only."""
    return _get("/api/solar-system")


# ================================================================ READ: playlist, library, stack, atlas
def get_queue():
    """The playlist: each entry's target, exposure, gain, frames and filter. Read-only."""
    return _get("/api/queue")


def get_queue_state(with_image: bool = False):
    """Whether the playlist is running, which entry, and its phase or error. Read-only. with_image=True also sends
    a picture of the latest frame, so you can see what the playlist is shooting."""
    return _with_image(_get("/api/queue/state"), with_image)


def get_session_log():
    """The session log: one entry per night, with targets shot, frame counts, calibration frames, events
    (autofocus, queue runs, weather) and per-target totals. Read-only."""
    return _get("/api/log")


def get_calibration_library():
    """What darks, bias and flats are on file, and whether each group of lights has matching ones. Read-only."""
    return _get("/api/calibration/library")


def get_calibration_state():
    """Whether a calibration run (darks, bias or flats) is going and how far along it is. Read-only."""
    return _get("/api/calibration/state")


def get_frames(target: str = ""):
    """The rated light frames of one target (default: the current or latest one): time, star count, HFR,
    star rating, whether rejected and why, plus the target list and any quality alarm. Read-only."""
    return _get("/api/frames", target=target or None)


def get_stack_status():
    """Live stack status: whether it is enabled, calibration and rejection on or off, frames stacked, rejected or
    skipped and why, the current target, and the last frame's alignment quality. Read-only."""
    return _get("/api/stack/status")


def browse_groups():
    """Every folder of images on disk (each target's lights, rejected, darks and stacks, and the calibration
    library) with its id and file count. Pass an id to browse_list. Read-only."""
    return _get("/api/browse/groups").get("groups", [])


def browse_list(group: str = "*", night: str = "", limit: int = 100):
    """List files on disk, newest first. group is an id from browse_groups, or "*" for everything. night is a
    night like "2026-12-08" (optional). Each file has its path, time, exposure, gain, filter, temperature, and for
    lights the star rating and HFR, for stacks the frame count. Pass a path to view_file to see the picture."""
    r = _get("/api/browse/list", group=group or "*", night=night or None)
    items = r.get("items", [])
    return {"files": items[:limit], "shown": min(limit, len(items)), "total": len(items), "nights": r.get("nights", [])}


def get_atlas_info():
    """The Sky Atlas: how many stacks and tiles it holds and where it covers. Read-only."""
    return _get("/api/atlas/info")


def get_atlas_stacks():
    """Saved stacks on disk and whether each is already in the Atlas. Read-only."""
    return _get("/api/atlas/stacks")


def get_atlas_state():
    """State of the Atlas build job (plate solving and blending), per stack results and any error. Read-only."""
    return _get("/api/atlas/state")


# ================================================================ SEE: pictures
def look_at_sky(view: str = "auto"):
    """A picture of what the telescope currently sees. view: "auto" (the live stack if it has frames, else the
    latest single-frame preview), "single", or "stack". Returns an error message, not an image, if there is
    nothing to show yet."""
    use_stack = view == "stack" or (view == "auto" and _get("/api/stack/status").get("frames", 0) > 0)
    return _image("/api/stack.png" if use_stack else "/api/preview.png", n=1 if use_stack else None)


def take_picture(exposure_s: float = 5.0, camera: str = "telephoto"):
    """Take one fresh test exposure right now and send it back as a picture. Nothing is saved or stacked, so it
    leaves no stray frames in a target's folder. Not while a capture, the playlist or autofocus is running (use
    look_at_sky then). Returns the settings used and the picture."""
    from mcp.types import ImageContent
    r = requests.post(BASE + "/api/grab", json={"exposure_s": exposure_s, "cam": camera}, timeout=TIMEOUT + exposure_s + 60)
    if r.status_code != 200 or r.headers.get("content-type", "").startswith("application/json"):
        try:
            msg = r.json().get("error", "No image")
        except Exception:
            msg = f"No image (HTTP {r.status_code})"
        return {"ok": False, "error": msg}
    return [{"ok": True, "exposure_s": exposure_s, "camera": camera},
            ImageContent(type="image", data=base64.b64encode(r.content).decode("ascii"), mimeType="image/png")]


def screenshot_app(window: str = "main"):
    """A picture of the Seestar app's own window exactly as it looks on screen right now (the Atlas, the library,
    a chart, an error message...), so you can see what the person is describing. window: "main" (the app) or "live"
    (the pop-out live view window). Windows only; the window must be open and not minimized. Nothing is saved."""
    return _image("/api/screenshot", window=window)


def look_at_live_view():
    """The latest frame from live view (short exposures, nothing saved). Start it with start_live_view."""
    return _image("/api/live.png")


def view_file(path: str, full: bool = False):
    """A picture of any saved frame, stack or calibration frame. path is the "path" field from browse_list
    (for example "Orion_Nebula/stacks/stack_Orion_Nebula_20f_20261209-002627.fits"). full=True gives full
    resolution (slower the first time); the default is a quick preview. Raw frames are shown stretched and
    colour balanced, darks and bias as a plain stretch."""
    return _image("/api/browse/image", path=path, full="1" if full else None)


# ================================================================ DO: connection and motion
def connect_scope():
    """Connect to the telescope (discovery plus all devices). Can take about 10 to 20 seconds."""
    return _post("/api/connect", timeout=90)


def disconnect_scope():
    """Disconnect from the telescope and release the camera so the Seestar app can use it."""
    return _post("/api/disconnect")


def reconnect_device(device_id: str):
    """Reconnect one device that shows disconnected or errored in get_devices; pass its "id" field (for example
    "camera_wide", "focuser_tele", "telescope")."""
    return _post("/api/devices/reconnect", {"id": device_id})


def slew(ra_deg: float, dec_deg: float, name: str = "", plate_solve: bool = True):
    """Slew the telescope to RA and Dec in DEGREES (RA 0 to 360, not hours: multiply hours by 15). Goes through
    the app's checks: below-horizon limit, and a target near the Sun is refused until the solar filter is
    confirmed in the app itself. plate_solve centres the target afterwards (real scope only). The slew runs in
    the background; poll get_status or get_activity."""
    return _post("/api/slew", {"ra": ra_deg, "dec": dec_deg, "name": name or f"RA {ra_deg / 15:.3f}h Dec {dec_deg:.2f}",
                               "solve": plate_solve}, timeout=60)


def slew_to_object(query: str, plate_solve: bool = True):
    """Slew to a catalogue object, planet, Sun or Moon by id or name ("M42", "Andromeda", "Jupiter"). If several
    match it returns the matches instead of moving. Same checks as slew."""
    cat = _get("/api/catalog")
    pool = cat.get("dso", []) + cat.get("stars", []) + [b for b in _get("/api/solar-system") if isinstance(b, dict)]
    q = query.strip().lower()
    exact = [o for o in pool if q in (str(o.get("id", "")).lower(), str(o.get("name", "")).lower())]
    hits = exact or [o for o in pool if q in str(o.get("id", "")).lower() or q in str(o.get("name", "")).lower()]
    if not hits:
        return {"ok": False, "error": f"Nothing in the catalogue matches '{query}'"}
    if len(hits) > 1:
        return {"ok": False, "error": "Several objects match; ask again with a more exact name or id",
                "matches": [{"id": o.get("id"), "name": o.get("name")} for o in hits[:10]]}
    o = hits[0]
    return {"object": {"id": o.get("id"), "name": o.get("name")}, **slew(o["ra"], o["dec"], o.get("name") or o.get("id"), plate_solve)}


def nudge(degrees_east: float = 0.0, degrees_up: float = 0.0):
    """Nudge the scope from where it points by degrees in azimuth (positive east) and altitude (positive up)."""
    return _post("/api/nudge", {"daz": degrees_east, "dalt": degrees_up})


def abort_slew():
    """Abort a slew and stop the playlist and any horizon scan. The first thing to call if something looks wrong."""
    return _post("/api/abort")


def set_target_name(name: str):
    """Name the current target; saved frames and stacks are filed under this name."""
    return _post("/api/target-name", {"name": name})


def set_tracking_rate(rate: str = "sidereal"):
    """Tracking rate: "sidereal" (stars, the normal choice), "lunar" or "solar"."""
    r = {"sidereal": 0, "lunar": 1, "solar": 2}.get(rate.lower())
    return _post("/api/tracking_rate", {"rate": r}) if r is not None else {"ok": False, "error": "rate must be sidereal, lunar or solar"}


def select_camera(camera: str = "telephoto"):
    """Switch the active camera: "telephoto" or "wide". Not while capturing or focusing."""
    return _post("/api/camera/select", {"camera": camera}, timeout=60)


# ================================================================ DO: capture and focus
def start_capture(exposure_s: float = 10.0, gain: int = 80, frames: int = 0, filter_name: str = ""):
    """Start taking light frames at the current pointing. frames=0 keeps going until stop_capture. filter_name is
    optional ("IR", "LP", "Dark"; matched on its first word). Frames are saved and fed to the live stack."""
    body = {"exposure_s": exposure_s, "gain": gain, "frames": frames}
    if filter_name:
        body["filter"] = filter_name
    return _post("/api/capture", body, timeout=60)


def stop_capture():
    """Stop the capture that is running."""
    return _post("/api/capture", {"action": "stop"})


def focus_move(position: int = None, delta: int = None):
    """Move the focuser to an absolute position, or by delta steps from where it is. Use get_focus_state for the range."""
    body = {"position": position} if position is not None else {"delta": delta or 0}
    return _post("/api/focus/move", body, timeout=60)


def focus_halt():
    """Stop the focuser and any autofocus run."""
    return _post("/api/focus/halt")


def start_autofocus(step: int = 10, count: int = 6, exposure_s: float = 2.0):
    """Run the autofocus sweep (count positions, step apart, each exposed exposure_s) and move to the best.
    Needs the scope connected and pointed at stars. Watch get_focus_state."""
    return _post("/api/autofocus/start", {"step": step, "count": count, "exposure_s": exposure_s}, timeout=60)


def stop_autofocus():
    """Stop autofocus."""
    return _post("/api/autofocus/stop")


def start_daytime_focus(step: int = 30, count: int = 8, exposure_s: float = None):
    """Run the daytime focus routine on a landscape (maximises sharpness). Use very short exposures."""
    return _post("/api/dayfocus/start", {"step": step, "count": count, "exposure_s": exposure_s}, timeout=60)


def stop_daytime_focus():
    """Stop the daytime focus routine."""
    return _post("/api/dayfocus/stop")


def start_live_view(exposure_s: float = 1.0, gain: int = None):
    """Start live view: a loop of short exposures shown as they arrive, nothing saved. See it with look_at_live_view."""
    return _post("/api/live/start", {"exposure_s": exposure_s, "gain": gain}, timeout=60)


def stop_live_view():
    """Stop live view."""
    return _post("/api/live/stop")


# ================================================================ DO: playlist
def set_queue(entries: list):
    """Replace the whole playlist. Each entry: {"name", "ra" (degrees), "dec" (degrees), "exposure_s", "gain",
    "frames", "filter"}. Use get_queue first to see the shape."""
    return _put("/api/queue", entries)


def add_to_queue(name: str, ra_deg: float, dec_deg: float, exposure_s: float = 10.0, gain: int = 80,
                 frames: int = 30, filter_name: str = "IR (UV/IR cut)"):
    """Add one target to the end of the playlist."""
    q = _get("/api/queue")
    q = q if isinstance(q, list) else []
    q.append({"name": name, "ra": ra_deg, "dec": dec_deg, "exposure_s": exposure_s, "gain": gain, "frames": frames, "filter": filter_name})
    return _put("/api/queue", q)


def clear_queue():
    """Empty the playlist."""
    return _put("/api/queue", [])


def run_queue():
    """Run the playlist: for each entry slew, then capture its frames. Targets near the Sun stop it. Watch get_queue_state."""
    return _post("/api/queue/run", timeout=30)


def stop_queue():
    """Stop the playlist run and the capture it is in."""
    return _post("/api/queue/stop")


# ================================================================ DO: calibration frames and horizon
def start_calibration(kind: str, gain: int = 80, frames: int = 30, exposure_s: float = None, filter_name: str = "",
                      light_source_ready: bool = False):
    """Shoot calibration frames into the shared library. kind: "dark" (needs exposure_s matching your lights),
    "bias", or "flat" (needs filter_name such as "IR" and light_source_ready=True, which you may only set after
    the person tells you a light source is over the lens). Watch get_calibration_state."""
    body = {"kind": kind, "gain": gain, "frames": frames, "exposure_s": exposure_s}
    if filter_name:
        body["filter"] = filter_name
    if kind == "flat":
        body["light_source_ready"] = bool(light_source_ready)
    return _post("/api/calibration/start", body, timeout=60)


def stop_calibration():
    """Stop the calibration run."""
    return _post("/api/calibration/stop")


def start_horizon_scan(step_deg: float = 30, alt_deg: float = 8, exposure_s: float = 0.05, camera: str = "telephoto", new_session: bool = False):
    """Start the horizon scan: slew around the horizon and save one frame per compass stop. Scans made within an hour of
    each other are one session and are stitched together; new_session=True keeps this one apart (the scope was moved)."""
    return _post("/api/horizon/scan", {"step_deg": step_deg, "alt_deg": alt_deg, "exposure_s": exposure_s, "camera": camera, "new_session": new_session}, timeout=60)


def stop_horizon_scan():
    """Stop the horizon scan."""
    return _post("/api/horizon/stop")


LAUNCHER = os.environ.get("SEESTAR_LAUNCHER_URL", "http://127.0.0.1:8766").rstrip("/")


def _launcher(cmd, force=False):
    """Talk to launcher.py (the small helper that runs on the PC). The key lives in launcher_key.txt in the app folder."""
    keyfile = os.environ.get("SEESTAR_LAUNCHER_KEY_FILE") or os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "launcher_key.txt")
    try:
        key = open(keyfile).read().strip()
    except OSError:
        return {"ok": False, "error": "launcher_key.txt not found. The launcher has not been installed yet: run install-launcher.bat in the mcp-bridge folder on the PC once."}
    try:
        r = requests.post(LAUNCHER + "/" + cmd, json={"force": force}, headers={"X-Key": key}, timeout=60)
        return r.json()
    except requests.ConnectionError:
        return {"ok": False, "error": "The launcher is not running. Run install-launcher.bat in the mcp-bridge folder on the PC once (it then starts with Windows)."}


def app_status():
    """Is the Seestar app running? Asks the launcher, so it works even when the app is closed."""
    return _launcher("status")


def start_app():
    """Start the Seestar app (real scope mode) through the launcher. Needs the launcher installed on the PC."""
    return _launcher("start")


def stop_app(force: bool = False):
    """Close the Seestar app through the launcher. Refuses while the playlist runs or the scope is capturing unless force=True."""
    return _launcher("stop", force)


def restart_app(force: bool = False):
    """Close the Seestar app and start it again by itself (needed after Python files change). It refuses while the scope is
    taking pictures or the playlist is running unless force=True. The scope disconnects: afterwards call connect_scope.
    This also drops the bridge's connection for a few seconds."""
    return _post("/api/restart", {"force": force})


def export_atlas(ra: float, dec: float, width_deg: float = 1.0, height_deg: float = 1.0, format: str = "png",
                 brightness: float = 1.0):
    """Save part of the sky atlas to the app's exports folder at the atlas's full resolution (about 2.5 arcsec per pixel).
    ra and dec (degrees) are the centre, width_deg and height_deg the size. format: png or fits (fits = linear red, green
    blue planes with sky coordinates; jpeg only works if Pillow is installed, otherwise use the Export button on the Atlas
    tab). brightness matches the Atlas brightness slider (1.0 = middle). Returns the saved file's path."""
    return _post("/api/atlas/export", {"ra": ra, "dec": dec, "width_deg": width_deg, "height_deg": height_deg,
                                       "format": format, "gain": brightness})


def get_auto_horizon():
    """The skyline the app has worked out by itself from your light frames: roofs, trees and walls as compass bins
    (az, alt). A bin only counts once three frames agree. Read-only."""
    return _get("/api/horizon/auto")


def scan_auto_horizon(target: str = "", every: int = 3):
    """Look through light frames already on disk for roofs and trees and add them to the automatic skyline. target is a
    folder name (omit for every target); every = use every Nth frame. Runs in the background; watch get_auto_horizon."""
    body = {"every": every}
    if target:
        body["target"] = target
    return _post("/api/horizon/auto/scan", body)


def get_horizon_state():
    """Progress of the horizon scan. Read-only."""
    return _get("/api/horizon/state")


# ================================================================ DO: stack, frames, atlas
def stack_reset():
    """Throw away the current live stack and start over (saved files are untouched)."""
    return _post("/api/stack/reset")


def stack_enable(enabled: bool = True):
    """Turn live stacking on or off."""
    return _post("/api/stack/enable", {"enabled": enabled})


def stack_reject(enabled: bool = True):
    """Turn the stacker's outlier rejection (satellite trails, hot pixels) on or off."""
    return _post("/api/stack/reject", {"enabled": enabled})


def stack_calibrate(enabled: bool = True):
    """Turn dark and flat calibration of incoming frames on or off (applies from the next frame)."""
    return _post("/api/stack/calibrate", {"enabled": enabled})


def stack_save():
    """Save the current live stack as FITS (clean linear data) and PNG into the target's stacks folder."""
    return _post("/api/stack/save", {}, timeout=120)


def restack_target(target: str, exposure_s: float = None):
    """Stack a target's saved light frames again with the current stacker (dark and flat calibration, banding fix,
    colour balance). target is the folder name from browse_groups, for example "Orion_Nebula". Mixed exposures can't
    share a stack, so the most common exposure is used unless exposure_s is given. Writes a NEW stack next to the old
    ones; nothing is deleted. It runs in the background; watch get_restack_state."""
    body = {"target": target}
    if exposure_s:
        body["exposure_s"] = exposure_s
    return _post("/api/stack/restack", body)


def get_restack_state():
    """Progress and result of a re-stack run. Read-only."""
    return _get("/api/stack/restack/state")


def reject_frame(target: str, file: str, reject: bool = True, reason: str = ""):
    """Move one light frame to the target's rejected folder (or back with reject=False). Nothing is deleted.
    file is the file name from get_frames or browse_list."""
    return _post("/api/frames/reject", {"target": target, "file": file, "reject": reject, "reason": reason or "rejected via Claude"})


def measure_frames(target: str):
    """Rate light frames of a target that were saved before frame rating existed."""
    return _post("/api/frames/measure", {"target": target}, timeout=300)


def atlas_add(all_new: bool = True, files: list = None, force: bool = False, hint_ra_deg: float = None, hint_dec_deg: float = None):
    """Plate solve saved stacks and add them to the Sky Atlas. all_new=True adds every saved stack not yet in
    it; or pass files (full paths from get_atlas_stacks). hint_ra_deg/hint_dec_deg speed up solving. It runs in
    the background; watch get_atlas_state."""
    body = {"force": force}
    if files:
        body["files"] = files
    else:
        body["all"] = all_new
    if hint_ra_deg is not None and hint_dec_deg is not None:
        body.update(hint_ra=hint_ra_deg, hint_dec=hint_dec_deg)
    return _post("/api/atlas/add", body, timeout=30)


def atlas_reset(confirm: bool = False):
    """Clear the whole Sky Atlas (the saved stacks themselves are untouched). Only call with confirm=True after
    the person has said to."""
    return _post("/api/atlas/reset", {"confirm": bool(confirm)})


TOOLS = [
    # read
    get_status, get_devices, get_activity, get_config, get_camera_info, get_focus_state, get_daytime_focus_state,
    get_solve_status, get_live_state, get_targets, search_catalog, get_weather, get_solar_system, get_queue,
    get_queue_state, get_session_log, get_calibration_library, get_calibration_state, get_frames, get_stack_status,
    browse_groups, browse_list, get_atlas_info, get_atlas_stacks, get_atlas_state, get_restack_state, get_horizon_state, get_auto_horizon,
    # see
    look_at_sky, look_at_live_view, take_picture, view_file, screenshot_app,
    # connection and motion
    connect_scope, disconnect_scope, reconnect_device, slew, slew_to_object, nudge, abort_slew, set_target_name,
    set_tracking_rate, select_camera,
    # capture, focus, live view
    start_capture, stop_capture, focus_move, focus_halt, start_autofocus, stop_autofocus, start_daytime_focus,
    stop_daytime_focus, start_live_view, stop_live_view,
    # playlist
    set_queue, add_to_queue, clear_queue, run_queue, stop_queue, scan_auto_horizon, restart_app, app_status, start_app, stop_app, export_atlas,
    # calibration and horizon
    start_calibration, stop_calibration, start_horizon_scan, stop_horizon_scan,
    # stack, frames, atlas
    stack_reset, stack_enable, stack_reject, stack_calibrate, stack_save, restack_target, reject_frame, measure_frames, atlas_add, atlas_reset,
]


def main():
    from mcp.server.fastmcp import FastMCP
    app = FastMCP("Seestar Bridge")
    for fn in TOOLS:
        app.tool()(fn)
    app.run()


if __name__ == "__main__":
    main()
