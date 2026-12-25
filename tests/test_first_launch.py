"""First launch of a fresh download: no config.json, the setup questions, and the location settings.
Run:  python -m unittest discover tests"""
import builtins, json, os, shutil, subprocess, sys, tempfile, unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class FirstLaunch(unittest.TestCase):
    def setUp(self):
        """A copy of the app without anyone's own files, like a download from GitHub."""
        self.dir = os.path.join(tempfile.mkdtemp(), "My Seestar")
        shutil.copytree(ROOT, self.dir, ignore=shutil.ignore_patterns(
            ".git", ".venv", "config.json", "user_state.json", "captures*", "atlas", "hips_cache", "downloads", "__pycache__"))
        self.addCleanup(shutil.rmtree, os.path.dirname(self.dir), True)

    def path(self, *p):
        return os.path.join(self.dir, *p)

    def config(self):
        with open(self.path("config.json"), encoding="utf-8") as f:
            return json.load(f)

    def python(self, code):
        """Run code in the copy and return its last line of output as JSON."""
        out = subprocess.run([sys.executable, "-c", "import sys; sys.path.insert(0, 'backend')\n" + code],
                             cwd=self.dir, capture_output=True, text=True, timeout=300)
        self.assertEqual(out.returncode, 0, out.stderr)
        return json.loads(out.stdout.strip().splitlines()[-1])

    def test_app_starts_without_config(self):
        r = self.python("""
import json, server
c = server.app.test_client()
before = c.get("/api/config").get_json()
bad = [c.post("/api/site", json=b).status_code for b in ({}, {"latitude": 91, "longitude": 0}, {"latitude": 0, "longitude": 0})]
ok = c.post("/api/site", json={"latitude": "40.5", "longitude": "-74"}).status_code
print(json.dumps([before["location_set"], before["mode"], bad, ok, c.get("/api/config").get_json()["location_set"],
                  c.get("/").status_code, c.get("/api/guide").get_data(as_text=True)[:7], server.hscan.lat]))""")
        self.assertEqual(r, [False, "simulator", [400, 400, 400], 200, True, 200, "# Using", 40.5])
        self.assertEqual((self.config()["latitude"], self.config()["longitude"]), (40.5, -74.0))

    def test_config_from_notepad_and_broken_config(self):
        with open(self.path("config.json"), "w", encoding="utf-8-sig") as f:
            f.write('{"latitude": 10}')
        self.assertEqual(self.python("import json, settings; c = settings.load(); print(json.dumps([c['latitude'], c['port']]))"), [10, 8765])
        with open(self.path("config.json"), "w") as f:
            f.write('{"latitude": 10,}')
        out = subprocess.run([sys.executable, "-c", "import sys; sys.path.insert(0, 'backend'); import settings; settings.load()"],
                             cwd=self.dir, capture_output=True, text=True)
        self.assertIn("setup.bat", out.stderr)
        self.assertNotIn("Traceback", out.stderr)

    def answer(self, answers, places=(), found=()):
        """Run the setup questions with these answers. Nothing is installed or sent."""
        for m in ("setup_app", "settings", "discover", "plate_solve"):
            sys.modules.pop(m, None)
        with mock.patch.object(sys, "path", [self.dir] + sys.path), mock.patch.object(sys, "argv", ["setup_app.py"]):
            import setup_app
            left = iter(answers)
            with mock.patch.object(builtins, "input", lambda q="": next(left)), mock.patch.object(builtins, "print"), \
                 mock.patch.object(setup_app, "find_places", lambda name: list(places)), \
                 mock.patch.object(setup_app, "find_astap", lambda: "astap.exe"), \
                 mock.patch.object(setup_app, "scope_name", lambda a: a), \
                 mock.patch.object(setup_app.discover, "discover", lambda t: list(found)), \
                 mock.patch.object(setup_app, "install", lambda: True):
                self.assertEqual(setup_app.main(), 0)
            self.assertEqual(list(left), [])

    def test_setup_with_a_scope(self):
        place = {"name": "Springfield", "admin1": "Illinois", "country": "United States", "latitude": 39.8, "longitude": -89.64}
        self.answer(["Springfield", "1", "1", "1", "1", "1", "n"], [place], ["192.168.1.50:32323"])
        c = self.config()
        self.assertEqual([c[k] for k in ("latitude", "longitude", "mode", "alpaca_address", "mount_mode", "astap_path")],
                         [39.8, -89.64, "alpaca", "192.168.1.50", "altaz", "astap.exe"])
        # a second run offers the same answers, and the mode it sets wins over the mode used last
        with open(self.path("user_state.json"), "w") as f:
            json.dump({"mode": "alpaca", "favorites": ["M31"]}, f)
        self.answer(["", "2", "", "n"])
        with open(self.path("user_state.json")) as f:
            self.assertEqual(json.load(f), {"mode": "simulator", "favorites": ["M31"]})
        self.assertEqual({**c, "mode": "simulator"}, self.config())

    def test_setup_with_coordinates_and_skips(self):
        self.answer(["95, 10", "-33.87, 151.21", "1", "1", "3", "2", "n"])
        c = self.config()
        self.assertEqual([c["latitude"], c["longitude"], c["alpaca_address"], c["mount_mode"]], [-33.87, 151.21, "", "equatorial"])


if __name__ == "__main__":
    unittest.main()
