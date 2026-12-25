"""Keep the sky map (Aladin) pictures on your own PC.

Aladin draws its background from HiPS surveys: millions of small tiles on a CDS server. This module sits between the page
and that server. Every tile that the map asks for is saved in the hips_cache folder the first time and read from disk after
that, so the map loads at local speed and keeps working with no internet. It can also fetch tiles ahead of time
(all-sky overview levels, plus finer levels around the places you choose) so even the first look is quick.

Tile addressing follows the HiPS standard: Norder{order}/Dir{(pixel // 10000) * 10000}/Npix{pixel}.{ext}, nested HEALPix.
"""
import json
import math
import os
import threading
import urllib.request
import urllib.error
from concurrent.futures import ThreadPoolExecutor

import numpy as np

UA = {"User-Agent": "SeestarApp/1.0 (local tile cache)"}
MOC_SERVERS = ("https://alasky.cds.unistra.fr/MocServer/query", "https://alaskybis.cds.unistra.fr/MocServer/query")
KNOWN = {      # fall-backs if the CDS directory cannot be asked
    "P/DSS2/color": "https://alasky.cds.unistra.fr/DSS/DSSColor",
    "P/Mellinger/color": "https://alasky.cds.unistra.fr/MellingerRGB",
    "P/2MASS/color": "https://alasky.cds.unistra.fr/2MASS/Color",
}
_lock = threading.Lock()


def key_of(sid):
    """Survey id such as 'P/DSS2/color' as a folder-safe name ('P~DSS2~color')."""
    return sid.replace("/", "~")


def sid_of(key):
    """Reverse of key_of: folder-safe name back to the survey id."""
    return key.replace("~", "/")


def _get(url, timeout=20):
    """Download a URL and return its bytes (raises on network errors)."""
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


class Cache:
    """Disk cache for HiPS survey tiles: serves a tile from disk if saved, otherwise downloads it from the survey's server and saves it, and can fetch many tiles ahead of time in the background (see prefetch)."""
    def __init__(self, root):
        """root is the cache folder (created if missing)."""
        self.root = root
        os.makedirs(root, exist_ok=True)
        self._bases = {}
        self.job = {"running": False, "survey": "", "done": 0, "total": 0, "failed": 0, "msg": "", "stop": False}

    # ---------------------------------------------------------------- where is the survey on the internet
    def _bases_path(self):
        """File that remembers each survey's web address."""
        return os.path.join(self.root, "_bases.json")

    def base_url(self, sid, allow_network=True):
        """Upstream root URL of survey sid (for example 'P/DSS2/color'), remembered on disk. None if it cannot be found."""
        with _lock:
            if not self._bases:
                try:
                    self._bases = json.load(open(self._bases_path()))
                except Exception:
                    self._bases = {}
            if sid in self._bases:
                return self._bases[sid]
        if not allow_network:
            return None
        cands = []
        for ms in MOC_SERVERS:
            try:
                q = f"{ms}?ID=*{sid}&get=record&fmt=json&fields=ID,hips_service_url"
                data = json.loads(_get(q, 15).decode("utf-8", "replace"))
                recs = data if isinstance(data, list) else [data]
                for r in recs:
                    if str(r.get("ID", "")).endswith(sid) and r.get("hips_service_url"):
                        cands.append(r["hips_service_url"])
                if cands:
                    break
            except Exception:
                continue
        if sid in KNOWN:
            cands.append(KNOWN[sid])
        for u in cands:
            u = u.rstrip("/")
            for v in (u, u.replace("http://", "https://")):
                try:
                    props = _get(v + "/properties", 15)
                    if b"hips_" in props:
                        os.makedirs(os.path.join(self.root, key_of(sid)), exist_ok=True)
                        open(os.path.join(self.root, key_of(sid), "properties"), "wb").write(props)
                        with _lock:
                            self._bases[sid] = v
                            json.dump(self._bases, open(self._bases_path(), "w"))
                        return v
                except Exception:
                    continue
        return None

    def properties(self, sid):
        """The survey's 'properties' file as a dict (tile format, maximum order...). Downloads it first if needed; {} if unavailable."""
        p = os.path.join(self.root, key_of(sid), "properties")
        if not os.path.exists(p):
            self.base_url(sid)
        try:
            txt = open(p, encoding="utf-8", errors="replace").read()
        except OSError:
            return {}
        out = {}
        for line in txt.splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                k, v = line.split("=", 1)
                out[k.strip()] = v.strip()
        return out

    # ---------------------------------------------------------------- one tile
    def local_path(self, sid, rest):
        """Where a file of a survey lives in the cache, or None if the path tries to leave the survey's folder."""
        rest = rest.replace("\\", "/")
        if ".." in rest.split("/") or rest.startswith("/"):
            return None
        return os.path.join(self.root, key_of(sid), *rest.split("/"))

    def fetch(self, sid, rest, network=True):
        """Bytes of one file of survey sid from disk, or from the internet (then saved). None if missing."""
        p = self.local_path(sid, rest)
        if p is None:
            return None
        if os.path.exists(p):
            try:
                return open(p, "rb").read()
            except OSError:
                pass
        if not network:
            return None
        base = self.base_url(sid)
        if not base:
            return None
        try:
            data = _get(f"{base}/{rest}", 20)
        except urllib.error.HTTPError:
            return None                                # a tile that does not exist (outside the survey): not an error
        except Exception:
            return None
        os.makedirs(os.path.dirname(p), exist_ok=True)
        tmp = p + ".part"
        with open(tmp, "wb") as f:
            f.write(data)
        os.replace(tmp, p)
        return data

    # ---------------------------------------------------------------- fetching ahead
    def prefetch(self, sid, max_order=5, regions=(), region_orders=(6, 7, 8)):
        """Download tiles ahead of time in the background. regions = [(ra, dec, radius_deg)]. Returns False if busy."""
        with _lock:
            if self.job["running"]:
                return False
            self.job.update(running=True, survey=sid, done=0, total=0, failed=0, msg="Looking up the survey", stop=False)
        threading.Thread(target=self._prefetch_run, args=(sid, max_order, list(regions), list(region_orders)), daemon=True).start()
        return True

    def stop(self):
        """Ask a running prefetch to stop."""
        self.job["stop"] = True

    def _prefetch_run(self, sid, max_order, regions, region_orders):
        """The prefetch itself (background thread): list every tile for the all-sky orders up to max_order plus the orders in region_orders around each region, skip what is already saved, and download the rest with 8 parallel workers while updating `job`."""
        try:
            if not self.base_url(sid):
                self.job["msg"] = "Could not reach that survey (offline?)"
                return
            props = self.properties(sid)
            fmts = (props.get("hips_tile_format") or "jpeg").replace(",", " ").split()
            ext = {"jpeg": "jpg", "jpg": "jpg", "png": "png", "fits": "fits"}.get(fmts[0].lower(), "jpg")
            hmax = int(props.get("hips_order", 9) or 9)
            todo = []
            for f in ("Allsky.jpg", "Allsky.png", "properties", "Moc.fits"):
                todo.append(f)
            for o in range(0, min(max_order, hmax) + 1):
                todo += [tile_path(o, p, ext) for p in range(12 * 4 ** o)]
            for ra, dec, rad in regions:
                for o in region_orders:
                    if o <= hmax:
                        todo += [tile_path(o, p, ext) for p in cone_pixels(o, ra, dec, rad)]
            todo = [t for t in dict.fromkeys(todo) if not os.path.exists(self.local_path(sid, t))]
            self.job.update(total=len(todo), msg="Downloading tiles")

            def one(t):
                if self.job["stop"]:
                    return
                ok = self.fetch(sid, t) is not None
                if not ok and not t.startswith("Norder"):
                    pass                                   # optional files (Allsky, Moc) may simply not exist
                elif not ok:
                    self.job["failed"] += 1
                self.job["done"] += 1
            with ThreadPoolExecutor(max_workers=8) as ex:
                list(ex.map(one, todo))
            self.job["msg"] = "Stopped" if self.job["stop"] else "Done"
        except Exception as e:
            self.job["msg"] = f"Failed: {e}"
        finally:
            self.job["running"] = False

    def size_on_disk(self):
        """(number of files, total bytes) of the cache."""
        n = b = 0
        for d, _, fs in os.walk(self.root):
            for f in fs:
                n += 1
                try:
                    b += os.path.getsize(os.path.join(d, f))
                except OSError:
                    pass
        return n, b


# ---------------------------------------------------------------- HEALPix (nested), numpy only
def tile_path(order, pix, ext):
    """Relative path of one HiPS tile: Norder<order>/Dir<pixel rounded down to 10000>/Npix<pixel>.<ext>."""
    return f"Norder{order}/Dir{(pix // 10000) * 10000}/Npix{pix}.{ext}"


def _spread(v):
    """Spread the bits of each number apart (one zero bit between each) so two such numbers can be interleaved; part of the HEALPix pixel calculation."""
    v = v.astype(np.int64)
    v = (v | (v << 16)) & 0x0000FFFF0000FFFF
    v = (v | (v << 8)) & 0x00FF00FF00FF00FF
    v = (v | (v << 4)) & 0x0F0F0F0F0F0F0F0F
    v = (v | (v << 2)) & 0x3333333333333333
    v = (v | (v << 1)) & 0x5555555555555555
    return v


def ang2pix_nest(order, ra_deg, dec_deg):
    """Nested HEALPix pixel numbers for sky positions (degrees). Vectorised."""
    nside = 1 << order
    ra = np.atleast_1d(np.asarray(ra_deg, float)) % 360.0
    z = np.sin(np.radians(np.atleast_1d(np.asarray(dec_deg, float))))
    tt = np.radians(ra) / (math.pi / 2)
    za = np.abs(z)
    eq = za <= 2.0 / 3.0
    t1 = nside * (0.5 + tt)
    t2 = nside * z * 0.75
    jp_e = np.floor(t1 - t2).astype(np.int64)
    jm_e = np.floor(t1 + t2).astype(np.int64)
    ifp, ifm = jp_e // nside, jm_e // nside
    face_e = np.where(ifp == ifm, ifp | 4, np.where(ifp < ifm, ifp, ifm + 8))
    ix_e = jm_e & (nside - 1)
    iy_e = nside - (jp_e & (nside - 1)) - 1
    ntt = np.minimum(np.floor(tt).astype(np.int64), 3)
    tp = tt - ntt
    tmp = nside * np.sqrt(3.0 * (1.0 - za))
    jp_p = np.minimum(np.floor(tp * tmp).astype(np.int64), nside - 1)
    jm_p = np.minimum(np.floor((1.0 - tp) * tmp).astype(np.int64), nside - 1)
    north = z >= 0
    face_p = np.where(north, ntt, ntt + 8)
    ix_p = np.where(north, nside - jm_p - 1, jp_p)
    iy_p = np.where(north, nside - jp_p - 1, jm_p)
    face = np.where(eq, face_e, face_p)
    ix = np.where(eq, ix_e, ix_p)
    iy = np.where(eq, iy_e, iy_p)
    return face * nside * nside + _spread(ix) + 2 * _spread(iy)


def cone_pixels(order, ra, dec, radius_deg):
    """Every tile at this order that touches a circle on the sky (found by sampling a fine grid, slightly padded)."""
    res = 58.6 / (1 << order) / 2.0                       # about half a tile
    r = radius_deg + 58.6 / (1 << order)
    n = max(8, int(2 * r / res) + 1)
    d = np.linspace(-r, r, n)
    dd, rr = np.meshgrid(d, d)
    dec_g = dec + dd
    ok = (np.hypot(dd, rr) <= r * 1.02) & (np.abs(dec_g) <= 90)
    ra_g = ra + rr / np.maximum(np.cos(np.radians(np.clip(dec_g, -89, 89))), 0.05)
    pix = ang2pix_nest(order, ra_g[ok], dec_g[ok])
    return sorted(set(int(p) for p in pix))
