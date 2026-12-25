"""Frame rating. Every light frame is measured when it is saved (star count, typical star size, background).
Ratings are relative to the other frames of that target on the same night, so they adapt to your sky:
few stars means clouds or dew, bigger stars mean bad focus or wobble. Nothing is deleted: rejecting a frame
moves it into the target's 'rejected' folder, and Restore moves it back."""
import json, os, shutil, threading
from datetime import datetime
import numpy as np

from focus import measure_hfr
from session_log import _night

_lock = threading.Lock()
settings = {"auto_reject": 0}  # 0 = off; 1 or 2 = move frames rated that or worse to 'rejected'


def _elongation(img, max_stars=60, box=7, sigma_thr=6.0):
    """How stretched the stars are: (median, 90th percentile) of major/minor axis ratio over the brightest stars.
    Round stars give ~1.05; wind or tracking trails push the median up, a bumped frame leaves some long streaks (p90 high)."""
    med = float(np.median(img))
    sig = float(np.median(np.abs(img - med)) * 1.4826) or 1.0
    ys, xs = np.nonzero(img > med + sigma_thr * sig)
    if len(ys) == 0:
        return None
    vals = img[ys, xs]
    if len(vals) > 4000:
        keep = np.argpartition(vals, -4000)[-4000:]
        ys, xs, vals = ys[keep], xs[keep], vals[keep]
    h, w = img.shape
    yy, xx = np.mgrid[-box:box + 1, -box:box + 1]
    picked, el = [], []
    for i in np.argsort(vals)[::-1]:
        y, x = int(ys[i]), int(xs[i])
        if y < box or x < box or y >= h - box or x >= w - box:
            continue
        if any(abs(y - py) <= 2 * box and abs(x - px) <= 2 * box for py, px in picked):
            continue
        picked.append((y, x))
        p = np.clip(img[y - box:y + box + 1, x - box:x + box + 1] - med, 0, None)
        f = float(p.sum())
        if f <= 0:
            continue
        cx, cy = float((p * xx).sum() / f), float((p * yy).sum() / f)
        mxx = float((p * (xx - cx) ** 2).sum() / f)
        myy = float((p * (yy - cy) ** 2).sum() / f)
        mxy = float((p * (xx - cx) * (yy - cy)).sum() / f)
        d = (((mxx - myy) / 2) ** 2 + mxy ** 2) ** 0.5
        l1, l2 = (mxx + myy) / 2 + d, (mxx + myy) / 2 - d
        if l2 > 0:
            el.append((l1 / l2) ** 0.5)
        if len(el) >= max_stars:
            break
    if len(el) < 3:
        return None
    return float(np.median(el)), float(np.percentile(el, 90))


def count_stars(img, sigma_thr=6.0, box=7, cap=1500):
    """How many stars the frame holds, without the 60-star ceiling of the size measurement. Thin cloud thins this number
    long before it kills the brightest stars. Stars closer than 2*box pixels count once."""
    img = np.asarray(img, dtype=np.float32)
    med = float(np.median(img))
    sig = float(np.median(np.abs(img - med)) * 1.4826) or 1.0
    ys, xs = np.nonzero(img > med + sigma_thr * sig)
    if len(ys) == 0:
        return 0
    vals = img[ys, xs]
    if len(vals) > 20000:
        keep = np.argpartition(vals, -20000)[-20000:]
        ys, xs, vals = ys[keep], xs[keep], vals[keep]
    order = np.argsort(vals)[::-1]
    h, w = img.shape
    py = np.empty(cap, np.int32)
    px = np.empty(cap, np.int32)
    n = 0
    for i in order:
        y, x = int(ys[i]), int(xs[i])
        if y < box or x < box or y >= h - box or x >= w - box:
            continue
        if n and ((np.abs(py[:n] - y) <= 2 * box) & (np.abs(px[:n] - x) <= 2 * box)).any():
            continue
        py[n], px[n] = y, x
        n += 1
        if n >= cap:
            break
    return n


def analyze(lum):
    """lum: half-resolution luminance array. Returns {stars, hfr, bg, elong, elong90}."""
    lum = np.asarray(lum, dtype=np.float32)
    m = measure_hfr(lum, max_stars=60, sigma_thr=6.0, sat_level=None)
    out = {"stars": (m["n"] if m else 0), "hfr": (round(m["hfr"], 3) if m else None), "bg": round(float(np.median(lum)), 1)}
    try:
        out["stars_all"] = count_stars(lum)
    except Exception:
        pass
    e = _elongation(lum)
    if e:
        out["elong"], out["elong90"] = round(e[0], 3), round(e[1], 3)
    return out


def update_record(target_dir, fname, fields):
    """Add or replace measurements on one frame's record (used to re-measure older frames)."""
    with _lock:
        recs = read_records(target_dir)
        for r in recs:
            if r["file"] == fname:
                r.update(fields)
        with open(_path(target_dir), "w", encoding="utf-8") as f:
            for r in recs:
                f.write(json.dumps(r) + "\n")


def _path(target_dir):
    """File with one JSON measurement record per light frame of a target."""
    return os.path.join(target_dir, "frames.jsonl")


def add_record(target_dir, rec):
    """Append one frame's measurements to the target's records file."""
    os.makedirs(target_dir, exist_ok=True)
    with _lock, open(_path(target_dir), "a", encoding="utf-8") as f:
        f.write(json.dumps(rec) + "\n")


def read_records(target_dir):
    """All saved measurement records of a target (bad lines are skipped)."""
    out = []
    try:
        for line in open(_path(target_dir), encoding="utf-8"):
            try:
                out.append(json.loads(line))
            except ValueError:
                pass
    except OSError:
        pass
    return out


def score(rec, base):
    """(rating 1-5, reason or None) against a baseline {stars, hfr} (medians of the other frames that night)."""
    if not base or not base.get("stars"):
        return None, None
    n_rec, n_base = rec["stars"], base["stars"]
    if rec.get("stars_all") is not None and base.get("stars_all"):   # uncapped counts: thin cloud shows up
        n_rec, n_base = rec["stars_all"], base["stars_all"]
    s = min(1.0, n_rec / n_base) if n_base else 1.0
    h = 1.0
    if rec.get("hfr") and base.get("hfr"):
        h = min(1.0, base["hfr"] / rec["hfr"])
    elif rec["stars"] < 3:
        h = 0.0
    q = s * (0.5 + 0.5 * h)  # star count matters most (clouds), softness second
    rating = 5 if q >= 0.85 else 4 if q >= 0.7 else 3 if q >= 0.5 else 2 if q >= 0.3 else 1
    trail = None
    el, e90 = rec.get("elong"), rec.get("elong90")
    if el is not None and e90 is not None:  # round stars measure ~1.05 / 1.15; trailed or bumped frames stand out
        if e90 >= 1.5 or el >= 1.15:
            rating, trail = min(rating, 2), f"trailed stars (elongation {el:.2f}, worst {e90:.2f})"
        elif e90 >= 1.3 or el >= 1.10:
            rating, trail = min(rating, 3), f"slightly trailed stars (elongation {el:.2f}, worst {e90:.2f})"
    reason = None
    if rating <= 3:
        bits = []
        if trail:
            bits.append(trail)
        if s < 0.8:
            bits.append(f"few stars ({n_rec} vs typical {int(n_base)})")
        if h < 0.85 and rec.get("hfr"):
            bits.append(f"soft stars (HFR {rec['hfr']:.2f} vs {base['hfr']:.2f})")
        reason = ", ".join(bits) or "below the night's typical quality"
    return rating, reason


def _baseline(recs):
    """What a typical frame of a night looks like: the 70th-percentile star count and the 30th-percentile star size (HFR). Needs at least 3 frames. Uses the full star count only when nearly all frames have it."""
    st = [r["stars"] for r in recs if r.get("stars") is not None]
    hf = [r["hfr"] for r in recs if r.get("hfr")]
    if len(st) < 3:
        return None
    sa = [r["stars_all"] for r in recs if r.get("stars_all") is not None]
    out = {"stars": float(np.percentile(st, 70)), "hfr": float(np.percentile(hf, 30)) if hf else None}
    if len(sa) >= 3 and len(sa) >= 0.8 * len(st):      # only when (nearly) every frame has the new count
        out["stars_all"] = float(np.percentile(sa, 70))
    return out


def frames_for(target_dir):
    """All measured frames of a target with rating, reason and rejected flag."""
    recs = read_records(target_dir)
    by_night = {}
    for r in recs:
        by_night.setdefault(_night(datetime.fromisoformat(r["t"])), []).append(r)
    bases = {n: _baseline(v) for n, v in by_night.items()}
    out = []
    for r in recs:
        rating, reason = score(r, bases[_night(datetime.fromisoformat(r["t"]))])
        rejected = os.path.exists(os.path.join(target_dir, "rejected", r["file"]))
        exists = rejected or os.path.exists(os.path.join(target_dir, "lights", r["file"]))
        if not exists:
            continue
        out.append({**r, "rating": rating, "reason": reason, "rejected": rejected})
    return out


def set_rejected(target_dir, fname, reject, reason=None):
    """Move a frame between the lights and rejected folders (reject=True rejects, False restores) and record or clear the reason. Returns False if the file is not where it should be."""
    src_dir, dst_dir = ("lights", "rejected") if reject else ("rejected", "lights")
    src, dst = os.path.join(target_dir, src_dir, fname), os.path.join(target_dir, dst_dir, fname)
    if not os.path.exists(src):
        return False
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    shutil.move(src, dst)
    if reason is not None or not reject:  # remember why (or forget it on restore)
        recs = read_records(target_dir)
        for r in recs:
            if r["file"] == fname:
                r["reject_reason"] = reason if reject else None
        with _lock, open(_path(target_dir), "w", encoding="utf-8") as f:
            for r in recs:
                f.write(json.dumps(r) + "\n")
    return True


def judge_new(target_dir, rec, auto_threshold):
    """Called right after a frame is measured: returns (rating, reason, should_reject)."""
    prior = [r for r in read_records(target_dir) if _night(datetime.fromisoformat(r["t"])) == _night(datetime.fromisoformat(rec["t"])) and r["file"] != rec["file"]]
    rating, reason = score(rec, _baseline(prior))
    return rating, reason, bool(auto_threshold and rating is not None and rating <= auto_threshold)


def alarm(target_dir, n=3, limit=2):
    """True when the last n frames are all rated <= limit (clouds, dew, bad focus): worth looking at the sky."""
    fr = frames_for(target_dir)
    fr.sort(key=lambda f: f["t"])
    last = fr[-n:]
    if len(last) < n or any(f["rating"] is None for f in last):
        return None
    if all(f["rating"] <= limit for f in last):
        return last[-1]["reason"] or "the last frames look poor"
    return None
