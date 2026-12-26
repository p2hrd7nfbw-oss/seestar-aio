"""Horizon sessions, and the stitched picture of one session.

One press of Start scan photographs one ring around the horizon. To cover the sky from the ground to overhead you scan a few
rings at different heights, so a session is a run of scans made one after another. The stitched picture only ever uses the
pictures of the session (or the single scan) that was asked for, so two evenings never end up in one picture.

The picture is flat: left edge = north, full width = 360 degrees, top = 90 degrees up, bottom = 20 degrees below level."""
import json, math, os, re, threading, time
import numpy as np

SESSION_GAP_S = 3600          # a scan that starts within an hour of the last picture belongs to the same session
WIDTH, HEIGHT = 3600, 1100    # 10 pixels per degree
TOP_ALT = 90.0
COARSE = 4                    # the geometry is worked out on a grid this many times smaller, then enlarged
WIDE_FOV_MIN = 10.0           # a field larger than this comes from the wide camera
WIDE_SCALE = 1.025            # wide camera: focal length measured on overlapping pictures, compared with its nominal field
MAX_AIM_OFF = 3.0             # degrees between where a picture was meant to be taken and where the scope says it was
VERSION = 1                   # raise this when the stitching changes, so saved pictures are made again
_lock = threading.Lock()


def _base(capture_dir):
    """The folder that holds every scan."""
    return os.path.join(capture_dir, "_horizon")


def _started(scan):
    """Start time of a scan (seconds), read from its folder name; None if the name is not a scan."""
    try:
        return time.mktime(time.strptime(scan, "%Y%m%d-%H%M%S"))
    except ValueError:
        return None


def mark_new_session(capture_dir, scan):
    """Make this scan the start of a new session, however soon it follows the last one."""
    with open(os.path.join(_base(capture_dir), scan, "new_session"), "w"):
        pass


def scans(capture_dir):
    """Every scan with pictures, oldest first: [{scan, session, start, end, stops}]. Scans without a mark of their own are
    sorted by time, so scans from before sessions existed are sorted too."""
    base, out = _base(capture_dir), []
    for name in sorted(os.listdir(base)) if os.path.isdir(base) else []:
        start, meta = _started(name), os.path.join(base, name, "meta.json")
        if start is None or not os.path.exists(meta):
            continue
        try:
            with open(meta) as f:
                stops = json.load(f)
        except ValueError:
            continue                                  # being written right now
        if not stops:
            continue
        end = os.path.getmtime(meta)
        if not start <= end <= start + 6 * 3600:      # copied files can carry a different date
            end = start
        last = out[-1] if out else None
        joins = last and start - last["end"] <= SESSION_GAP_S and not os.path.exists(os.path.join(base, name, "new_session"))
        out.append({"scan": name, "session": last["session"] if joins else name, "start": start, "end": end, "stops": stops})
    return out


def pick(capture_dir, which=None):
    """The scans to use. which: a session id, "one:" plus a scan id for a single scan, or empty for the newest session.
    Returns (which, scans); the list is empty if there is nothing."""
    all_ = scans(capture_dir)
    if not which:
        which = all_[-1]["session"] if all_ else ""
    if which.startswith("one:"):
        return which, [s for s in all_ if s["scan"] == which[4:]]
    return which, [s for s in all_ if s["session"] == which]


def _file(capture_dir, kind, which, ext):
    """Where the stitched picture or the painting of a session is kept."""
    if not re.fullmatch(r"(one:)?\d{8}-\d{6}", which):
        raise ValueError("unknown horizon session")
    return os.path.join(_base(capture_dir), f"{kind}-{which.replace(':', '-')}.{ext}")


def mask_path(capture_dir, which, write=False):
    """The painting that belongs to a session. The single painting of older versions (paint_mask.png) belongs to the newest
    session that existed when it was saved; it is read from there until that session gets a painting of its own."""
    p = _file(capture_dir, "mask", which, "png")
    old = os.path.join(_base(capture_dir), "paint_mask.png")
    if write or os.path.exists(p) or not os.path.exists(old):
        return p
    before = [s["session"] for s in scans(capture_dir) if s["start"] <= os.path.getmtime(old)]
    return old if before and before[-1] == which else p


def _vec(alt, az):
    """Unit vector (east, north, up) of a direction in degrees."""
    a, z = np.radians(alt), np.radians(az)
    return np.stack([np.cos(a) * np.sin(z), np.cos(a) * np.cos(z), np.sin(a)], axis=-1)


def _grid(w, h):
    """Direction of every pixel of a w by h version of the stitched picture."""
    az, alt = np.meshgrid((np.arange(w) + 0.5) * 360.0 / w, TOP_ALT - (np.arange(h) + 0.5) * (HEIGHT / 10.0) / h)
    return _vec(alt, az).astype(np.float32)


def _project(stop, shape, lat, mount, dirs):
    """Where each direction falls in a picture: (column, row, weight). The weight is 0 outside the picture, 1 in its middle."""
    h, w = shape
    fov = max(stop.get("fov_w") or 0, stop.get("fov_h") or 0) or 2.4       # the long side; pixels are square
    focal = max(h, w) / math.radians(fov) * (WIDE_SCALE if fov > WIDE_FOV_MIN else 1.0)
    c = _vec(stop["alt"], stop["az"])
    # up in the picture: straight up on a flat tripod, toward the celestial pole on a wedge
    top = _vec(abs(lat), 0.0 if lat >= 0 else 180.0) if mount == "equatorial" else np.array([0.0, 0.0, 1.0])
    up = top - (top @ c) * c
    if np.linalg.norm(up) < 1e-6:                                          # aimed exactly at the pole or the zenith
        up = np.array([0.0, 0.0, 1.0]) if mount == "equatorial" else -_vec(0.0, stop["az"])
        up = up - (up @ c) * c
    up /= np.linalg.norm(up)
    right = np.cross(c, up)
    z = dirs @ c.astype(np.float32)
    front = z > 0.2
    zz = np.where(front, z, 1.0)
    x = (dirs @ right.astype(np.float32)) / zz * focal
    y = (dirs @ up.astype(np.float32)) / zz * focal
    weight = np.clip(np.minimum(1 - np.abs(x) / (w / 2), 1 - np.abs(y) / (h / 2)), 0, 1) * front
    return (x + w / 2 - 0.5).astype(np.float32), (h / 2 - 0.5 - y).astype(np.float32), weight.astype(np.float32)


def _arrived(stop):
    """False if the recorded direction is not the one this picture was meant for (its name, azNNN.png, says which)."""
    aim = re.fullmatch(r"az(\d{3})\.png", stop["file"])
    off = abs((stop["az"] - int(aim[1]) + 180) % 360 - 180) if aim else 0
    return off * math.cos(math.radians(stop["alt"])) <= MAX_AIM_OFF


def _load(capture_dir, rings):
    """The pictures of these scans as (stop, image). If both cameras were used, only the wide one counts: the telephoto
    pictures are tiny specks beside it. A picture identical to the one before it is a repeat of the previous direction that
    the camera handed out again, so it is left out, and so is one taken while the scope was still on its way."""
    import cv2
    todo = [(os.path.join(_base(capture_dir), r["scan"], os.path.basename(s["file"])), s) for r in rings for s in r["stops"]]
    wide = [t for t in todo if max(t[1].get("fov_w") or 0, t[1].get("fov_h") or 0) > WIDE_FOV_MIN]
    out, last = [], None
    for path, stop in wide or todo:
        try:
            with open(path, "rb") as f:
                raw = f.read()
        except OSError:
            continue
        repeat, last = raw == last, raw
        if repeat or not _arrived(stop):
            continue
        img = cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_GRAYSCALE)
        if img is not None:
            out.append((stop, img))
    return out


def stitch(pictures, lat, mount):
    """Lay the pictures on the flat map by where the scope was pointing, even out their brightness and blend the seams."""
    import cv2
    cw, ch = WIDTH // COARSE, HEIGHT // COARSE
    dirs = _grid(cw, ch)
    maps = [_project(stop, img.shape, lat, mount, dirs) for stop, img in pictures]
    # brightness: compare each pair where they overlap and solve for one gain per picture
    logs, seen = [], []
    for (_, img), (u, v, wt) in zip(pictures, maps):
        small = cv2.blur(img, (9, 9))
        logs.append(np.log(cv2.remap(small, u[::2, ::2], v[::2, ::2], cv2.INTER_LINEAR).astype(np.float32).ravel() + 4.0))
        seen.append((wt[::2, ::2].ravel() > 0.02).astype(np.float32))
    logs, seen = np.array(logs), np.array(seen)
    both, part = seen @ seen.T, (seen * logs) @ seen.T
    np.fill_diagonal(both, 0)
    n = len(pictures)
    lhs = np.diag(both.sum(axis=1)) - both + np.eye(n) * (0.05 * both.sum() / n + 1.0)
    gains = np.exp(np.clip(np.linalg.solve(lhs, (part.T - part).sum(axis=1)), -1.2, 1.2))
    total, weight = np.zeros((HEIGHT, WIDTH), np.float32), np.zeros((HEIGHT, WIDTH), np.float32)
    big = lambda a: cv2.resize(a, (WIDTH, HEIGHT), interpolation=cv2.INTER_LINEAR)
    for (_, img), (u, v, wt), gain in zip(pictures, maps, gains):
        if not wt.any():
            continue
        wt = big(wt) ** 4                         # the picture whose middle is nearest wins, with a soft seam
        total += cv2.remap(img, big(u), big(v), cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE).astype(np.float32) * wt * float(gain)
        weight += wt
    seen = weight > 0
    out = total / np.where(seen, weight, 1.0)
    white = float(np.percentile(out[seen], 99)) if seen.any() else 0.0
    return (np.clip(out / (white or 1.0), 0, 1) ** 0.6 * 255).astype(np.uint8)     # lifts the shadows, keeps the sky


def pano(capture_dir, which, lat, mount):
    """Path of the stitched picture of a session, made now if it is missing or its scans have changed. None if the session
    has no pictures."""
    import cv2
    which, rings = pick(capture_dir, which)
    if not rings:
        return None
    path, note = _file(capture_dir, "pano", which, "jpg"), _file(capture_dir, "pano", which, "json")
    key = {"version": VERSION, "lat": round(lat, 3), "mount": mount, "scans": [[r["scan"], len(r["stops"])] for r in rings]}
    with _lock:
        try:
            with open(note) as f:
                if json.load(f) == key and os.path.exists(path):
                    return path
        except (OSError, ValueError):
            pass
        pictures = _load(capture_dir, rings)
        if not pictures:
            return None
        ok, jpg = cv2.imencode(".jpg", stitch(pictures, lat, mount), [cv2.IMWRITE_JPEG_QUALITY, 88])
        with open(path + ".tmp", "wb") as f:
            f.write(jpg.tobytes())
        os.replace(path + ".tmp", path)
        with open(note, "w") as f:
            json.dump(key, f)
    return path
