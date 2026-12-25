"""Tiny FITS writer for 16-bit raw frames (no astropy needed). Siril/PixInsight/ASTAP read these."""
import numpy as np


def _card(key, value, comment=""):
    """One 80-column FITS header card: key, value (bool, string or number) and optional comment."""
    if isinstance(value, bool):
        v = "T" if value else "F"
        v = f"{v:>20}"
    elif isinstance(value, str):
        v = f"'{value:<8}'"
        v = f"{v:<20}"
    else:
        v = f"{value:>20}"
    return f"{key:<8}= {v}" + (f" / {comment}" if comment else "")


def write_fits(path, arr, header=None):
    """Write a 2-D array as a 16-bit FITS file (BZERO 32768, rows top-down) with the extra header entries given. Values are limited to 0-65535."""
    arr = np.asarray(arr, dtype=np.uint16)
    h, w = arr.shape
    cards = [_card("SIMPLE", True), _card("BITPIX", 16), _card("NAXIS", 2), _card("NAXIS1", w), _card("NAXIS2", h),
             _card("BZERO", 32768), _card("BSCALE", 1), _card("ROWORDER", "TOP-DOWN")]
    for k, v in (header or {}).items():
        if v is not None:
            cards.append(_card(k[:8].upper(), v if not isinstance(v, float) else repr(round(v, 6))))
    cards.append("END")
    text = "".join(c[:80].ljust(80) for c in cards)
    text = text.ljust(((len(text) + 2879) // 2880) * 2880)
    data = (arr.astype(np.int32) - 32768).astype(">i2").tobytes()
    data += b"\x00" * (-len(data) % 2880)
    with open(path, "wb") as f:
        f.write(text.encode("ascii") + data)


def read_fits(path):
    """Read a FITS file written by write_fits above. Returns (uint16 array, header dict).
    Only handles 16-bit 2-axis images (what we write). Not a general FITS reader."""
    hdr = read_header(path)
    h, w = int(hdr.get("NAXIS2", 0)), int(hdr.get("NAXIS1", 0))
    if not h or not w:
        raise ValueError(f"Cannot read {path}: NAXIS1/NAXIS2 missing")
    with open(path, "rb") as f:
        # skip header blocks
        while True:
            blk = f.read(2880)
            if b"END" + b" " * 77 in blk or blk.rstrip(b"\x00 ").endswith(b"END"):
                break
        data = f.read(h * w * 2)
    arr = np.frombuffer(data, dtype=">i2").reshape(h, w).astype(np.int32) + 32768
    return arr.astype(np.uint16), hdr


_hdr_cache = {}


def read_header(path):
    """Read just the header of a FITS file (cheap, cached by file time). Returns {KEY: value} or {}."""
    import os
    try:
        st = os.stat(path)
        key = (path, st.st_mtime_ns, st.st_size)
        if key in _hdr_cache:
            return _hdr_cache[key]
        out = {}
        with open(path, "rb") as f:
            while True:
                blk = f.read(2880)
                if len(blk) < 2880:
                    break
                done = False
                for i in range(0, 2880, 80):
                    card = blk[i:i + 80].decode("ascii", "replace")
                    k = card[:8].strip()
                    if k == "END":
                        done = True
                        break
                    if card[8:10] == "= ":
                        v = card[10:].split("/")[0].strip()
                        if v.startswith("'"):
                            v = v.strip("'").strip()
                        else:
                            try:
                                v = float(v) if any(c in v for c in ".eE") else int(v)
                            except ValueError:
                                pass
                        out[k] = v
                if done:
                    break
        _hdr_cache[key] = out
        return out
    except OSError:
        return {}
