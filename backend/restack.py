"""Re-stack a target's saved light frames with the current stacker (darks, flats, banding fix, colour balance).

Use it when a stack was made with older code, or to stack a night again with different settings. It never touches the
live stack and never deletes anything: it writes a new stack file next to the old ones. Runs offline, one frame at a
time, so it can take a minute or two for a few dozen frames.
"""
import os
import time
from collections import Counter


import stacker
from fits_util import read_fits, read_header

INFO = {"bayeroffsetx": 1, "bayeroffsety": 0}   # the S50's sensor is GRBG


def _lights(capdir, target):
    """List a target's light frames as (path, header), skipping files whose header says they are not lights. Raises FileNotFoundError if the target has no lights folder."""
    d = os.path.join(capdir, target, "lights")
    if not os.path.isdir(d):
        raise FileNotFoundError(f"No lights folder for '{target}'")
    out = []
    for fn in sorted(os.listdir(d)):
        if not fn.lower().endswith(".fits"):
            continue
        p = os.path.join(d, fn)
        try:
            h = read_header(p)
        except Exception:
            continue
        if str(h.get("IMAGETYP", "Light")).lower() not in ("light", ""):
            continue
        out.append((p, h))
    return out


def plan(capdir, target, exposure_s=None):
    """Which frames would be used. Mixed exposures can't share one stack, so the most common exposure wins unless
    exposure_s is given. Returns {"files", "exposure_s", "gain", "filter", "skipped", "exposures"}."""
    lights = _lights(capdir, target)
    if not lights:
        raise RuntimeError("No light frames found")
    cnt = Counter(round(float(h.get("EXPTIME", 0) or 0), 3) for _, h in lights)
    exp = round(float(exposure_s), 3) if exposure_s else cnt.most_common(1)[0][0]
    use = [(p, h) for p, h in lights if round(float(h.get("EXPTIME", 0) or 0), 3) == exp]
    if not use:
        raise RuntimeError(f"No frames of {exp:g} s. Exposures on file: " + ", ".join(f"{k:g} s ×{v}" for k, v in cnt.items()))
    gains = Counter(int(h.get("GAIN", 0) or 0) for _, h in use)
    filt = Counter(str(h.get("FILTER") or "") for _, h in use).most_common(1)[0][0]
    gain = gains.most_common(1)[0][0]
    use = [(p, h) for p, h in use if int(h.get("GAIN", 0) or 0) == gain]
    return {"files": [p for p, _ in use], "exposure_s": exp, "gain": gain, "filter": filt,
            "skipped": len(lights) - len(use), "exposures": {f"{k:g}": v for k, v in cnt.items()},
            "object": next((h.get("OBJECT") for _, h in use if h.get("OBJECT")), None)}


def run(capdir, target, exposure_s=None, state=None, calibrate=True, reject=True):
    """Stack the frames and save. state (a dict) is updated as it goes: total, done, msg."""
    st_ = state if state is not None else {}
    p = plan(capdir, target, exposure_s)
    files = p["files"]
    st_.update(total=len(files), done=0, msg=f"stacking {len(files)} frames of {p['exposure_s']:g} s", error=None)
    s = stacker.LiveStacker()
    s.calibrate = bool(calibrate)
    s.reject = bool(reject)
    s.capture_dir = capdir
    # Save beside the lights that were stacked. The frames' OBJECT name can point at another folder: a second pointing
    # of "M31 P01" is kept in M31_P01_2, but its frames still say "M31 P01".
    obj = p["object"] or target
    s.target = obj if "".join(ch if ch.isalnum() or ch in "-_." else "_" for ch in obj) == target else target
    t0 = time.time()
    for i, f in enumerate(files, 1):
        try:
            raw, _ = read_fits(f)
            s._process(raw, dict(INFO), p["exposure_s"], p["gain"], p["filter"])
        except Exception as e:      # one bad frame must not stop the rest
            s.rejected += 1
            s.last = {"msg": f"{os.path.basename(f)} failed: {e}"}
        st_.update(done=i, msg=f"{i} of {len(files)} frames ({s.frames} stacked, {s.rejected} rejected)")
    if s.frames < 1:
        raise RuntimeError("No frames could be stacked. " + s.last.get("msg", ""))
    out = s.save(capdir)
    frames, rejected, total_s = s.frames, s.rejected, s.exposure_s
    s.reset("saved")    # its worker thread keeps the stacker alive, so free the ~75 MB of image data by hand
    res = {"fits": out["fits"], "png": out["png"], "stacked": frames, "rejected": rejected, "of": len(files),
           "exposure_s": p["exposure_s"], "total_s": round(total_s, 1), "calibration": s.cal_note,
           "seconds": round(time.time() - t0), "left_out": p["skipped"]}
    st_.update(msg=f"done: {frames} of {len(files)} frames", result=res)
    return res


# ---------------------------------------------------------------- every target that has no stack yet
def target_folders(capdir):
    """Names of the target folders that hold light frames (folders starting with "_" and the atlas are not targets)."""
    if not os.path.isdir(capdir):
        return []
    out = []
    for t in sorted(os.listdir(capdir)):
        d = os.path.join(capdir, t, "lights")
        if not t.startswith("_") and t != "atlas" and os.path.isdir(d) and any(f.lower().endswith(".fits") for f in os.listdir(d)):
            out.append(t)
    return out


def has_stack(capdir, target, exposure_s):
    """True if the target's stacks folder holds a stack made of frames of exposure_s. A stack file does not record the
    exposure of its frames, so it is worked out as total exposure / number of frames."""
    d = os.path.join(capdir, target, "stacks")
    if not os.path.isdir(d):
        return False
    for fn in os.listdir(d):
        if not (fn.startswith("stack_") and fn.lower().endswith(".fits")):
            continue
        h = read_header(os.path.join(d, fn))
        try:
            n, total = int(h["STACKCNT"]), float(h["TOTEXP"])
        except (KeyError, TypeError, ValueError):
            continue
        if n > 0 and abs(total / n - exposure_s) <= 0.002 + 0.05 / n:     # TOTEXP is rounded to 0.1 s
            return True
    return False


def run_missing(capdir, state, frame_state=None, calibrate=True, busy=None, on_done=None):
    """Go through every target folder and re-stack the ones with no stack of their main exposure. One failing target
    does not stop the rest. state (a dict) is updated as it goes; set state["stop"] to finish after the current target.
    busy() names the folder being captured into right now (left alone, its frames are still coming in), or None.
    on_done(target, result) is called after each new stack. Returns the summary, also left in state["result"]."""
    import planetary
    names = target_folders(capdir)
    res = {"targets": len(names), "stacked": [], "had_stack": 0, "solar": [], "busy": [], "failed": [], "not_checked": 0, "stopped": False}
    state.update(total=len(names), done=0)
    for i, t in enumerate(names):
        if state.get("stop"):
            res.update(stopped=True, not_checked=len(names) - i)
            break
        state.update(done=i, target=t, phase="checking")
        try:
            if busy and busy() == t:
                res["busy"].append(t)
            elif planetary.check(capdir, t)["ok"]:      # no stars to line up on; these have their own stacker
                res["solar"].append(t)
            elif has_stack(capdir, t, plan(capdir, t)["exposure_s"]):
                res["had_stack"] += 1
            else:
                state["phase"] = "stacking"
                r = run(capdir, t, state=frame_state, calibrate=calibrate)
                res["stacked"].append({"target": t, "stacked": r["stacked"], "of": r["of"], "exposure_s": r["exposure_s"]})
                if on_done:
                    on_done(t, r)
        except Exception as e:
            res["failed"].append({"target": t, "error": str(e)})
    state.update(done=len(names) - res["not_checked"], target=None, phase="", result=res)
    return res
