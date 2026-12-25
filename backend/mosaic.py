"""Mosaic planner: split a patch of sky into overlapping panels the Seestar can shoot one after another.

The telephoto frame is portrait on the sky: FOV_W across (east-west) and FOV_H tall (north-south), the same shape the
stacker saves (1080x1920). Panels are laid on a regular grid in true angle, then each panel's RA is stretched by
1/cos(dec) so panels at high declination still touch. Order is a serpentine up and down each RA column, so the scope
makes the fewest big moves. Pure geometry, no hardware.
"""
import math

FOV_W = 1.35   # degrees, east-west (stack width 1080 px)
FOV_H = 2.40   # degrees, north-south (stack height 1920 px)
MAX_PANELS = 60


def _count(size, fov, overlap):
    """Panels needed along one axis so fov + (n-1)*step >= size."""
    step = fov * (1.0 - overlap)
    if size <= fov:
        return 1
    return int(math.ceil((size - fov) / step - 1e-9)) + 1


def plan(ra, dec, width, height, overlap=0.2, fov_w=FOV_W, fov_h=FOV_H, name="Mosaic"):
    """width = east-west extent to cover, height = north-south extent, both in degrees on the sky.
    Returns {"panels": [...], "nx", "ny", "cover_w", "cover_h", "overlap"} with panels in shooting order."""
    ra, dec = float(ra), float(dec)
    width, height = float(width), float(height)
    overlap = min(0.6, max(0.05, float(overlap)))
    if not (-90 <= dec <= 90):
        raise ValueError("Dec must be between -90 and 90")
    if width <= 0 or height <= 0:
        raise ValueError("Width and height must be above zero")
    nx, ny = _count(width, fov_w, overlap), _count(height, fov_h, overlap)
    if nx * ny > MAX_PANELS:
        raise ValueError(f"That needs {nx * ny} panels (limit {MAX_PANELS}). Make the area smaller or the overlap smaller.")
    sx, sy = fov_w * (1 - overlap), fov_h * (1 - overlap)
    panels = []
    for ci in range(nx):                      # columns run west to east on the sky (RA falls to the west)
        xoff = (ci - (nx - 1) / 2.0) * sx     # degrees, positive = east
        rows = list(range(ny))
        if ci % 2:
            rows.reverse()                    # serpentine: next column goes back down
        for ri in rows:
            yoff = (ri - (ny - 1) / 2.0) * sy  # degrees, positive = north
            pdec = dec + yoff
            if pdec > 89.0 or pdec < -89.0:
                continue
            pra = (ra + xoff / max(0.05, math.cos(math.radians(pdec)))) % 360.0
            panels.append({"col": ci + 1, "row": ri + 1, "ra": round(pra, 5), "dec": round(pdec, 5)})
    for i, p in enumerate(panels, 1):
        p["n"] = i
        p["name"] = f"{name} P{i:02d}"
        p["w"], p["h"] = fov_w, fov_h
    return {"panels": panels, "nx": nx, "ny": ny, "overlap": overlap,
            "cover_w": round(fov_w + (nx - 1) * sx, 3), "cover_h": round(fov_h + (ny - 1) * sy, 3)}


def queue_entries(panels, exposure_s=10, gain=80, frames=30, filt="IR (UV/IR cut)"):
    """Panels as playlist entries (same shape as the app's queue)."""
    return [{"name": p["name"], "ra": p["ra"], "dec": p["dec"], "exposure_s": exposure_s, "gain": gain,
             "frames": frames, "filter": filt} for p in panels]


def auto_plan(ra, dec, panels=None, hours=None, exposure_s=10, frames=30, overhead_s=75, overlap=0.2,
              fov_w=FOV_W, fov_h=FOV_H, name="Auto Mosaic"):
    """Automatic mosaic: start with one panel at (ra, dec) and keep adding panels in rings outward (the 8 neighbours,
    then the next ring, and so on) so the picture grows evenly in every direction and every new panel touches one
    already shot. Give either `panels` (how many) or `hours` (a time budget); the number of panels is then however
    many fit, counting exposure, download time and about `overhead_s` seconds per panel for the slew and plate solve.
    Same output shape as plan(), plus ring numbers and timing."""
    ra, dec = float(ra), float(dec)
    if not (-90 <= dec <= 90):
        raise ValueError("Dec must be between -90 and 90")
    overlap = min(0.6, max(0.05, float(overlap)))
    exposure_s, frames = float(exposure_s), int(frames)
    per_panel_s = frames * exposure_s * 1.08 + float(overhead_s)
    if panels not in (None, "", 0):
        n = int(panels)
    elif hours not in (None, "", 0):
        n = int(float(hours) * 3600 // per_panel_s)
    else:
        raise ValueError("Give a number of panels or a number of hours")
    if n < 1:
        raise ValueError("That time budget is too short for even one panel. Use fewer or shorter frames, or more hours.")
    n = min(n, MAX_PANELS)
    sx, sy = fov_w * (1 - overlap), fov_h * (1 - overlap)
    cells, r = [(0, 0, 0)], 0
    while len(cells) < n + 40 and r < 12:     # a few spare cells in case some fall beyond the poles
        r += 1
        ring = [(i, j) for i in range(-r, r + 1) for j in range(-r, r + 1) if max(abs(i), abs(j)) == r]
        # walk the ring counter-clockwise from due east, so each panel sits next to the last one
        ring.sort(key=lambda c: math.atan2(c[1] * sy, c[0] * sx) % (2 * math.pi))
        cells += [(i, j, r) for i, j in ring]
    out = []
    for i, j, ring_no in cells:
        pdec = dec + j * sy
        if abs(pdec) > 89.0:
            continue
        pra = (ra + (i * sx) / max(0.05, math.cos(math.radians(pdec)))) % 360.0
        out.append({"col": i, "row": j, "ring": ring_no, "ra": round(pra, 5), "dec": round(pdec, 5)})
        if len(out) == n:
            break
    for k, pn in enumerate(out, 1):
        pn["n"] = k
        pn["name"] = f"{name} P{k:02d}"
        pn["w"], pn["h"] = fov_w, fov_h
    cols = [pn["col"] for pn in out]; rows = [pn["row"] for pn in out]
    nx, ny = max(cols) - min(cols) + 1, max(rows) - min(rows) + 1
    return {"panels": out, "nx": nx, "ny": ny, "overlap": overlap, "rings": max(pn["ring"] for pn in out),
            "cover_w": round(fov_w + (nx - 1) * sx, 3), "cover_h": round(fov_h + (ny - 1) * sy, 3),
            "per_panel_s": round(per_panel_s), "total_s": round(per_panel_s * len(out))}


def strip_plan(ra1, dec1, ra2, dec2, width=1, overlap=0.2, fov_w=FOV_W, fov_h=FOV_H, name="Strip"):
    """A line (or band) of panels from point 1 to point 2, following the straight line between them on the Atlas map
    (which is flat in RA and Dec). The panels stay square to the sky like every other mosaic. Neighbouring panels
    are spaced so they overlap by at least `overlap` in both directions in true sky angle, however the line is
    tilted or how far north it runs. width = how many panels across the band (1 is a single row, 2 or 3 a wider
    band centred on the line). Order: along the line, then back along the next lane."""
    ra1, dec1, ra2, dec2 = float(ra1), float(dec1), float(ra2), float(dec2)
    if not (-90 <= dec1 <= 90 and -90 <= dec2 <= 90):
        raise ValueError("Dec must be between -90 and 90")
    overlap = min(0.6, max(0.05, float(overlap)))
    width = max(1, min(5, int(width or 1)))
    sx, sy = fov_w * (1 - overlap), fov_h * (1 - overlap)
    dra = ((ra2 - ra1 + 180.0) % 360.0) - 180.0          # shortest way round in RA
    ddec = dec2 - dec1

    def pt(t):                                            # a point on the map line, t from 0 to 1
        """Point on the strip's map line at fraction t (0 = first end, 1 = last end), as (RA, Dec)."""
        return ra1 + dra * t, dec1 + ddec * t

    def gaps_ok(n):                                       # every neighbouring pair overlaps enough, in true angle
        """True if n panels along the line overlap their neighbours enough, measured in true sky angle."""
        for k in range(n - 1):
            (ra_a, de_a), (ra_b, de_b) = pt(k / (n - 1)), pt((k + 1) / (n - 1))
            dx = (ra_b - ra_a) * math.cos(math.radians((de_a + de_b) / 2))
            if abs(dx) > sx + 1e-9 or abs(de_b - de_a) > sy + 1e-9:
                return False
        return True

    mdec = (dec1 + dec2) / 2.0
    length = math.hypot(dra * math.cos(math.radians(mdec)), ddec)
    n_along = 1
    if length > 1e-9:
        n_along = 2
        while not gaps_ok(n_along) and n_along <= MAX_PANELS:
            n_along += 1
    if n_along * width > MAX_PANELS:
        raise ValueError(f"That needs {n_along * width} panels (limit {MAX_PANELS}). Pick points closer together or use a narrower strip.")
    ux, uy = ((dra * math.cos(math.radians(mdec))) / length, ddec / length) if length > 1e-9 else (0.0, 1.0)
    px, py = uy, -ux                                      # sideways, at right angles to the line (east, north)
    big = 1e9
    lane = min(sx / abs(px) if abs(px) > 1e-9 else big, sy / abs(py) if abs(py) > 1e-9 else big)
    panels = []
    for li in range(width):
        off = (li - (width - 1) / 2.0) * lane
        idx = list(range(n_along))
        if li % 2:
            idx.reverse()
        for k in idx:
            lra, ldec = pt(k / (n_along - 1) if n_along > 1 else 0.0)
            pdec = ldec + py * off
            if abs(pdec) > 89.0:
                continue
            pra = (lra + px * off / max(0.05, math.cos(math.radians(pdec)))) % 360.0
            panels.append({"col": k + 1, "row": li + 1, "ra": round(pra, 5), "dec": round(pdec, 5)})
    for i, p in enumerate(panels, 1):
        p["n"] = i
        p["name"] = f"{name} P{i:02d}"
        p["w"], p["h"] = fov_w, fov_h
    mra = (ra1 + dra / 2.0) % 360.0
    return {"panels": panels, "nx": n_along, "ny": width, "overlap": overlap, "length_deg": round(length, 2),
            "mid": {"ra": round(mra, 5), "dec": round(mdec, 5)}}
