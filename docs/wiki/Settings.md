# Settings

## In the app

Press **Settings** at the top.

- **Your location**: latitude and longitude in decimal degrees. South and west are negative. If this is wrong, target heights, tonight's list and the weather are wrong too.
- **Mount mode**: Alt-Az when the scope stands flat on its tripod, Equatorial when it is tilted on a wedge. This tells the app how it stands; it does not change the Seestar's own mode.
- **Tracking**: Sidereal for stars, Lunar for the Moon, Solar for the Sun. **Mode** on the Observe tab changes it for you.
- **ASTAP path**: leave empty to search the usual places. **Test** shows whether it was found.
- **Plate-solve after each slew**: keep on. It is what centres your target.
- **Wide FOV**: only for marking the horizon with the wide-angle camera.

## In config.json

`config.json` is in the app's folder. Close the app, open the file in Notepad, change a value, save, and start the app again. Keep the quotes and commas as they are.

| Name | Meaning |
| --- | --- |
| `latitude`, `longitude` | Your location |
| `mode` | `alpaca` for your Seestar or `simulator`. The app reopens in the mode you used last |
| `alpaca_address` | The Seestar's IP address. Empty means search for it |
| `discovery_timeout_s` | Seconds to search. Raise it if the scope is found only sometimes |
| `mount_mode` | `altaz` or `equatorial`, used until you pick one in the app |
| `min_altitude_deg` | Targets lower than this are not suggested, and the playlist skips them |
| `capture_dir` | The folder for your pictures |
| `port` | Change it if another program uses 8765 |
| `astap_path` | Where ASTAP is. Empty means search for it |
| `atlas_flatten` | How strongly sky glow is removed from Atlas pictures, from 0 (off) to 3 |

If the app says that `config.json` cannot be read, a comma or quote is missing. Fix the line it names, or run `setup.bat` to start with fresh settings.
