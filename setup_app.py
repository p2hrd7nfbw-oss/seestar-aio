"""First-time setup, started by setup.bat. Asks a few questions, writes config.json and installs what the app needs.

Safe to run again at any time: your earlier answers are offered as the defaults, and nothing you photographed is touched.
Uses only Python's standard library, because nothing else is installed yet.

    setup.bat              the normal way
    setup.bat --defaults   no questions: simulator, no location (used by the automatic test on GitHub)
"""
import json, os, subprocess, sys, urllib.parse, urllib.request, webbrowser

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [os.path.join(ROOT, "backend"), os.path.join(ROOT, "tools")]
import discover  # noqa: E402
import settings  # noqa: E402
from plate_solve import find_astap  # noqa: E402

VENV = os.path.join(ROOT, ".venv")
PYTHON = os.path.join(VENV, "Scripts", "python.exe") if os.name == "nt" else os.path.join(VENV, "bin", "python")
STATE = os.path.join(ROOT, "user_state.json")
DOWNLOADS = os.path.join(ROOT, "downloads")
GEOCODER = "https://geocoding-api.open-meteo.com/v1/search?"
ASTAP_FILES = "https://sourceforge.net/projects/astap-program/files/"
ASTAP_INSTALLERS = (("ASTAP", "windows_installer/astap_setup.exe"),
                    ("the D05 star database", "star_databases/d05_star_database.exe"))


# ---------------------------------------------------------------- asking
def title(text):
    print(f"\n--- {text} ---")


def ask(question, default=""):
    """The typed answer, or the default when Enter is pressed."""
    return input(f"{question}{f' [{default}]' if default != '' else ''}: ").strip() or str(default)


def yes(question, default=True):
    while True:
        a = input(f"{question} [{'Y/n' if default else 'y/N'}]: ").strip().lower()
        if not a:
            return default
        if a in ("y", "yes", "n", "no"):
            return a[0] == "y"
        print("Please type y or n.")


def choose(question, options, default=1):
    """Number (from 1) of the option that was picked."""
    for i, text in enumerate(options, 1):
        print(f"  {i}. {text}")
    while True:
        a = ask(question, default)
        if a.isdigit() and 1 <= int(a) <= len(options):
            return int(a)
        print(f"Please type a number from 1 to {len(options)}.")


# ---------------------------------------------------------------- location
def find_places(name):
    """Places with this name or postal code, from Open-Meteo's free place search."""
    url = GEOCODER + urllib.parse.urlencode({"name": name, "count": 8})
    with urllib.request.urlopen(url, timeout=15) as r:
        return json.load(r).get("results") or []


def ask_location(cfg):
    title("1 of 4: Where do you observe from?")
    print("The app needs this to know what is up in your sky. It is saved only in config.json on this PC.")
    if settings.location_set(cfg) and yes(f"Keep {cfg['latitude']}, {cfg['longitude']}?"):
        return
    print("Type a town or postal code to look it up (this sends what you type to open-meteo.com),")
    print("or type your latitude and longitude, such as 40.71, -74.01. Press Enter to skip.")
    while True:
        text = input("Town, postal code or coordinates: ").strip()
        if not text:
            print("Skipped. You can set it later in the app, under Settings.")
            return
        parts = text.replace(",", " ").split()
        try:
            numbers = [float(p) for p in parts]
        except ValueError:
            numbers = []
        if len(numbers) == 2:
            try:
                cfg["latitude"], cfg["longitude"] = settings.check_location(*numbers)
                return
            except ValueError as e:
                print(e)
                continue
        try:
            places = find_places(text)
        except (OSError, ValueError) as e:
            print(f"The place search did not work ({e}). Type your latitude and longitude instead.")
            continue
        if not places:
            print("Nothing found. Try a larger town nearby, or type your latitude and longitude.")
            continue
        names = [", ".join(p[k] for k in ("name", "admin1", "country") if p.get(k)) +
                 f"  ({p['latitude']:.2f}, {p['longitude']:.2f})" for p in places]
        n = choose("Which one", names + ["None of these"])
        if n <= len(places):
            cfg["latitude"], cfg["longitude"] = places[n - 1]["latitude"], places[n - 1]["longitude"]
            return


# ---------------------------------------------------------------- telescope
def scope_name(address):
    """What the device at this address calls itself."""
    try:
        d = discover.get(f"http://{address}/management/v1/description")["Value"]
        return f"{address}  {d.get('ServerName') or ''} {d.get('Manufacturer') or ''}".rstrip()
    except Exception:
        return address


def ask_telescope(cfg):
    title("2 of 4: Your Seestar")
    print("The app can use your Seestar, or a built-in simulator to look around without one.")
    print("You can switch between them at any time at the top of the app window.")
    first = 2 if cfg["mode"] == "simulator" and settings.location_set(cfg) and os.path.exists(settings.CONFIG) else 1
    if choose("Start with", ["My Seestar", "The simulator"], first) == 2:
        cfg["mode"] = "simulator"
        return
    cfg["mode"] = "alpaca"
    print("\nBefore going on, in the Seestar phone app:")
    print("  - put the Seestar in station mode, on the same Wi-Fi network as this PC")
    print("  - turn on Seestar Alpaca in the advanced settings, then wait two minutes")
    while True:
        n = choose("Then", ["Search the network for it", "Type its address", "Skip (the app searches when you press Connect)"])
        if n == 3:
            cfg["alpaca_address"] = ""
            return
        if n == 2:
            address = ask("IP address, such as 192.168.1.50", cfg["alpaca_address"])
            if address:
                cfg["alpaca_address"] = address
                return
            continue
        print("If Windows asks, allow Python on private networks.")
        found = discover.discover(cfg["discovery_timeout_s"])
        if not found:
            print("No Seestar answered. Check the two points above and try again.")
            continue
        n = choose("Use", [scope_name(a) for a in found] + ["None of these"])
        if n <= len(found):
            # Only the IP: the app looks up the port each time it connects, since it can change.
            cfg["alpaca_address"] = found[n - 1].split(":")[0]
            return


def ask_mount(cfg):
    title("3 of 4: How is it mounted?")
    n = choose("Mount", ["Flat on its tripod (alt-az, the way it comes)", "Tilted on a wedge (equatorial / EQ mode)"],
               2 if cfg["mount_mode"] == "equatorial" and os.path.exists(settings.CONFIG) else 1)
    cfg["mount_mode"] = "altaz" if n == 1 else "equatorial"


# ---------------------------------------------------------------- ASTAP
def download(url, path):
    """Download a file, showing how far it is. Raises OSError if the result is not a Windows program."""
    with urllib.request.urlopen(url, timeout=60) as r, open(path + ".part", "wb") as f:
        total, done = int(r.headers.get("Content-Length") or 0), 0
        while chunk := r.read(1 << 18):
            f.write(chunk)
            done += len(chunk)
            print(f"\r  {done / 1e6:.0f}{f' of {total / 1e6:.0f}' if total else ''} MB", end="", flush=True)
    print()
    with open(path + ".part", "rb") as f:
        if f.read(2) != b"MZ" or (total and done != total):
            raise OSError("the download was not complete")
    os.replace(path + ".part", path)


def ask_astap(cfg):
    title("4 of 4: ASTAP (recommended)")
    exe = cfg["astap_path"] if os.path.isfile(cfg["astap_path"] or "") else find_astap()
    cfg["astap_path"] = exe or ""
    if exe:
        print(f"Found: {exe}")
        return
    print("ASTAP is a free program that recognises star fields. The app uses it to centre targets exactly and to build the Atlas.")
    print("Everything else works without it.")
    if os.name != "nt":
        print("Install it from https://www.hnsky.org/astap.htm")
        return
    if not yes("Download ASTAP and its star database from SourceForge now? You click through their two installers"):
        print("You can run setup.bat again when you want it.")
        return
    os.makedirs(DOWNLOADS, exist_ok=True)
    try:
        for name, file in ASTAP_INSTALLERS:
            path = os.path.join(DOWNLOADS, os.path.basename(file))
            print(f"Downloading {name}")
            download(ASTAP_FILES + file + "/download", path)
            os.startfile(path)
            input("Finish that installer, keep the folder it suggests, then press Enter here: ")
    except OSError as e:
        print(f"That did not work ({e}). Opening the ASTAP page: install ASTAP and the D05 database from there.")
        webbrowser.open("https://www.hnsky.org/astap.htm")
        input("Press Enter here when you are done, or to go on without it: ")
    cfg["astap_path"] = find_astap() or ""
    print(f"Found: {cfg['astap_path']}" if cfg["astap_path"] else "ASTAP was not found. The app works without it for now.")


# ---------------------------------------------------------------- installing
def run(*args):
    return subprocess.run(args, cwd=ROOT).returncode == 0


def install():
    """Put the Python packages in .venv, a private folder inside the app, so nothing else on the PC changes."""
    title("Installing (a few minutes the first time)")
    works = os.path.exists(PYTHON) and subprocess.run([PYTHON, "-m", "pip", "--version"], capture_output=True).returncode == 0
    if not works and not run(sys.executable, "-m", "venv", "--clear", VENV):
        return False
    if not run(PYTHON, "-m", "pip", "install", "--disable-pip-version-check", "-r", "requirements.txt"):
        return False
    print("\nGetting the planet positions (17 MB)")
    code = f"from skyfield.api import Loader; Loader({os.path.join(ROOT, 'backend', 'data')!r})('de421.bsp')"
    if subprocess.run([PYTHON, "-c", code], cwd=ROOT, stderr=subprocess.DEVNULL).returncode:
        print("That download failed. The app tries again when it starts, and shows only the Sun and Moon until then.")
    return True


def remember_mode(mode):
    """The app opens in the mode used last. After setup that should be the mode picked here."""
    try:
        with open(STATE, encoding="utf-8") as f:
            state = json.load(f)
    except (OSError, ValueError):
        return
    state["mode"] = mode
    with open(STATE, "w", encoding="utf-8") as f:
        json.dump(state, f)


def main():
    defaults = "--defaults" in sys.argv[1:]
    print("Seestar app setup")
    try:
        cfg = settings.load(create=False)
    except SystemExit as e:
        print(e)
        if defaults or not yes("Start again with fresh settings? The old file is kept as config.broken.json"):
            return 1
        os.replace(settings.CONFIG, os.path.join(ROOT, "config.broken.json"))
        cfg = settings.load(create=False)
    if not defaults:
        print("Four questions, then everything is installed. Press Enter to accept the answer in [brackets].")
        ask_location(cfg)
        ask_telescope(cfg)
        ask_mount(cfg)
        ask_astap(cfg)
    settings.save(cfg)
    remember_mode(cfg["mode"])
    if not install():
        print("\nThe installation did not finish. Your answers are saved. Check the internet connection and the message")
        print("above, then run setup.bat again.")
        return 1
    print("\nSetup is finished. From now on, double-click start.bat to open the app.")
    if not defaults and yes("Open it now?"):
        print("Opening the app. This window closes the app if you close it.")
        return subprocess.run([PYTHON, os.path.join(ROOT, "desktop.py")], cwd=ROOT).returncode
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (KeyboardInterrupt, EOFError):
        print("\nSetup stopped. Run setup.bat to start again.")
        sys.exit(1)
