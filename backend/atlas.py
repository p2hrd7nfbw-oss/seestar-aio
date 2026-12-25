"""Personal sky atlas (v66): your own saved stacks blended onto one tiled map of the sky.

How it works
  * Every saved stack is plate solved (ASTAP) once, which gives it a WCS: where each pixel is on the sky.
  * The atlas is a flat RA/Dec grid at a fixed scale (about 2.47 arcsec per pixel), cut into 512 x 512 tiles.
    Tiles are only created where you have shot something, so the folder grows with your coverage, not the sky.
  * Adding a stack: remove its sky background, balance colour on its stars, reproject it onto the grid
    (proper tangent-plane maths, so rotation and field curvature are handled), feather its edges, nudge its
    background to match what is already in the overlap, then blend into each tile as a running weighted mean.
  * Each tile stores: m (mean, float16, linear and background-subtracted), w (sum of blend weights, float32) and
    c (sum of edge feather weights = how well covered the pixel is, float16).
  * Viewing: render_tile() makes PNG tiles with ONE shared stretch for the whole atlas, so tile edges never show.

Known limits (v1): the grid is flat in RA, so objects far from the celestial equator look stretched sideways
(about 1.4x at Dec 45); no flux calibration between filters; stacks cannot be removed one by one (reset and re-add).
"""
import json
import math
import os
import struct
import threading
import time
import zlib
from datetime import datetime

import numpy as np

TILE = 512
NTX = 1024                         # tiles around the sky in RA
NTY = 512                          # tiles from pole to pole
PPD = NTX * TILE / 360.0           # atlas pixels per degree (same in RA and Dec)
SCALE_ARCSEC = 3600.0 / PPD
ZOFF = 8                           # viewer zoom offset: URL z = zoom + ZOFF, overview level k = ZOFF - z
SKY_SPREAD_K = 1.5                 # how much of a tile's own sky spread the display stretch respects
MIN_OVERLAP_PX = 4000              # overlap needed before a background nudge is trusted
D2R = math.pi / 180.0


# ---------------------------------------------------------------- WCS (pixel <-> sky)
# A wcs is a plain dict: crval [ra, dec] deg, crpix [x, y] (FITS, 1-based), cd [[a, b], [c, d]] deg/pixel, w, h,
# topdown (True when image row 0 is the TOP row, which is how this app stores frames: ROWORDER TOP-DOWN).
def make_wcs(ra, dec, pa_deg, scale_arcsec, w, h, topdown=True):
    """Build a WCS from a centre, a position angle (degrees, north through east to the image's up direction) and a
    pixel scale. At pa=0, north is up and east is to the left (a normal, unmirrored sky image)."""
    s = scale_arcsec / 3600.0
    c, sn = math.cos(pa_deg * D2R), math.sin(pa_deg * D2R)
    return {"crval": [float(ra), float(dec)], "crpix": [(w + 1) / 2.0, (h + 1) / 2.0],
            "cd": [[-s * c, s * sn], [s * sn, s * c]], "w": int(w), "h": int(h), "topdown": bool(topdown)}


def wcs_from_keys(k, w, h, topdown=True):
    """Build a WCS from FITS-style keys (what ASTAP's .wcs sidecar holds). Uses the CD matrix when present, else
    CDELT1/CDELT2 + CROTA2."""
    def g(n):
        """Header value as a float, or None if missing."""
        v = k.get(n)
        return None if v is None else float(v)
    ra, dec = g("CRVAL1"), g("CRVAL2")
    if ra is None or dec is None:
        raise ValueError("solution has no CRVAL1/CRVAL2")
    cx = g("CRPIX1") if g("CRPIX1") is not None else (w + 1) / 2.0
    cy = g("CRPIX2") if g("CRPIX2") is not None else (h + 1) / 2.0
    if all(g(n) is not None for n in ("CD1_1", "CD1_2", "CD2_1", "CD2_2")):
        cd = [[g("CD1_1"), g("CD1_2")], [g("CD2_1"), g("CD2_2")]]
    elif g("CDELT1") is not None and g("CDELT2") is not None:
        r = (g("CROTA2") or 0.0) * D2R
        c, s = math.cos(r), math.sin(r)
        d1, d2 = g("CDELT1"), g("CDELT2")
        cd = [[d1 * c, -d2 * s], [d1 * s, d2 * c]]
    else:
        raise ValueError("solution has no pixel scale (CD or CDELT)")
    return {"crval": [ra, dec], "crpix": [cx, cy], "cd": cd, "w": int(w), "h": int(h), "topdown": bool(topdown)}


def wcs_scale_arcsec(wcs):
    """Pixel scale of a WCS in arcseconds per pixel (square root of the determinant of its CD matrix)."""
    cd = np.array(wcs["cd"], float)
    return float(math.sqrt(abs(np.linalg.det(cd)))) * 3600.0


def _tan_inverse(xi, eta, ra0, dec0):
    """Tangent-plane offsets (degrees, east/north) -> sky (ra, dec degrees)."""
    xr, er = np.asarray(xi, float) * D2R, np.asarray(eta, float) * D2R
    d0 = dec0 * D2R
    rho = np.hypot(xr, er)
    c = np.arctan(rho)
    sc, cc = np.sin(c), np.cos(c)
    with np.errstate(invalid="ignore", divide="ignore"):
        t = np.where(rho > 0, er * sc * math.cos(d0) / np.where(rho > 0, rho, 1.0), 0.0)
    dec = np.degrees(np.arcsin(np.clip(cc * math.sin(d0) + t, -1, 1)))
    ra = ra0 + np.degrees(np.arctan2(xr * sc, rho * math.cos(d0) * cc - er * math.sin(d0) * sc))
    return ra, dec


def pix_to_sky(wcs, col, row):
    """Image pixel (0-based col, row; row 0 = top when topdown) -> (ra, dec) degrees. ra is NOT wrapped to 0..360."""
    cd = np.array(wcs["cd"], float)
    cx, cy = wcs["crpix"]
    col, row = np.asarray(col, float), np.asarray(row, float)
    x = col + 1 - cx
    yf = (wcs["h"] - row) if wcs.get("topdown", True) else (row + 1)
    y = yf - cy
    xi = cd[0, 0] * x + cd[0, 1] * y
    eta = cd[1, 0] * x + cd[1, 1] * y
    return _tan_inverse(xi, eta, wcs["crval"][0], wcs["crval"][1])


def sky_to_atlas(ra, dec):
    """Sky (deg) -> atlas pixel (X, Y). X grows toward the west (so east is on the left, like a sky chart) and Y
    grows toward the south. X is not wrapped."""
    return (360.0 - np.asarray(ra, float)) * PPD, (90.0 - np.asarray(dec, float)) * PPD


def atlas_to_sky(X, Y):
    """Atlas pixel position (X, Y) to (RA, Dec) in degrees. RA runs right to left (east on the left): X = (360 - RA) * PPD, Y = (90 - Dec) * PPD."""
    return (360.0 - np.asarray(X, float) / PPD) % 360.0, 90.0 - np.asarray(Y, float) / PPD


# ---------------------------------------------------------------- preparing a stack
def _feather_map(valid, ramp):
    """0 outside the data and at its very edge, rising smoothly to 1 about `ramp` pixels inside it."""
    from pngutil import _box
    v = np.pad(valid.astype(np.float32), ramp, mode="constant")
    b = _box(v, 2 * ramp + 1)[ramp:-ramp, ramp:-ramp]
    w = np.clip((b - 0.5) * 2.0, 0.0, 1.0).astype(np.float32)
    return w * w * (3 - 2 * w)


def _flatten_sky(x, deg=4, grid=(28, 16), pct=30, clip_hi=2.5, rounds=6):
    """Strong sky-background removal for the atlas (level 3). Each block votes with its darker 30th percentile, not its
    median, so stars and nebulosity do not drag the fit up, and the surface is a 4th-degree curve, which can follow the
    broad dome of glow a single panel picks up (a plain median fit treats the dome's middle as 'object' and ignores it).
    Very large, faint nebulosity can be flattened a little; that is the price of seamless panels."""
    H, W, C = x.shape
    gx, gy = grid
    ys = np.linspace(0, H, gy + 1).astype(int)
    xs = np.linspace(0, W, gx + 1).astype(int)
    px, py, vals = [], [], []
    for i in range(gy):
        for j in range(gx):
            blk = x[ys[i]:ys[i + 1], xs[j]:xs[j + 1]].reshape(-1, C)[::3]
            vals.append(np.percentile(blk, pct, axis=0))
            px.append((xs[j] + xs[j + 1]) / W - 1.0)
            py.append((ys[i] + ys[i + 1]) / H - 1.0)
    px, py, vals = np.array(px), np.array(py), np.array(vals)
    terms = [(a, b) for a in range(deg + 1) for b in range(deg + 1 - a)]
    Am = np.stack([px ** a * py ** b for a, b in terms], axis=1)
    X = (np.arange(W) + 0.5) / W * 2 - 1
    Y = (np.arange(H) + 0.5) / H * 2 - 1
    out = x.copy()
    for c in range(C):
        m = np.ones(len(vals), bool)
        for _ in range(rounds):
            coef, *_r = np.linalg.lstsq(Am[m], vals[m, c], rcond=None)
            r = vals[:, c] - Am @ coef
            sd = 1.4826 * np.median(np.abs(r[m] - np.median(r[m]))) or 1.0
            m = (r < clip_hi * sd) & (r > -4.0 * sd)
            if m.sum() < len(terms) + 3:
                break
        surf = sum(coef[k] * (X[None, :] ** a) * (Y[:, None] ** b) for k, (a, b) in enumerate(terms))
        out[..., c] = x[..., c] - (surf - np.median(surf)).astype(np.float32)
    return out


def prepare_cube(cube, flatten=1, colour=True):
    """Return (x, valid, notes): x = linear RGB with the sky background removed (and optionally flattened and
    colour balanced on its stars), valid = where the stack really has data (stackers leave zeros at the borders)."""
    cube = np.asarray(cube, np.float32)
    valid = np.isfinite(cube).all(axis=2) & (np.abs(cube).sum(axis=2) > 0)
    notes = {}
    sub = cube[::6, ::6][valid[::6, ::6]]
    bg = np.median(sub, axis=0) if len(sub) else np.zeros(3, np.float32)
    x = np.where(valid[..., None], cube - bg, 0).astype(np.float32)
    notes["background"] = [float(v) for v in bg]
    if flatten:
        try:
            if int(flatten) >= 3:
                x = np.where(valid[..., None], _flatten_sky(x), 0).astype(np.float32)
            else:
                from stacker import remove_gradient
                x = np.where(valid[..., None], remove_gradient(x, level=int(flatten)), 0).astype(np.float32)
            notes["flattened"] = int(flatten)
        except Exception as e:  # keep going without it
            notes["flatten_error"] = str(e)
    try:                                  # how bumpy this stack's sky is after flattening
        lum = x.mean(axis=2)[valid][::7]
        notes["sig"] = float(1.4826 * np.median(np.abs(lum - np.median(lum)))) if lum.size else 0.0
    except Exception:
        notes["sig"] = 0.0
    if colour:
        try:
            from pngutil import _star_gains
            g = np.asarray(_star_gains(x), np.float32)
            x = x * g
            notes["colour_gains"] = [round(float(v), 3) for v in g]
        except Exception as e:
            notes["colour_error"] = str(e)
    return x, valid, notes


def sample_tile(src, wcs, txu, ty):
    """Resample src (H, W, 4) = [r, g, b, feather] onto atlas tile (txu, ty). txu is the UNWRAPPED tile column so
    RA stays continuous across 0h. Returns (val (T,T,3), feather (T,T)) or None if the stack does not reach it."""
    H, W = src.shape[:2]
    X = txu * TILE + np.arange(TILE) + 0.5
    Y = ty * TILE + np.arange(TILE) + 0.5
    ra, dec = 360.0 - X / PPD, 90.0 - Y / PPD
    ra0, dec0 = wcs["crval"]
    dra = (ra - ra0) * D2R
    d = dec * D2R
    sind, cosd = np.sin(d)[:, None], np.cos(d)[:, None]
    sdr, cdr = np.sin(dra)[None, :], np.cos(dra)[None, :]
    sd0, cd0 = math.sin(dec0 * D2R), math.cos(dec0 * D2R)
    cosc = sd0 * sind + cd0 * cosd * cdr
    ok = cosc > 1e-3
    cosc = np.where(ok, cosc, 1.0)
    xi = cosd * sdr / cosc / D2R
    eta = (cd0 * sind - sd0 * cosd * cdr) / cosc / D2R
    inv = np.linalg.inv(np.array(wcs["cd"], float))
    px = inv[0, 0] * xi + inv[0, 1] * eta
    py = inv[1, 0] * xi + inv[1, 1] * eta
    cx, cy = wcs["crpix"]
    col = px + cx - 1
    row = (H - (py + cy)) if wcs.get("topdown", True) else (py + cy - 1)
    inb = ok & (col >= 0) & (col <= W - 1) & (row >= 0) & (row <= H - 1)
    if not inb.any():
        return None
    idx = np.nonzero(inb)
    c, r = col[idx], row[idx]
    x0 = np.minimum(c.astype(np.int32), W - 2)
    y0 = np.minimum(r.astype(np.int32), H - 2)
    fx = (c - x0).astype(np.float32)[:, None]
    fy = (r - y0).astype(np.float32)[:, None]
    v = (src[y0, x0] * (1 - fx) * (1 - fy) + src[y0, x0 + 1] * fx * (1 - fy)
         + src[y0 + 1, x0] * (1 - fx) * fy + src[y0 + 1, x0 + 1] * fx * fy)
    val = np.zeros((TILE, TILE, 3), np.float32)
    f = np.zeros((TILE, TILE), np.float32)
    val[idx] = v[:, :3]
    f[idx] = v[:, 3]
    if f.max() <= 0:
        return None
    return val, f


# ---------------------------------------------------------------- small file helpers
def png_rgba(arr8):
    """Encode an 8-bit RGBA array (h, w, 4) as PNG bytes."""
    h, w, _ = arr8.shape
    raw = b"".join(b"\x00" + arr8[y].tobytes() for y in range(h))

    def chunk(t, d):
        """One PNG chunk: length, type, data and CRC."""
        c = struct.pack(">I", len(d)) + t + d
        return c + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 3)) + chunk(b"IEND", b""))


_EMPTY_PNG = png_rgba(np.zeros((TILE, TILE, 4), np.uint8))


def read_fits_cube(path):
    """Read a float32 (or 16-bit) FITS image written by the stacker. Returns (H, W, 3) float32 and the header."""
    from fits_util import read_header
    hdr = read_header(path)
    w, h, c = int(hdr.get("NAXIS1", 0)), int(hdr.get("NAXIS2", 0)), int(hdr.get("NAXIS3", 1))
    bitpix = int(hdr.get("BITPIX", -32))
    if not w or not h:
        raise ValueError(f"{os.path.basename(path)}: not a readable FITS image")
    dt = {-32: ">f4", 16: ">i2"}.get(bitpix)
    if dt is None:
        raise ValueError(f"{os.path.basename(path)}: BITPIX {bitpix} not supported")
    with open(path, "rb") as f:
        while True:
            blk = f.read(2880)
            if len(blk) < 2880:
                raise ValueError("FITS header has no END card")
            if any(blk[i:i + 8].rstrip() == b"END" for i in range(0, 2880, 80)):
                break
        data = np.frombuffer(f.read(w * h * c * np.dtype(dt).itemsize), dtype=dt)
    if data.size != w * h * c:
        raise ValueError(f"{os.path.basename(path)}: file is shorter than its header says")
    arr = data.reshape(c, h, w).astype(np.float32)
    if bitpix == 16:
        arr = arr + float(hdr.get("BZERO", 0))
    cube = np.moveaxis(arr, 0, -1)
    if cube.shape[2] == 1:
        cube = np.repeat(cube, 3, axis=2)
    return np.ascontiguousarray(cube[:, :, :3]), hdr


def write_mono_fits(path, img, header=None):
    """float32 single-plane FITS (used to hand ASTAP a plain luminance image to solve)."""
    from fits_util import _card
    h, w = img.shape
    cards = [_card("SIMPLE", True), _card("BITPIX", -32), _card("NAXIS", 2), _card("NAXIS1", w), _card("NAXIS2", h),
             _card("ROWORDER", "TOP-DOWN")]
    for k, v in (header or {}).items():
        if v is not None:
            cards.append(_card(k[:8].upper(), v))
    cards.append("END")
    text = "".join(c[:80].ljust(80) for c in cards)
    text = text.ljust(((len(text) + 2879) // 2880) * 2880)
    data = np.asarray(img, ">f4").tobytes()
    data += b"\x00" * (-len(data) % 2880)
    with open(path, "wb") as f:
        f.write(text.encode("ascii"))
        f.write(data)


def write_cube_fits(path, cube, x0, y1, extra=None):
    """float32 3-plane FITS (red, green, blue planes of the linear data) of an atlas box, north up, with a plain
    plate-carree sky grid (CTYPE RA---CAR / DEC--CAR) so Siril, PixInsight and astrometry tools know where it is.
    cube is (3, h, w) with row 0 = the TOP (north) row; x0 is the box's left atlas pixel, y1 its bottom atlas pixel."""
    from fits_util import _card
    _, h, w = cube.shape
    ra0 = (360.0 - (x0 + 0.5) / PPD) % 360.0
    cards = [_card("SIMPLE", True), _card("BITPIX", -32), _card("NAXIS", 3), _card("NAXIS1", w), _card("NAXIS2", h),
             _card("NAXIS3", 3), _card("CTYPE1", "RA---CAR"), _card("CTYPE2", "DEC--CAR"), _card("CTYPE3", "RGB"),
             _card("CRPIX1", 1.0), _card("CRVAL1", round(ra0, 8)),
             _card("CDELT1", -1.0 / PPD), _card("CRPIX2", round(y1 - 90.0 * PPD + 0.5, 4)), _card("CRVAL2", 0.0),
             _card("CDELT2", 1.0 / PPD), _card("RADESYS", "ICRS"), _card("BUNIT", "ADU"),
             _card("COMMENT", "Linear, background-subtracted atlas data; red, green, blue planes")]
    for k, v in (extra or {}).items():
        if v is not None:
            cards.append(_card(k[:8].upper(), v))
    cards.append("END")
    text = "".join(c[:80].ljust(80) for c in cards)
    text = text.ljust(((len(text) + 2879) // 2880) * 2880)
    with open(path, "wb") as f:
        f.write(text.encode("ascii"))
        for p in range(3):                                   # one plane at a time keeps memory low
            f.write(np.ascontiguousarray(cube[p], ">f4").tobytes())
        pad = -(3 * h * w * 4) % 2880
        f.write(b"\x00" * pad)


def find_saved_stacks(capdir):
    """All stack_*.fits the live stacker has saved under a captures folder, newest first."""
    out = []
    if not os.path.isdir(capdir):
        return out
    for tgt in sorted(os.listdir(capdir)):
        d = os.path.join(capdir, tgt, "stacks")
        if os.path.isdir(d):
            for fn in os.listdir(d):
                if fn.startswith("stack_") and fn.lower().endswith(".fits"):
                    p = os.path.join(d, fn)
                    out.append({"path": p, "name": fn, "target": tgt, "mtime": os.path.getmtime(p), "size": os.path.getsize(p)})
    out.sort(key=lambda s: -s["mtime"])
    return out


def stack_id(path):
    """Identity of a stack file for the atlas: its name plus its size in bytes (so a re-saved file counts as a new stack)."""
    return f"{os.path.basename(path)}:{os.path.getsize(path)}"


# ---------------------------------------------------------------- the atlas
class Atlas:
    """The tiled sky atlas on disk (see the module notes at the top). Holds the index of stacks and tiles, adds stacks (stage_stack, then commit_group blends a batch together), and draws tiles and regions for the viewer and the exporter."""
    def __init__(self, root):
        """root is the atlas folder (tiles go in root/tiles, the index in root/index.json). Loads the index if one exists."""
        self.root = root
        self.tdir = os.path.join(root, "tiles")
        os.makedirs(self.tdir, exist_ok=True)
        self._lock = threading.RLock()
        self._ipath = os.path.join(root, "index.json")
        self.stacks = {}
        self.tiles = {}            # (tx, ty) -> number of stacks that touched it
        self.rev = 0               # bumps whenever the atlas changes (viewer uses it to refresh tiles)
        self._stretch = None
        self._cache = {}
        self._load()

    # -- index
    def _load(self):
        """Read the index (stacks, tile list, revision) from disk; start empty if it is missing or damaged."""
        try:
            with open(self._ipath, "r", encoding="utf-8") as f:
                d = json.load(f)
        except (OSError, ValueError):
            d = {}
        self.stacks = d.get("stacks", {})
        self.tiles = {tuple(int(v) for v in k.split("_")): n for k, n in d.get("tiles", {}).items()}
        self.rev = int(d.get("rev", 0))

    def _save(self):
        """Write the index to disk safely (write a temp file, then replace the old one)."""
        d = {"version": 1, "ntx": NTX, "tile": TILE, "rev": self.rev, "stacks": self.stacks,
             "tiles": {f"{a}_{b}": n for (a, b), n in self.tiles.items()}}
        tmp = self._ipath + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(d, f)
        os.replace(tmp, self._ipath)

    # -- tile files
    def _tpath(self, tx, ty):
        """File path of tile (tx, ty)."""
        return os.path.join(self.tdir, f"{tx}_{ty}.npz")

    def _read(self, tx, ty):
        """Read tile (tx, ty) as (mean, weight, coverage) float32 arrays, or None if the tile does not exist or cannot be read."""
        if (tx, ty) not in self.tiles:
            return None
        try:
            with np.load(self._tpath(tx, ty)) as z:
                return z["m"].astype(np.float32), z["w"].astype(np.float32), z["c"].astype(np.float32)
        except (OSError, ValueError, KeyError):
            return None

    def _write(self, tx, ty, m, w, c, sg=None):
        """Save tile (tx, ty) as float16 mean, float32 weight, float16 coverage and, if given, the per-pixel sky spread. Writes a temp file first so a crash cannot leave half a tile."""
        p = self._tpath(tx, ty)
        tmp = p[:-4] + ".tmp.npz"
        extra = {} if sg is None else {"sg": sg.astype(np.float16)}
        np.savez(tmp, m=np.clip(m, -65000, 65000).astype(np.float16), w=w.astype(np.float32), c=c.astype(np.float16), **extra)
        os.replace(tmp, p)

    def _read_sg(self, tx, ty):
        """Per-pixel sky spread stored with the tile, or None for older tiles."""
        if (tx, ty) not in self.tiles:
            return None
        try:
            with np.load(self._tpath(tx, ty)) as z:
                return z["sg"].astype(np.float32) if "sg" in z.files else None
        except (OSError, ValueError, KeyError):
            return None

    # -- adding a stack
    @staticmethod
    def _footprint(wcs):
        """Unwrapped tile columns and tile rows a frame can touch."""
        w, h, n = wcs["w"], wcs["h"], 24
        t = np.linspace(0, 1, n)
        cols = np.concatenate([t * (w - 1), np.full(n, w - 1.0), t[::-1] * (w - 1), np.zeros(n)])
        rows = np.concatenate([np.zeros(n), t * (h - 1), np.full(n, h - 1.0), t[::-1] * (h - 1)])
        ra, dec = pix_to_sky(wcs, cols, rows)
        ra0 = wcs["crval"][0]
        ra = ra0 + ((ra - ra0 + 180.0) % 360.0) - 180.0
        X, Y = sky_to_atlas(ra, dec)
        txs = range(int(math.floor(X.min() / TILE)), int(math.floor(X.max() / TILE)) + 1)
        tys = range(max(0, int(math.floor(Y.min() / TILE))), min(NTY - 1, int(math.floor(Y.max() / TILE))) + 1)
        corners = [[float(a % 360.0), float(b)] for a, b in zip(*pix_to_sky(
            wcs, [0, w - 1, w - 1, 0], [0, 0, h - 1, h - 1]))]
        return txs, tys, corners

    def add_stack(self, cube, wcs, sid, meta=None, flatten=1, force=False):
        """Blend one stack (H, W, 3 linear float cube + its WCS) into the atlas. Returns a result dict."""
        meta = dict(meta or {})
        with self._lock:
            if sid in self.stacks and not force:
                return {"ok": True, "skipped": True, "msg": "already in the atlas"}
        sc = wcs_scale_arcsec(wcs)
        if not (0.3 <= sc <= 30.0):
            raise ValueError(f"solved pixel scale {sc:.2f} arcsec/px looks wrong")
        t0 = time.time()
        x, valid, notes = prepare_cube(cube, flatten=flatten)
        H, W = valid.shape
        if wcs["w"] != W or wcs["h"] != H:
            raise ValueError("WCS size does not match the image")
        ramp = max(24, int(0.08 * min(H, W)))
        src = np.concatenate([x, _feather_map(valid, ramp)[..., None]], axis=2)
        del x
        frames = int(meta.get("frames") or 1)
        swt = float(min(max(frames, 1), 2000))
        txs, tys, corners = self._footprint(wcs)
        new = {}
        for txu in txs:
            for ty in tys:
                r = sample_tile(src, wcs, txu, ty)
                if r is not None:
                    new[(txu, ty)] = r
        del src
        if not new:
            raise ValueError("this stack does not land anywhere on the atlas grid")
        with self._lock:
            # Where does this stack overlap what is already there? Fit  old - new = a + b*u + c*v  per colour
            # (u, v = position across the frame, -1..1). The tilt term is held back unless the overlap really
            # pins it down, so a thin overlap strip cannot twist the rest of the frame.
            X0, Y0 = sky_to_atlas(wcs["crval"][0], wcs["crval"][1])
            span = max((txs[-1] - txs[0] + 1), (tys[-1] - tys[0] + 1)) * TILE / 2.0
            X0 = float(X0)
            Y0 = float(Y0)
            olds, pts, dif = {}, [], []
            for (txu, ty), (val, f) in new.items():
                old = self._read(txu % NTX, ty)
                olds[(txu, ty)] = old
                if old is not None:
                    m, w, c = old
                    ov = (c > 0.3) & (f > 0.3)
                    if ov.any():
                        Yi, Xi = np.nonzero(ov)
                        step = max(1, len(Yi) // 6000)
                        Yi, Xi = Yi[::step], Xi[::step]
                        pts.append(np.stack([(txu * TILE + Xi + 0.5 - X0) / span, (ty * TILE + Yi + 0.5 - Y0) / span], axis=1))
                        dif.append((m - val)[Yi, Xi])
            plane, overlap = np.zeros((3, 3), np.float32), 0     # rows: colour; cols: a, b, c
            if pts:
                P, D = np.concatenate(pts), np.concatenate(dif)
                # the true overlap size in pixels (the fit uses a thinned sample of it)
                overlap = int(sum(((o[2] > 0.3) & (new[k][1] > 0.3)).sum() for k, o in olds.items() if o is not None))
                if overlap >= MIN_OVERLAP_PX:
                    plane = self._fit_plane(P, D)
            for (txu, ty), (val, f) in new.items():
                tx = txu % NTX
                old = olds[(txu, ty)]
                if old is None:
                    m = np.zeros((TILE, TILE, 3), np.float32)
                    w = np.zeros((TILE, TILE), np.float32)
                    c = np.zeros((TILE, TILE), np.float32)
                else:
                    m, w, c = old
                U = ((txu * TILE + np.arange(TILE) + 0.5 - X0) / span).astype(np.float32)
                V = ((ty * TILE + np.arange(TILE) + 0.5 - Y0) / span).astype(np.float32)
                corr = (plane[:, 0][None, None, :] + plane[:, 1][None, None, :] * U[None, :, None]
                        + plane[:, 2][None, None, :] * V[:, None, None])
                v = val + corr
                wn = f * swt
                wt = w + wn
                num = m * w[..., None] + v * wn[..., None]
                m = np.where(wt[..., None] > 0, num / np.maximum(wt, 1e-12)[..., None], 0).astype(np.float32)
                self._write(tx, ty, m, wt, c + f, self._read_sg(tx, ty))
                self.tiles[(tx, ty)] = self.tiles.get((tx, ty), 0) + 1
            offset = plane[:, 0]
            self.stacks[sid] = {
                "name": meta.get("name") or sid, "target": meta.get("target"), "frames": frames,
                "exposure_s": meta.get("exposure_s"), "added": datetime.now().isoformat(timespec="seconds"),
                "ra": wcs["crval"][0] % 360.0, "dec": wcs["crval"][1], "scale_arcsec": round(sc, 3),
                "corners": corners, "tiles": len(new), "nudge": [round(float(v), 3) for v in offset],
                "tilt": [[round(float(v), 3) for v in row[1:]] for row in plane],
                "overlap_px": int(overlap), "notes": notes}
            self.rev += 1
            self._stretch = None
            self._cache.clear()
            self._save()
        return {"ok": True, "tiles": len(new), "overlap_px": int(overlap), "nudge": [float(v) for v in offset],
                "tilt": plane[:, 1:].tolist(),
                "seconds": round(time.time() - t0, 1)}

    # -- adding several stacks at once (all-at-once background matching, like Montage)
    def stage_stack(self, cube, wcs, sid, meta, flatten, tmpdir):
        """First half of a batch add: clean the stack, resample it onto the atlas grid and park the pieces in a temp file.
        Nothing is written to the atlas yet. Returns the small record commit_group needs."""
        meta = dict(meta or {})
        sc = wcs_scale_arcsec(wcs)
        if not (0.3 <= sc <= 30.0):
            raise ValueError(f"solved pixel scale {sc:.2f} arcsec/px looks wrong")
        x, valid, notes = prepare_cube(cube, flatten=flatten)
        H, W = valid.shape
        if wcs["w"] != W or wcs["h"] != H:
            raise ValueError("WCS size does not match the image")
        ramp = max(24, int(0.08 * min(H, W)))
        src = np.concatenate([x, _feather_map(valid, ramp)[..., None]], axis=2)
        del x
        txs, tys, corners = self._footprint(wcs)
        keys, vals, fs = [], [], []
        for txu in txs:
            for ty in tys:
                r = sample_tile(src, wcs, txu, ty)
                if r is not None:
                    keys.append((txu, ty))
                    vals.append(np.clip(r[0], -65000, 65000).astype(np.float16))
                    fs.append(r[1].astype(np.float16))
        del src
        if not keys:
            raise ValueError("this stack does not land anywhere on the atlas grid")
        X0, Y0 = sky_to_atlas(wcs["crval"][0], wcs["crval"][1])
        span = max((txs[-1] - txs[0] + 1), (tys[-1] - tys[0] + 1)) * TILE / 2.0
        path = os.path.join(tmpdir, f"s{abs(hash(sid)) % 10**12}.npz")
        np.savez(path, keys=np.array(keys), val=np.stack(vals), f=np.stack(fs))
        return {"sid": sid, "path": path, "X0": float(X0), "Y0": float(Y0), "span": float(span), "scale": sc,
                "corners": corners, "notes": notes, "meta": meta, "keys": keys,
                "sig": float(notes.get("sig", 0.0))}

    def commit_group(self, staged, ridge=0.02, step=4):
        """Second half: find, for every stack at once, the offset + tilt that makes all the overlaps agree as well as
        possible (a robust least-squares over every overlapping pixel pair, plus the tiles already in the atlas, which
        stay fixed), then blend everything in. Adding stacks one after another let small errors pile up from panel to
        panel (a mosaic of six ended up hundreds of units apart in red); solving together cannot do that."""
        N = len(staged)
        if not N:
            return []
        bykey = {}
        for i, s in enumerate(staged):
            for k in s["keys"]:
                bykey.setdefault(tuple(int(v) for v in k), []).append(i)
        # thinned samples of each stack on every tile it shares with another stack or with the atlas
        need = {k for k, L in bykey.items() if len(L) > 1 or ((k[0] % NTX, k[1]) in self.tiles)}
        samp = {}                                    # (key, i) -> (px, py, val(n,3), f(n))
        for i, s in enumerate(staged):
            with np.load(s["path"]) as z:
                keys = [tuple(int(v) for v in k) for k in z["keys"]]
                for n, k in enumerate(keys):
                    if k in need:
                        f = z["f"][n].astype(np.float32)[::step, ::step]
                        v = z["val"][n].astype(np.float32)[::step, ::step]
                        yy, xx = np.mgrid[0:TILE:step, 0:TILE:step]
                        samp[(k, i)] = (k[0] * TILE + xx + 0.5, k[1] * TILE + yy + 0.5, v, f)
        pairs = []                                   # (i, j or None, Pi(n,3 terms), Pj, D(n,3 colours))
        def terms(i, px, py):
            """Fit terms for one staged stack at pixel positions: a constant plus a slope in x and y across the stack, used to match the background between overlapping panels."""
            s = staged[i]
            return np.stack([np.ones_like(px), (px - s["X0"]) / s["span"], (py - s["Y0"]) / s["span"]], axis=1)
        for k in need:
            L = bykey.get(k, [])
            for a in range(len(L)):
                for b in range(a + 1, len(L)):
                    i, j = L[a], L[b]
                    px, py, vi, fi = samp[(k, i)]
                    _, _, vj, fj = samp[(k, j)]
                    ov = (fi > 0.3) & (fj > 0.3)
                    if ov.sum() >= 50:
                        pxo, pyo = px[ov], py[ov]
                        pairs.append((i, j, terms(i, pxo, pyo), terms(j, pxo, pyo), (vi[ov] - vj[ov])))
            old = self._read(k[0] % NTX, k[1]) if (k[0] % NTX, k[1]) in self.tiles else None
            if old is not None:
                m, _, c = old
                for i in L:
                    px, py, vi, fi = samp[(k, i)]
                    ov = (fi > 0.3) & (c[::step, ::step] > 0.3)
                    if ov.sum() >= 50:
                        pairs.append((i, None, terms(i, px[ov], py[ov]), None, (vi[ov] - m[::step, ::step][ov])))
        del samp
        plane = np.zeros((N, 3, 3), np.float32)      # per stack: rows colour, cols a, b, c
        overlap_n = np.zeros(N, int)
        if pairs:
            wts = [np.ones(len(p[4]), np.float64) for p in pairs]
            npts = np.zeros(N)
            for (i, j, _, _, D) in pairs:
                npts[i] += len(D)
                if j is not None:
                    npts[j] += len(D)
            for rnd in range(4):
                M = np.zeros((3 * N, 3 * N))
                R = np.zeros((3 * N, 3))
                for (i, j, Bi, Bj, D), w in zip(pairs, wts):
                    Bw = Bi * w[:, None]
                    M[3 * i:3 * i + 3, 3 * i:3 * i + 3] += Bw.T @ Bi
                    R[3 * i:3 * i + 3] += -(Bw.T @ D)
                    if j is not None:
                        Bjw = Bj * w[:, None]
                        M[3 * j:3 * j + 3, 3 * j:3 * j + 3] += Bjw.T @ Bj
                        M[3 * i:3 * i + 3, 3 * j:3 * j + 3] += -(Bw.T @ Bj)
                        M[3 * j:3 * j + 3, 3 * i:3 * i + 3] += -(Bjw.T @ Bi)
                        R[3 * j:3 * j + 3] += Bjw.T @ D
                for i in range(N):                   # hold the tilts back, and pin the overall level softly
                    M[3 * i, 3 * i] += 1e-4 * max(npts[i], 1)
                    M[3 * i + 1, 3 * i + 1] += ridge * max(npts[i], 1)
                    M[3 * i + 2, 3 * i + 2] += ridge * max(npts[i], 1)
                sol = np.linalg.solve(M + 1e-9 * np.eye(3 * N), R)          # (3N, 3 colours)
                for idx, (i, j, Bi, Bj, D) in enumerate(pairs):
                    r = D + Bi @ sol[3 * i:3 * i + 3]
                    if j is not None:
                        r = r - Bj @ sol[3 * j:3 * j + 3]
                    ra = np.abs(r).mean(axis=1)
                    sd = 1.4826 * np.median(ra) or 1.0
                    wts[idx] = np.clip(1.0 - (ra / (4.0 * sd + 1e-6)) ** 2, 0.0, 1.0) ** 2 + 1e-3
            for i in range(N):
                plane[i] = sol[3 * i:3 * i + 3].T
                overlap_n[i] = int(npts[i] * step * step)
        # blend every stack into the atlas with its correction
        out = []
        with self._lock:
            for i, s in enumerate(staged):
                meta = s["meta"]
                frames = int(meta.get("frames") or 1)
                swt = float(min(max(frames, 1), 2000))
                pl = plane[i]
                with np.load(s["path"]) as z:
                    keys = [tuple(int(v) for v in k) for k in z["keys"]]
                    for n, (txu, ty) in enumerate(keys):
                        val = z["val"][n].astype(np.float32)
                        f = z["f"][n].astype(np.float32)
                        tx = txu % NTX
                        old = self._read(tx, ty)
                        if old is None:
                            m = np.zeros((TILE, TILE, 3), np.float32)
                            w = np.zeros((TILE, TILE), np.float32)
                            c = np.zeros((TILE, TILE), np.float32)
                            sg_old = np.zeros((TILE, TILE), np.float32)
                        else:
                            m, w, c = old
                            sg_old = self._read_sg(tx, ty)
                            if sg_old is None:
                                sg_old = np.zeros((TILE, TILE), np.float32)
                        U = ((txu * TILE + np.arange(TILE) + 0.5 - s["X0"]) / s["span"]).astype(np.float32)
                        V = ((ty * TILE + np.arange(TILE) + 0.5 - s["Y0"]) / s["span"]).astype(np.float32)
                        corr = (pl[:, 0][None, None, :] + pl[:, 1][None, None, :] * U[None, :, None]
                                + pl[:, 2][None, None, :] * V[:, None, None])
                        v = val + corr
                        wn = f * swt
                        wt = w + wn
                        num = m * w[..., None] + v * wn[..., None]
                        m = np.where(wt[..., None] > 0, num / np.maximum(wt, 1e-12)[..., None], 0).astype(np.float32)
                        sg = np.where(wt > 0, (sg_old * w + s["sig"] * wn) / np.maximum(wt, 1e-12), 0)
                        self._write(tx, ty, m, wt, c + f, sg)
                        self.tiles[(tx, ty)] = self.tiles.get((tx, ty), 0) + 1
                self.stacks[s["sid"]] = {
                    "name": meta.get("name") or s["sid"], "target": meta.get("target"), "frames": frames,
                    "exposure_s": meta.get("exposure_s"), "added": datetime.now().isoformat(timespec="seconds"),
                    "ra": float(meta.get("ra", 0.0)), "dec": float(meta.get("dec", 0.0)), "scale_arcsec": round(s["scale"], 3),
                    "corners": s["corners"], "tiles": len(keys), "nudge": [round(float(v), 3) for v in pl[:, 0]],
                    "tilt": [[round(float(v), 3) for v in row[1:]] for row in pl],
                    "overlap_px": int(overlap_n[i]), "notes": s["notes"]}
                out.append({"tiles": len(keys), "nudge": [float(v) for v in pl[:, 0]], "overlap_px": int(overlap_n[i])})
            self.rev += 1
            self._stretch = None
            self._cache.clear()
            self._save()
        return out

    @staticmethod
    def _fit_plane(P, D, ridge=0.02, rounds=4):
        """Robust least squares for D ~ a + b*u + c*v (per colour column of D). The tilt terms are shrunk
        (ridge) in directions the overlap barely spans. Returns a (3 colours x 3 terms) float32 array."""
        n = len(P)
        A = np.stack([np.ones(n), P[:, 0], P[:, 1]], axis=1)
        R = np.diag([0.0, ridge * n, ridge * n])
        keep = np.ones(n, bool)
        coef = np.zeros((3, 3))
        coef[0] = np.median(D, axis=0)          # start from a plain offset
        for _ in range(rounds):
            r = np.abs(D - A @ coef.T).mean(axis=1)
            sd = 1.4826 * np.median(r[keep] if keep.any() else r) or 1.0
            keep = r < max(3.0 * sd, 1e-6)
            if keep.sum() < 50:
                break
            Ak, Dk = A[keep], D[keep]
            coef = np.linalg.solve(Ak.T @ Ak + R * (keep.sum() / n), Ak.T @ Dk).T
        return coef.astype(np.float32)

    def reset(self):
        """Delete every tile and forget every stack (the atlas becomes empty)."""
        with self._lock:
            for (a, b) in list(self.tiles):
                try:
                    os.remove(self._tpath(a, b))
                except OSError:
                    pass
            self.tiles, self.stacks = {}, {}
            self.rev += 1
            self._stretch = None
            self._cache.clear()
            self._save()

    # -- viewing
    def info(self):
        """Summary for the page: grid size, scale, revision, tile count, the covered area and the list of stacks with their corners and background corrections."""
        with self._lock:
            if self.tiles:
                xs = [a for a, _ in self.tiles]
                ys = [b for _, b in self.tiles]
                bounds = {"x0": min(xs) * TILE, "x1": (max(xs) + 1) * TILE, "y0": min(ys) * TILE, "y1": (max(ys) + 1) * TILE}
            else:
                bounds = None
            return {"ppd": PPD, "scale_arcsec": SCALE_ARCSEC, "tile": TILE, "ntx": NTX, "nty": NTY, "zoff": ZOFF,
                    "rev": self.rev, "tile_count": len(self.tiles), "bounds": bounds,
                    "stacks": [{"id": k, **{kk: vv for kk, vv in v.items() if kk != "notes"}} for k, v in self.stacks.items()]}

    def _stretch_params(self):
        """The one display stretch shared by every tile (noise level, bright limit), worked out from a sample of tiles and cached. A single shared stretch is why tile edges never show."""
        if self._stretch is not None:
            return self._stretch
        keys = sorted(self.tiles)
        keys = keys[:: max(1, len(keys) // 48)] if keys else []
        vals = []
        for tx, ty in keys:
            r = self._read(tx, ty)
            if r is None:
                continue
            m, _, c = r
            sel = c > 0.5
            if sel.any():
                vals.append(m.mean(axis=2)[sel][::29])
        if not vals:
            self._stretch = (1.0, 100.0)
        else:
            L = np.concatenate(vals)
            med = float(np.median(L))
            sig = float(np.median(np.abs(L - med)) * 1.4826) or 1.0
            hi = max(float(np.percentile(L, 99.9)), 20 * sig)
            self._stretch = (sig, hi)
        return self._stretch

    def _gather(self, k, x, y):
        """Mean / coverage arrays for output tile (x, y) at overview level k (k=0 is native)."""
        f = 1 << k
        if k == 0:
            r = self._read(x % NTX, y) if 0 <= y < NTY else None
            return None if r is None else (r[0], r[2], self._read_sg(x % NTX, y))
        if f > TILE or x < 0 or y < 0:
            return None
        n = TILE // f
        acc = np.zeros((TILE, TILE, 3), np.float32)
        cov = np.zeros((TILE, TILE), np.float32)
        sgacc = np.zeros((TILE, TILE), np.float32)
        have_sg = False
        hit = False
        for (tx, ty) in self.tiles:
            if x * f <= tx < (x + 1) * f and y * f <= ty < (y + 1) * f:
                r = self._read(tx, ty)
                if r is None:
                    continue
                m, w, c = r
                ws = np.maximum(c, 1e-6)          # average by coverage so a thin edge does not dominate
                num = (m * ws[..., None]).reshape(n, f, n, f, 3).sum(axis=(1, 3))
                den = ws.reshape(n, f, n, f).sum(axis=(1, 3))
                cc = c.reshape(n, f, n, f).max(axis=(1, 3))
                ox, oy = (tx - x * f) * n, (ty - y * f) * n
                acc[oy:oy + n, ox:ox + n] = num / np.maximum(den, 1e-12)[..., None]
                cov[oy:oy + n, ox:ox + n] = cc
                sgt = self._read_sg(tx, ty)
                if sgt is not None:
                    sgacc[oy:oy + n, ox:ox + n] = (sgt * ws).reshape(n, f, n, f).sum(axis=(1, 3)) / np.maximum(den, 1e-12)
                    have_sg = True
                hit = True
        return (acc, cov, sgacc if have_sg else None) if hit else None

    def _tile_rgba(self, k, x, y, gain):
        """uint8 RGBA picture of tile (x, y) at overview level k, or None where nothing was shot."""
        with self._lock:
            g = self._gather(k, x, y)
            if g is None:
                return None
            sig, hi = self._stretch_params()
        m, cov, sg = g
        # The shared stretch is set by the whole atlas, which is mostly quiet dark sky, so a bumpier field such as Orion
        # would look far harsher than its neighbours. Where a tile's own sky is bumpier, use its own spread instead.
        sig_l = sig if sg is None else np.maximum(sig, SKY_SPREAD_K * sg)
        a = 3.0 * sig_l / gain
        L = m.mean(axis=2)
        # same trick as the stack previews: colour only where there is real signal, so a faint red sky glow stays grey
        from pngutil import _box
        wgt = np.clip((_box(L, 3) - 1.5 * sig_l) / (6.0 * sig_l), 0.0, 1.0)
        m = L[..., None] + (m - L[..., None]) * wgt[..., None]
        s = np.arcsinh(np.maximum(L, 0) / a) / np.arcsinh(np.maximum(hi / a, 1.0001))
        scale = np.where(L > 1e-9, s / np.maximum(L, 1e-9), 0.0)
        rgb = np.clip(np.maximum(m, 0) * scale[..., None], 0, 1)
        alpha = np.clip(cov / 0.3, 0, 1)
        return np.dstack([(rgb * 255).astype(np.uint8), (alpha * 255).astype(np.uint8)])

    def region_rgb(self, x0, y0, x1, y1, gain=1.0):
        """Native-resolution picture of an atlas pixel box [x0, x1) x [y0, y1) as uint8 RGB. Where nothing was shot it is
        black. Looks exactly like the viewer at full zoom, because it uses the same tiles and the same stretch."""
        gain = min(max(float(gain), 0.05), 40.0)
        w, h = int(x1 - x0), int(y1 - y0)
        out = np.zeros((h, w, 3), np.uint8)
        for ty in range(int(y0) // TILE, (int(y1) - 1) // TILE + 1):
            for tx in range(int(x0) // TILE, (int(x1) - 1) // TILE + 1):
                t = self._tile_rgba(0, tx, ty, gain)
                if t is None:
                    continue
                self._paste(out, (t[..., :3].astype(np.uint16) * t[..., 3:4] // 255).astype(np.uint8), tx * TILE, ty * TILE, x0, y0)
        return out

    def region_linear(self, x0, y0, x1, y1):
        """The unstretched data of a box: float32 (3, h, w) background-subtracted means, plus (h, w) coverage 0 to 1."""
        w, h = int(x1 - x0), int(y1 - y0)
        cube = np.zeros((3, h, w), np.float32)
        cov = np.zeros((h, w), np.float32)
        for ty in range(int(y0) // TILE, (int(y1) - 1) // TILE + 1):
            for tx in range(int(x0) // TILE, (int(x1) - 1) // TILE + 1):
                r = self._read(tx % NTX, ty) if 0 <= ty < NTY else None
                if r is None:
                    continue
                m, _, c = r
                self._paste(cube, np.moveaxis(m, 2, 0), tx * TILE, ty * TILE, x0, y0)
                self._paste(cov, np.clip(c, 0, 1), tx * TILE, ty * TILE, x0, y0)
        return cube, cov

    @staticmethod
    def _paste(dst, src, tx0, ty0, x0, y0):
        """Copy the part of a tile (src, its top-left at atlas pixel tx0, ty0) that falls inside the output box. Works for
        (h, w), (h, w, 3) and (3, h, w) arrays; the two arrays must have the same layout."""
        ax = (1, 2) if (dst.ndim == 3 and dst.shape[0] == 3 and dst.shape[2] != 3) else (0, 1)
        dh, dw = dst.shape[ax[0]], dst.shape[ax[1]]
        sh, sw = src.shape[ax[0]], src.shape[ax[1]]
        ax0, ay0 = max(tx0, x0), max(ty0, y0)
        ax1, ay1 = min(tx0 + sw, x0 + dw), min(ty0 + sh, y0 + dh)
        if ax1 <= ax0 or ay1 <= ay0:
            return
        ys, xs = slice(ay0 - ty0, ay1 - ty0), slice(ax0 - tx0, ax1 - tx0)
        yd, xd = slice(ay0 - y0, ay1 - y0), slice(ax0 - x0, ax1 - x0)
        if ax == (1, 2):
            dst[:, yd, xd] = src[:, ys, xs]
        else:
            dst[yd, xd] = src[ys, xs]

    def render_tile(self, z, x, y, gain=1.0):
        """PNG bytes for viewer tile (z, x, y). z = viewer zoom + ZOFF, so level k = ZOFF - z (0 = native pixels)."""
        k = ZOFF - int(z)
        gain = min(max(float(gain), 0.05), 40.0)
        if k < 0 or k > 9:
            return _EMPTY_PNG
        key = (self.rev, k, x, y, round(gain, 3))
        with self._lock:
            hit = self._cache.get(key)
        if hit is not None:
            return hit
        out = self._tile_rgba(k, x, y, gain)
        if out is None:
            return _EMPTY_PNG
        png = png_rgba(out)
        with self._lock:
            if len(self._cache) > 400:
                self._cache.clear()
            self._cache[key] = png
        return png


# ---------------------------------------------------------------- background job: solve + add saved stacks
class AtlasBuilder:
    """Solves and adds saved stacks one at a time on a worker thread. solve_fn(mono_fits_path, hint) must return a
    dict of FITS-style WCS keys (CRVAL1, CRVAL2, CD1_1... or CDELT1/CDELT2/CROTA2) or raise RuntimeError."""

    def __init__(self, atlas, solve_fn, flatten=1):
        """atlas is the Atlas, solve_fn(path, hint) plate-solves a FITS file, flatten is the background-flattening strength."""
        self.atlas, self.solve_fn, self.flatten = atlas, solve_fn, flatten
        self.state = {"running": False, "total": 0, "done": 0, "current": "", "results": [], "started": None}
        self._lock = threading.Lock()

    def status(self):
        """Copy of the progress state (running, total, done, current file, per-file results)."""
        with self._lock:
            return json.loads(json.dumps(self.state))

    def start(self, paths, hint=None, force=False):
        """Start adding the given stack files in the background. Returns False if a build is already running. force=True re-adds stacks that are already in the atlas."""
        with self._lock:
            if self.state["running"]:
                return False
            self.state = {"running": True, "total": len(paths), "done": 0, "current": "", "results": [], "started": time.time()}
        threading.Thread(target=self._run, args=(list(paths), hint, force), daemon=True).start()
        return True

    def _note(self, **kw):
        """Update progress fields (thread-safe)."""
        with self._lock:
            self.state.update(kw)

    @staticmethod
    def _auto_hint(path):
        """Where a saved stack was pointing, read from the first light frame of the same target
        (captures/<target>/lights/*.fits carries RA/DEC in degrees). None if it cannot be found."""
        try:
            from fits_util import read_header
            lights = os.path.join(os.path.dirname(os.path.dirname(path)), "lights")
            if not os.path.isdir(lights):
                return None
            for fn in sorted(os.listdir(lights)):
                if not fn.lower().endswith(".fits"):
                    continue
                h = read_header(os.path.join(lights, fn))
                ra, dec = h.get("RA"), h.get("DEC")
                if ra is None or dec is None:
                    continue
                ra, dec = float(ra), float(dec)
                if 0.0 <= ra <= 360.0 and -90.0 <= dec <= 90.0:
                    return (ra, dec)
        except Exception:
            pass
        return None

    def _run(self, paths, hint, force):
        """The build (background thread): for each stack, skip it if already in, otherwise read it, use its saved sky solution or plate-solve it, and stage it. Then match and blend all staged stacks together with commit_group, record each result and clean up the temporary files."""
        import shutil, tempfile
        tmpdir = tempfile.mkdtemp(prefix="seestar_atlas_stage_")
        staged, names = [], []
        for p in paths:
            name = os.path.basename(p)
            self._note(current=name)
            res = {"file": name, "ok": False, "msg": ""}
            tmp = None
            try:
                sid = stack_id(p)
                if sid in self.atlas.stacks and not force:
                    res.update(ok=True, msg="already in the atlas")
                else:
                    cube, hdr = read_fits_cube(p)
                    solved_here = False
                    H, W = cube.shape[:2]
                    if hdr.get("CRVAL1") is not None and (hdr.get("CD1_1") is not None or hdr.get("CDELT1") is not None):
                        keys = hdr                       # already solved
                    else:
                        tmp = os.path.join(tempfile.mkdtemp(prefix="seestar_atlas_"), "lum.fits")
                        write_mono_fits(tmp, cube.mean(axis=2))
                        keys = self.solve_fn(tmp, hint or self._auto_hint(p))
                        solved_here = True
                    # ASTAP reads our mono FITS with row 0 = y 1 (it does not honour ROWORDER TOP-DOWN), so its WCS
                    # counts rows from the TOP. A WCS already stored in a stack header uses the FITS bottom-up convention.
                    wcs = wcs_from_keys(keys, W, H, topdown=not solved_here)
                    meta = {"name": name, "target": hdr.get("OBJECT"), "frames": hdr.get("STACKCNT"),
                            "exposure_s": hdr.get("TOTEXP"), "ra": wcs["crval"][0] % 360.0, "dec": wcs["crval"][1]}
                    staged.append(self.atlas.stage_stack(cube, wcs, sid, meta, self.flatten, tmpdir))
                    names.append(name)
                    continue                             # reported once the whole batch is matched and blended
            except Exception as e:
                res["msg"] = str(e) or e.__class__.__name__
            finally:
                if tmp:
                    shutil.rmtree(os.path.dirname(tmp), ignore_errors=True)
            with self._lock:
                self.state["results"].append(res)
                self.state["done"] += 1
        if staged:
            self._note(current="matching the panels to each other")
            try:
                outs = self.atlas.commit_group(staged)
                for nm, r in zip(names, outs):
                    with self._lock:
                        self.state["results"].append({"file": nm, "ok": True, "msg": "added, %d tiles" % r["tiles"]})
                        self.state["done"] += 1
            except Exception as e:
                for nm in names:
                    with self._lock:
                        self.state["results"].append({"file": nm, "ok": False, "msg": "matching failed: " + (str(e) or e.__class__.__name__)})
                        self.state["done"] += 1
        shutil.rmtree(tmpdir, ignore_errors=True)
        self._note(running=False, current="")
