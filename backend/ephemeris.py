"""Sky math. Uses Skyfield when installed (all planets, accurate); otherwise a
low-precision built-in Sun/Moon fallback so the app still runs."""
import math
from datetime import datetime, timezone

try:
    from skyfield.api import Loader
    import os
    _loader = Loader(os.path.join(os.path.dirname(__file__), "data"))
    _ts = _loader.timescale()
    _eph = _loader("de421.bsp")  # downloads once (~17 MB)
    HAVE_SKYFIELD = True
except Exception:  # not installed, or offline on first run
    HAVE_SKYFIELD = False

BODIES = ["sun", "moon", "mercury", "venus", "mars", "jupiter", "saturn", "uranus", "neptune"]
_SF_NAMES = {"sun": "sun", "moon": "moon", "mercury": "mercury barycenter",
             "venus": "venus barycenter", "mars": "mars barycenter",
             "jupiter": "jupiter barycenter", "saturn": "saturn barycenter",
             "uranus": "uranus barycenter", "neptune": "neptune barycenter"}


def julian_date(dt):
    """Julian date of a datetime (any timezone)."""
    dt = dt.astimezone(timezone.utc)
    y, m = dt.year, dt.month
    d = dt.day + (dt.hour + (dt.minute + dt.second / 60) / 60) / 24
    if m <= 2:
        y -= 1
        m += 12
    a = y // 100
    b = 2 - a + a // 4
    return int(365.25 * (y + 4716)) + int(30.6001 * (m + 1)) + d + b - 1524.5


def altaz(ra_deg, dec_deg, lat, lon, dt):
    """Geometric alt/az in degrees (no refraction). lon east-positive."""
    jd = julian_date(dt)
    gmst = (280.46061837 + 360.98564736629 * (jd - 2451545.0)) % 360
    ha = math.radians((gmst + lon - ra_deg) % 360)
    dec, la = math.radians(dec_deg), math.radians(lat)
    sin_alt = math.sin(dec) * math.sin(la) + math.cos(dec) * math.cos(la) * math.cos(ha)
    alt = math.asin(max(-1, min(1, sin_alt)))
    az = math.atan2(-math.sin(ha) * math.cos(dec),
                    math.sin(dec) * math.cos(la) - math.cos(dec) * math.sin(la) * math.cos(ha))
    return math.degrees(alt), math.degrees(az) % 360


def _sun_fallback(jd):
    """Low-accuracy Sun position (RA, Dec in degrees) from a Julian date. Used only when the Skyfield ephemeris file is unavailable."""
    n = jd - 2451545.0
    L = math.radians((280.460 + 0.9856474 * n) % 360)
    g = math.radians((357.528 + 0.9856003 * n) % 360)
    lam = L + math.radians(1.915) * math.sin(g) + math.radians(0.020) * math.sin(2 * g)
    eps = math.radians(23.439 - 0.0000004 * n)
    ra = math.degrees(math.atan2(math.cos(eps) * math.sin(lam), math.cos(lam))) % 360
    dec = math.degrees(math.asin(math.sin(eps) * math.sin(lam)))
    return ra, dec


def _moon_fallback(jd):
    """Astronomical Almanac low-precision Moon (about 0.3 deg, geocentric)."""
    T = (jd - 2451545.0) / 36525.0
    s = lambda a: math.sin(math.radians(a))
    lam = (218.32 + 481267.881 * T + 6.29 * s(135.0 + 477198.87 * T) - 1.27 * s(259.3 - 413335.36 * T)
           + 0.66 * s(235.7 + 890534.22 * T) + 0.21 * s(269.9 + 954397.74 * T)
           - 0.19 * s(357.5 + 35999.05 * T) - 0.11 * s(186.5 + 966404.03 * T))
    bet = (5.13 * s(93.3 + 483202.02 * T) + 0.28 * s(228.2 + 960400.89 * T)
           - 0.28 * s(318.3 + 6003.15 * T) - 0.17 * s(217.6 - 407332.21 * T))
    lr, br = math.radians(lam), math.radians(bet)
    l = math.cos(br) * math.cos(lr)
    m = 0.9175 * math.cos(br) * math.sin(lr) - 0.3978 * math.sin(br)
    n = 0.3978 * math.cos(br) * math.sin(lr) + 0.9175 * math.sin(br)
    return math.degrees(math.atan2(m, l)) % 360, math.degrees(math.asin(n))


def body_radec(name, dt, site=None):
    """J2000 RA/Dec in degrees, or None if unavailable without Skyfield. With site=(lat, lon) the position is the one seen from that
    spot on the ground instead of from the middle of the Earth. That matters for the Moon, which is so close that it sits up to
    about 1 degree lower in your sky than its position from the Earth's centre (about half a degree at 55 degrees up)."""
    if HAVE_SKYFIELD:
        t = _ts.from_datetime(dt.astimezone(timezone.utc))
        obs = _eph["earth"]
        if site is not None:
            try:
                from skyfield.api import wgs84
                obs = _eph["earth"] + wgs84.latlon(site[0], site[1])
            except Exception:
                obs = _eph["earth"]
        ra, dec, _ = obs.at(t).observe(_eph[_SF_NAMES[name]]).radec()
        return ra._degrees, dec.degrees
    jd = julian_date(dt)
    if name == "sun":
        return _sun_fallback(jd)
    if name == "moon":
        return _moon_fallback(jd)
    return None


def solar_system(lat, lon, dt=None):
    """Sun, Moon and planets for the sky map: a list of {name, type, ra, dec, alt, az} for the site (lat/lon) at time dt (default now)."""
    dt = dt or datetime.now(timezone.utc)
    out = []
    for name in BODIES:
        rd = body_radec(name, dt, (lat, lon))
        if rd is None:
            continue
        alt, az = altaz(rd[0], rd[1], lat, lon, dt)
        out.append({"name": name.capitalize(), "type": "solar_system",
                    "ra": rd[0], "dec": rd[1], "alt": alt, "az": az})
    return out


def angular_sep(ra1, dec1, ra2, dec2):
    """Angle in degrees between two sky positions given as RA/Dec in degrees."""
    a1, d1, a2, d2 = map(math.radians, (ra1, dec1, ra2, dec2))
    c = math.sin(d1) * math.sin(d2) + math.cos(d1) * math.cos(d2) * math.cos(a1 - a2)
    return math.degrees(math.acos(max(-1, min(1, c))))
