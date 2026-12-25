"""Minimal Alpaca HTTP client (standard library + numpy). Used for the camera and filter wheel,
because the camera image must come as binary ImageBytes (a 2160x3840 frame as JSON is far too slow).

The Seestar's own Alpaca support is a thin bridge onto a single internal command channel (community
research: ~20 of 64 JSON-RPC methods, relayed one at a time). Our app has several parts polling the
scope at once (status, activity, live view...), each over its own HTTP connection. If two of those
land on the bridge at the same moment, the second one seems to queue behind the first rather than
run in parallel, and depending on what the first call was doing, that wait can be long. DEVICE_LOCK
below serializes every call this app makes to the scope (telescope, camera, filter wheel, focuser)
so we no longer create that pile-up ourselves. This is our best-supported guess at why live view's
frames were taking far longer than their exposure time; it is not confirmed on hardware."""
import json, struct, threading, time, urllib.parse, urllib.request
import numpy as np

DEVICE_LOCK = threading.RLock()  # shared by every AlpacaDevice and by alpaca_link's telescope calls


class AlpacaError(RuntimeError):
    """Raised when the Alpaca device answers with a non-zero ErrorNumber."""
    pass


_DTYPES = {1: "<i2", 2: "<i4", 3: "<f8", 4: "<f4", 5: "<u8", 6: "u1", 8: "<u2"}


class AlpacaDevice:
    """One Alpaca device (camera, focuser, telescope) reached over HTTP at /api/v1/<type>/<number>. All calls share DEVICE_LOCK so only one request is in flight at a time."""
    def __init__(self, address, dtype, number, timeout=10):
        """address is 'host:port', dtype the device type ('camera', 'focuser', ...), number its index on the scope. timeout is in seconds."""
        self.base = f"http://{address}/api/v1/{dtype}/{number}"
        self.timeout = timeout
        self.last_call_s = 0.0  # how long the most recent get/put/image took, for diagnostics

    def _check(self, j):
        """Return the reply's Value, or raise AlpacaError if the reply carries an error."""
        if j.get("ErrorNumber"):
            raise AlpacaError(f"{j['ErrorNumber']}: {j.get('ErrorMessage')}")
        return j.get("Value")

    def get(self, prop, **q):
        """Read a property (GET). Extra keyword arguments become query parameters. Records how long the call took in last_call_s."""
        q.update(ClientID=78, ClientTransactionID=1)
        t0 = time.time()
        with DEVICE_LOCK, urllib.request.urlopen(f"{self.base}/{prop}?{urllib.parse.urlencode(q)}", timeout=self.timeout) as r:
            v = self._check(json.loads(r.read().decode()))
        self.last_call_s = time.time() - t0
        return v

    def put(self, prop, **data):
        """Set a property or run a command (PUT) with the given form fields. Records how long the call took in last_call_s."""
        data.update(ClientID=78, ClientTransactionID=1)
        req = urllib.request.Request(f"{self.base}/{prop}", urllib.parse.urlencode(data).encode(), method="PUT")
        t0 = time.time()
        with DEVICE_LOCK, urllib.request.urlopen(req, timeout=self.timeout) as r:
            v = self._check(json.loads(r.read().decode()))
        self.last_call_s = time.time() - t0
        return v

    def image(self):
        """Fetch the last exposure as a 2-D uint16 array shaped (rows=y, cols=x)."""
        req = urllib.request.Request(f"{self.base}/imagearray?ClientID=78&ClientTransactionID=2",
                                     headers={"Accept": "application/imagebytes"})
        t0 = time.time()
        with DEVICE_LOCK, urllib.request.urlopen(req, timeout=60) as r:
            body = r.read()
        self.last_call_s = time.time() - t0
        if body[:1] == b"{":  # server answered with JSON (an error, or it ignored imagebytes)
            j = json.loads(body.decode())
            self._check(j)
            raise AlpacaError("Server returned JSON instead of ImageBytes; JSON images are too slow to use")
        (_ver, err, _c, _s, start, _etype, ttype, rank, d1, d2, _d3) = struct.unpack("<11i", body[:44])
        if err:
            raise AlpacaError(f"{err}: {body[start:].decode(errors='replace')}")
        if rank != 2:
            raise AlpacaError(f"Unexpected image rank {rank}")
        a = np.frombuffer(body, dtype=_DTYPES[ttype], offset=start, count=d1 * d2)
        a = a.reshape(d1, d2).T  # Alpaca arrays are [x][y]; flip to (y, x) for normal image order
        return np.clip(a, 0, 65535).astype(np.uint16) if a.dtype.kind in "if" else a.astype(np.uint16)
