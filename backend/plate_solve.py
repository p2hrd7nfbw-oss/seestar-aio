"""ASTAP plate solver wrapper.

Calls the ASTAP command-line solver on a FITS file. Returns the solved
RA/Dec (degrees) and position angle, or raises RuntimeError on failure.

ASTAP command-line reference:
  astap.exe -f <fits> -r <search_radius_deg> -fov <fov_deg> -wcs -update

After a successful solve, ASTAP writes a .wcs sidecar file and updates the
FITS header with WCS keywords (CRVAL1 / CRVAL2 = RA/Dec at the reference
pixel, usually the image centre).

Usage:
    from plate_solve import PlateSolver
    solver = PlateSolver(astap_exe="C:/Program Files/astap/astap.exe")
    ra_deg, dec_deg, pa_deg = solver.solve(fits_path, fov_deg=2.8, hint_ra=None, hint_dec=None)
"""

import os
import re
import subprocess
import tempfile
import shutil

# Common Windows install locations for ASTAP
_ASTAP_CANDIDATES = [
    r"C:\Program Files\astap\astap.exe",
    r"C:\Program Files (x86)\astap\astap.exe",
    r"C:\astap\astap.exe",
]


def find_astap():
    """Return the first ASTAP executable found on the system, or None."""
    for path in _ASTAP_CANDIDATES:
        if os.path.isfile(path):
            return path
    # Check PATH
    found = shutil.which("astap") or shutil.which("astap.exe")
    return found


class PlateSolver:
    """Solves where an image is pointing by running ASTAP, using a hint position to keep the search small."""
    def __init__(self, astap_exe=None, search_radius_deg=10.0, timeout_s=60):
        """
        astap_exe: full path to astap.exe; if None, auto-detect
        search_radius_deg: how far from hint_ra/hint_dec ASTAP searches (degrees)
        timeout_s: seconds before giving up on a solve
        """
        self.astap_exe = astap_exe or find_astap()
        self.search_radius_deg = search_radius_deg
        self.timeout_s = timeout_s

    def available(self):
        """True if the ASTAP executable exists and is runnable."""
        if not self.astap_exe:
            return False
        return os.path.isfile(self.astap_exe)

    def solve(self, fits_path, fov_deg=2.8, hint_ra=None, hint_dec=None, search_radius_deg=None):
        """
        Solve a FITS file. Returns (ra_deg, dec_deg, pa_deg) for the image centre.
        Raises RuntimeError with a human-readable message on failure.
        fov_deg: horizontal field of view in degrees
        hint_ra, hint_dec: approximate pointing (degrees). Narrows the search.
        """
        k = self.solve_wcs(fits_path, fov_deg, hint_ra, hint_dec, search_radius_deg)
        return k["CRVAL1"], k["CRVAL2"], k.get("CROTA2") or 0.0

    def solve_wcs(self, fits_path, fov_deg=2.8, hint_ra=None, hint_dec=None, search_radius_deg=None):
        """
        Same solve as solve(), but returns every WCS key ASTAP wrote as a dict (CRVAL1/2, CRPIX1/2, CD1_1..CD2_2,
        CDELT1/2, CROTA2 where present). The sky atlas uses these to place a stack exactly (scale and rotation).
        """
        if not self.available():
            raise RuntimeError(
                "ASTAP not found. Set astap_path in config.json or install ASTAP to "
                f"one of: {', '.join(_ASTAP_CANDIDATES)}"
            )

        # Work on a copy so we don't clobber the original FITS header with WCS cards
        tmp_dir = tempfile.mkdtemp(prefix="seestar_solve_")
        try:
            tmp_fits = os.path.join(tmp_dir, "frame.fits")
            shutil.copy2(fits_path, tmp_fits)

            radius = search_radius_deg if search_radius_deg is not None else self.search_radius_deg
            cmd = [
                self.astap_exe,
                "-f", tmp_fits,
                "-r", str(radius),
                "-fov", str(fov_deg),
                "-wcs",       # write WCS to sidecar .wcs
                "-update",    # update FITS header with solution
            ]
            if hint_ra is not None and hint_dec is not None:
                cmd += ["-ra", str(hint_ra / 15.0),   # ASTAP -ra wants hours
                        "-spd", str(hint_dec + 90.0)]  # -spd = south-polar distance

            # On Windows, suppress the ASTAP GUI window so it runs silently in the background.
            kwargs = {}
            if os.name == "nt":
                si = subprocess.STARTUPINFO()
                si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
                si.wShowWindow = subprocess.SW_HIDE
                kwargs["startupinfo"] = si
                kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW

            result = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=self.timeout_s,
                cwd=tmp_dir,
                **kwargs,
            )

            # Try parsing the .wcs sidecar file first (most reliable)
            wcs_path = tmp_fits.replace(".fits", ".wcs")
            if os.path.isfile(wcs_path):
                keys = _parse_wcs_full(wcs_path)
                if keys.get("CRVAL1") is not None and keys.get("CRVAL2") is not None:
                    return keys

            # Fall back: parse the updated FITS header
            from fits_util import read_header
            hdr = read_header(tmp_fits)
            ra = hdr.get("CRVAL1")
            dec = hdr.get("CRVAL2")
            if ra is not None and dec is not None:
                keys = {n: float(hdr[n]) for n in _WCS_KEYS if isinstance(hdr.get(n), (int, float))}
                if hdr.get("CROTA2") is None and isinstance(hdr.get("PA"), (int, float)):
                    keys["CROTA2"] = float(hdr["PA"])
                return keys

            # Failed
            stderr = result.stderr.strip()
            stdout = result.stdout.strip()
            msg = stderr or stdout or "No solution found"
            raise RuntimeError(f"ASTAP solve failed: {msg}")

        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)

    def test(self):
        """Check ASTAP exists without launching it. Returns a one-line info string."""
        if not self.available():
            candidates = ", ".join(_ASTAP_CANDIDATES)
            return f"ASTAP not found. Install from hnsky.org/astap.htm or enter the path above. Looked in: {candidates}"
        import os
        size_mb = os.path.getsize(self.astap_exe) / 1_048_576
        return f"ASTAP found: {self.astap_exe} ({size_mb:.1f} MB)"


_WCS_KEYS = ("CRVAL1", "CRVAL2", "CRPIX1", "CRPIX2", "CD1_1", "CD1_2", "CD2_1", "CD2_2", "CDELT1", "CDELT2", "CROTA1", "CROTA2")


def _parse_wcs_full(wcs_path):
    """Every numeric WCS key in ASTAP's .wcs sidecar, as {KEY: float}."""
    out = {}
    try:
        with open(wcs_path, "r", errors="replace") as f:
            for line in f:
                m = re.match(r"([A-Z0-9_]{1,8})\s*=\s*([-+]?[\d.]+(?:[eE][-+]?\d+)?)", line)
                if m and m.group(1) in _WCS_KEYS:
                    out[m.group(1)] = float(m.group(2))
    except Exception:
        pass
    return out


def _parse_wcs(wcs_path):
    """Parse ASTAP's .wcs sidecar file for CRVAL1, CRVAL2, CROTA2."""
    ra = dec = pa = None
    try:
        with open(wcs_path, "r", errors="replace") as f:
            for line in f:
                m = re.match(r"CRVAL1\s*=\s*([\d.eE+\-]+)", line)
                if m:
                    ra = float(m.group(1))
                m = re.match(r"CRVAL2\s*=\s*([\d.eE+\-]+)", line)
                if m:
                    dec = float(m.group(1))
                m = re.match(r"CROTA2\s*=\s*([\d.eE+\-]+)", line)
                if m:
                    pa = float(m.group(1))
    except Exception:
        pass
    return ra, dec, pa or 0.0
