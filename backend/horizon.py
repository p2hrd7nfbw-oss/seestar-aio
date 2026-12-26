"""Horizon scan: slew around the horizon at a fixed altitude, save one frame per compass stop.
You then click the skyline in each frame (in the app) to build your own horizon line.

Climbing mode: at each compass stop the scan starts at the requested altitude. If the top strip
of the frame looks blocked (bright in daylight, or uniformly dark at night) it tilts up by one
FOV height and shoots again, repeating until the top strip looks like sky or the ceiling is hit.
The highest unblocked frame is the one shown; the clicked altitude is computed from that frame.

Refused-stop handling: if the scope refuses a slew (e.g. 0x4FF below-horizon), the scan retries
at higher altitude (REFUSE_STEP_DEG increments, up to REFUSE_MAX_ALT).  If it still refuses,
the stop is skipped and the scan continues."""
import json, math, os, threading, time
from datetime import datetime, timezone
import numpy as np
from ephemeris import altaz
from pngutil import auto_stretch, png_gray

# Climbing parameters
CLIMB_CEILING_DEG = 88.0   # never tilt higher than this (was 65, which made a ring above 65 degrees take no pictures)
CLIMB_STEP_FRAC = 0.75     # step up by this fraction of the FOV height each time
TOP_STRIP_FRAC = 0.20      # fraction of frame height to test for "is the top clear?"
BLOCKED_BRIGHT = 0.75      # median of top strip > this fraction of frame max → blocked (daylight)
BLOCKED_DARK = 0.03        # median of top strip < this fraction of frame max → blocked (night, solid dark = trees)

# Refused-stop handling (scope returns 0x4FF "below horizon")
REFUSE_STEP_DEG = 5.0      # nudge up by this many degrees each retry
REFUSE_MAX_ALT  = 45.0     # give up and skip the stop if we've climbed this high


def radec_from_altaz(alt, az, lat, lon, dt):
    """Inverse of ephemeris.altaz (J2000 treated as of-date; error is well under a field of view)."""
    a, z, la = math.radians(alt), math.radians(az), math.radians(lat)
    dec = math.asin(max(-1, min(1, math.sin(a) * math.sin(la) + math.cos(a) * math.cos(la) * math.cos(z))))
    ha = math.atan2(-math.sin(z) * math.cos(a), math.sin(a) * math.cos(la) - math.cos(a) * math.sin(la) * math.cos(z))
    jd = dt.timestamp() / 86400.0 + 2440587.5
    gmst = (280.46061837 + 360.98564736629 * (jd - 2451545.0)) % 360
    return (gmst + lon - math.degrees(ha)) % 360, math.degrees(dec)


def horizon_alt(points, az):
    """Altitude of a traced horizon (list of {az, alt}) at a compass azimuth; 0 if there is none."""
    auto = [p for p in (points or []) if p.get("auto")]
    points = [p for p in (points or []) if not p.get("auto")]
    a = 0.0                              # skyline found automatically from frames: isolated bumps, never interpolated
    for p in auto:
        d = abs((az - p["az"] + 180.0) % 360.0 - 180.0)
        if d <= 1.5 and p["alt"] > a:
            a = p["alt"]
    return max(a, _manual_alt(points, az))


def _manual_alt(points, az):
    """Altitude of the hand-made horizon line at azimuth az, interpolating between the points (wrapping at north). With no points it is 0; with one point, that point's altitude."""
    h = sorted(points or [], key=lambda p: p["az"])
    if len(h) < 2:
        return h[0]["alt"] if h else 0.0
    n = len(h)
    for i in range(n):
        a, b = h[i], h[(i + 1) % n]
        bz = b["az"] + (360 if i == n - 1 else 0)
        z = az + 360 if (i == n - 1 and az < a["az"]) else az
        if a["az"] <= z <= bz:
            return a["alt"] + (b["alt"] - a["alt"]) * ((z - a["az"]) / max(bz - a["az"], 1e-6))
    return h[0]["alt"]


class HorizonScan:
    """Automatic horizon scan with the telephoto camera: points the scope at evenly spaced compass directions, climbs until the top of the frame shows open sky, and saves a picture and its angles for each stop. Runs on a background thread; progress is in `state`."""
    def __init__(self, scope, capture_dir, lat, lon, near_sun, on_event=None):
        """scope is the scope object, capture_dir the capture folder (results go in _horizon/), lat/lon the site, near_sun(ra, dec) says whether a position is too close to the Sun, on_event(type, **data) logs events."""
        self.scope, self.dir, self.lat, self.lon = scope, capture_dir, lat, lon
        self.near_sun, self.on_event = near_sun, on_event or (lambda *a, **k: None)
        self.state = {"running": False, "phase": "", "index": 0, "total": 0, "error": None, "scan": None, "skipped": []}
        self._stop = False

    def stop(self):
        """Ask a running scan to stop at the next safe point."""
        self._stop = True

    def _wait(self, cond, timeout=240):
        """Poll cond() until it is true. Returns False if the scan was stopped or the timeout (seconds) ran out first."""
        end = time.time() + timeout
        while not cond():
            if self._stop or time.time() > end:
                return False
            time.sleep(0.4)
        return True

    def start(self, step_deg=30, alt_deg=8, exposure_s=0.05, camera="telephoto"):
        """Start a scan in the background. step_deg is the spacing between compass stops (clamped to 10-90), alt_deg the first altitude tried at each stop, exposure_s the starting exposure. Returns the scan id (a timestamp). Raises if a scan is already running."""
        if self.state["running"]:
            raise RuntimeError("A horizon scan is already running")
        step = max(10, min(90, float(step_deg)))
        stops = [round(a, 1) for a in np.arange(0, 360, step)]
        scan = time.strftime("%Y%m%d-%H%M%S")
        os.makedirs(os.path.join(self.dir, "_horizon", scan), exist_ok=True)
        self._stop = False
        self.state.update(running=True, phase="starting", index=0, total=len(stops), error=None, scan=scan, skipped=[], camera=camera)
        threading.Thread(target=self._run, args=(scan, stops, float(alt_deg), float(exposure_s)), daemon=True).start()
        return scan

    def _grab(self, exposure_s):
        """One short frame; halve the exposure if it is blown out, double it if it is nearly black."""
        lim = self.scope.exposure_limits()
        e = min(max(exposure_s, lim[0]), lim[1])
        for _ in range(6):
            arr = self.scope.focus_grab(e)
            p99 = float(np.percentile(arr, 99))
            if p99 > 58000 and e > lim[0] * 1.01:
                e = max(lim[0], e / 2)
            elif p99 < 6000 and e < min(lim[1], 2.0) * 0.99 and self.scope.kind != "simulator":
                e = min(lim[1], e * 2)
            else:
                break
        return arr, e

    @staticmethod
    def _top_clear(arr):
        """Return True if the top strip of the frame looks like open sky.
        Blocked in daylight = very bright; blocked at night = solid dark (a solid obstacle).
        Open sky at night is mid-toned (some stars) or gradient; open sky in daylight is very bright
        BUT has a gradient and variance, while a solid roof/tree-top is uniformly bright.
        Strategy: measure median of the top strip relative to the whole frame max, and variance.
        Uniformly very bright or uniformly very dark both indicate blocked."""
        h = arr.shape[0]
        strip = arr[:max(1, int(h * TOP_STRIP_FRAC)), :]
        frame_max = float(np.percentile(arr, 99)) or 1.0
        strip_med = float(np.median(strip)) / frame_max
        strip_std = float(np.std(strip)) / frame_max
        # Uniformly solid-bright (roof reflecting sun) or uniformly solid-dark (trees at night)
        if strip_std < 0.04 and strip_med > BLOCKED_BRIGHT:
            return False   # solid-bright obstacle
        if strip_std < 0.04 and strip_med < BLOCKED_DARK:
            return False   # solid-dark obstacle (tree silhouette etc.)
        return True

    def _run(self, scan, stops, alt, exposure_s):
        """The scan itself (background thread). At each compass stop: slew (nudging up if the scope refuses a below-horizon target), photograph, and climb until the frame's top strip is open sky. Stops near the Sun are skipped. Saves azNNN.png and meta.json per scan and always aborts the scope when finished."""
        meta = []
        try:
            fov = self.scope.status().get("fov") or (2.8, 1.6)
            fov_h = fov[1]  # degrees per frame vertically
            step_deg = fov_h * CLIMB_STEP_FRAC
            for i, az in enumerate(stops):
                if self._stop:
                    break
                current_alt = alt
                best_arr = best_e = best_alt = None
                refused_alt = current_alt  # tracks retries after a scope refusal
                # --- climb loop at this azimuth ---
                while current_alt <= CLIMB_CEILING_DEG and not self._stop:
                    self.state.update(index=i, phase=f"slewing to {az:.0f}° / {current_alt:.0f}°")
                    ra, dec = radec_from_altaz(current_alt, az, self.lat, self.lon, datetime.now(timezone.utc))
                    if self.near_sun(ra, dec):
                        break  # skip this whole stop if near Sun at any altitude
                    # --- slew, retrying upward if scope refuses (0x4FF below-horizon) ---
                    slew_ok = False
                    while current_alt <= max(REFUSE_MAX_ALT, CLIMB_CEILING_DEG) and not self._stop:
                        try:
                            self.scope.slew(ra, dec, "Horizon scan", solve=False)
                            slew_ok = True
                            break
                        except Exception as exc:
                            msg = str(exc)
                            if "0x4ff" in msg.lower() or "below horizon" in msg.lower() or "0x4FF" in msg:
                                current_alt = round(current_alt + REFUSE_STEP_DEG, 1)
                                if current_alt > REFUSE_MAX_ALT:
                                    break  # give up on this stop
                                self.state["phase"] = f"retrying {az:.0f}° → {current_alt:.0f}° (scope limit)"
                                ra, dec = radec_from_altaz(current_alt, az, self.lat, self.lon, datetime.now(timezone.utc))
                            else:
                                raise  # unexpected error — let the outer handler catch it
                    if self._stop:
                        break
                    if not slew_ok:
                        self.state["skipped"].append({"az": az, "reason": "below scope horizon limit"})
                        best_arr = None  # ensure this stop is marked as skipped below
                        break
                    if not self._wait(lambda: not self.scope.status().get("slewing")):
                        self._stop = True
                        break
                    time.sleep(2.0)  # settle
                    self.state["phase"] = f"photographing {az:.0f}° / {current_alt:.0f}°"
                    arr, e = self._grab(exposure_s)
                    best_arr, best_e, best_alt = arr, e, current_alt
                    if self._top_clear(arr):
                        break  # found open sky — stop climbing
                    current_alt = round(current_alt + step_deg, 1)
                if self._stop:
                    break
                if best_arr is None:
                    if not any(isinstance(s, dict) and s.get("az") == az for s in self.state["skipped"]):
                        self.state["skipped"].append({"az": az, "reason": "no frame"})
                    continue
                fn = f"az{int(round(az)):03d}.png"
                open(os.path.join(self.dir, "_horizon", scan, fn), "wb").write(
                    png_gray(auto_stretch(best_arr)))
                # report where the scope really pointed at the final altitude
                s = self.scope.status()
                real_alt, real_az = (
                    altaz(s["ra"], s["dec"], self.lat, self.lon, datetime.now(timezone.utc))
                    if s.get("ra") is not None else (best_alt, az)
                )
                meta.append({
                    "az": round(real_az, 1), "alt": round(real_alt, 2), "file": fn,
                    "exposure_s": round(best_e, 5),
                    "h": int(best_arr.shape[0]), "w": int(best_arr.shape[1]),
                    "fov_w": fov[0], "fov_h": fov_h,
                    "climbed": best_alt > alt,  # flag so the UI can show it climbed
                    "camera": self.state.get("camera", "telephoto"),
                })
                json.dump(meta, open(os.path.join(self.dir, "_horizon", scan, "meta.json"), "w"))
        except Exception as e:
            self.state["error"] = str(e)
        finally:
            try:
                self.scope.abort()
            except Exception:
                pass
            self.on_event("horizon_scan", scan=scan, stops=len(meta), error=self.state["error"], stopped=self._stop)
            self.state.update(running=False, phase="")


def latest_scan(capture_dir):
    """The most recent saved horizon scan as {'scan': id, 'stops': [...]}, or None if there is none."""
    base = os.path.join(capture_dir, "_horizon")
    if not os.path.isdir(base):
        return None
    for name in sorted(os.listdir(base), reverse=True):
        p = os.path.join(base, name, "meta.json")
        if os.path.exists(p):
            return {"scan": name, "stops": json.load(open(p))}
    return None


def all_scans(capture_dir):
    """Every horizon scan, newest first. Used by the frontend to show all thumbnails across scans."""
    base = os.path.join(capture_dir, "_horizon")
    if not os.path.isdir(base):
        return []
    out = []
    for name in sorted(os.listdir(base), reverse=True):
        p = os.path.join(base, name, "meta.json")
        if os.path.exists(p):
            out.append({"scan": name, "stops": json.load(open(p))})
    return out
