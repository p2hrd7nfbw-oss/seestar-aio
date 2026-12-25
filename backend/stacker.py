"""Live stacker. Each new frame is aligned to the first one by matching stars (rotation + shift), then
averaged into a running stack. numpy only. Display/preview and an optional saved result; the original
FITS frames are never touched."""
import os, queue, threading, time, math
from datetime import datetime
import numpy as np

from pngutil import _box, _star_gains, _gray_world_gains, auto_stretch, unsharp, png_rgb
from fits_util import _card
import master_cal


# ---------------------------------------------------------------- image prep
def debayer_linear(raw, ox=1, oy=0):
    """One RGB pixel per 2x2 Bayer cell, linear, float32."""
    base = [["R", "G"], ["G", "B"]]
    h, w = (raw.shape[0] // 2) * 2, (raw.shape[1] // 2) * 2
    planes = {"R": [], "G": [], "B": []}
    for r in (0, 1):
        for c in (0, 1):
            planes[base[(r + oy) % 2][(c + ox) % 2]].append(raw[r:h:2, c:w:2].astype(np.float32))
    return np.stack([np.mean(planes[k], axis=0) for k in "RGB"], axis=-1)


def prep(rgb):
    """Zero each channel's sky level and remove the sensor's fixed column banding. Banding is measured on sky
    pixels only and only its fine (< ~64 px) structure is removed, so real nebulosity and the smooth vignette
    are left alone (the old whole-column median erased faint nebulosity running down the frame)."""
    x = rgb - np.median(rgb[::4, ::4].reshape(-1, 3), axis=0)
    if x.shape[0] >= 200:
        lum = x.mean(axis=2)[::2]
        sky = lum < np.percentile(lum, 60)
        k = 65
        for c in range(3):
            cp = np.nan_to_num(np.nanmedian(np.where(sky, x[::2, :, c], np.nan), axis=0))
            sm = np.convolve(np.pad(cp, (k // 2, k // 2), mode="edge"), np.ones(k) / k, "valid")
            x[..., c] -= (cp - sm)[None, :]
    return x.astype(np.float32)


# ---------------------------------------------------------------- stars
def _maxfilt(a, r):
    """Maximum over a (2r+1) by (2r+1) square around each pixel (separable roll-and-max); finds local peaks."""
    out = a
    for ax in (0, 1):
        acc = out.copy()
        for s in range(1, r + 1):
            for sgn in (-1, 1):
                sh = np.roll(out, sgn * s, axis=ax)
                np.maximum(acc, sh, out=acc)
        out = acc
    return out


def find_stars(lum, max_stars=60, nsig=6.0):
    """Returns an (N, 3) array of x, y, flux for the brightest round stars (sub-pixel centroids)."""
    sm = _box(lum, 3).astype(np.float32)
    sub = sm[::4, ::4]
    med = float(np.median(sub))
    sig = float(np.median(np.abs(sub - med))) * 1.4826 or 1.0
    thr = med + nsig * sig
    mx = _maxfilt(sm, 3)
    cand = np.argwhere((sm >= mx) & (sm > thr))
    h, w = lum.shape
    cand = cand[(cand[:, 0] >= 8) & (cand[:, 0] < h - 8) & (cand[:, 1] >= 8) & (cand[:, 1] < w - 8)]
    if len(cand) == 0:
        return np.zeros((0, 3))
    order = np.argsort(-sm[cand[:, 0], cand[:, 1]])[: max_stars * 3]
    out = []
    yy, xx = np.mgrid[-4:5, -4:5]
    for i in order:
        y, x = cand[i]
        win = lum[y - 4:y + 5, x - 4:x + 5] - med
        wgt = np.clip(win, 0, None)
        flux = float(wgt.sum())
        if flux <= 0:
            continue
        peak = float(win.max())
        if peak <= 0 or flux / peak < 2.5:      # hot pixel: all the light in one pixel
            continue
        out.append((x + float((wgt * xx).sum() / flux), y + float((wgt * yy).sum() / flux), flux))
    out.sort(key=lambda t: -t[2])
    return np.array(out[:max_stars], dtype=np.float64).reshape(-1, 3)


# ---------------------------------------------------------------- registration
def _fit(a, b):
    """Rotation + shift mapping points a onto b (no scale). Returns theta, tx, ty."""
    ca, cb = a.mean(axis=0), b.mean(axis=0)
    A, B = a - ca, b - cb
    th = math.atan2(float((A[:, 0] * B[:, 1] - A[:, 1] * B[:, 0]).sum()), float((A * B).sum()))
    c, s = math.cos(th), math.sin(th)
    t = cb - np.array([c * ca[0] - s * ca[1], s * ca[0] + c * ca[1]])
    return th, t[0], t[1]


def _apply(th, tx, ty, p):
    """Apply a rotation th (radians) and shift (tx, ty) to an (N, 2) array of x, y points."""
    c, s = math.cos(th), math.sin(th)
    return np.stack([c * p[:, 0] - s * p[:, 1] + tx, s * p[:, 0] + c * p[:, 1] + ty], axis=1)


def register(ref, new, tol=2.5, top=15):
    """Find the rotation+shift taking the new frame's stars onto the reference's. None if no good match."""
    if len(ref) < 6 or len(new) < 6:
        return None
    R, S = ref[:, :2], new[:, :2]
    Rt, St = R[:top], S[:top]
    ths, txs, tys = [], [], []
    for i in range(len(St)):
        for j in range(i + 1, len(St)):
            ds = St[j] - St[i]
            dl = math.hypot(*ds)
            if dl < 60:
                continue
            for k in range(len(Rt)):
                for l in range(len(Rt)):
                    if k == l:
                        continue
                    dr = Rt[l] - Rt[k]
                    if abs(math.hypot(*dr) - dl) > 1.5:
                        continue
                    th = math.atan2(dr[1], dr[0]) - math.atan2(ds[1], ds[0])
                    c, s = math.cos(th), math.sin(th)
                    ths.append(th)
                    txs.append(Rt[k][0] - (c * St[i][0] - s * St[i][1]))
                    tys.append(Rt[k][1] - (s * St[i][0] + c * St[i][1]))
    if not ths:
        return None
    ths, txs, tys = map(np.array, (ths, txs, tys))
    best, best_n = None, -1
    for a in range(0, len(ths), 400):
        th, tx, ty = ths[a:a + 400], txs[a:a + 400], tys[a:a + 400]
        c, s = np.cos(th)[:, None], np.sin(th)[:, None]
        X = c * S[None, :, 0] - s * S[None, :, 1] + tx[:, None]
        Y = s * S[None, :, 0] + c * S[None, :, 1] + ty[:, None]
        d = np.sqrt((X[:, :, None] - R[None, None, :, 0]) ** 2 + (Y[:, :, None] - R[None, None, :, 1]) ** 2).min(axis=2)
        n = (d < tol).sum(axis=1)
        h = int(n.argmax())
        if n[h] > best_n:
            best_n, best = int(n[h]), (th[h], tx[h], ty[h])
    if best is None:
        return None
    th, tx, ty = best
    for _ in range(3):   # refine on all matched stars
        P = _apply(th, tx, ty, S)
        d = np.sqrt(((P[:, None, :] - R[None, :, :]) ** 2).sum(axis=2))
        nn = d.argmin(axis=1)
        ok = d[np.arange(len(S)), nn] < tol
        if ok.sum() < 4:
            return None
        th, tx, ty = _fit(S[ok], R[nn[ok]])
    P = _apply(th, tx, ty, S)
    d = np.sqrt(((P[:, None, :] - R[None, :, :]) ** 2).sum(axis=2))
    dm = d.min(axis=1)
    ok = dm < tol
    return {"theta": th, "tx": tx, "ty": ty, "inliers": int(ok.sum()), "rms": float(np.sqrt((dm[ok] ** 2).mean())) if ok.any() else 99.0}


def warp(img, th, tx, ty, band=160):
    """Resample img (H, W, C) onto the reference grid: ref point q takes the value at p = R^-1 (q - t).
    Returns the warped image and a 0/1 coverage mask."""
    H, W, C = img.shape
    c, s = math.cos(th), math.sin(th)
    out = np.zeros_like(img)
    mask = np.zeros((H, W), np.float32)
    xs = np.arange(W, dtype=np.float32)
    for y0 in range(0, H, band):
        y1 = min(H, y0 + band)
        Y, X = np.meshgrid(np.arange(y0, y1, dtype=np.float32), xs, indexing="ij")
        dx, dy = X - tx, Y - ty
        sx = c * dx + s * dy
        sy = -s * dx + c * dy
        valid = (sx >= 0) & (sx <= W - 1) & (sy >= 0) & (sy <= H - 1)
        sx = np.clip(sx, 0, W - 1.001)
        sy = np.clip(sy, 0, H - 1.001)
        x0, yy0 = sx.astype(np.int32), sy.astype(np.int32)
        fx, fy = (sx - x0)[..., None], (sy - yy0)[..., None]
        v = (img[yy0, x0] * (1 - fx) * (1 - fy) + img[yy0, x0 + 1] * fx * (1 - fy)
             + img[yy0 + 1, x0] * (1 - fx) * fy + img[yy0 + 1, x0 + 1] * fx * fy)
        out[y0:y1] = v * valid[..., None]
        mask[y0:y1] = valid
    return out, mask


# ---------------------------------------------------------------- display
def render_rgb(avg, shrink=2, opts=None):
    """Same look as the single-frame preview: neutral sky, star-balanced colour, one shared stretch. opts adds
    gradient removal, noise reduction, stretch strength, colour boost, a second whole-frame colour-calibration
    pass, bright-core highlight protection and gentle sharpening (see DEFAULT_OPTS). The three latter are all
    off by default and only ever change the displayed/exported picture, never the stack or saved FITS data."""
    o = {**DEFAULT_OPTS, **(opts or {})}
    x = avg
    if shrink > 1:
        hh, ww = (x.shape[0] // shrink) * shrink, (x.shape[1] // shrink) * shrink
        x = x[:hh, :ww].reshape(hh // shrink, shrink, ww // shrink, shrink, 3).mean(axis=(1, 3))
    x = x - np.median(x.reshape(-1, 3), axis=0)
    if o["grad"]:
        x = remove_gradient(x, level=o["grad"])
    if o["dn"]:
        x = wavelet_denoise(x, _DN[o["dn"]])
    x = x - np.median(x.reshape(-1, 3), axis=0)
    x = x * _star_gains(x)
    if o["cc"]:
        x = x * _gray_world_gains(x)
    lum = x.mean(axis=2, keepdims=True)
    sig = np.median(np.abs(lum - np.median(lum))) * 1.4826 or 1.0
    wgt = np.clip((_box(lum, 3) - 1.5 * sig) / (6.0 * sig), 0, 1)
    img = auto_stretch(lum + (x - lum) * wgt * _SAT[o["sat"]], target_median=_ST[o["st"]], protect_highlights=bool(o["hl"]))
    if o["sr"]:
        img = reduce_stars(img, o["sr"], 2 if shrink <= 1 else 1)
    img = apply_levels(img, o["bp"], o["mp"], o["wp"])
    if o["sh"]:
        img = unsharp(img, amount=0.5)
    return img


# ---------------------------------------------------------------- star reduction (display + saved PNG only)
_SR = {1: (1, 0.55), 2: (2, 0.9)}   # per level: how far to grow around each star, how far to pull it toward the surrounding sky


def _minfilt(a, r):
    """Minimum over a (2r+1) by (2r+1) square around each pixel."""
    return -_maxfilt(-a, r)


def reduce_stars(img, level, scale=1):
    """Make stars smaller and dimmer in the stretched 8-bit picture. Stars are found as bright features narrower than
    about 7 pixels (a white top-hat), plus small saturated discs in dark sky; each is replaced by the colour of the
    sky around it. Nebulae and galaxies are wider than that, so they are left alone. level 1 (Low) dims and shrinks,
    level 2 (High) removes most stars. scale=2 for a full-size picture, whose stars are twice as wide. Never touches saved FITS data."""
    if not level:
        return img
    r, k = _SR.get(level, _SR[1])
    r, ro, big, wide = r * scale, 3 * scale, 5 * scale, (13 * scale) | 1
    f = img.astype(np.float32) / 255.0
    lum = f.mean(axis=2)
    th = lum - _maxfilt(_minfilt(lum, ro), ro)
    core = np.clip((th - 0.10) / 0.12, 0, 1)
    sat = (lum > 0.9).astype(np.float32)             # bright stars saturate into flat discs wider than the top-hat
    dark_around = (_box(lum, (41 * scale) | 1) < 0.40).astype(np.float32)   # not inside a bright nebula core, whose saturated knots are real
    core = np.maximum(core, sat * (1 - _maxfilt(_minfilt(sat, big), big)) * dark_around)
    grown = np.clip(_box(_maxfilt(core, r + scale), 3) * 1.3, 0, 1)         # each star plus its halo, feathered
    keep = (1 - np.clip(_maxfilt(core, r + 2 * scale) * 2, 0, 1))[..., None]   # clearly-not-star pixels, used to sample the sky
    den = _box(keep, wide)
    fill = np.where(den > 0.05, _box(f * keep, wide) / np.maximum(den, 1e-3), f)
    w = (grown * k)[..., None]
    out = f * (1 - w) + np.minimum(fill, f) * w
    return (np.clip(out, 0, 1) * 255 + 0.5).astype(np.uint8)


# ---------------------------------------------------------------- enhancement (display + saved PNG only)
def _atrous_smooth(a, j):
    """B3-spline smoothing with hole spacing 2**j along both image axes (a trous wavelet step)."""
    k = (1 / 16, 4 / 16, 6 / 16, 4 / 16, 1 / 16)
    s = 2 ** j
    out = a
    for ax in (0, 1):
        pad = [(0, 0)] * out.ndim
        pad[ax] = (2 * s, 2 * s)
        p = np.pad(out, pad, mode="reflect")
        acc = 0
        for t, w in zip(range(-2, 3), k):
            sl = [slice(None)] * out.ndim
            start = 2 * s + t * s
            sl[ax] = slice(start, start + out.shape[ax])
            acc = acc + w * p[tuple(sl)]
        out = acc
    return out


_ATROUS_SIGMA = (0.889, 0.200, 0.086, 0.041)   # noise std of each detail layer for unit-variance white noise


def wavelet_denoise(x, strength):
    """Soft-threshold the fine detail layers of x (H, W, C), linear data. Stars carry coefficients far above the
    noise, so they pass through; flat noise is removed. strength ~0.5 low, 1 medium, 1.6 high."""
    if strength <= 0:
        return x
    x = x.astype(np.float32)
    layers, cur = [], x
    for j in range(4):
        nxt = _atrous_smooth(cur, j)
        layers.append(cur - nxt)
        cur = nxt
    sig = np.median(np.abs(layers[0][::2, ::2].reshape(-1, x.shape[2]) - np.median(layers[0][::2, ::2].reshape(-1, x.shape[2]), axis=0)), axis=0) / 0.6745 / _ATROUS_SIGMA[0]
    out = cur
    for j, w in enumerate(layers):
        t = 2.2 * strength * sig * _ATROUS_SIGMA[j] * (1.0 if j < 3 else 0.6)
        out = out + np.sign(w) * np.maximum(np.abs(w) - t, 0)
    return out


_GRAD_LEVELS = {1: (1, (16, 10)), 2: (2, (32, 18))}   # mild: linear tilt only; strong: finer grid, curved surface


def remove_gradient(x, level=1, deg=None, grid=None):
    """Fit a smooth polynomial surface to the sky background (block medians, ignoring bright blocks such as the
    target) and subtract it. Evens out light-pollution gradients and vignetting.
    level 1 (mild) fits a simple tilt — safe on small or uneven fields; level 2 (strong) uses a finer grid and
    a curved surface — better for strong gradients but can flatten faint, large nebulosity if overused."""
    if deg is None or grid is None:
        deg, grid = _GRAD_LEVELS.get(level, _GRAD_LEVELS[1])
    H, W, C = x.shape
    gx, gy = grid
    ys = np.linspace(0, H, gy + 1).astype(int)
    xs = np.linspace(0, W, gx + 1).astype(int)
    px, py, vals = [], [], []
    for i in range(gy):
        for j in range(gx):
            blk = x[ys[i]:ys[i + 1], xs[j]:xs[j + 1]].reshape(-1, C)
            vals.append(np.median(blk[::3], axis=0))
            px.append((xs[j] + xs[j + 1]) / W - 1.0)
            py.append((ys[i] + ys[i + 1]) / H - 1.0)
    px, py, vals = np.array(px), np.array(py), np.array(vals)
    terms = [(a, b) for a in range(deg + 1) for b in range(deg + 1 - a)]
    A = np.stack([px ** a * py ** b for a, b in terms], axis=1)
    X = (np.arange(W) + 0.5) / W * 2 - 1
    Y = (np.arange(H) + 0.5) / H * 2 - 1
    out = x.copy()
    for c in range(C):
        m = np.ones(len(vals), bool)
        for _ in range(5):
            coef, *_r = np.linalg.lstsq(A[m], vals[m, c], rcond=None)
            r = vals[:, c] - A @ coef
            sd = 1.4826 * np.median(np.abs(r[m] - np.median(r[m]))) or 1.0
            m = (r < 2.0 * sd) & (r > -4.0 * sd)    # drop bright blocks (target, nebulosity)
            if m.sum() < len(terms) + 3:
                break
        surf = sum(coef[k] * (X[None, :] ** a) * (Y[:, None] ** b) for k, (a, b) in enumerate(terms))
        out[..., c] = x[..., c] - (surf - np.median(surf)).astype(np.float32)
    return out


def apply_levels(img_u8, black=0, mid=128, white=255):
    """A standard Levels adjustment on the final 8-bit image: black/white set the clip points, mid bends the
    midtone gamma so that value maps to 0.5. Values 0/128/255 are a no-op. Display and saved PNG only."""
    black, mid, white = float(black), float(mid), float(white)
    if black <= 0 and mid == 128 and white >= 255:
        return img_u8
    white = max(white, black + 1.0)
    mid = min(max(mid, black + 1.0), white - 1.0)
    x = np.clip((img_u8.astype(np.float64) - black) / (white - black), 0, 1)
    t = (mid - black) / (white - black)
    gamma = float(np.clip(math.log(0.5) / math.log(min(max(t, 1e-6), 1 - 1e-6)), 0.2, 5.0))
    return (np.power(x, gamma) * 255).astype(np.uint8)


DEFAULT_OPTS = {"grad": 0, "dn": 0, "sr": 0, "st": 0, "sat": 0, "bp": 0, "mp": 128, "wp": 255,
                "cc": 0, "hl": 0, "sh": 0}
# gradient, denoise, star reduction, stretch, colour, then levels black/mid/white (0/128/255 = no-op),
# then three optional picture-only enhancements, all off (0) by default: cc = second colour-calibration pass,
# hl = protect bright cores from clipping, sh = gentle sharpening
_DN = (0.0, 0.5, 1.0, 1.6)
_ST = (0.10, 0.16, 0.24)
_SAT = (1.0, 1.5, 2.0)


def parse_opts(args):
    """Turn query-string style options (gradient, denoise, star, saturation, black/mid/white point, colour
    calibration, highlight protection, sharpening...) into a clean options dict, using DEFAULT_OPTS for anything
    missing and clamping each value to its allowed range."""
    o = dict(DEFAULT_OPTS)
    for k in ("grad", "dn", "sr", "st", "sat", "bp", "mp", "wp", "cc", "hl", "sh"):
        try:
            o[k] = int(args.get(k, o[k]))
        except (TypeError, ValueError):
            pass
    o["dn"] = max(0, min(3, o["dn"])); o["st"] = max(0, min(2, o["st"])); o["sat"] = max(0, min(2, o["sat"]))
    o["grad"] = max(0, min(2, o["grad"])); o["sr"] = max(0, min(2, o["sr"]))
    o["cc"] = max(0, min(1, o["cc"])); o["hl"] = max(0, min(1, o["hl"])); o["sh"] = max(0, min(1, o["sh"]))
    return o


def write_fits_cube(path, cube, header=None):
    """float32 FITS image, 3 planes (R, G, B). Opens in Siril, PixInsight, ASTAP."""
    h, w, c = cube.shape
    cards = [_card("SIMPLE", True), _card("BITPIX", -32), _card("NAXIS", 3), _card("NAXIS1", w), _card("NAXIS2", h),
             _card("NAXIS3", c), _card("ROWORDER", "TOP-DOWN")]
    for k, v in (header or {}).items():
        if v is not None:
            cards.append(_card(k[:8].upper(), v if not isinstance(v, float) else repr(round(v, 6))))
    cards.append("END")
    text = "".join(x[:80].ljust(80) for x in cards)
    text = text.ljust(((len(text) + 2879) // 2880) * 2880)
    data = np.moveaxis(cube, -1, 0).astype(">f4").tobytes()
    data += b"\x00" * (-len(data) % 2880)
    with open(path, "wb") as f:
        f.write(text.encode("ascii"))
        f.write(data)


# ---------------------------------------------------------------- the stacker
class LiveStacker:
    """Live stack of the light frames as they arrive: each frame is calibrated, debayered, matched to the first frame by its stars, warped, and added to a running per-pixel mean with outlier rejection (satellite trails, hot pixels). Frames queue up (at most MAX_BACKLOG) and are processed on a worker thread so capture never waits."""
    MAX_BACKLOG = 4
    CLIP_AFTER = 4      # start rejecting outliers once a pixel has this many frames behind it
    CLIP_K = 3.5        # reject a pixel more than this many sigma from the running mean

    def __init__(self):
        """Start with defaults (stacking, rejection and calibration on) and an empty stack; starts the worker thread."""
        self.enabled = True
        self.reject = True       # outlier rejection (satellite trails, hot pixels)
        self.calibrate = True    # subtract the matching master dark and divide by the master flat when on file
        self.capture_dir = None  # set by the server; where the _calibration library lives
        self.cal_note = ""
        self._q = queue.Queue()
        self._lock = threading.Lock()
        self._busy = False
        self._png_cache = None
        self.reset("startup")
        threading.Thread(target=self._worker, daemon=True).start()

    # ---- state
    def reset(self, why=""):
        """Throw away the current stack and start empty (`why` is shown in the status). Keeps the settings."""
        with self._lock:
            self.ref = None
            self.mean = None      # running per-pixel mean (H, W, 3)
            self.m2 = None        # running sum of squared deviations (Welford)
            self.n = None         # frames accepted per pixel and channel
            self.frames = 0
            self.rejected = 0
            self.skipped = 0
            self.fail_streak = 0
            self.clipped_total = 0.0
            self.target = None
            self.pointing = None
            self.last = {"msg": "waiting for the first frame" if not why else f"reset ({why})"}
            self.exposure_s = 0.0
            self.t_start = None
            self._png_cache = None
        try:
            while True:
                self._q.get_nowait()
        except queue.Empty:
            pass

    def set_enabled(self, on):
        """Turn live stacking on or off."""
        self.enabled = bool(on)

    def set_calibrate(self, on):
        """Turn dark/flat calibration of incoming frames on or off."""
        self.calibrate = bool(on)

    def set_reject(self, on):
        """Turn outlier rejection on or off."""
        self.reject = bool(on)

    # ---- input
    def submit(self, raw, meta, info, filt=None, exposure_s=0.0):
        """Called after each saved light frame. Cheap: the work happens on the worker thread."""
        if not self.enabled or (meta or {}).get("calib") or (filt or "").lower() == "dark":
            return
        meta = meta or {}
        tgt, ra, dec = meta.get("target"), meta.get("ra"), meta.get("dec")
        moved = (self.pointing is not None and ra is not None and dec is not None and
                 math.hypot((ra - self.pointing[0] + 180) % 360 - 180, dec - self.pointing[1]) > 3.0)
        if self.frames and (tgt != self.target or moved):   # new target: start a fresh stack
            self.reset("new target")
        if self.target is None:
            self.target = tgt
        if ra is not None and dec is not None and self.pointing is None:
            self.pointing = (ra, dec)
        while self._q.qsize() >= self.MAX_BACKLOG:
            try:
                self._q.get_nowait()
                self.skipped += 1
            except queue.Empty:
                break
        self._q.put((raw, info, exposure_s, meta.get("gain"), filt))

    def _worker(self):
        """Worker thread: take queued frames one at a time and process them. A bad frame is counted as rejected and never stops the worker."""
        while True:
            item = self._q.get()
            self._busy = True
            try:
                self._process(*item)
            except Exception as e:   # a bad frame must never kill the stacker
                self.rejected += 1
                self.last = {"msg": f"frame failed: {e}"}
            finally:
                self._busy = False

    def _accumulate(self, x, valid, sky_sigma):
        """Fold one aligned frame into the running mean. Pixels far outside what the stack has seen there
        (a satellite or plane trail, a hot pixel, a cosmic-ray hit) are skipped for this frame only."""
        keep = np.broadcast_to(valid[..., None], x.shape)
        clipped = 0.0
        if self.reject and self.frames >= self.CLIP_AFTER:
            sd = np.sqrt(self.m2 / np.maximum(self.n - 1, 1))
            sd = np.maximum(sd, np.maximum(0.7 * sky_sigma, 0.08 * np.abs(self.mean)))   # stars may breathe 8%
            ok = (np.abs(x - self.mean) <= self.CLIP_K * sd) | (self.n < self.CLIP_AFTER)
            clipped = float((keep & ~ok).sum()) / max(float(keep.sum()), 1.0)
            keep = keep & ok
        k = keep.astype(np.float32)
        self.n += k
        delta = x - self.mean
        self.mean += k * delta / np.maximum(self.n, 1.0)
        self.m2 += k * delta * (x - self.mean)
        return clipped

    def _process(self, raw, info, exposure_s, gain=None, filt=None):
        """Add one frame to the stack: calibrate with the matching master dark/flat if on file, debayer, find stars, and register against the first frame. The first frame needs at least 8 stars. A later frame is rejected when too few stars match or the fit is poor (clouds, trailing, or the pointing moved)."""
        cdir = self.capture_dir() if callable(self.capture_dir) else self.capture_dir
        if self.calibrate and cdir:
            try:
                cal = master_cal.find(cdir, exposure_s, gain if gain is not None else info.get("gain"), filt)
                raw = master_cal.apply(raw, cal)
                self.cal_note = ", ".join(cal["notes"])
            except Exception as e:
                self.cal_note = f"calibration skipped: {e}"
        rgb = prep(debayer_linear(raw, int(info.get("bayeroffsetx", 1)), int(info.get("bayeroffsety", 0))))
        stars = find_stars(rgb.mean(axis=2))
        t0 = time.time()
        sub = rgb[::4, ::4].reshape(-1, 3)
        sky_sigma = np.median(np.abs(sub - np.median(sub, axis=0)), axis=0) * 1.4826 + 1e-6
        if self.ref is None:
            if len(stars) < 8:
                self.rejected += 1
                self.last = {"msg": f"only {len(stars)} stars found, can't use as the first frame"}
                return
            with self._lock:
                self.ref = stars
                self.mean = rgb.astype(np.float32).copy()
                self.m2 = np.zeros_like(self.mean)
                self.n = np.ones_like(self.mean)
                self.frames, self.exposure_s, self.t_start = 1, exposure_s, time.time()
                self.last = {"msg": f"first frame set ({len(stars)} stars)", "shift_px": 0.0, "rot_deg": 0.0}
                self._png_cache = None
            return
        m = register(self.ref, stars)
        need = max(6, int(0.25 * min(len(self.ref), len(stars))))
        if not m or m["inliers"] < need or m["rms"] > 1.2:
            self.rejected += 1
            self.fail_streak += 1
            why = "no star match" if not m else f"weak match ({m['inliers']} stars, {m['rms']:.1f} px)"
            self.last = {"msg": f"frame rejected: {why} (clouds, trailing, or pointing moved)"}
            return
        warped, mask = warp(rgb, m["theta"], m["tx"], m["ty"])
        with self._lock:
            clipped = self._accumulate(warped, mask > 0.5, sky_sigma)
            self.frames += 1
            self.exposure_s += exposure_s
            self.fail_streak = 0
            self.clipped_total += clipped
            self.last = {"msg": f"added frame {self.frames}", "shift_px": round(math.hypot(m["tx"], m["ty"]), 1),
                         "rot_deg": round(math.degrees(m["theta"]), 3), "stars": m["inliers"], "rms_px": round(m["rms"], 2),
                         "clipped_pct": round(100 * clipped, 3), "secs": round(time.time() - t0, 1)}
            self._png_cache = None

    # ---- output
    def average(self):
        """Copy of the current stack (running mean, H x W x 3), or None if empty."""
        with self._lock:
            return None if self.mean is None else self.mean.copy()

    def png(self, full=False, opts=None):
        """The stack as a stretched PNG. full=True gives full size. The last picture is cached until a frame is added or the options change. Raises NotImplementedError if there is no stack yet."""
        o = {**DEFAULT_OPTS, **(opts or {})}
        key = (self.frames, full, tuple(sorted(o.items())))
        c = self._png_cache
        if c and c[0] == key:
            return c[1]
        avg = self.average()
        if avg is None:
            raise NotImplementedError("No stack yet. Start a capture with Live stack on.")
        png = png_rgb(render_rgb(avg, 1 if full else 2, o))
        self._png_cache = (key, png)
        return png

    def status(self):
        """Counts and the last message for the page: frames stacked, rejected, skipped, queued, total exposure and the latest alignment details."""
        return {"enabled": self.enabled, "reject": self.reject, "calibrate": self.calibrate, "calibration": self.cal_note, "frames": self.frames, "rejected": self.rejected,
                "skipped": self.skipped, "queued": self._q.qsize(), "busy": self._busy, "target": self.target,
                "total_exposure_s": round(self.exposure_s, 1), "fail_streak": self.fail_streak, **self.last}

    def auto_levels(self, opts=None, clip_pct=0.1):
        """Black/white points picked statistically from the stack's own histogram (a standard auto-stretch):
        clip the darkest and brightest clip_pct percent of pixels, midtone left at the pre-levels default."""
        counts = self.histogram(opts)
        total = sum(counts)
        if not total:
            return {"bp": 0, "mp": 128, "wp": 255}
        lo_n, hi_n = total * clip_pct / 100.0, total * (1 - clip_pct / 100.0)
        cum, bp, wp = 0, 0, 255
        for i, c in enumerate(counts):
            cum += c
            if cum >= lo_n:
                bp = i
                break
        cum = 0
        for i, c in enumerate(counts):
            cum += c
            if cum >= hi_n:
                wp = i
                break
        if wp <= bp:
            bp, wp = 0, 255
        return {"bp": bp, "mp": (bp + wp) // 2, "wp": wp}

    def histogram(self, opts=None):
        """256-bin luminance histogram of the stack as it would be displayed with the given opts, minus any
        levels adjustment (bp/mp/wp), so the sliders can be drawn against a fixed curve while being dragged."""
        avg = self.average()
        if avg is None:
            raise NotImplementedError("No stack yet.")
        o = {**DEFAULT_OPTS, **(opts or {}), "bp": 0, "mp": 128, "wp": 255}
        img = render_rgb(avg, 4, o)
        lum = img.mean(axis=2).astype(np.uint8) if img.ndim == 3 else img
        counts = np.bincount(lum.reshape(-1), minlength=256)[:256]
        return counts.tolist()

    def save(self, root, opts=None):
        """Write the current stack to <root>/<target>/stacks/ as a FITS cube and a PNG, named with frame count and time. Raises if nothing is stacked yet."""
        avg = self.average()
        if avg is None or self.frames < 1:
            raise RuntimeError("Nothing stacked yet")
        safe = "".join(ch if ch.isalnum() or ch in "-_." else "_" for ch in (self.target or "untargeted"))
        d = os.path.join(root, safe, "stacks")
        os.makedirs(d, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        base = os.path.join(d, f"stack_{safe}_{self.frames}f_{stamp}")
        # FITS = the clean linear stack (no enhancement) so you can process it further; PNG = what you see
        write_fits_cube(base + ".fits", avg, {"OBJECT": self.target, "STACKCNT": self.frames, "TOTEXP": round(self.exposure_s, 1), "CALIBRAT": self.cal_note or "none"})
        with open(base + ".png", "wb") as f:
            f.write(png_rgb(render_rgb(avg, 1, {**DEFAULT_OPTS, **(opts or {})})))
        return {"fits": base + ".fits", "png": base + ".png"}
