"""Self-test for the sky atlas (v66). Needs no telescope, no ASTAP and no saved stacks.

    python tests/atlas_selftest.py

It invents a patch of sky (stars + a faint nebula), "photographs" it with rotated, overlapping, noisy frames that
each have their own background level and gradient and empty borders, adds them to a fresh atlas in a temp folder,
and then checks the result against the known truth. Prints PASS or FAIL per check and exits non-zero on failure.
"""
import math
import os
import shutil
import warnings
import struct
import sys
import tempfile
import time
import zlib

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "backend"))
import numpy as np  # noqa: E402

import atlas as A  # noqa: E402

FAILS = []
warnings.filterwarnings("ignore", message="Mean of empty slice")


def check(name, ok, detail=""):
    print(("PASS  " if ok else "FAIL  ") + name + (("  (" + detail + ")") if detail else ""))
    if not ok:
        FAILS.append(name)


class Sky:
    """A made-up patch of sky that can be evaluated at any RA/Dec."""

    def __init__(self, ra, dec, radius=0.7, n=220, seed=1, neb=60.0):
        rng = np.random.default_rng(seed)
        self.ra0, self.dec0 = ra, dec
        r = radius * np.sqrt(rng.uniform(0, 1, n))
        t = rng.uniform(0, 2 * np.pi, n)
        self.sra = ra + r * np.cos(t) / math.cos(math.radians(dec))
        self.sdec = dec + r * np.sin(t)
        self.amp = rng.uniform(150, 2500, n)
        self.sig = 5.0 / 3600.0                       # 5 arcsec star width
        self.neb = neb

    def stars(self, ra, dec):
        out = np.zeros(np.shape(ra), np.float32)
        for a, b, p in zip(self.sra, self.sdec, self.amp):
            dx = ((ra - a + 180) % 360 - 180) * math.cos(math.radians(b))
            dy = dec - b
            m = (np.abs(dx) < 8 * self.sig) & (np.abs(dy) < 8 * self.sig)
            if m.any():
                out[m] += p * np.exp(-(dx[m] ** 2 + dy[m] ** 2) / (2 * self.sig ** 2))
        return out

    def nebula(self, ra, dec):
        dx = ((ra - self.ra0 + 180) % 360 - 180) * math.cos(math.radians(self.dec0))
        dy = dec - self.dec0
        return (self.neb * np.exp(-(dx ** 2 / (2 * 0.12 ** 2) + dy ** 2 / (2 * 0.07 ** 2)))).astype(np.float32)


def shoot(sky, wcs, seed, bg, grad, noise=8.0, border=6):
    """One noisy frame (H, W, 3) of the sky through `wcs`, with its own background, gradient and empty border."""
    rng = np.random.default_rng(seed)
    H, W = wcs["h"], wcs["w"]
    col, row = np.meshgrid(np.arange(W, dtype=np.float64), np.arange(H, dtype=np.float64))
    ra, dec = A.pix_to_sky(wcs, col, row)
    s, nb = sky.stars(ra, dec), sky.nebula(ra, dec)
    tilt = (grad[0] * (col / W - 0.5) + grad[1] * (row / H - 0.5)).astype(np.float32)
    cube = np.zeros((H, W, 3), np.float32)
    for c, (mult, b) in enumerate(zip((1.0, 0.9, 0.75), bg)):
        cube[..., c] = (s + nb) * mult + b + tilt + rng.normal(0, noise, (H, W))
    cube[:border] = 0
    cube[-border:] = 0
    cube[:, :border] = 0
    cube[:, -border:] = 0
    return cube


def decode_png_rgba(png):
    assert png[:8] == b"\x89PNG\r\n\x1a\n"
    pos, idat, w, h = 8, b"", 0, 0
    while pos < len(png):
        n = struct.unpack(">I", png[pos:pos + 4])[0]
        t = png[pos + 4:pos + 8]
        d = png[pos + 8:pos + 8 + n]
        if t == b"IHDR":
            w, h = struct.unpack(">II", d[:8])
        elif t == b"IDAT":
            idat += d
        pos += 12 + n
    raw = zlib.decompress(idat)
    rows = np.frombuffer(raw, np.uint8).reshape(h, 1 + w * 4)
    assert (rows[:, 0] == 0).all()
    return rows[:, 1:].reshape(h, w, 4)


def test_roundtrip():
    """Atlas pixel -> frame pixel (inside sample_tile) must agree with frame pixel -> sky (pix_to_sky)."""
    for name, wcs in (("normal", A.make_wcs(83.8, -5.4, 33.0, 2.6, 640, 360)),
                      ("mirrored", {**A.make_wcs(83.8, -5.4, -70.0, 2.6, 640, 360),
                                    "cd": [[2.6 / 3600 * math.cos(1), 2.6 / 3600 * math.sin(1)],
                                           [2.6 / 3600 * math.sin(1), -2.6 / 3600 * math.cos(1)]]})):
        H, W = wcs["h"], wcs["w"]
        col, row = np.meshgrid(np.arange(W, dtype=np.float32), np.arange(H, dtype=np.float32))
        src = np.stack([col, row, np.zeros_like(col), np.ones_like(col)], axis=2)
        txs, tys, _ = A.Atlas._footprint(wcs)
        worst, n = 0.0, 0
        for txu in txs:
            for ty in tys:
                r = A.sample_tile(src, wcs, txu, ty)
                if r is None:
                    continue
                val, f = r
                sel = f > 0.99
                if not sel.any():
                    continue
                Y, X = np.nonzero(sel)
                ra, dec = A.atlas_to_sky(txu * A.TILE + X + 0.5, ty * A.TILE + Y + 0.5)
                ra0 = wcs["crval"][0]
                ra = ra0 + ((ra - ra0 + 180) % 360) - 180
                c2, r2 = val[Y, X, 0], val[Y, X, 1]
                bra, bdec = A.pix_to_sky(wcs, c2.astype(float), r2.astype(float))
                bra = ra0 + ((bra - ra0 + 180) % 360) - 180
                err = np.hypot((bra - ra) * np.cos(np.radians(dec)), bdec - dec) * 3600 / (A.SCALE_ARCSEC)
                worst, n = max(worst, float(err.max())), n + sel.sum()
        check(f"pixel <-> sky round trip, {name} frame", n > 50000 and worst < 0.05, f"{n} px checked, worst error {worst:.4f} px")


def run_field(label, ra, dec, pas, seed, root, flatten=1, neb=60.0, step_limit=2.0, drift_limit=8.0):
    """Shoot a 3 x 2 grid of overlapping frames, add them, and score the atlas against the truth."""
    sky = Sky(ra, dec, seed=seed, neb=neb)
    W, H, scale = 640, 360, 2.9                     # different scale from the atlas on purpose (forces resampling)
    step_x = 0.62 * W * scale / 3600 / math.cos(math.radians(dec))
    step_y = 0.62 * H * scale / 3600
    atlas = A.Atlas(root)
    rng = np.random.default_rng(seed + 10)
    wcss = []
    t0 = time.time()
    k = 0
    for iy in range(2):
        for ix in range(3):
            fra = ra + (ix - 1) * step_x
            fdec = dec + (iy - 0.5) * step_y
            pa = pas[k % len(pas)]
            wcs = A.make_wcs(fra, fdec, pa, scale, W, H)
            wcss.append(wcs)
            bg = (1000 + rng.uniform(-150, 150), 1100 + rng.uniform(-150, 150), 900 + rng.uniform(-150, 150))
            grad = rng.uniform(-30, 30, 2)
            cube = shoot(sky, wcs, seed * 100 + k, bg, grad)
            r = atlas.add_stack(cube, wcs, f"{label}-{k}", {"name": f"{label}-{k}", "frames": 50}, flatten=flatten)
            check(f"{label}: frame {k} added", r["ok"] and r["tiles"] >= 1, f"{r['tiles']} tiles, overlap {r['overlap_px']} px, nudge {np.round(r['nudge'], 2)}")
            k += 1
    print(f"      ({time.time() - t0:.1f} s to shoot and add {k} frames)")

    rms, step, drift = score_mosaic(atlas, sky)
    check(f"{label}: sky residual after blending is near the noise floor", rms < 6.0, f"rms {rms:.2f} ADU (single-frame noise is 8)")
    check(f"{label}: no seams between frames (64 px blocks)", step < step_limit, f"largest step between neighbouring blocks {step:.2f} ADU")
    check(f"{label}: background drift across the mosaic stays small", drift < drift_limit, f"spread of block means {drift:.2f} ADU")
    return atlas, sky


def score_mosaic(atlas, sky, B=64):
    """Stitch the atlas's tiles into one array, subtract the known truth, and measure what is left between stars:
    rms (noise floor), step (largest jump between neighbouring 64 px blocks = a seam) and drift (spread of the
    block means across the whole mosaic = slow background error)."""
    keys = list(atlas.tiles)
    cols = sorted({(a - A.NTX if a > A.NTX // 2 else a) for a, _ in keys})
    rows = sorted({b for _, b in keys})
    c0, r0 = cols[0], rows[0]
    nx, ny = cols[-1] - c0 + 1, rows[-1] - r0 + 1
    R = np.full((ny * A.TILE, nx * A.TILE), np.nan, np.float32)
    Y, X = np.mgrid[0:A.TILE, 0:A.TILE]
    for (a, b) in keys:
        m, w, c = atlas._read(a, b)
        au = a - A.NTX if a > A.NTX // 2 else a
        ra, dec = A.atlas_to_sky(a * A.TILE + X + 0.5, b * A.TILE + Y + 0.5)
        r = m.mean(axis=2) - sky.nebula(ra, dec)
        r[(sky.stars(ra, dec) >= 0.3) | (c < 1.0)] = np.nan
        oy, ox = (b - r0) * A.TILE, (au - c0) * A.TILE
        R[oy:oy + A.TILE, ox:ox + A.TILE] = r
    R = R - np.nanmedian(R)
    rms = float(np.sqrt(np.nanmean(R ** 2)))
    ny2, nx2 = ny * A.TILE // B, nx * A.TILE // B
    blk = R[:ny2 * B, :nx2 * B].reshape(ny2, B, nx2, B)
    with np.errstate(all="ignore"):
        M = np.nanmean(blk, axis=(1, 3))
        N = np.sum(~np.isnan(blk), axis=(1, 3))
    M[N < 0.2 * B * B] = np.nan
    steps = np.concatenate([np.abs(np.diff(M, axis=0)).ravel(), np.abs(np.diff(M, axis=1)).ravel()])
    steps = steps[~np.isnan(steps)]
    return rms, float(steps.max()), float(np.nanmax(M) - np.nanmin(M))


def test_render(atlas, label):
    some = sorted(atlas.tiles)[len(atlas.tiles) // 2]
    png = atlas.render_tile(A.ZOFF, some[0], some[1])
    img = decode_png_rgba(png)
    check(f"{label}: native tile renders as RGBA PNG with sky in it", img.shape == (512, 512, 4) and img[..., 3].max() > 0 and img[..., :3].max() > 60,
          f"alpha>0 on {int((img[..., 3] > 0).sum())} px, brightest {int(img[..., :3].max())}")
    e = decode_png_rgba(atlas.render_tile(A.ZOFF, 3, 3))
    check(f"{label}: an unshot tile is fully transparent", int(e[..., 3].max()) == 0)
    k = 3
    ov = decode_png_rgba(atlas.render_tile(A.ZOFF - k, some[0] >> k, some[1] >> k))
    check(f"{label}: overview tile (8x zoomed out) has data", int((ov[..., 3] > 0).sum()) > 100, f"{int((ov[..., 3] > 0).sum())} px")


def main():
    base = tempfile.mkdtemp(prefix="atlas_selftest_")
    try:
        print("== coordinate maths")
        test_roundtrip()
        print("== field near the celestial equator, frames rotated differently, empty sky between stars")
        atlas, _ = run_field("equator", 83.8, -5.4, [0, 31, -47, 112, 200, -88], 3, os.path.join(base, "a"), neb=0.0)
        test_render(atlas, "equator")
        n_stacks, n_tiles, rev = len(atlas.stacks), len(atlas.tiles), atlas.rev
        again = atlas.add_stack(np.ones((360, 640, 3), np.float32), A.make_wcs(83.8, -5.4, 0, 2.9, 640, 360), "equator-0")
        check("adding the same stack twice is skipped", again.get("skipped") is True and len(atlas.tiles) == n_tiles and atlas.rev == rev)
        re = A.Atlas(os.path.join(base, "a"))
        check("atlas reloads from disk", len(re.stacks) == n_stacks and len(re.tiles) == n_tiles and re.rev == rev)
        some = sorted(re.tiles)[0]
        check("reloaded atlas renders identical tiles", re.render_tile(A.ZOFF, *some) == atlas.render_tile(A.ZOFF, *some))
        print("== field straddling RA 0h (wrap-around)")
        atlas2, _ = run_field("wrap", 359.97, 20.0, [10, -25, 80], 5, os.path.join(base, "b"), neb=0.0)
        cols = sorted({tx for tx, _ in atlas2.tiles})
        check("wrap: tiles exist on both sides of RA 0h", cols[0] <= 2 and cols[-1] >= A.NTX - 3, f"tile columns {cols}")
        print("== field at high declination, with a big faint nebula (the hard case: background flattening eats part of it)")
        run_field("highdec", 150.0, 62.0, [0, 50, -50], 7, os.path.join(base, "c"), neb=30.0, step_limit=4.0, drift_limit=14.0)
    finally:
        shutil.rmtree(base, ignore_errors=True)
    print()
    if FAILS:
        print(f"{len(FAILS)} check(s) FAILED: " + "; ".join(FAILS))
        sys.exit(1)
    print("All checks passed.")


if __name__ == "__main__":
    main()
