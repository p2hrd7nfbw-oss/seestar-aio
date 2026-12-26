"""Horizon sessions: which scans belong together, and that a stitched picture only holds its own session.
Run:  python -m unittest discover tests"""
import json, math, os, sys, tempfile, time, unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "backend"))
import cv2
import numpy as np
import horizon_pano as hp


class HorizonSessions(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name

    def scan(self, name, value, minutes=4, **stop):
        """A scan of 12 flat pictures of one brightness, finished some minutes after it started."""
        d = os.path.join(self.dir, "_horizon", name)
        os.makedirs(d)
        stops = []
        for az in range(0, 360, 30):
            img = np.full((192, 108), value, np.uint8)
            img[0, 0] = az // 30                                  # no two pictures are the same file
            cv2.imwrite(os.path.join(d, f"az{az:03d}.png"), img)
            stops.append({"az": az, "alt": 20.0, "file": f"az{az:03d}.png", "fov_w": 58.5, "fov_h": 33.0, **stop})
        meta = os.path.join(d, "meta.json")
        with open(meta, "w") as f:
            json.dump(stops, f)
        end = hp._started(name) + minutes * 60
        os.utime(meta, (end, end))

    def sessions(self):
        return [(s["scan"], s["session"]) for s in hp.scans(self.dir)]

    def test_grouping(self):
        self.assertEqual(hp.scans(self.dir), [])
        self.scan("20260101-200000", 50)
        self.scan("20260101-205000", 50)                          # 46 minutes after the last picture
        self.scan("20260101-223000", 50)                          # more than an hour later
        self.scan("20260101-223500", 50)
        hp.mark_new_session(self.dir, "20260101-223500")          # the box was ticked
        self.assertEqual([b for _, b in self.sessions()],
                         ["20260101-200000", "20260101-200000", "20260101-223000", "20260101-223500"])
        self.assertEqual([s["scan"] for s in hp.pick(self.dir)[1]], ["20260101-223500"])
        self.assertEqual(len(hp.pick(self.dir, "20260101-200000")[1]), 2)
        self.assertEqual([s["scan"] for s in hp.pick(self.dir, "one:20260101-205000")[1]], ["20260101-205000"])

    def test_stitch_uses_only_its_session(self):
        self.scan("20260101-200000", 60)
        self.scan("20260102-200000", 200)
        used = []
        real = hp.stitch
        hp.stitch = lambda pics, *a: used.append({int(i[90, 50]) for _, i in pics}) or real(pics, *a)
        self.addCleanup(setattr, hp, "stitch", real)
        a = hp.pano(self.dir, "20260101-200000", 40.0, "altaz")
        b = hp.pano(self.dir, "", 40.0, "altaz")
        self.assertEqual(used, [{60}, {200}])
        self.assertNotEqual(a, b)
        self.assertEqual(cv2.imread(a, 0).shape, (1100, 3600))
        hp.pano(self.dir, "20260101-200000", 40.0, "altaz")
        self.assertEqual(len(used), 2)                            # kept, not stitched again
        self.scan("20260101-201000", 61)
        hp.pano(self.dir, "20260101-200000", 40.0, "altaz")
        self.assertEqual(used[2], {60, 61})                       # a new ring in the session: stitched again
        self.assertIsNone(hp.pano(self.dir, "20250101-000000", 40.0, "altaz"))

    def test_direction_of_a_mark(self):
        """A dark spot in a picture lands where the camera saw it, on both mounts and in the southern hemisphere."""
        focal = 1920 / math.radians(58.5) * hp.WIDE_SCALE
        for mount, lat in (("altaz", 40.0), ("equatorial", 40.0), ("equatorial", -35.0)):
            for az, alt in ((0, 20), (100, 35), (180, 50), (270, 10)):
                c = hp._vec(alt, az)
                top = np.array([0, 0, 1.0]) if mount == "altaz" else hp._vec(abs(lat), 0 if lat > 0 else 180)
                up = top - (top @ c) * c
                up /= np.linalg.norm(up)
                img = np.full((1920, 1080), 200, np.uint8)
                cv2.circle(img, (540 + 200, 960 - 300), 12, 60, -1)       # to the right of and above the middle
                d = c + (np.cross(c, up) * 200 + up * 300) / focal
                d /= np.linalg.norm(d)
                want = (math.degrees(math.atan2(d[0], d[1])) % 360, math.degrees(math.asin(d[2])))
                out = hp.stitch([({"az": az, "alt": alt, "fov_w": 58.5, "fov_h": 33.0}, img)], lat, mount)
                ys, xs = np.nonzero((out > 90) & (out < 160))
                self.assertLess(abs((xs.mean() + 0.5) / 10 - want[0]), 0.3)
                self.assertLess(abs(90 - (ys.mean() + 0.5) / 10 - want[1]), 0.3)

    def test_pictures_left_out(self):
        self.scan("20260101-200000", 60)
        d = os.path.join(self.dir, "_horizon", "20260101-200000")
        with open(os.path.join(d, "az060.png"), "rb") as f, open(os.path.join(d, "az090.png"), "wb") as g:
            g.write(f.read())                                     # the camera handed out the same picture twice
        with open(os.path.join(d, "meta.json")) as f:
            stops = json.load(f)
        stops[5]["az"] = 138.0                                    # still moving
        with open(os.path.join(d, "meta.json"), "w") as f:
            json.dump(stops, f)
        kept = [s["file"] for s, _ in hp._load(self.dir, hp.scans(self.dir))]
        self.assertEqual(len(kept), 10)
        self.assertNotIn("az090.png", kept)
        self.assertNotIn("az150.png", kept)

    def test_old_painting_stays_with_its_session(self):
        self.scan("20260101-200000", 60)
        self.scan("20260103-200000", 60)
        old = os.path.join(self.dir, "_horizon", "paint_mask.png")
        with open(old, "wb") as f:
            f.write(b"x")
        t = time.mktime((2026, 1, 2, 12, 0, 0, 0, 0, -1))
        os.utime(old, (t, t))
        self.assertEqual(hp.mask_path(self.dir, "20260101-200000"), old)
        self.assertNotEqual(hp.mask_path(self.dir, "20260103-200000"), old)
        self.assertNotEqual(hp.mask_path(self.dir, "20260101-200000", write=True), old)
        for bad in ("", "../x", "one:"):
            with self.assertRaises(ValueError):
                hp.mask_path(self.dir, bad)


if __name__ == "__main__":
    unittest.main()
