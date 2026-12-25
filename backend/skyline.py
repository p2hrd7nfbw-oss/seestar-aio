"""Automatic skyline: find roofs, trees and walls in ordinary light frames and add them to the horizon.

Every light frame is plate-pointed (the scope knows where it points), so anything that blocks the sky in the picture can be
turned into a real compass direction and height. Frame up is toward the zenith, so a blocker that rises from the bottom of
the picture (a roof, a treetop) shows up as a smooth patch that is far brighter or darker than the sky around it, with no
stars in it. For each column of the picture we walk up from the bottom while the pixels look blocked; where that stops is
the skyline there. The results go into skyline_auto.json as 2 degree bins and are merged with the horizon you traced by hand
(whichever is higher wins), so the target list and the mosaic planner stop offering sky behind your roofline."""
import json, math, os, threading
import numpy as np

BIN_DEG = 2.0
SHRINK = 8            # work on a picture 8 times smaller so stars melt away and it is fast
MIN_RUN_ROWS = 6      # a blocker must be at least this many small rows tall (about 0.1 degrees) to count
EDGE_ROWS = 2
MIN_BIN_SEEN = 3      # a compass bin only counts once three frames agree on it
MIN_FLAG_FRAC = 0.004 # ignore a frame unless at least this much of it looks blocked (guards against noise)
_lock = threading.Lock()


def _sky_fit(small):
    """Plane + row curve fitted to the top of the picture with outlier clipping; returns (model, sigma)."""
    h, w = small.shape
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    yy, xx = yy / h, xx / w
    A = np.stack([np.ones_like(yy), xx, yy, yy * yy], axis=-1).reshape(-1, 4)
    v = small.reshape(-1)
    use = (yy.reshape(-1) < 0.55)               # blockers come up from the bottom, so trust the top half
    for _ in range(6):
        c, *_ = np.linalg.lstsq(A[use], v[use], rcond=None)
        r = v - A @ c
        s = 1.4826 * np.median(np.abs(r[use])) + 1e-6
        use = use & (np.abs(r) < 3.0 * s)
        if use.sum() < 200:
            break
    return (A @ c).reshape(h, w), s


def _stars(lum):
    """Pixel positions (row, col) of star-like peaks in the full picture. Peaks are judged against the noise right around
    them, so a bright noisy roof does not look like it is full of stars, while a nebula with stars on it still does."""
    import cv2
    f = np.asarray(lum, np.float32)
    dog = cv2.GaussianBlur(f, (0, 0), 1.5) - cv2.GaussianBlur(f, (0, 0), 5.0)
    noise = cv2.blur(np.abs(dog), (41, 41)) * 1.25 + 1e-3
    peak = (dog > 7.0 * noise) & (dog == cv2.dilate(dog, np.ones((7, 7), np.uint8)))
    return np.argwhere(peak)


def detect(lum, alt0, az0, fov_w, fov_h):
    """lum: 2-D picture (rows top to bottom). alt0/az0: where the picture centre points, degrees.
    Returns (blocked, clear_alt): blocked = list of (az, alt, whole_column) for columns whose bottom is blocked, and
    clear_alt = altitude of the bottom of the picture (every column that is not blocked sees sky down to there)."""
    import cv2
    lum = np.asarray(lum, np.float32)
    h, w = lum.shape
    small = cv2.resize(lum, (w // SHRINK, h // SHRINK), interpolation=cv2.INTER_AREA)
    small = cv2.medianBlur(small, 3) if small.max() < 65535 else small
    model, sig = _sky_fit(small)
    level = float(np.median(model[: small.shape[0] // 2])) or 1.0
    thr = max(8.0 * sig, 0.04 * abs(level))
    flag = np.abs(small - model) > thr
    flag = cv2.morphologyEx(flag.astype(np.uint8), cv2.MORPH_OPEN, np.ones((3, 3), np.uint8)).astype(bool)
    flag[-EDGE_ROWS:, :] = flag[-EDGE_ROWS - 1:-EDGE_ROWS, :]      # the last rows of a frame often carry edge artefacts
    sh, sw = flag.shape
    clear_alt = alt0 - fov_h / 2.0
    if flag.mean() < MIN_FLAG_FRAC:
        return [], clear_alt
    # a real blocker hides the stars behind it; a bright nebula or the glow of a bright star does not. Compare the stars
    # found inside each flagged patch with how many the rest of the picture would put in a patch that size.
    st = _stars(lum)
    if len(st):
        n_lab, lab = cv2.connectedComponents(flag.astype(np.uint8))
        r = np.minimum(st[:, 0] // SHRINK, sh - 1)
        c = np.minimum(st[:, 1] // SHRINK, sw - 1)
        inside = lab[r, c]
        out_area = float((lab == 0).sum()) * SHRINK * SHRINK
        density = float((inside == 0).sum()) / max(out_area, 1.0)
        for lbl in range(1, n_lab):
            area_px = float((lab == lbl).sum()) * SHRINK * SHRINK
            seen, expected = int((inside == lbl).sum()), density * area_px
            if (expected >= 3 and seen > 0.5 * expected) or (expected < 3 and seen >= 2):
                flag[lab == lbl] = False
    out = []
    cos_alt = max(0.05, math.cos(math.radians(alt0)))
    for x in range(sw):
        col = flag[:, x]
        if not col[-1]:
            continue
        y = sh - 1
        while y > 0 and col[y - 1]:
            y -= 1
        if sh - y < MIN_RUN_ROWS:
            continue
        alt = alt0 + (0.5 - y / sh) * fov_h
        az = (az0 + ((x + 0.5) / sw - 0.5) * fov_w / cos_alt) % 360.0
        out.append((az, alt, y == 0))
    return out, clear_alt


def _path(capdir):
    """File that stores the automatic skyline."""
    return os.path.join(capdir, "_horizon", "skyline_auto.json")


def load(capdir):
    """Read the saved automatic skyline ({'bins': {}} if there is none yet)."""
    try:
        return json.load(open(_path(capdir)))
    except Exception:
        return {"bins": {}}


def update(capdir, blocked, clear_alt, az_c, fov_w):
    """Fold one frame's result into the saved skyline. Returns how many bins changed."""
    with _lock:
        data = load(capdir)
        bins = data.setdefault("bins", {})
        changed = 0
        seen = {}
        for az, alt, whole in blocked:
            k = str(int(az // BIN_DEG) * int(BIN_DEG))
            seen.setdefault(k, []).append(alt)
        for k, alts in seen.items():
            alt = float(np.median(alts))
            b = bins.get(k)
            if b:
                n = b["n"]
                b["alt"] = round((b["alt"] * n + alt) / (n + 1), 2)
                b["n"] = min(n + 1, 50)
            else:
                bins[k] = {"alt": round(alt, 2), "n": 1}
            changed += 1
        # sky seen all the way down to clear_alt at this compass direction cancels an older, higher claim
        lo = az_c - fov_w / 2.0
        a = lo
        while a <= az_c + fov_w / 2.0:
            k = str(int((a % 360.0) // BIN_DEG) * int(BIN_DEG))
            if k not in seen and k in bins and bins[k]["alt"] >= clear_alt + 0.3:
                bins[k]["n"] -= 1
                if bins[k]["n"] <= 0:
                    del bins[k]
                    changed += 1
            a += BIN_DEG
        if changed:
            os.makedirs(os.path.dirname(_path(capdir)), exist_ok=True)
            tmp = _path(capdir) + ".tmp"
            json.dump(data, open(tmp, "w"))
            os.replace(tmp, _path(capdir))
        return changed


def points(capdir):
    """The auto skyline as horizon points flagged auto, centred in their bins."""
    return [{"az": float(k) + BIN_DEG / 2.0, "alt": v["alt"], "auto": True} for k, v in sorted(load(capdir)["bins"].items(), key=lambda kv: float(kv[0])) if v["n"] >= MIN_BIN_SEEN]
