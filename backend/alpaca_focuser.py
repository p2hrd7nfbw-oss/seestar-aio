"""Seestar telephoto focuser over Alpaca (absolute positions 0..maxstep; probe showed max 2600)."""
import time
from alpaca_raw import AlpacaDevice, AlpacaError


class SeestarFocuser:
    """The scope's focuser through Alpaca: connect, read position and temperature, move to a position, halt."""
    def __init__(self, address, number=0):
        """address is the scope's 'host:port'. The timeout is long because the scope's bridge can be slow to answer its first call."""
        self.number = number
        self.dev = AlpacaDevice(address, "focuser", number, timeout=25)   # the scope's bridge can take a while to answer the first call
        self.max = 2600
        self._temp = (0, None)

    def _step(self, label, fn, tries=3):
        """Run one connection step, retrying up to `tries` times, and raise an error that names the step (label) if it keeps failing."""
        last, t0 = None, time.time()
        for i in range(tries):
            try:
                return fn()
            except Exception as e:
                last = e
                if i < tries - 1:
                    time.sleep(2)
        name = "wide" if self.number == 1 else "telephoto"
        raise RuntimeError(f"{name} focuser {label} failed after {tries} tries ({time.time() - t0:.0f}s): {last}")

    def connect(self):
        """Connect to the focuser and read its travel range (falls back to the default range if that read fails)."""
        self._step("'connected'", lambda: self.dev.put("connected", Connected="true"))
        try:
            self.max = int(self._step("'maxstep'", lambda: self.dev.get("maxstep")))
        except Exception:
            pass   # keep the default range; the focuser still works

    def position(self):
        """Current focuser position in steps."""
        return int(self.dev.get("position"))

    def temperature(self):
        """Focuser temperature, or None if unavailable. Cached for 10 seconds so frequent polling does not hammer the scope."""
        if time.time() - self._temp[0] > 10:
            try:
                self._temp = (time.time(), self.dev.get("temperature"))
            except Exception:
                self._temp = (time.time(), None)
        return self._temp[1]

    def moving(self):
        """True while the focuser is still moving."""
        return bool(self.dev.get("ismoving"))

    def move(self, pos, timeout=40):
        """Blocking absolute move, clamped to the focuser's range."""
        pos = int(min(max(pos, 0), self.max))
        self.dev.put("move", Position=pos)
        end = time.time() + timeout
        time.sleep(0.2)
        while time.time() < end:
            if not self.moving():
                return self.position()
            time.sleep(0.2)
        raise AlpacaError("Focuser move timed out")

    def halt(self):
        """Stop the focuser where it is."""
        self.dev.put("halt")

    def disconnect(self):
        """Release the focuser. Errors are ignored: this runs while shutting down."""
        try:
            self.dev.put("connected", Connected="false")
        except Exception:
            pass
