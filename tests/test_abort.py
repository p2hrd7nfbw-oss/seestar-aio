"""Abort slew on the real-scope link, against a pretend mount.
Run:  python -m unittest discover tests"""
import os, sys, threading, time, unittest
from unittest import mock

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "backend"))


class Mount:
    """Arrives at once and records what it was told."""
    CanSync, Slewing, Tracking = True, False, False

    def __init__(self):
        self.calls = []

    def SlewToCoordinatesAsync(self, ra, dec):
        self.calls.append("slew")

    def SyncToCoordinates(self, ra, dec):
        self.calls.append("sync")

    def AbortSlew(self):
        self.calls.append("abort")


class Abort(unittest.TestCase):
    def setUp(self):
        import alpaca_link
        self.mod = alpaca_link
        self.link = alpaca_link.AlpacaTelescope("127.0.0.1:1")
        self.link.tel = self.mount = Mount()
        self.link.camera = mock.Mock(capturing=False)
        self.link.camera.expose_raw.return_value = np.zeros((8, 8), np.uint16)
        self.link._ps = mock.Mock()
        self.link._ps.available.return_value = True
        self.link._ps.solve.return_value = (11.0, 20.0, 0)
        settle = mock.patch.object(alpaca_link, "SOLVE_SETTLE_S", 0)
        settle.start()
        self.addCleanup(settle.stop)

    def test_centring_corrects_when_not_stopped(self):
        self.link._ps.solve.side_effect = [(11.0, 20.0, 0), (10.0, 20.0, 0)]
        self.link.slew(10.0, 20.0)
        self.link._solve_thread.join(15)
        self.assertEqual(self.mount.calls, ["slew", "sync", "slew"])

    def test_no_new_slew_after_a_stop_during_centring(self):
        def solve(*_a, **_k):
            self.link.abort()
            return 11.0, 20.0, 0
        self.link._ps.solve.side_effect = solve
        self.link.slew(10.0, 20.0)
        self.link._solve_thread.join(15)
        self.assertEqual(self.mount.calls, ["slew", "abort"])
        self.assertFalse(self.link.solve_status()["running"])

    def test_stop_before_the_slew_is_sent(self):
        self.link.camera.capturing = True
        self.link.camera.stop_capture.side_effect = self.link.abort
        with self.assertRaises(self.mod.Stopped):
            self.link.slew(10.0, 20.0)
        self.assertEqual(self.mount.calls, ["abort"])

    def test_stop_does_not_wait_for_an_image_download(self):
        held, done = threading.Event(), threading.Event()

        def download():
            with self.mod.DEVICE_LOCK:
                held.set()
                done.wait(10)
        t = threading.Thread(target=download)
        t.start()
        held.wait()
        t0 = time.time()
        stop = threading.Thread(target=self.link.abort)
        stop.start()
        stop.join(3)
        took = time.time() - t0
        done.set()
        t.join()
        stop.join()
        self.assertLess(took, 2)

    def test_failed_stop_is_tried_again_then_reported(self):
        self.mount.AbortSlew = mock.Mock(side_effect=OSError("no link"))
        with self.assertRaises(OSError):
            self.link.abort()
        self.assertEqual(self.mount.AbortSlew.call_count, 2)


if __name__ == "__main__":
    unittest.main()
