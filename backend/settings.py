"""Reads and writes config.json, the file with this computer's own settings (location, scope address, port, ASTAP path).

config.json is never in the repository. setup.bat writes it; if someone starts the app without running setup first, it is
made here from config.example.json, so the app always opens (simulator, location not set)."""
import json, os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONFIG = os.path.join(ROOT, "config.json")
EXAMPLE = os.path.join(ROOT, "config.example.json")


def _read(path):
    """A settings file as a dict. utf-8-sig also accepts files saved by Notepad with a byte-order mark."""
    with open(path, encoding="utf-8-sig") as f:
        cfg = json.load(f)
    if not isinstance(cfg, dict):
        raise ValueError("it should be a list of settings between { and }")
    return cfg


def load(create=True):
    """The settings: config.json on top of the defaults in config.example.json. Makes config.json if there is none
    (create=False: only returns the defaults then)."""
    defaults = _read(EXAMPLE)
    if not os.path.exists(CONFIG):
        if create:
            save(defaults)
        return defaults
    try:
        return {**defaults, **_read(CONFIG)}
    except ValueError as e:
        raise SystemExit(f"config.json cannot be read: {e}\nFix that line, or run setup.bat to make the file again.")


def save(cfg):
    """Write config.json safely (temp file, then replace), so a crash cannot leave half a file."""
    tmp = CONFIG + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=2)
        f.write("\n")
    os.replace(tmp, CONFIG)


def location_set(cfg):
    """False while the location is still the 0, 0 of the example file."""
    return bool(cfg.get("latitude") or cfg.get("longitude"))


def check_location(lat, lon):
    """(latitude, longitude) as numbers, or ValueError with a message for the user."""
    try:
        lat, lon = float(lat), float(lon)
    except (TypeError, ValueError):
        raise ValueError("Latitude and longitude must be numbers, such as 40.71 and -74.01.") from None
    if not -90 <= lat <= 90:
        raise ValueError("Latitude must be between -90 and 90.")
    if not -180 <= lon <= 180:
        raise ValueError("Longitude must be between -180 and 180.")
    if not lat and not lon:
        raise ValueError("0, 0 is in the ocean. Enter your own latitude and longitude.")
    return lat, lon
