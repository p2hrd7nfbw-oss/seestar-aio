"""Session log. Nights are rebuilt from the FITS headers on disk (so past nights show up too), plus a small
events file for things that leave no frame behind (autofocus, queue runs, calibration runs, weather at the start)."""
import glob, json, os, threading
from datetime import datetime, timedelta, timezone

from fits_util import read_header

_lock = threading.Lock()


def _events_path(capture_dir):
    """Path of the append-only events log (one JSON object per line) inside the capture folder."""
    return os.path.join(capture_dir, "_logs", "events.jsonl")


def log_event(capture_dir, type_, **data):
    """Append one event (time, type and any extra fields) to the events log. Logging problems are swallowed so they can never interrupt a capture."""
    try:
        os.makedirs(os.path.join(capture_dir, "_logs"), exist_ok=True)
        rec = {"t": datetime.now(timezone.utc).isoformat(timespec="seconds"), "type": type_, **data}
        with _lock, open(_events_path(capture_dir), "a", encoding="utf-8") as f:
            f.write(json.dumps(rec) + "\n")
    except OSError:
        pass


def _night(dt_utc):
    """Local evening-to-morning date: 01:00 on the 2nd belongs to the night of the 1st."""
    return (dt_utc.astimezone() - timedelta(hours=12)).date().isoformat()


def _parse_utc(s):
    """Parse an ISO time string (to the second) as UTC, or return None if it is malformed."""
    try:
        return datetime.strptime(str(s)[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def nights(capture_dir, max_nights=60):
    """One summary per observing night (newest first, at most `max_nights`), built from the FITS headers on disk plus the events log: per target the frame count, seconds, exposure/gain settings and filters; calibration frames by type; and the logged events. A night runs noon to noon."""
    frames = []
    pats = [os.path.join(capture_dir, "*", "lights", "*.fits"), os.path.join(capture_dir, "*", "darks", "*.fits"),
            os.path.join(capture_dir, "_calibration", "*", "*", "*.fits")]
    for pat in pats:
        for f in glob.glob(pat):
            parts = f.replace("\\", "/").split("/")
            h = read_header(f)
            t = _parse_utc(h.get("DATE-OBS")) if h else None
            if not t:
                continue
            frames.append((t, h, "_calibration" in parts))
    by = {}
    for t, h, is_cal in frames:
        n = by.setdefault(_night(t), {"night": _night(t), "targets": {}, "calibration": {}, "first": t, "last": t, "events": []})
        n["first"], n["last"] = min(n["first"], t), max(n["last"], t)
        exp = float(h.get("EXPTIME", 0) or 0)
        kind = str(h.get("IMAGETYP") or "Light")
        if is_cal or kind != "Light":
            k = n["calibration"].setdefault(kind, {"frames": 0, "seconds": 0.0})
            k["frames"] += 1
            k["seconds"] += exp
            continue
        name = str(h.get("OBJECT") or "untargeted")
        tg = n["targets"].setdefault(name, {"target": name, "frames": 0, "seconds": 0.0, "settings": set(), "filters": set()})
        tg["frames"] += 1
        tg["seconds"] += exp
        tg["settings"].add(f"{exp:g} s, gain {h.get('GAIN', '?')}")
        tg["filters"].add(str(h.get("FILTER") or "?"))
    try:
        with open(_events_path(capture_dir), encoding="utf-8") as f:
            for line in f:
                try:
                    e = json.loads(line)
                    t = datetime.fromisoformat(e["t"])
                except (ValueError, KeyError):
                    continue
                n = by.setdefault(_night(t), {"night": _night(t), "targets": {}, "calibration": {}, "first": t, "last": t, "events": []})
                n["events"].append({**e, "local": t.astimezone().strftime("%H:%M")})
    except OSError:
        pass
    out, totals = [], {}
    for key in sorted(by, reverse=True)[:max_nights]:
        n = by[key]
        tl = sorted(({**t, "settings": sorted(t["settings"]), "filters": sorted(t["filters"])} for t in n["targets"].values()), key=lambda t: -t["seconds"])
        out.append({"night": key, "targets": tl, "calibration": n["calibration"], "events": n["events"],
                    "frames": sum(t["frames"] for t in tl), "seconds": sum(t["seconds"] for t in tl),
                    "first": n["first"].astimezone().strftime("%H:%M"), "last": n["last"].astimezone().strftime("%H:%M")})
    for n in by.values():
        for t in n["targets"].values():
            tt = totals.setdefault(t["target"], {"target": t["target"], "frames": 0, "seconds": 0.0, "nights": 0})
            tt["frames"] += t["frames"]; tt["seconds"] += t["seconds"]; tt["nights"] += 1
    return {"nights": out, "totals": sorted(totals.values(), key=lambda t: -t["seconds"])}
