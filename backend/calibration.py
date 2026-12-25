"""Calibration frames (darks, bias, flats) shot into one shared library, plus a scan of what is on file.

Library layout (under the capture folder):
  _calibration/darks/<exposure>s_g<gain>/   dark_<exp>s_g<gain>_t<temp>C_<time>_<n>.fits
  _calibration/bias/g<gain>/                bias_...
  _calibration/flats/<filter>_g<gain>/      flat_...
"""
import glob, os, re, threading, time
from datetime import datetime

from fits_util import read_header

DARK_TEMP_TOLERANCE_C = 5.0   # rule of thumb: darks within this many degrees of the lights count as a match
FLAT_TARGET_ADU = 32000       # about half of full scale
BLACK_LEVEL = 2000            # approximate sensor offset seen in real frames (used when scaling flat exposures)


def cal_root(capture_dir):
    """Folder that holds the calibration frames (darks, bias, flats) inside the capture folder."""
    return os.path.join(capture_dir, "_calibration")


def _temp_of(name):
    """Sensor temperature in °C from a calibration file name like '..._t-5.0C_...', or None."""
    m = re.search(r"_t(-?\d+(?:\.\d+)?)C_", name)
    return float(m.group(1)) if m else None


def _scan_kind(capture_dir, kind):
    """List the calibration sets of one kind ('darks', 'bias' or 'flats') with frame count, temperature range, date of the newest frame and the settings parsed from the folder name (exposure, gain, filter)."""
    out = []
    for d in sorted(glob.glob(os.path.join(cal_root(capture_dir), kind, "*"))):
        files = sorted(glob.glob(os.path.join(d, "*.fits")))
        if not files:
            continue
        sub = os.path.basename(d)
        temps = [t for t in (_temp_of(os.path.basename(f)) for f in files) if t is not None]
        item = {"sub": sub, "frames": len(files), "temp_min": min(temps) if temps else None,
                "temp_max": max(temps) if temps else None, "last": datetime.fromtimestamp(os.path.getmtime(files[-1])).strftime("%Y-%m-%d")}
        m = re.fullmatch(r"([\d.]+)s_g(\d+)", sub)
        if kind == "darks" and m:
            item.update(exposure_s=float(m.group(1)), gain=int(m.group(2)))
        elif kind == "bias" and re.fullmatch(r"g(\d+)", sub):
            item.update(gain=int(sub[1:]))
        elif kind == "flats":
            m = re.fullmatch(r"(.+)_g(\d+)", sub)
            if m:
                item.update(filter=m.group(1), gain=int(m.group(2)))
        out.append(item)
    return out


def _light_groups(capture_dir):
    """Group all saved light frames by (exposure, gain, filter) with their frame count, targets and sensor temperatures, to see which calibration they need."""
    groups = {}
    for f in glob.glob(os.path.join(capture_dir, "*", "lights", "*.fits")):
        if os.path.basename(os.path.dirname(os.path.dirname(f))).startswith("_"):
            continue
        h = read_header(f)
        if not h:
            continue
        key = (float(h.get("EXPTIME", 0) or 0), int(h.get("GAIN", 0) or 0), str(h.get("FILTER") or "?"))
        g = groups.setdefault(key, {"exposure_s": key[0], "gain": key[1], "filter": key[2], "frames": 0, "targets": set(), "temps": []})
        g["frames"] += 1
        g["targets"].add(str(h.get("OBJECT") or "untargeted"))
        try:
            g["temps"].append(float(h.get("CCD-TEMP")))
        except (TypeError, ValueError):
            pass
    return list(groups.values())


def library(capture_dir):
    """What calibration frames exist, and whether each group of lights on disk has matching ones."""
    darks, bias, flats = (_scan_kind(capture_dir, k) for k in ("darks", "bias", "flats"))
    lights = []
    for g in sorted(_light_groups(capture_dir), key=lambda g: (-g["frames"])):
        temp = sum(g["temps"]) / len(g["temps"]) if g["temps"] else None
        d_same = [d for d in darks if abs(d.get("exposure_s", -1) - g["exposure_s"]) < 1e-6 and d.get("gain") == g["gain"]]
        if not d_same:
            dstat = {"ok": False, "text": f"no darks for {g['exposure_s']:g} s, gain {g['gain']}"}
        elif temp is None or d_same[0]["temp_min"] is None:
            dstat = {"ok": True, "text": f"darks on file ({sum(d['frames'] for d in d_same)})"}
        else:
            near = [d for d in d_same if d["temp_min"] - DARK_TEMP_TOLERANCE_C <= temp <= d["temp_max"] + DARK_TEMP_TOLERANCE_C]
            dstat = ({"ok": True, "text": f"darks ok ({sum(d['frames'] for d in near)})"} if near else
                     {"ok": False, "text": f"darks are at {d_same[0]['temp_min']:.0f} to {d_same[0]['temp_max']:.0f} C, lights at {temp:.0f} C"})
        b_same = [b for b in bias if b.get("gain") == g["gain"]]
        f_same = [f for f in flats if f.get("filter", "").lower() == g["filter"].lower()]
        lights.append({"exposure_s": g["exposure_s"], "gain": g["gain"], "filter": g["filter"], "frames": g["frames"],
                       "targets": sorted(g["targets"]), "temp": round(temp, 1) if temp is not None else None,
                       "darks": dstat, "bias": {"ok": bool(b_same), "text": "bias on file" if b_same else "no bias (optional if darks match)"},
                       "flats": {"ok": bool(f_same), "text": "flats on file" if f_same else f"no flats for {g['filter']}"}})
    return {"darks": darks, "bias": bias, "flats": flats, "lights": lights, "temp_tolerance_c": DARK_TEMP_TOLERANCE_C}


class CalibrationRunner:
    """Shoots a set of calibration frames in a background thread using the connected scope's camera."""

    def __init__(self, scope, on_event=None):
        """scope is the scope object; on_event(type, **data) logs calibration events."""
        self.scope, self.on_event = scope, on_event or (lambda *a, **k: None)
        self.state = {"running": False, "kind": None, "phase": "", "done": 0, "total": 0, "exposure_s": None, "error": None}
        self._stop = threading.Event()

    def start(self, kind, exposure_s, gain, frames, filter_name=None):
        """Start a calibration run in the background. kind is 'dark', 'bias' or 'flat'; filter_name is needed for flats. Raises if a run is already going."""
        if self.state["running"]:
            raise RuntimeError("A calibration run is already going")
        if kind not in ("dark", "bias", "flat"):
            raise ValueError("kind must be dark, bias or flat")
        self._stop.clear()
        self.state.update(running=True, kind=kind, phase="starting", done=0, total=int(frames), exposure_s=exposure_s, error=None)
        threading.Thread(target=self._run, args=(kind, exposure_s, gain, int(frames), filter_name), daemon=True).start()

    def stop(self):
        """Stop the run and the scope's capture."""
        self._stop.set()
        try:
            self.scope.stop_capture()
        except Exception:
            pass

    def _wait(self, cond, timeout):
        """Poll cond() until true. Returns False if stopped, raises RuntimeError on timeout (seconds)."""
        end = time.time() + timeout
        while time.time() < end:
            if self._stop.is_set():
                return False
            if cond():
                return True
            time.sleep(0.3)
        raise RuntimeError("Timed out")

    def _auto_flat_exposure(self, gain, start):
        """Find a flat exposure whose median brightness is within 20% of FLAT_TARGET_ADU, by up to 8 tries that scale the exposure. Returns the exposure, or None if stopped."""
        sc, st = self.scope, self.state
        lo, hi = sc.exposure_limits()
        e = min(max(start or 0.05, lo), hi)
        for i in range(8):
            if self._stop.is_set():
                return None
            st["phase"] = f"finding flat exposure (try {i + 1}, {e:.4g} s)"
            m = sc.flat_median(e, gain)
            if 0.8 * FLAT_TARGET_ADU <= m <= 1.2 * FLAT_TARGET_ADU:
                return e
            factor = 0.2 if m >= 60000 else (FLAT_TARGET_ADU - BLACK_LEVEL) / max(m - BLACK_LEVEL, 50)
            ne = min(max(e * min(max(factor, 0.1), 10), lo), hi)
            if abs(ne - e) < 1e-9:
                break
            e = ne
        raise RuntimeError(f"Could not get the flat to about half brightness (last exposure {e:.4g} s). "
                           "Make the light source dimmer or brighter, or check that it covers the lens evenly.")

    def _run(self, kind, exposure_s, gain, frames, filter_name):
        """The run itself (background thread): switch the filter wheel (Dark for darks and bias), pick the exposure (shortest for bias, automatic for flats), shoot the frames, wait for them, then put the filter wheel back where it was."""
        sc, st = self.scope, self.state
        prev = sc.status().get("filter")
        self.on_event("calibration_start", kind=kind, frames=frames, gain=gain, filter=filter_name)
        try:
            if kind in ("dark", "bias"):
                st["phase"] = "switching to the Dark filter"
                sc.set_filter("Dark")
            else:
                st["phase"] = f"switching to the {filter_name} filter"
                sc.set_filter(filter_name)
            if kind == "bias":
                exposure_s = sc.exposure_limits()[0]
            elif kind == "flat":
                exposure_s = self._auto_flat_exposure(gain, exposure_s)
                if exposure_s is None:
                    return
            st["exposure_s"] = exposure_s
            st["phase"] = f"shooting {kind} frames"
            sc.start_capture(exposure_s, gain, frames, calib=kind)
            def finished():
                stt = sc.status()
                st["done"] = stt.get("frames") or 0
                return st["done"] >= frames or bool(stt.get("error"))
            self._wait(finished, frames * (float(exposure_s) + 12) + 60)
            st["done"] = sc.status().get("frames") or 0
            err = sc.status().get("error")
            if err:
                raise RuntimeError(f"Capture failed: {err}")
            sc.stop_capture()
            st["phase"] = "stopped" if self._stop.is_set() else "done"
            self.on_event("calibration_done", kind=kind, frames=st["done"], exposure_s=exposure_s, gain=gain)
        except Exception as e:
            st["error"] = str(e)
            st["phase"] = "failed"
            self.on_event("calibration_failed", kind=kind, error=str(e))
            try:
                sc.stop_capture()
            except Exception:
                pass
        finally:
            try:
                if prev and sc.status().get("filter") != prev:
                    sc.set_filter(prev)  # leave the wheel where it was
            except Exception:
                pass
            st["running"] = False
