"""Star-based focus measurement and the autofocus sweep.

Measures the median half-flux radius (HFR, in pixels) of the brightest unsaturated stars at each
focuser position, then fits a parabola around the lowest point to find best focus.
Lower HFR = sharper stars.

For daytime / wide-camera focusing: measure_contrast() computes a Laplacian sharpness score on
a greyscale frame. Higher = sharper. The DaytimeFocus class sweeps the focuser and finds the
peak contrast, identical to the star-based sweep but maximising instead of minimising."""
import threading, time
import numpy as np


def measure_hfr(img, max_stars=40, sigma_thr=8.0, box=7, sat_level=None):
    """Return {'hfr': median HFR, 'n': stars used} or None if too few stars."""
    img = np.asarray(img, dtype=np.float32)
    med = float(np.median(img))
    sig = float(np.median(np.abs(img - med)) * 1.4826) or 1.0
    ys, xs = np.nonzero(img > med + sigma_thr * sig)
    if len(ys) == 0:
        return None
    vals = img[ys, xs]
    if len(vals) > 4000:  # keep only the brightest pixels
        keep = np.argpartition(vals, -4000)[-4000:]
        ys, xs, vals = ys[keep], xs[keep], vals[keep]
    order = np.argsort(vals)[::-1]
    h, w = img.shape
    picked, hfrs = [], []
    for i in order:
        y, x = int(ys[i]), int(xs[i])
        if y < box or x < box or y >= h - box or x >= w - box:
            continue
        if any(abs(y - py) <= 2 * box and abs(x - px) <= 2 * box for py, px in picked):
            continue
        picked.append((y, x))
        patch = img[y - box:y + box + 1, x - box:x + box + 1] - med
        if sat_level is not None and img[y, x] >= sat_level:
            continue  # saturated stars hide defocus
        patch = np.clip(patch, 0, None)
        flux = float(patch.sum())
        if flux <= 0:
            continue
        yy, xx = np.mgrid[-box:box + 1, -box:box + 1]
        hfrs.append(float((patch * np.hypot(yy, xx)).sum() / flux))
        if len(hfrs) >= max_stars:
            break
    if len(hfrs) < 3:
        return None
    return {"hfr": float(np.median(hfrs)), "n": len(hfrs)}


def fit_best(positions, values):
    """Vertex of a parabola fitted around the lowest HFR; falls back to the best measured point."""
    pts = [(p, v) for p, v in zip(positions, values) if v is not None]
    if not pts:
        return None
    pts.sort()
    ps, vs = np.array([p for p, _ in pts], float), np.array([v for _, v in pts], float)
    i = int(np.argmin(vs))
    lo, hi = max(0, i - 2), min(len(ps), i + 3)
    if hi - lo >= 3:
        a, b, _ = np.polyfit(ps[lo:hi], vs[lo:hi], 2)
        if a > 0:
            v = -b / (2 * a)
            return float(min(max(v, ps[lo]), ps[hi - 1]))
    return float(ps[i])


class Autofocus:
    """Runs in a background thread. `scope` must provide focus_status(), focus_move(pos), focus_grab(exposure_s)."""

    def __init__(self, scope, sat_level=None):
        self.scope, self.sat_level = scope, sat_level
        self.state = {"running": False, "phase": "", "results": [], "best": None, "final_hfr": None,
                      "start_position": None, "error": None, "index": 0, "total": 0}
        self._stop = threading.Event()
        self.on_done = None  # optional callback(state) when a run ends

    def start(self, step, count, exposure_s, wide=False):
        """Begin a sweep in a background thread. With wide=True a coarse search over a much larger stretch of the
        focuser runs first, then the normal fine sweep is done around the sharpest coarse point."""
        if self.state["running"]:
            raise RuntimeError("Autofocus already running")
        self._stop.clear()
        self.state.update(running=True, phase="starting", results=[], best=None, final_hfr=None, error=None, index=0)
        threading.Thread(target=self._run, args=(int(step), int(count), float(exposure_s), bool(wide)), daemon=True).start()

    def stop(self):
        self._stop.set()

    def _measure(self, exposure_s):
        return measure_hfr(self.scope.focus_grab(exposure_s), sat_level=self.sat_level)

    def _run(self, step, count, exposure_s, wide=False):
        """The sweep itself (thread body). Optional coarse pass, then a fine pass that re-centres up to 3 times
        if the sharpest point lands on the edge, then a parabola fit and a move to the best position."""
        sc, st = self.scope, self.state
        start = None
        try:
            fs = sc.focus_status()
            start = fs["position"]
            st["start_position"] = start
            center = start
            if wide:  # coarse pass: about 13 points over +-(25% of the focuser range or 4x the fine sweep, whichever is larger)
                span = max(count * step * 4, int(fs["max"] * 0.25))
                cstep = max(step * 3, span // 6)
                cpos = [p for p in range(start - span, start + span + 1, cstep) if 0 <= p <= fs["max"]]
                st["total"] = len(cpos)
                for i, p in enumerate(cpos):
                    if self._stop.is_set():
                        break
                    st.update(phase=f"wide search: measuring at {p}", index=i + 1)
                    sc.focus_move(p)
                    time.sleep(0.4)
                    m = self._measure(exposure_s)
                    st["results"].append({"position": p, "hfr": m["hfr"] if m else None, "stars": m["n"] if m else 0, "coarse": True})
                coarse = [r for r in st["results"] if r["hfr"] is not None]
                if coarse and not self._stop.is_set():
                    center = min(coarse, key=lambda r: r["hfr"])["position"]
                elif not self._stop.is_set():
                    raise RuntimeError("The wide search found no stars at any position. Point at a star-rich field and try a longer exposure. Focus returned to the start.")
            for rnd in range(1, 7 if wide else 4):  # if the sharpest point is at the sweep edge, re-center there and sweep again
                done = {r["position"] for r in st["results"]}
                positions = [p for p in (center + k * step for k in range(-count, count + 1))
                             if 0 <= p <= fs["max"] and p not in done]
                if rnd == 1 and len(positions) < 5:
                    raise RuntimeError("Sweep range is too small or falls outside the focuser's limits")
                st["total"] = len(positions)
                for i, p in enumerate(positions):  # low to high, one direction
                    if self._stop.is_set():
                        break
                    st.update(phase=f"round {rnd}: measuring at {p}", index=i + 1)
                    sc.focus_move(p)
                    time.sleep(0.4)  # let the optics settle
                    m = self._measure(exposure_s)
                    st["results"].append({"position": p, "hfr": m["hfr"] if m else None, "stars": m["n"] if m else 0})
                if self._stop.is_set():
                    break
                fine = [r for r in st["results"] if not r.get("coarse")]  # the edge test only looks at the fine sweep
                valid = [r for r in fine if r["hfr"] is not None]
                if not valid:
                    break
                lowest = min(valid, key=lambda r: r["hfr"])["position"]
                all_pos = [r["position"] for r in fine]
                at_edge = lowest in (min(all_pos), max(all_pos))
                can_extend = (lowest == min(all_pos) and lowest - step >= 0) or (lowest == max(all_pos) and lowest + step <= fs["max"])
                if not (at_edge and can_extend):
                    break
                center = lowest
            st["results"].sort(key=lambda r: r["position"])
            if self._stop.is_set():
                st["phase"] = "stopped, returning to start"
                sc.focus_move(start)
                return
            fit_set = [r for r in st["results"] if not r.get("coarse")]  # fit on the evenly spaced fine points only
            if sum(r["hfr"] is not None for r in fit_set) < 3:
                fit_set = st["results"]
            best = fit_best([r["position"] for r in fit_set], [r["hfr"] for r in fit_set])
            if best is None:
                sc.focus_move(start)
                raise RuntimeError("No stars detected at any position. Point at a star-rich field and try a longer exposure. Focus returned to the start.")
            best = int(round(best))
            st.update(phase=f"moving to best focus {best}", best=best)
            sc.focus_move(best)
            time.sleep(0.4)
            m = self._measure(exposure_s)
            st["final_hfr"] = m["hfr"] if m else None
            st["phase"] = "done"
        except Exception as e:
            st["error"] = str(e)
            st["phase"] = "failed"
            try:
                if start is not None:
                    sc.focus_move(start)
            except Exception:
                pass
        finally:
            st["running"] = False
            if self.on_done:
                try:
                    self.on_done(dict(st))
                except Exception:
                    pass


# ---------------------------------------------------------------------------
# Daytime / contrast-based focusing (no stars needed)
# ---------------------------------------------------------------------------

def measure_contrast(img):
    """Laplacian variance: higher = sharper edges. Returns a float."""
    img = np.asarray(img, dtype=np.float32)
    # Laplacian kernel [0,1,0],[1,-4,1],[0,1,0]
    lap = (np.roll(img, -1, 0) + np.roll(img, 1, 0) +
           np.roll(img, -1, 1) + np.roll(img, 1, 1) - 4 * img)
    return float(np.var(lap))


class DaytimeFocus:
    """Contrast-based autofocus for the wide camera in daylight.
    Sweeps the focuser, shoots a very short exposure at each step,
    measures sharpness via Laplacian variance, fits a parabola, moves to peak."""

    # Exposure for daytime frames: very short to avoid saturation
    DAYTIME_EXPOSURE_S = 0.001  # 1 ms; camera exposuremin is 30 µs so this is safe

    def __init__(self, scope):
        self.scope = scope
        self.state = {
            "running": False, "phase": "", "results": [], "best": None,
            "error": None, "index": 0, "total": 0, "start_position": None,
        }
        self._stop = threading.Event()
        self.on_done = None

    def start(self, step, count, exposure_s=None):
        if self.state["running"]:
            raise RuntimeError("Daytime focus already running")
        self._stop.clear()
        exp = float(exposure_s) if exposure_s else self.DAYTIME_EXPOSURE_S
        # clamp to camera limits
        try:
            lo, hi = self.scope.exposure_limits()
            exp = float(min(max(exp, lo), hi))
        except Exception:
            pass
        self.state.update(running=True, phase="starting", results=[], best=None,
                          error=None, index=0)
        threading.Thread(target=self._run, args=(int(step), int(count), exp), daemon=True).start()

    def stop(self):
        self._stop.set()

    def _grab_contrast(self, exposure_s):
        arr = self.scope.focus_grab(exposure_s)
        return measure_contrast(arr)

    def _run(self, step, count, exposure_s):
        sc, st = self.scope, self.state
        start = None
        try:
            fs = sc.focus_status()
            start = fs["position"]
            st["start_position"] = start
            center = start
            for rnd in range(1, 4):
                done = {r["position"] for r in st["results"]}
                positions = [p for p in (center + k * step for k in range(-count, count + 1))
                             if 0 <= p <= fs["max"] and p not in done]
                if rnd == 1 and len(positions) < 3:
                    raise RuntimeError("Sweep range too small or outside focuser limits")
                st["total"] = len(positions)
                for i, p in enumerate(positions):
                    if self._stop.is_set():
                        break
                    st.update(phase=f"round {rnd}: measuring at {p}", index=i + 1)
                    sc.focus_move(p)
                    time.sleep(0.3)
                    contrast = self._grab_contrast(exposure_s)
                    st["results"].append({"position": p, "contrast": round(contrast, 1)})
                if self._stop.is_set():
                    break
                valid = [r for r in st["results"] if r["contrast"] is not None]
                if not valid:
                    break
                # Find peak (maximum contrast = sharpest)
                best_r = max(valid, key=lambda r: r["contrast"])
                highest = best_r["position"]
                all_pos = [r["position"] for r in st["results"]]
                at_edge = highest in (min(all_pos), max(all_pos))
                can_extend = ((highest == min(all_pos) and highest - step >= 0) or
                              (highest == max(all_pos) and highest + step <= fs["max"]))
                if not (at_edge and can_extend):
                    break
                center = highest
            st["results"].sort(key=lambda r: r["position"])
            if self._stop.is_set():
                st["phase"] = "stopped, returning to start"
                sc.focus_move(start)
                return
            # Fit a parabola to find the peak (negate contrast so fit_best finds the minimum)
            positions_l = [r["position"] for r in st["results"]]
            contrasts_l = [r["contrast"] for r in st["results"]]
            # negate: fit_best finds vertex of minimum
            neg = [-c for c in contrasts_l]
            best = fit_best(positions_l, neg)
            if best is None:
                sc.focus_move(start)
                raise RuntimeError("No contrast gradient found. Point at a distant scene and retry.")
            best = int(round(best))
            st.update(phase=f"moving to best focus {best}", best=best)
            sc.focus_move(best)
            time.sleep(0.3)
            final_contrast = self._grab_contrast(exposure_s)
            st["final_contrast"] = round(final_contrast, 1)
            st["phase"] = "done"
        except Exception as e:
            st["error"] = str(e)
            st["phase"] = "failed"
            try:
                if start is not None:
                    sc.focus_move(start)
            except Exception:
                pass
        finally:
            st["running"] = False
            if self.on_done:
                try:
                    self.on_done(dict(st))
                except Exception:
                    pass
