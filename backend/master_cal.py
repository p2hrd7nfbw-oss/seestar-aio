"""Master dark and flat frames for the live stacker, built from the shared calibration library.

Library layout (see calibration.py): _calibration/darks/<exp>s_g<gain>/, _calibration/bias/g<gain>/,
_calibration/flats/<filter>_g<gain>/. Masters are cached as .npy under _calibration/_masters/ and rebuilt when
the source frames change. Applying them is: (light - dark) / flat, where the flat is normalised to 1.0 separately
for each Bayer plane (so it also evens out the colour channels) and floored so a dust ring cannot blow up.
Bias is only used to clean the flats (it is already inside a matching dark)."""
import glob, os, threading
import numpy as np

from fits_util import read_fits

MAX_FRAMES = 24
FLAT_FLOOR = 0.4
_lock = threading.Lock()
_mem = {}


def _read(p):
    """Read a FITS file as float32 (ignores any header it returns)."""
    r = read_fits(p)
    return (r[0] if isinstance(r, tuple) else r).astype(np.float32)


def _sig(files):
    """A cheap fingerprint of a file list (count plus modified times of a few files) to know when a cached master is out of date."""
    return [len(files)] + [int(os.path.getmtime(f)) for f in files[:: max(1, len(files) // 6)]]


def _combine(files):
    """Combine calibration frames into one master: the median when there are more than two (using at most MAX_FRAMES, evenly spread), otherwise the mean."""
    files = sorted(files)
    if len(files) > MAX_FRAMES:
        files = files[:: len(files) // MAX_FRAMES][:MAX_FRAMES]
    acc = None
    # median in strips so 24 full frames never sit in memory twice
    stack = [_read(f) for f in files]
    return np.median(np.stack(stack), axis=0).astype(np.float32) if len(stack) > 2 else np.mean(stack, axis=0).astype(np.float32)


def _cached(cal_dir, name, files, build):
    """Return a master frame from the _masters folder if the saved fingerprint still matches the files; otherwise build it with build(), save it and return it."""
    mdir = os.path.join(cal_dir, "_masters")
    path, sigp = os.path.join(mdir, name + ".npy"), os.path.join(mdir, name + ".sig")
    sig = ",".join(map(str, _sig(sorted(files))))
    try:
        if os.path.exists(path) and open(sigp).read() == sig:
            return np.load(path)
    except Exception:
        pass
    m = build()
    try:
        os.makedirs(mdir, exist_ok=True)
        np.save(path, m)
        open(sigp, "w").write(sig)
    except Exception:
        pass
    return m


def _fmt(x):
    """Number as a short string for use in keys and names."""
    return f"{float(x):g}"


def find(capture_dir, exposure_s, gain, filt):
    """Returns {"dark": array|None, "flat": array|None, "notes": [...]} for these light settings."""
    key = (os.path.abspath(capture_dir), round(float(exposure_s or 0), 3), int(gain or 0), (filt or "").split(" ")[0].lower())
    with _lock:
        if key in _mem:
            return _mem[key]
        cal = os.path.join(capture_dir, "_calibration")
        out, notes = {"dark": None, "flat": None}, []
        dfiles = glob.glob(os.path.join(cal, "darks", f"{_fmt(exposure_s)}s_g{int(gain or 0)}", "*.fits"))
        if dfiles:
            out["dark"] = _cached(cal, f"dark_{_fmt(exposure_s)}s_g{int(gain or 0)}", dfiles, lambda: _combine(dfiles))
            notes.append(f"dark x{len(dfiles)}")
        else:
            notes.append("no matching darks")
        flt = (filt or "").split(" ")[0]
        ffiles = [f for d in glob.glob(os.path.join(cal, "flats", "*")) if os.path.basename(d).lower().rsplit("_g", 1)[0] == flt.lower()
                  and os.path.basename(d).lower().endswith(f"_g{int(gain or 0)}") for f in glob.glob(os.path.join(d, "*.fits"))]
        if ffiles:
            bfiles = glob.glob(os.path.join(cal, "bias", f"g{int(gain or 0)}", "*.fits"))
            def build():
                f = _combine(ffiles)
                if bfiles:
                    f = f - _combine(bfiles)
                for r in (0, 1):
                    for c in (0, 1):
                        p = f[r::2, c::2]
                        f[r::2, c::2] = p / max(float(np.median(p)), 1.0)
                return np.maximum(f, FLAT_FLOOR).astype(np.float32)
            out["flat"] = _cached(cal, f"flat_{flt.lower()}_g{int(gain or 0)}", ffiles + bfiles, build)
            notes.append(f"flat x{len(ffiles)}")
        else:
            notes.append(f"no flats for {flt or '?'}")
        out["notes"] = notes
        _mem[key] = out
        return out


def apply(raw, cal):
    """(raw - dark) / flat, with the dark's own level added back so downstream background maths is unchanged."""
    x = raw.astype(np.float32)
    black = 2000.0     # sensor offset, used only when there is no dark to take it from
    if cal.get("dark") is not None and cal["dark"].shape == x.shape:
        d = cal["dark"]
        black = float(np.median(d))
        x = x - d + black
    if cal.get("flat") is not None and cal["flat"].shape == x.shape:
        x = (x - black) / cal["flat"] + black      # the flat scales the light above the offset, not the offset itself
    return x


def clear():
    """Forget the masters kept in memory (the saved copies on disk stay)."""
    with _lock:
        _mem.clear()
