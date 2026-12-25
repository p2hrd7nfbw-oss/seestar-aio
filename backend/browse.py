"""Library browser: lists every FITS and PNG under the capture folder (lights, rejected, stacks, calibration frames)
and renders previews of them. Read-only: nothing here changes or moves a file."""
import hashlib, os
from datetime import datetime, timedelta, timezone

import numpy as np

from fits_util import read_fits, read_header
from pngutil import debayer_preview, png_rgb

SKIP = {"_logs", "_thumbs", "_masters", "atlas"}
LABELS = {"lights": "lights", "rejected": "rejected lights", "darks": "darks", "stacks": "stacks"}
MAX_ITEMS = 600


def _safe_rel(capdir, rel):
    """Absolute path for rel (forward slashes) if it stays inside capdir, else None."""
    p = os.path.abspath(os.path.join(capdir, *[x for x in rel.replace("\\", "/").split("/") if x]))
    root = os.path.abspath(capdir)
    return p if (p == root or p.startswith(root + os.sep)) else None


def _is_img(n):
    """True for file names the library shows (FITS and PNG)."""
    return n.lower().endswith((".fits", ".fit", ".png"))


def groups(capdir):
    """Every folder that holds images: [{id, label, count}] with targets first, then the calibration library."""
    out = []
    if not os.path.isdir(capdir):
        return out
    for t in sorted(os.listdir(capdir)):
        td = os.path.join(capdir, t)
        if not os.path.isdir(td) or t in SKIP:
            continue
        if t == "_calibration":
            for kind in sorted(os.listdir(td)):
                kd = os.path.join(td, kind)
                if not os.path.isdir(kd) or kind in SKIP:
                    continue
                for sub in sorted(os.listdir(kd)):
                    sd = os.path.join(kd, sub)
                    n = sum(1 for f in os.listdir(sd) if _is_img(f)) if os.path.isdir(sd) else 0
                    if n:
                        out.append({"id": f"_calibration/{kind}/{sub}", "label": f"Calibration {kind}: {sub}", "count": n, "cal": True})
            continue
        if t.startswith("_"):
            continue
        for sub in sorted(os.listdir(td)):
            sd = os.path.join(td, sub)
            n = sum(1 for f in os.listdir(sd) if _is_img(f)) if os.path.isdir(sd) else 0
            if n:
                out.append({"id": f"{t}/{sub}", "label": f"{t.replace('_', ' ')}: {LABELS.get(sub, sub)}", "count": n, "cal": False})
    return out


def _night(dt_utc):
    """Observing night of a UTC time as a local date: the day is cut at local noon, so a session that runs past midnight stays one night."""
    return (dt_utc.astimezone() - timedelta(hours=12)).date().isoformat()


def _when(h, st):
    """When a frame was taken: its DATE-OBS header (UTC), or the file's modified time if the header is missing or malformed."""
    try:
        return datetime.strptime(str(h.get("DATE-OBS"))[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc)
    except ValueError:
        return datetime.fromtimestamp(st.st_mtime, tz=timezone.utc)


def _ratings(tdir):
    """Quality records of one target keyed by file name ({} if there are none or the rating module fails)."""
    try:
        import quality
        return {r["file"]: r for r in quality.read_records(tdir)}
    except Exception:
        return {}


def _items_in(capdir, gid, rate_cache):
    """List the images in one library group (e.g. 'Orion40_P05/lights'), with size, time and, for light frames, the quality rating. rate_cache holds each target's ratings so they are read once per listing."""
    gdir = _safe_rel(capdir, gid)
    if not gdir or not os.path.isdir(gdir):
        return []
    parts = gid.split("/")
    rated = parts[0] != "_calibration" and parts[-1] in ("lights", "rejected")
    if rated and parts[0] not in rate_cache:
        rate_cache[parts[0]] = _ratings(os.path.join(capdir, parts[0]))
    out = []
    for fn in sorted(os.listdir(gdir)):
        if not _is_img(fn):
            continue
        p = os.path.join(gdir, fn)
        try:
            st = os.stat(p)
        except OSError:
            continue
        h = read_header(p) if fn.lower().endswith((".fits", ".fit")) else {}
        when = _when(h, st)
        it = {"group": gid, "name": fn, "path": f"{gid}/{fn}", "kb": round(st.st_size / 1024), "t": when.isoformat(timespec="seconds"),
              "local": when.astimezone().strftime("%Y-%m-%d %H:%M:%S"), "night": _night(when), "png": fn.lower().endswith(".png")}
        for k_out, k in (("exp", "EXPTIME"), ("gain", "GAIN"), ("filter", "FILTER"), ("temp", "CCD-TEMP"), ("kind", "IMAGETYP"),
                         ("frames", "STACKCNT"), ("total_s", "TOTEXP"), ("calibration", "CALIBRAT"), ("ra", "RA"), ("dec", "DEC")):
            if h.get(k) not in (None, ""):
                it[k_out] = h[k]
        if rated:
            r = rate_cache.get(parts[0], {}).get(fn)
            if r:
                it.update(rating=r.get("rating"), stars=r.get("stars"), hfr=r.get("hfr"))
        out.append(it)
    return out


def list_items(capdir, gid=None, night=None):
    """Items of one group, or of every group when gid is empty/'*'. Newest first. Returns (items, truncated, nights)."""
    cache, items = {}, []
    for g in ([{"id": gid}] if gid and gid != "*" else groups(capdir)):
        items += _items_in(capdir, g["id"], cache)
    nights = sorted({i["night"] for i in items}, reverse=True)
    if night:
        items = [i for i in items if i["night"] == night]
    items.sort(key=lambda i: i["t"], reverse=True)
    return items[:MAX_ITEMS], len(items) > MAX_ITEMS, nights


def _render(path, full):
    """PNG bytes for a file. Raw frames are shown the same way as the live preview (sky level zeroed, stars colour
    balanced, auto-stretched); stacks are rendered like the Stack view. Calibration frames get the same treatment, so
    a dark shows its noise and hot pixels and a flat its vignette."""
    if path.lower().endswith(".png"):
        with open(path, "rb") as f:
            return f.read()
    hdr = read_header(path)
    if int(hdr.get("NAXIS", 2)) == 3:
        from atlas import read_fits_cube
        import stacker
        cube, _h = read_fits_cube(path)
        return png_rgb(stacker.render_rgb(cube, 1 if full else 2, {}))
    raw, _h = read_fits(path)
    bay = (1, 0) if str(hdr.get("BAYERPAT") or "GRBG").upper() == "GRBG" else (0, 0)
    if str(hdr.get("IMAGETYP") or "").lower() in ("dark", "bias"):
        # darks and bias have no stars: show them as a plain stretch around their own level so defects stand out
        h, w = (raw.shape[0] // 2) * 2, (raw.shape[1] // 2) * 2
        x = raw[:h, :w].astype(np.float32)
        s = 1 if full else 4
        x = x[: h // s * s, : w // s * s].reshape(h // s, s, w // s, s).mean(axis=(1, 3))
        m, sd = float(np.median(x)), float(np.median(np.abs(x - np.median(x))) * 1.4826) or 1.0
        g = np.clip((x - (m - 3 * sd)) / (12 * sd), 0, 1)
        return png_rgb(np.repeat((g * 255).astype(np.uint8)[..., None], 3, axis=2))
    return png_rgb(debayer_preview(raw, bay[0], bay[1], shrink=1 if full else 4))


def _thumb_path(capdir, rel, st, full):
    """Where the cached preview of a file is kept. The name covers its path, size and modified time."""
    key = hashlib.sha1(f"{rel}|{st.st_mtime_ns}|{st.st_size}|{int(full)}|v1".encode()).hexdigest()[:20]
    return os.path.join(capdir, "_thumbs", key + ".png")


def thumb_paths(capdir, target):
    """Cached previews that exist for a target's files."""
    out = []
    root = os.path.join(capdir, target)
    for d, _dirs, files in os.walk(root):
        for f in filter(_is_img, files):
            p = os.path.join(d, f)
            rel = os.path.relpath(p, capdir).replace(os.sep, "/")
            out += [c for c in (_thumb_path(capdir, rel, os.stat(p), full) for full in (False, True)) if os.path.exists(c)]
    return out


def preview(capdir, rel, full=False):
    """Make (or fetch from the _thumbs cache) a PNG preview of a FITS/PNG file inside the capture folder. full=True gives the full-size picture. The cache key includes the file's size and modified time, so edited files are re-rendered. Raises FileNotFoundError for paths outside the folder."""
    p = _safe_rel(capdir, rel)
    if not p or not os.path.isfile(p) or not _is_img(p):
        raise FileNotFoundError(rel)
    if p.lower().endswith(".png") and not full:
        return _render(p, False)
    cp = _thumb_path(capdir, rel, os.stat(p), full)
    cdir = os.path.dirname(cp)
    try:
        with open(cp, "rb") as f:
            return f.read()
    except OSError:
        pass
    png = _render(p, full)
    try:
        os.makedirs(cdir, exist_ok=True)
        with open(cp, "wb") as f:
            f.write(png)
    except OSError:
        pass
    return png
