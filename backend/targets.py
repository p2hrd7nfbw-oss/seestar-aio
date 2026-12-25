"""Target list built from catalog.py. Adds tonight's altitude and a simple score."""
from datetime import datetime, timezone, timedelta
from ephemeris import altaz
from horizon import horizon_alt
import catalog

# (id, name, ra, dec) tuples, used for naming whatever the telescope is already pointing at.
DSO = [(o["id"], o["name"], o["ra"], o["dec"]) for o in catalog.DSO_OBJECTS]


def targets(lat, lon, horizon_min=20.0, dt=None, max_mag=11.0, min_size=0.0, favorites=(), limit=None, horizon=None, types=None):
    """Catalog objects passing the brightness/size filters, with current altitude, altitude in 2 h and a
    'tonight' score (altitude, plus a brightness bonus). Favorites that pass the horizon sort first."""
    dt = dt or datetime.now(timezone.utc)
    later = dt + timedelta(hours=2)
    fav = set(favorites)
    out = []
    for o in catalog.DSO_OBJECTS:
        is_fav = o["id"] in fav
        if not is_fav and (o["mag"] > max_mag or o["size"] < min_size):
            continue
        if not is_fav and types is not None and o["dtype"] not in types:
            continue
        alt, az = altaz(o["ra"], o["dec"], lat, lon, dt)
        alt2, _ = altaz(o["ra"], o["dec"], lat, lon, later)
        blocked = alt < max(horizon_min, horizon_alt(horizon, az))  # your traced horizon counts too
        score = -1.0 if blocked else round(alt + 0.5 * min(alt2, 90) / 2 + (11 - o["mag"]) * 1.5, 1)
        out.append({**o, "type": "dso", "alt": round(alt, 1), "az": round(az, 1), "alt_in_2h": round(alt2, 1),
                    "visible": not blocked, "score": score, "favorite": is_fav})
    out.sort(key=lambda t: (not t["favorite"] or not t["visible"], -t["score"]))
    return out[:limit] if limit else out
