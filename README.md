# All-in-One Seestar

A Windows desktop app for the ZWO Seestar S50 Pro: a sky map with tonight's best targets, pointing, focusing, capture,
live stacking, a playlist for the whole night, and an atlas stitched from your own pictures. It talks to the telescope over
ASCOM Alpaca on your own network. A built-in simulator lets you look around without a telescope.

This is a hobby project and is not made or supported by ZWO. It was built for the S50 Pro; other Seestar models are untested.

**Never point the Seestar at the Sun without its solar filter.** The app asks before it points near the Sun, but it cannot
see whether the filter is on.

## Install

You need a 64-bit Windows 10 or 11 PC and an internet connection.

1. On this page press **Code**, then **Download ZIP**. Right-click the ZIP and choose **Extract All**.
2. In the extracted folder, double-click `setup.bat`. If Windows warns about an unknown publisher, choose **More info**, then **Run anyway**.
3. Answer four questions: your location, your telescope, your mount, and whether to install ASTAP.

Setup installs the rest by itself, including Python if the PC has none. Afterwards, double-click `start.bat` to open the app.
You can run `setup.bat` again at any time to change your answers or repair the install.

### Before you connect to the telescope

The app cannot find the Seestar until both of these are set in the Seestar phone app:

1. Put the Seestar in **station mode**, on the same Wi-Fi network as your PC.
2. In the advanced settings, turn on **Seestar Alpaca**, then wait about two minutes. It is off by default, and it can switch off
   when the scope restarts.

Then open the arm in the phone app and close the phone app, so that only one app controls the scope. The full steps, and what to
check if the scope is not found, are in [Connect your Seestar](docs/wiki/Connect-your-Seestar.md). The simulator needs none of this.

## Use

Read the [guide](docs/GUIDE.md): connecting, your first picture, a whole night, and what to do when something fails. The
**Guide** button in the app opens the same text.

## What is in the folder

- `setup.bat` sets everything up; `start.bat` opens the app.
- To switch between your telescope and the simulator, use the menu at the top of the window. The app remembers your choice.
- `config.json` holds your settings. Setup makes it, and it is never uploaded.
- `captures` holds your pictures, sorted by target. Simulator files go to `captures_sim`.
- `backend`, `frontend` and `desktop.py` are the program. `tools` holds two small scripts that setup uses.
- `mcp-bridge` optionally lets Claude Desktop use the app. See [its README](mcp-bridge/README.md).

## Settings in config.json

- `latitude`, `longitude`: where you observe from, in decimal degrees. Also in the app under **Settings**.
- `mode`: `alpaca` (your Seestar) or `simulator`. The app reopens in the mode you used last.
- `alpaca_address`: the Seestar's IP address. Empty means the app searches for it.
- `discovery_timeout_s`: how many seconds to search.
- `mount_mode`: `altaz` or `equatorial`.
- `min_altitude_deg`: targets lower than this are not suggested.
- `capture_dir`: the folder for pictures.
- `port`: the local port the app uses. Change it if another program uses 8765.
- `astap_path`: where ASTAP is. Empty means the app looks in the usual places.
- `atlas_flatten`: how strongly sky glow is removed from Atlas pictures, from 0 (off) to 3.

## Changes

See the [change log](CHANGELOG.md).

## License

[MIT](LICENSE): use it, change it and share it as you like, as long as you keep the license text with it.

One file has its own license: `backend/catalog_ngc.json` is a filtered and reformatted copy of data from
[OpenNGC](https://github.com/mattiaverga/OpenNGC) by Mattia Verga, under
[CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/).
