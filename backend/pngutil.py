"""Tiny PNG writer plus synthetic frame + auto-stretch (display only)."""
import struct, zlib
import numpy as np


def png_gray(arr8):
    """Encode an 8-bit grayscale array (h, w) as PNG bytes. Needs no imaging library."""
    h, w = arr8.shape
    raw = b"".join(b"\x00" + arr8[y].tobytes() for y in range(h))
    def chunk(t, d):
        """One PNG chunk: length, type, data and CRC."""
        c = struct.pack(">I", len(d)) + t + d
        return c + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 0, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 6)) + chunk(b"IEND", b""))


def png_rgb(arr8):
    """Encode an 8-bit colour array (h, w, 3) as PNG bytes. Needs no imaging library; uses fast compression."""
    h, w, _ = arr8.shape
    raw = b"".join(b"\x00" + arr8[y].tobytes() for y in range(h))
    def chunk(t, d):
        """One PNG chunk: length, type, data and CRC."""
        c = struct.pack(">I", len(d)) + t + d
        return c + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 3)) + chunk(b"IEND", b""))


def _box(a, k):
    """Separable box blur (numpy only) over the first two axes, edges replicated."""
    k = int(k) | 1
    r = k // 2
    for ax in (0, 1):
        pad = [(0, 0)] * a.ndim
        pad[ax] = (r, r)
        p = np.pad(a, pad, mode="edge")
        c = np.cumsum(p, axis=ax, dtype=np.float64)
        z = np.zeros_like(np.take(c, [0], axis=ax))
        c = np.concatenate([z, c], axis=ax)
        n = a.shape[ax]
        a = (np.take(c, np.arange(k, k + n), axis=ax) - np.take(c, np.arange(0, n), axis=ax)) / k
    return a


def _local_max(a, r=2):
    """Maximum over a (2r+1) by (2r+1) square around every pixel; used to find local peaks (stars)."""
    out = a
    for ax in (0, 1):
        acc = out.copy()
        for k in range(1, r + 1):
            for sg in (-1, 1):
                np.maximum(acc, np.roll(out, sg * k, axis=ax), out=acc)
        out = acc
    return out


def _star_gains(x):
    """Per-channel gains that make typical stars neutral. Uses aperture sums with a local sky ring on
    many unsaturated stars and takes the median, so hot pixels and a few odd stars cannot skew it.
    Candidates are the unsaturated local peaks (the bright nebula core and saturated stars are excluded up front,
    so they cannot crowd the faint, colour-reliable stars out of the candidate list)."""
    lum = _box(x.mean(axis=2), 3)
    med = np.median(lum)
    sig = np.median(np.abs(lum - med)) * 1.4826 or 1.0
    h, w = lum.shape
    cmask = (lum > med + 10 * sig) & (lum < 6000) & (lum >= _local_max(lum, 2))
    cand = np.argwhere(cmask)
    if len(cand) == 0:
        return np.ones(3)
    order = np.argsort(-lum[cand[:, 0], cand[:, 1]])
    picked, used = [], np.zeros((h, w), bool)
    for i in order[:8000]:
        y, xx = cand[i]
        if not (12 <= y < h - 12 and 12 <= xx < w - 12) or used[y, xx]:
            continue
        win = x[y - 3:y + 4, xx - 3:xx + 4]
        if win.max() > 8000:  # near saturation, colors are unreliable
            continue
        used[y - 6:y + 7, xx - 6:xx + 7] = True
        ring = np.median(x[y - 11:y + 12, xx - 11:xx + 12].reshape(-1, 3), axis=0)
        sflux = win.reshape(-1, 3).sum(axis=0) - ring * 49
        if (sflux > 0).all():
            picked.append((sflux.mean(), sflux / sflux.mean()))
        if len(picked) >= 300:
            break
    if len(picked) < 5:
        return np.ones(3)
    picked.sort(key=lambda t: -t[0])
    top = np.array([r for _, r in picked[: max(5, len(picked) // 2)]])
    m = np.median(top, axis=0)
    return np.clip(1.0 / np.maximum(m, 0.05), 0.5, 2.5)


def debayer_preview(raw, offset_x=1, offset_y=0, shrink=2, r_gain=1.0, b_gain=1.0):
    """Preview: each 2x2 Bayer cell becomes one RGB pixel (then average shrink x shrink blocks). Display only.
    Steps: remove vertical banding, neutralize the sky background, balance colors on many real stars,
    smooth the color (not the brightness) to hide per-channel noise, apply the user's R/B sliders,
    then one shared auto-stretch. The saved FITS is never touched."""
    base = [["R", "G"], ["G", "B"]]
    cell = {(r, c): base[(r + offset_y) % 2][(c + offset_x) % 2] for r in (0, 1) for c in (0, 1)}
    h, w = (raw.shape[0] // 2) * 2, (raw.shape[1] // 2) * 2
    planes = {"R": [], "G": [], "B": []}
    for (r, c), ch in cell.items():
        planes[ch].append(raw[r:h:2, c:w:2].astype(np.float32))
    rgb = np.stack([np.mean(planes[k], axis=0) for k in "RGB"], axis=-1)
    if shrink > 1:
        hh, ww = (rgb.shape[0] // shrink) * shrink, (rgb.shape[1] // shrink) * shrink
        rgb = rgb[:hh, :ww].reshape(hh // shrink, shrink, ww // shrink, shrink, 3).mean(axis=(1, 3))
    x = rgb - np.median(rgb.reshape(-1, 3), axis=0)
    # Column banding (the sensor has a fixed vertical stripe pattern): subtract each column's median.
    if x.shape[0] >= 200:
        # sky pixels only, and only the fine (< ~64 px) structure: a whole-column median erased faint nebulosity
        lum0 = x.mean(axis=2)[::2]
        sky = lum0 < np.percentile(lum0, 60)
        k = 65
        for c in range(3):
            cp = np.nan_to_num(np.nanmedian(np.where(sky, x[::2, :, c], np.nan), axis=0))
            sm = np.convolve(np.pad(cp, (k // 2, k // 2), mode="edge"), np.ones(k) / k, "valid")
            x[..., c] -= (cp - sm)[None, :]
    x = x - np.median(x.reshape(-1, 3), axis=0)
    x = x * _star_gains(x)
    x = x * np.array([r_gain, 1.0, b_gain])
    # Hide per-channel noise: fade color out where the pixel is not clearly above the sky noise.
    lum = x.mean(axis=2, keepdims=True)
    sig = np.median(np.abs(lum - np.median(lum))) * 1.4826 or 1.0
    wgt = np.clip((_box(lum, 3) - 1.5 * sig) / (6.0 * sig), 0, 1)
    chroma = (x - lum) * wgt
    return auto_stretch(lum + chroma, target_median=0.16)


def luminance_half(raw, offset_x=1, offset_y=0):
    """Half-resolution luminance (mean of each 2x2 Bayer cell) for focus measurement."""
    h, w = (raw.shape[0] // 2) * 2, (raw.shape[1] // 2) * 2
    r = raw[:h, :w].astype(np.float32)
    return (r[0::2, 0::2] + r[0::2, 1::2] + r[1::2, 0::2] + r[1::2, 1::2]) / 4.0


def auto_stretch(raw, black_sigma=2.8, target_median=0.25, protect_highlights=False, knee=0.75):
    """Midtone-transfer style stretch. Display only; never touches saved data.
    protect_highlights=True adds a soft roll-off above `knee` (0-1, post-stretch) so very bright structures
    (a bright nebula core, the Trapezium in Orion) fade smoothly toward white instead of clipping into a flat,
    detail-less disc. Off by default; only changes the displayed/exported picture."""
    x = raw.astype(np.float64)
    med = np.median(x)
    mad = np.median(np.abs(x - med)) * 1.4826 or 1.0
    lo = max(x.min(), med - black_sigma * mad)
    hi = x.max()
    y = np.clip((x - lo) / max(hi - lo, 1e-9), 0, 1)
    m = np.median(y)
    if 0 < m < 1:  # midtones balance so the median lands on target_median
        mt = (m * (target_median - 1)) / (2 * target_median * m - target_median - m)
        y = ((mt - 1) * y) / ((2 * mt - 1) * y - mt)
    y = np.clip(y, 0, 1)
    if protect_highlights:
        span = 1 - knee
        over = y > knee
        if span > 1e-6 and np.any(over):
            y[over] = knee + span * (1 - np.exp(-(y[over] - knee) / span * 2.0))
    return (np.clip(y, 0, 1) * 255).astype(np.uint8)


def _gray_world_gains(x, excl_frac=0.02):
    """Optional second colour-balance pass over the whole frame, not just stars: assumes the scene averages out
    to neutral grey once the very brightest (saturated cores, stars) and darkest (pure sky noise) pixels are
    excluded. Catches a residual colour cast across extended nebulosity that star-based balancing (which only
    samples point sources) can miss. Blended at half strength since it is only an approximation of the real
    colour. Off by default."""
    lum = x.mean(axis=2)
    lo, hi = np.percentile(lum, [excl_frac * 100, (1 - excl_frac) * 100])
    mask = (lum > lo) & (lum < hi)
    if mask.sum() < 1000:
        return np.ones(3)
    means = x[mask].reshape(-1, 3).mean(axis=0)
    g = np.clip(means.mean() / np.maximum(means, 1e-6), 0.7, 1.4)
    return 1.0 + (g - 1.0) * 0.5


def unsharp(img_u8, amount=0.5, radius=2):
    """Gentle unsharp-mask sharpening applied to the final 8-bit picture: boosts the small-scale contrast the eye
    reads as sharpness, at a low enough amount to avoid visible halos. Display and saved PNG only, never the
    FITS data. Off by default."""
    if amount <= 0:
        return img_u8
    x = img_u8.astype(np.float32)
    blur = _box(x, radius * 2 + 1)
    return np.clip(x + (x - blur) * amount, 0, 255).astype(np.uint8)


def synthetic_frame(seed, w=480, h=270, n_stars=60, blur=1.0):
    """blur > 1 makes stars bigger and dimmer, like a defocused telescope."""
    rng = np.random.default_rng(seed)
    img = rng.normal(1000, 25, (h, w)) + rng.normal(0, 4, (1, w))  # sky + pattern noise
    yy, xx = np.mgrid[0:h, 0:w]
    for _ in range(n_stars):
        x, y = rng.uniform(0, w), rng.uniform(0, h)
        amp = (rng.pareto(1.5) * 150 + 40) / blur ** 2
        sig = rng.uniform(1.2, 2.2) * blur
        img += amp * np.exp(-((xx - x) ** 2 + (yy - y) ** 2) / (2 * sig ** 2))
    return img
