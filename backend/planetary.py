"""Moon, planet and Sun stacking ("lucky imaging").

Deep-sky stacking lines frames up on stars and averages long exposures. The Moon, the planets and the Sun have no
stars to line up on, and what limits the picture is the air: each short frame is blurred a little differently. So this
module does it the other way round:

  1. score every frame for sharpness (how much fine contrast the disc has),
  2. keep only the best share of them (for example the best 30 percent),
  3. line the kept frames up on the picture itself (phase correlation on the disc, to a fraction of a pixel),
  4. average them (this removes noise and the random blur),
  5. sharpen the result with wavelets, working on brightness only so colour noise is not boosted.

Only for solar system targets: the folder is named for the Sun, the Moon or a planet, or the frames are all shorter
than one second (nothing deep-sky is shot that fast). Nothing is changed or deleted: the result is written as new files
in the target's stacks folder, named planetary_*, which the sky atlas ignores.
"""
import os
import time
from datetime import datetime

import numpy as np

from fits_util import read_fits, read_header
from pngutil import png_rgb, _box

SOLAR = {"sun", "moon", "mercury", "venus", "mars", "jupiter", "saturn", "uranus", "neptune", "pluto"}
BAYER = (1, 0)                 # the S50 sensor is GRBG (x offset 1, y offset 0)
SHARPEN = {0: [], 1: [1.5, 1.3, 1.1], 2: [2.2, 1.7, 1.3, 1.1], 3: [3.2, 2.3, 1.6, 1.2]}
MAX_SHORT_EXPOSURE_S = 1.0     # frames longer than this are not planetary/lunar/solar frames


def _is_solar_name(text):
    """True if a folder or object name is the Sun, the Moon or a planet ("Moon", "Saturn_2", "moon lunar")."""
    return any(t in SOLAR for t in str(text or "").lower().replace("_", " ").replace("-", " ").split())


def _lights(capdir, target):
    """(path, header) of each light frame in a target's lights folder, oldest first."""
    d = os.path.join(capdir, target, "lights")
    if not os.path.isdir(d):
        raise FileNotFoundError(f"No lights folder for '{target}'")
    out = []
    for fn in sorted(os.listdir(d)):
        if fn.lower().endswith(".fits"):
            p = os.path.join(d, fn)
            h = read_header(p)
            if h and str(h.get("IMAGETYP", "Light")).lower() in ("light", ""):
                out.append((p, h))
    return out


def check(capdir, target):
    """Can this target be stacked here? {ok, reason, frames, exposure_s}. Only solar system targets or short-exposure frames."""
    try:
        lights = _lights(capdir, target)
    except FileNotFoundError as e:
        return {"ok": False, "reason": str(e), "frames": 0}
    if not lights:
        return {"ok": False, "reason": "No light frames found", "frames": 0}
    exps = sorted(float(h.get("EXPTIME", 0) or 0) for _, h in lights)
    med = exps[len(exps) // 2]
    solar = _is_solar_name(target) or any(_is_solar_name(h.get("OBJECT")) for _, h in lights[:3])
    if not solar and med >= MAX_SHORT_EXPOSURE_S:
        return {"ok": False, "frames": len(lights), "exposure_s": med,
                "reason": "This is for the Sun, the Moon and the planets. Deep-sky targets use the normal stack."}
    return {"ok": True, "frames": len(lights), "exposure_s": med, "reason": ""}


# ---------------------------------------------------------------- small image tools (numpy only)
def _super(raw):
    """Half-size brightness picture: each 2x2 block of the raw frame averaged (no colour handling needed)."""
    h, w = (raw.shape[0] // 2) * 2, (raw.shape[1] // 2) * 2
    r = raw[:h, :w].astype(np.float32)
    return (r[0::2, 0::2] + r[0::2, 1::2] + r[1::2, 0::2] + r[1::2, 1::2]) * 0.25


def _conv3(a, kind):
    """3x3 smoothing used by the demosaic: 'rb' = [[1,2,1],[2,4,2],[1,2,1]], 'g' = [[0,1,0],[1,4,1],[0,1,0]] (both divided by 4 later)."""
    p = np.pad(a, 1, mode="edge")
    if kind == "g":
        return 4 * a + p[:-2, 1:-1] + p[2:, 1:-1] + p[1:-1, :-2] + p[1:-1, 2:]
    t = p[:-2, :] + 2 * p[1:-1, :] + p[2:, :]                 # vertical 1-2-1
    return t[:, :-2] + 2 * t[:, 1:-1] + t[:, 2:]              # horizontal 1-2-1


def demosaic(raw, ox=BAYER[0], oy=BAYER[1]):
    """Bilinear colour picture (3, h, w) float32 from a Bayer frame. Where a pixel has its own colour that value is kept."""
    h, w = raw.shape
    f = raw.astype(np.float32)
    rows = ((np.arange(h) + oy) % 2)[:, None]
    cols = ((np.arange(w) + ox) % 2)[None, :]
    mr, mb = (rows == 0) & (cols == 0), (rows == 1) & (cols == 1)
    mg = ~(mr | mb)
    out = np.empty((3, h, w), np.float32)
    for i, (m, kind) in enumerate(((mr, "rb"), (mg, "g"), (mb, "rb"))):
        mm = m.astype(np.float32)
        out[i] = _conv3(f * mm, kind) / np.maximum(_conv3(mm, kind), 1e-6)
    return out


def _shift_plane(a, dy, dx):
    """Move a picture by (dy, dx) pixels (fractions allowed, bilinear); what moves off one edge wraps to the other, so the caller crops."""
    iy, ix = int(np.floor(dy)), int(np.floor(dx))
    fy, fx = dy - iy, dx - ix
    def r(y, x):
        return np.roll(np.roll(a, y, axis=0), x, axis=1) if (y or x) else a
    top = (1 - fx) * r(iy, ix) + fx * r(iy, ix + 1)
    if fy < 1e-4:
        return top
    return (1 - fy) * top + fy * ((1 - fx) * r(iy + 1, ix) + fx * r(iy + 1, ix + 1))


def _disc(lum):
    """Mask of the bright disc (Moon, planet or Sun) against the dark sky, and its bounding box (y0, y1, x0, x1) or None."""
    bg = float(np.median(lum))
    hi = float(np.percentile(lum, 99.9))
    if hi - bg < 8:
        return None, None
    m = lum > bg + 0.25 * (hi - bg)
    ys, xs = np.where(m)
    if len(ys) < 30:
        return None, None
    return m, (int(ys.min()), int(ys.max()) + 1, int(xs.min()), int(xs.max()) + 1)


def sharpness(lum):
    """Score of a frame: energy of the finest detail (a second-difference filter) across the disc, divided by the disc's
    brightness so a thin cloud that dims the whole frame does not count as softer. None if no disc is found."""
    m, box = _disc(lum)
    if m is None:
        return None, None
    p = np.pad(lum, 1, mode="edge")
    lap = 4 * lum - p[:-2, 1:-1] - p[2:, 1:-1] - p[1:-1, :-2] - p[1:-1, 2:]
    near = _box(m.astype(np.float32), 9) > 0
    n = int(near.sum())
    mean_b = max(float(lum[m].mean()) - float(np.median(lum)), 1.0)
    return float((lap[near] ** 2).sum() / n) / (mean_b ** 2), box


def _peak(cc):
    """Sub-pixel position of the peak of a correlation picture, as (dy, dx) with wrap-around (negative = up or left)."""
    py, px = np.unravel_index(int(np.argmax(cc)), cc.shape)
    h, w = cc.shape
    def refine(a, b, c):
        d = a - 2 * b + c
        return 0.0 if abs(d) < 1e-12 else 0.5 * (a - c) / d
    dy = py + refine(cc[(py - 1) % h, px], cc[py, px], cc[(py + 1) % h, px])
    dx = px + refine(cc[py, (px - 1) % w], cc[py, px], cc[py, (px + 1) % w])
    return (dy - h if dy > h / 2 else dy), (dx - w if dx > w / 2 else dx)


def _offset(ref_f, win, lum):
    """How far (dy, dx) a frame's picture sits from the reference, in half-size pixels, by phase correlation."""
    f = np.fft.rfft2((lum - lum.mean()) * win)
    cross = ref_f * np.conj(f)
    cross /= np.maximum(np.abs(cross), 1e-9)
    return _peak(np.fft.irfft2(cross, s=lum.shape))


# ---------------------------------------------------------------- sharpening
def _blur5(a, step):
    """B3-spline smoothing [1 4 6 4 1]/16 with gaps of `step` pixels (the 'a trous' wavelet building block)."""
    k = (1 / 16, 4 / 16, 6 / 16, 4 / 16, 1 / 16)
    for axis in (0, 1):
        pad = [(0, 0), (0, 0)]
        pad[axis] = (2 * step, 2 * step)
        p = np.pad(a, pad, mode="edge")
        n = a.shape[axis]
        sl = lambda i: [slice(None), slice(None)][:axis] + [slice(i * step, i * step + n)] + [slice(None)] * (1 - axis)
        a = sum(c * p[tuple(sl(i))] for i, c in enumerate(k))
    return a


def wavelet_sharpen(lum, gains):
    """Boost detail at each scale by gains (finest first). Detail smaller than the noise level is left alone so noise is not amplified."""
    if not gains:
        return lum
    cur, out_layers = lum, []
    for j in range(len(gains)):
        nxt = _blur5(cur, 2 ** j)
        out_layers.append(cur - nxt)
        cur = nxt
    res = cur
    for g, w in zip(gains, out_layers):
        sigma = 1.4826 * float(np.median(np.abs(w - np.median(w))))
        soft = np.sign(w) * np.maximum(np.abs(w) - sigma, 0)
        res = res + w + (g - 1.0) * soft
    return res


# ---------------------------------------------------------------- the stack
def run(capdir, target, keep_pct=30, sharpen=2, state=None):
    """Stack a solar system target's saved frames. state (a dict) is updated as it goes (total, done, msg). Returns a result dict."""
    st = state if state is not None else {}
    c = check(capdir, target)
    if not c["ok"]:
        raise RuntimeError(c["reason"])
    lights = _lights(capdir, target)
    # one exposure and gain only: the most common
    from collections import Counter
    key = Counter((round(float(h.get("EXPTIME", 0) or 0), 5), int(h.get("GAIN", 0) or 0)) for _, h in lights).most_common(1)[0][0]
    files = [p for p, h in lights if (round(float(h.get("EXPTIME", 0) or 0), 5), int(h.get("GAIN", 0) or 0)) == key]
    keep_pct = min(max(float(keep_pct), 1.0), 100.0)
    sharpen = int(min(max(int(sharpen), 0), 3))
    t0 = time.time()
    n = len(files)
    st.update(total=n * 2, done=0, msg=f"scoring {n} frames", error=None, result=None)

    # pass 1: score every frame
    scores = []
    for i, f in enumerate(files):
        try:
            raw, _ = read_fits(f)
            s, box = sharpness(_super(raw))
        except Exception:
            s, box = None, None
        scores.append((s, f, box))
        st.update(done=i + 1, msg=f"scoring frame {i + 1} of {n}")
    good = [x for x in scores if x[0] is not None]
    if len(good) < 1:
        raise RuntimeError("No disc found in the frames. Check the exposure: a blank or white frame cannot be stacked.")
    good.sort(key=lambda x: -x[0])
    n_keep = max(min(len(good), 3), int(round(len(good) * keep_pct / 100.0)))
    kept = good[:n_keep]
    st.update(total=n + n_keep, msg=f"keeping the best {n_keep} of {len(good)} frames")

    # reference = the sharpest frame; the crop is the disc plus a margin, so everything after is small and quick
    ref_raw, _ = read_fits(kept[0][1])
    ref_lum = _super(ref_raw)
    H2, W2 = ref_lum.shape
    y0, y1, x0, x1 = kept[0][2]
    margin = 60
    ry0, ry1 = max(0, y0 - margin), min(H2, y1 + margin)
    rx0, rx1 = max(0, x0 - margin), min(W2, x1 + margin)
    win = np.outer(np.hanning(H2), np.hanning(W2)).astype(np.float32)
    ref_f = np.fft.rfft2((ref_lum - ref_lum.mean()) * win)

    acc, used, shifts = None, 0, []
    for i, (s, f, _box_) in enumerate(kept):
        try:
            raw, _ = read_fits(f)
            lum = _super(raw)
            dy, dx = (0.0, 0.0) if i == 0 else _offset(ref_f, win, lum)
            iy, ix = int(round(dy)), int(round(dx))
            cy0, cy1, cx0, cx1 = ry0 + iy, ry1 + iy, rx0 + ix, rx1 + ix
            if cy0 < 0 or cx0 < 0 or cy1 > H2 or cx1 > W2:
                continue                                           # the disc drifted too close to the edge of this frame
            crop = raw[2 * cy0:2 * cy1, 2 * cx0:2 * cx1]            # whole 2-pixel steps keep the colour pattern intact
            rgb = demosaic(crop)
            ry, rx = 2.0 * (dy - iy), 2.0 * (dx - ix)               # what is left over, in full-size pixels
            if abs(ry) > 1e-3 or abs(rx) > 1e-3:
                rgb = np.stack([_shift_plane(rgb[k], -ry, -rx) for k in range(3)])
            acc = rgb if acc is None else acc + rgb
            used += 1
            shifts.append((dy, dx))
        except Exception:
            pass
        st.update(done=n + i + 1, msg=f"aligning and adding frame {i + 1} of {n_keep}")
    if used < 1:
        raise RuntimeError("Could not line the frames up. The disc may be too close to the edge of the picture.")
    lin = acc / used                                                # (3, h, w) counts, linear
    pad = int(np.ceil(max(max(abs(a), abs(b)) for a, b in shifts) * 2)) + 2 if shifts else 2
    pad = min(pad, min(lin.shape[1:]) // 4)
    lin = lin[:, pad:-pad, pad:-pad] if pad > 0 else lin           # drop the edge that wrapped around when shifting

    # sharpen on brightness only
    L = lin.mean(axis=0)
    mask, _b = _disc(L)
    Ls = wavelet_sharpen(L, SHARPEN[sharpen])
    ratio = np.where(L > 1e-3, Ls / np.maximum(L, 1e-3), 1.0)
    out = lin * np.clip(ratio, 0.0, 4.0)[None]
    far = ~mask if mask is not None else None
    if far is not None and far.sum() > 50:
        sky = np.array([np.median(out[k][far]) for k in range(3)], np.float32)
    else:
        sky = np.array([np.percentile(out[k], 5) for k in range(3)], np.float32)
    out = out - sky[:, None, None]
    # colour balance: Moon and Sun are grey-world balanced; planets keep part of their colour
    if mask is not None and mask.sum() > 20:
        means = np.array([out[k][mask].mean() for k in range(3)], np.float64)
        gains = means[1] / np.maximum(means, 1e-6)
        power = 0.6 if _is_solar_name(target) and not any(x in str(target).lower() for x in ("moon", "sun")) else 1.0
        out = out * (gains ** power).astype(np.float32)[:, None, None]
    lum2 = out.mean(axis=0)
    white = float(np.percentile(lum2[mask], 99.7)) if mask is not None and mask.sum() > 20 else float(np.percentile(lum2, 99.7))
    img = np.clip(out / max(white, 1e-6), 0, 1.0) ** 0.7
    arr8 = (np.moveaxis(img, 0, 2) * 255 + 0.5).astype(np.uint8)

    # write the picture and the clean (unsharpened, linear) stack
    safe = "".join(ch if ch.isalnum() or ch in "-_." else "_" for ch in target)
    d = os.path.join(capdir, safe, "stacks")
    os.makedirs(d, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    base = os.path.join(d, f"planetary_{safe}_{used}f_best{int(keep_pct)}pct_sharp{sharpen}_{stamp}")
    with open(base + ".png", "wb") as fh:
        fh.write(png_rgb(arr8))
    try:
        from stacker import write_fits_cube
        write_fits_cube(base + ".fits", np.moveaxis(lin, 0, 2), {"OBJECT": target, "STACKCNT": used, "EXPTIME": key[0], "GAIN": key[1],
                                                                   "CALIBRAT": "none (planetary stack)"})
        fits_path = base + ".fits"
    except Exception:
        fits_path = None
    res = {"png": base + ".png", "fits": fits_path, "stacked": used, "of": len(files), "scored": len(good), "keep_pct": keep_pct,
           "sharpen": sharpen, "exposure_s": key[0], "gain": key[1], "seconds": round(time.time() - t0),
           "png_rel": f"{safe}/stacks/{os.path.basename(base)}.png",
           "best_score": round(kept[0][0], 4), "worst_kept_score": round(kept[-1][0], 4)}
    st.update(msg=f"done: best {used} of {len(files)} frames", result=res)
    return res
