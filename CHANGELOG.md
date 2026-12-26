# Seestar App Change Log

Newest version first. Each version has its own heading, and each change is its own bullet under
**Added**, **Fixed** or **Changed**. Add a new heading for every version that ships; do not edit old entries.
The log starts at version 46.

---

## Version 121: Choose which horizon scan to stitch
*Needs an app restart (Python change).*

**Added**
- Horizon tab: a **Horizon scan** list. The stitched picture, the painting and the small pictures below all come from the session you choose, so two scans are never mixed. Scans made within an hour of each other are one session, and existing scans are sorted the same way. You can also choose a single scan of a session.
- The app now makes the stitched picture by itself, with the first press of **Paint obstructions on the stitched picture**. It works for scans with the scope on a wedge or flat on its tripod.
- A **new session** box next to **Start scan**, for when the telescope was moved within the hour.
- The Claude bridge's `start_horizon_scan` has the same `new_session` choice.

**Changed**
- Each session keeps its own painting. The painting you already had stays with the session it was made on.
- Clicking the skyline in a picture first offers to remove points that came from another session.

**Fixed**
- Points clicked in pictures from different scans at the same compass direction replaced each other.
- Repeated pictures, and pictures taken while the scope was still moving, are left out of the stitched picture.

## Version 120: Abort slew stops the scope for good
*Needs an app restart (Python change).*

**Fixed**
- **Abort slew** stopped the slew, but the automatic centring kept going and could move the scope to the target again. It now stops the centring too, and **Centre on disc**.
- **Abort slew** could wait up to a minute behind an image download. It now goes to the scope straight away.
- A stop that did not reach the scope looked like it had worked. The app now says so.
- A horizon scan that was stopped while taking a picture could make one more move first.

## Version 119: Only the app in the download
*If you installed the launcher for Claude Desktop, run `mcp-bridge/install-launcher.bat` once more: it moved.*

**Changed**
- The research and diagnostic scripts, the native-port bridge and the project notes are no longer part of this project.
- The launcher files moved into `mcp-bridge`, the only thing that uses them.
- `start-real.bat` and `start-simulator.bat` are gone: the menu at the top of the window switches between the two, and `start.bat` reopens the last one used.
- The app now has an MIT license. The OpenNGC catalog data keeps its own, CC BY-SA 4.0.
- The tests are left out of the ZIP that GitHub offers.

## Version 118: Setup for new users
*Needs an app restart (Python change).*

**Added**
- `setup.bat` sets everything up after a download: it finds or installs Python, asks four questions (location, telescope, mount, ASTAP), writes `config.json` and installs the packages in a private `.venv` folder. `start.bat` runs it by itself on the first launch.
- **Guide** button, which opens `docs/GUIDE.md` in the app. It also opens by itself the first time.
- **Your location** in Settings, and a banner while no location is set.
- `mount_mode` in `config.json`: the mount used until you pick another one in Settings.

**Fixed**
- The app and the launcher crashed when there was no `config.json`. It is now made from `config.example.json`.
- The automatic skyline did nothing on a fresh install, because OpenCV was missing from `requirements.txt`.
- The ASTAP **Save** button in Settings showed "200" instead of whether ASTAP was found, and saving an empty path failed.
- ASTAP was not searched for when the example settings were used.
- The weather error showed as an empty message.

---

## Version 117: Delete a target folder
*Needs an app restart (Python change).*

**Added**
- **Target folders (delete)** in Library > Browse: a list of every target folder with its frames, stacks and size, and a **Delete…** button on each. It asks first, showing the folder name, the frame count (lights, rejected lights, darks) and the stacks. Then it deletes the whole folder for good; nothing goes to the Recycle Bin.
- It refuses while the target is being captured, while a stack or the Atlas is being built, if a file in the folder is open in another program, or if the folder changed after you were asked. The shared calibration library and what is already in the Atlas are not touched. The session log is rebuilt from saved frames, so a deleted target's frames also leave its totals.
- New file `backend/delete_target.py`; new routes `GET /api/library/targets` and `POST /api/library/delete_target`.

**Changed**
- **Stack missing targets…** is now called **Build missing stacks**.

---

## Version 116: Stack every target that has no stack yet
*Needs an app restart (Python change).*

**Added**
- **Stack missing targets…** button in Library > Browse. It goes through every target folder and runs the existing re-stack on the ones that have no stack of their main (most common) exposure. Targets that already have one are skipped. It shows the target and frame it is on, has a **Stop** button (it finishes the current target first), and ends with a summary: new stacks, already stacked, left out and failed, with the names under Details.
- Left out: the Sun, the Moon, planets and folders of frames shorter than 1 s, which have their own Moon/planet stack; and the target being captured at that moment.
- New routes `POST /api/stack/restack_missing`, `POST /api/stack/restack_missing/stop` and `GET /api/stack/restack_missing/state`.

**Fixed**
- Re-stack saved the stack of a second pointing (for example `M31_P01_2`) in the first pointing's folder (`M31_P01`), because the frames carry the same object name. It now always saves in the folder whose lights were stacked. Stacks saved in the wrong folder earlier are not moved.
- Re-stack kept about 75 MB in memory after each run until the app was closed.

---

## Version 115: Three optional picture enhancements for the live stack
*Needs an app restart (Python change); the page part updates by itself.*

**Added**
- **Colour calib.** toggle: a second, whole-frame colour-balance pass on top of the usual star-based one, for a residual colour cast in nebulosity that balancing on stars alone can miss. Off by default.
- **Protect bright cores** toggle: bright cores (the Trapezium in Orion, a bright galaxy core) now fade smoothly toward white instead of clipping into a flat, detail-less disc. Off by default.
- **Sharpen** toggle: a gentle unsharp mask on the final picture. Off by default.
- All three are switches next to the existing stack display options (Background, Noise reduction, Star reduction, Stretch, Colour), remembered the same way, and only ever change the displayed and exported picture (and the saved stack PNG) — never the live stack itself or the saved FITS data.

---

## Version 114: Centre on disc for the Moon, planets and Sun
*Needs a restart (new route).*

**Added**
- **Centre on disc** button in Moon, Planet and Sun modes. The plate solver needs stars, so it cannot correct a Moon pointing. The app now takes a short frame, finds the bright disc, makes two small test moves to learn which way the picture shifts, then makes one correction and checks it. It also runs by itself once after a slew to the Sun, Moon or a planet finishes (not again within 90 s). It keeps the target name, so the mode does not flip back to deep sky.

---

## Version 113: Moon, planet and Sun stacker, and the Moon lands centred
*Needs a restart (new Python files).*

**Added**
- **Moon/planet stack** button in the Library (shows only for the Sun, the Moon and the planets, or folders of frames shorter than 1 s; never for deep-sky targets). It scores every frame for sharpness, keeps the best share (10, 20, 30, 50 % or all), lines them up on the disc to a fraction of a pixel, adds them and sharpens with wavelets (Off, Low, Medium, High). Saves `planetary_*.png` and `.fits` in the target's stacks folder; the atlas ignores them and nothing is deleted. New file `backend/planetary.py`. Tried on the 100 real Moon frames.

**Fixed**
- The Moon sat about half a degree low in the frame after a slew. The app aimed at where the Moon is seen from the middle of the Earth; from here it is shifted by up to about half a degree (parallax). Slews and the Targets list now use your own position (`ephemeris.py`).

---

## Version 112: Moon, planet and Sun modes
*Front-end only; the app reloads by itself.*

**Added**
- A "Mode" menu in the capture row on the Observe tab: Deep sky, Moon, Planet and Sun. Choosing a mode sets the exposure, gain, number of frames, IR filter and tracking speed together:
  - Moon: 0.01 s, gain 0, 200 frames, lunar tracking (tested on a half Moon).
  - Planet: 0.05 s, gain 120, 500 frames, sidereal tracking.
  - Sun: 0.0002 s, gain 0, 100 frames, solar tracking (the solar filter check on slewing is unchanged).
  - Deep sky: your own settings come back when you leave a mode.
- The mode changes by itself when the telescope is pointed at the Sun, the Moon or a planet, and goes back to deep sky when it is pointed at anything else. It never changes while a capture is running.
- Your changes to the exposure, gain and frames boxes are remembered separately for each mode.
- The exposure box now accepts very short exposures (down to 0.0001 s).

**Changed**
- The Moon, planet and Sun values are starting points. Adjust them for your sky and the phase of the Moon; the app remembers the change.

---

## Version 111: Roofline skip in the playlist
*Restart the app after this change.*

**Added**
- When the playlist reaches a panel that is behind your horizon, it skips that panel and goes on to the next one that is clear, instead of slewing there and shooting the fence, roof or trees. The check uses the horizon you painted or traced, the skyline found from your frames, and the minimum altitude in config.json, with a 1 degree margin. The skipped panel is written to the session log with the reason ("queue_panel_skipped") and shows in the playlist's skipped list.
- A panel is only skipped for being low at the moment the playlist reaches it. If it climbs clear later, run the playlist again to pick it up.

---

## Version 110: Atlas map pieces that fail are asked for again
*Front-end only; the app reloads by itself.*

**Fixed**
- The Atlas sometimes showed blank areas where the map pieces (tiles) had failed to load once, for example while the app was busy or just restarted, and they stayed blank until you panned or zoomed. A failed piece is now asked for again up to three times.
- Coming back to the Atlas tab after a piece failed reloads the pieces automatically.
- The map library (Leaflet) now has a second download source if the first one does not answer, and the message says what to do when neither does.

**Added**
- A "Reload" button next to "Fit my data" asks for every map piece again.

---

## Version 109: Library tab opens on the calibration frames
*Front-end only; the app reloads by itself.*

**Changed**
- The Browse card now opens on your flats, darks and bias frames. A new "show" menu switches to Stacks, Lights or Everything, and the folder menu next to it only lists folders of that kind. Lights are listed one target at a time, so you no longer scroll past every light of every target.
- The Frames card shows its summary and the reject controls, but the long table of every frame of the target is folded away under "Show every frame of this target".

---

## Version 108: Atlas tab gives the map the whole panel
*Front-end only; the app reloads by itself.*

**Changed**
- The atlas map now fills the panel (almost the full window height) instead of sharing it with the stack list.
- The list of stacks in the atlas is folded away under "Stacks in the atlas"; click it to open.
- The Add-stacks progress message is one line (hover it for the full text).

---

## Version 107: Scope address updated
*Restart the app after this change.*

**Changed**
- The telescope now has a new address, because the router changed it. Saved in config.json. If it changes again, the new address goes in Settings or config.json.

---

## Version 106: Weather map background fixed
*Front-end only; the app reloads by itself.*

**Fixed**
- The Weather tab cloud map showed only gray blocks. The CARTO background map now covers its tiles with "API KEY REQUIRED", so the map was blank behind the forecast squares. The background is now Esri dark gray (no key needed), with plain OpenStreetMap, darkened, as a backup if Esri tiles fail.
- With "Live satellite (infrared)" ticked the whole map went black, because the satellite picture was drawn solid. It now uses the see-through version first and blends with "screen" so only the clouds light up over the map.

---

## Version 105: Launcher installer made reliable
*Close the launcher-test window, then run install-launcher.bat once more (no app restart needed).*

**New**
- launcher-test.bat: runs the launcher in a visible window, so if it will not start you can see the error.
- launcher-hidden.vbs: starts the launcher with no window and writes its messages to launcher_start.log.

**Fixed**
- The installer started the launcher with "pythonw" (then "pyw") straight from the scheduled task. On this PC that created the task and reported "Done" but nothing started, and left no trace, while the same launcher worked fine in a visible window. The task now starts launcher-hidden.vbs, which runs "py launcher.py" (the same Python as start-real.bat) hidden, and keeps any error in launcher_start.log.

---

## Version 104: Star reduction
*Restart the app once (Python change); the page picks up the front end by itself.*

**New**
- A "Star reduction" choice (Off, Low, High) in the live stack options, next to Background and Noise reduction. Low shrinks and dims stars so the nebula or galaxy stands out; High removes most of them. Each star is replaced by the colour of the sky around it, and nebulae and galaxies are left alone because they are wider than a star.
- It applies to the stack picture, the full-size view and the saved PNG. The saved FITS stack is never changed, so you can still process the clean data elsewhere.

**Tested** on your Orion stack at half and full size and on a Triangulum frame. Low kept all the nebula detail. High removes nearly every star; the very brightest few can be left as small white dots. On a single noisy frame the effect is small, because faint stars are below the detection level; it works best on a stack. Takes about 0.1 s at half size and 0.7 s extra at full size.

**Checked and left alone:** the existing Background removal. On your Orion and Triangulum images, Strong already brought the sky unevenness below the noise level, and a new adaptive method was no better. Use Strong; Mild only fits a tilt and can leave a frame slightly more uneven than no removal at all.

---

## Version 103: Bug test pass (manual aim latitude, clearer errors, tidy imports)
*Restart the app once (Python change).*

**Fixed**
- Manual aim (the arrow buttons) and clicking the skyline on a frame used latitude 0 and longitude 0 instead of your site, because they looked up the wrong setting names ("lat" and "lon"; the config calls them "latitude" and "longitude"). The up and down arrows then moved the scope in the wrong direction on the sky, and a hand-clicked horizon point got the wrong compass and height. Both now use your real location.
- Grab frame in simulator mode failed with an error about a missing camera, so Manual aim fell back to the old preview. It now serves the simulator's latest frame.
- A request with a missing or badly shaped body (for example a slew with no position) used to answer with a bare HTML "Internal Server Error". Every /api route now answers with JSON that says what was wrong (HTTP 400 for a bad request, 500 for a real fault), so the page can show the reason. Normal 404 answers are unchanged.

**Changed**
- Removed unused imports in server.py, ephemeris.py, hips.py, quality.py and restack.py. No behaviour change.

**Tested**
- All 104 routes were called against a test copy in simulator mode, each with normal, empty, wrong-shaped and broken bodies, and every tab was opened in a test browser: no page errors, no slow routes (all under 1.5 s).

---

## Version 102: Dew heater listed in the Devices window
*Restart the app once (Python change).*

**Added**
- The Devices window now lists "Dew heater (switch)" with its state (on or off), a green dot when the switch answers, and the usual reconnect.

---

## Version 101: Dew heater uses the scope's Switch device
*Restart the app once (Python change).*

**Fixed**
- The scope offers the dew heater as an Alpaca Switch (switch 0, named "Dew heater"), not as camera actions. The On and Off buttons now use that switch and read the state back to confirm each press. An Alpaca switch lists nothing until it is connected, which is why the earlier survey saw no switches; the survey now connects it first.

---

## Version 100: The dew heater row says why a switch failed
*Restart the app once (Python change).*

**Changed**
- When the heater will not switch, the row now shows the scope's own answer for each way of writing the command, instead of "not reachable". The buttons stay usable after an error so you can try again.

---

## Version 99: Dew heater buttons work even though the scope says it has no heater
*Restart the app once (Python change).*

**Changed**
- The scope answers "False" when asked whether it supports a dew heater, but it still reports the heater state (off) and accepts the heater commands. The On and Off buttons are therefore no longer blocked by that answer: the line shows the state plus a note, and each press is checked by reading the state back. If the state never changes, the message says so.

---

## Version 98: The Alpaca survey also records the scope's raw dew heater answers
*Restart the app once (Python change).*

**Changed**
- The read-only survey saved to captures/_alpaca_devices.json now also records, for both cameras, the scope's exact answers to the dew heater questions (supported, on or off) and the fan speed, to find out why the dew heater row says the scope has none.

---

## Version 97: Dew heater On and Off in the Telescope panel
*Restart the app once (new server routes). The page then updates by itself.*

**Added**
- The Telescope panel has a Dew heater row with On and Off buttons and a line that says whether the heater is on. The state is read from the scope when the page opens and once a minute.
- The scope offers the heater as camera actions over Alpaca (GetDewHeaterEnable, SetDewHeaterEnable). Its command format is not documented, so after a switch the app reads the state back to confirm, and tries the other common spellings if the first does not take. If none works it says so and leaves the heater as it was.
- New server routes: GET and POST /api/dew. The simulator has a pretend heater so the buttons can be tried without the scope.

---

## Version 96: The app records what the scope offers over Alpaca
*Restart the app once (Python change).*

**Added**
- Each time the app connects to the scope it now asks, read-only, which Alpaca devices the scope lists, whether any is a switch (where a dew heater would appear, with each switch's name, range and value), and every device's supported actions. The answer is saved to captures/_alpaca_devices.json. Nothing is switched or moved. This is the first step of the dew heater control.

---

## Version 95: Horizon scan rings can go above 65 degrees
*Restart the app once (Python change).*

**Fixed**
- A horizon scan started above 65 degrees ended at once with "no frame" at every stop, because the climb limit was 65. The limit is now 88 degrees, so a ring at 68 degrees (or higher) takes its pictures.

---

## Version 94: Paint the obstructions on a stitched picture of your horizon
*Restart the app once (new server routes). The page then updates by itself.*

**Added**
- Horizon tab: a "Paint obstructions on the stitched picture" button. It opens one flat picture stitched from the horizon scan rings, with compass and altitude lines. Paint over the fence, house and trees with the brush (Erase, brush size and zoom are included).
- "Save as my horizon" turns the painting into your horizon line: the highest painted point in each 2 degree slice of compass. The Sky view shades it and blocked targets are flagged as before.
- The painting is kept on the PC (captures/_horizon/paint_mask.png) and comes back when you reopen the tool.
- New server routes: GET /api/horizon/pano, GET and PUT /api/horizon/mask.

---

## Version 93: Mosaic overlap starts at 40 percent
*The page updates by itself.*

**Changed**
- The Mosaic planner's overlap now starts at 40 percent (it was 20). More shared sky between panels keeps brightness gradients out of the stitch. You can still change it.

---

## Version 92: Shorter, resizable stack list in the Atlas
*The page updates by itself.*

**Changed**
- Atlas: the list of stacks under the map (name, frames, date added) is now a short scroll box instead of as tall as the whole list. Drag its bottom right corner to make it taller or shorter. The "Adding stacks" and "Done" message above the map scrolls and resizes the same way.

---

## Version 91: Wider autofocus search
*The page updates by itself. Restart the app to use the new search.*

**Added**
- Autofocus has a "wide search first" box, on by default. It first measures about 13 points over a much bigger stretch of the focuser (the larger of 25% of its range or four times your sweep), picks the sharpest, then runs your normal fine sweep around it. The last run only measured 890 to 1010, which could miss a best focus outside that range.
- If the sharpest point lands on the edge it re-centres and sweeps again, up to 6 times in wide mode (3 before).
- The final best-focus fit now uses only the evenly spaced fine points, so the wide points cannot pull it off.
- Fix: "Measure existing" skipped frames rated before the uncapped star count (version 87), so old nights kept their 60-star cap. It now re-rates any frame whose record lacks that count.
- If the wide search finds no stars anywhere, it says so and puts the focuser back where it started.

---

## Version 90: Azimuth lines on the dome, and the sky view grid follows the map
*The page updates by itself.*

**Added**
- Dome: an azimuth line from the centre every 15 degrees (before, every 30), brighter at the 8 compass points, with the degrees written just inside the rim at each compass point. Matches the panorama.

**Changed**
- The sky view's "RA / Dec grid" box and the map's "Grid" box are now one setting: ticking either one changes both, so the dome and panorama always match the map. The stars, deep sky, type, magnitude and size filters already acted on the sky view too. The grid is on by default now, like the map's.

---

## Version 89: Compass markings and an RA / Dec grid on the Sky View
*The page updates by itself. Remembering the grid choice between sessions needs an app restart (Python change).*

**Added**
- Panorama: compass names (N, NE, E, SE, S, SW, W, NW) with their degrees under the plot, repeated faintly along the top, and brighter lines at the eight compass points. Before, only N, E, S, W were named and the diagonals were missing.
- "RA / Dec grid" check box next to "Celestial equator" for both the dome and the panorama: a line every 2 hours of right ascension and every 30 degrees of declination, labelled where each line climbs highest. Off by default.

---

## Version 88: Code documentation and lighter polling
*The page updates by itself; the Python changes are comments only, so no restart is needed for them (version 85 to 87 changes still need one).*

**Added**
- Every function and class in the backend now has a plain-language explanation in the code (about 300 were missing one): what it does, what its inputs mean and any trap to know about. Checked by comparing the code before and after: only comments and docstrings changed, no behaviour.
- The page code is documented too: a short comment above each of the ~190 functions in `app.js` and a header explaining how the file is laid out, a comment above every panel in `index.html`, and a header in `style.css`. Only comments were added.

**Changed**
- While the window is hidden or minimised, the page's fast pollers (every 3 seconds or quicker) skip their turn instead of asking the app over and over. They pick up again within a few seconds of the window coming back.
- A profile of the app on real frames found no slow spots in the normal paths: rating a frame takes about 0.3 s, skyline detection 0.2 s, re-stacking one frame about 1 s, and every page request answers in under 100 ms once the files are in the disk cache. Nothing else was changed for speed.

---

## Version 87: Frame rating sees thin cloud (no more 60-star ceiling)
*Needs an app restart (Python change); the page part updates by itself.*

**Fixed**
- The star count used for rating stopped at 60, so a clear sky and a sky with thin cloud both read "60 stars" and rated the same. Each frame now also gets a full star count (up to 1500) and the rating compares that with the night's typical count. In a test, a field that lost half its faint stars rated clearly lower; the old count still said 60.

**Changed**
- The Frames table shows the full count when a frame has one (hover says so). Frames measured before this keep the old capped count and are rated the old way until re-measured; a night is only rated with the new count once nearly all of its frames have it. Use the `measure_frames` tool (or the re-measure option) to upgrade old frames.

---

## Version 86: Launcher so Claude can start, stop and restart the app
*Needs one-time setup on the PC: double-click `install-launcher.bat`. Python change, so the app needs a restart too.*

**Added**
- `launcher.py`: a tiny background helper that starts with Windows. It can only start the app (real scope mode, same as start-real.bat), stop it, and say whether it is running. It listens only on this PC (127.0.0.1:8766) and every command needs the secret key in `launcher_key.txt` (made on first run). It cannot run anything else. Commands are logged in `launcher.log`.
- `install-launcher.bat` / `uninstall-launcher.bat`: add or remove the sign-in task.
- Bridge tools `app_status`, `start_app`, `stop_app` (stop refuses while the playlist runs or the scope is capturing unless forced). `restart_app` still works when the app is up.
- App route `/api/quit`: closes the app cleanly (releases the scope), with the same busy check as restart.

**Notes**
- Claude Desktop needs a restart to see the new bridge tools. The helper only runs while you are signed in to Windows, because the app window needs your desktop.

---

## Version 85: Sky map tiles saved on your PC
*Needs an app restart (Python change). The page part updates by itself.*

**Added**
- The Sky tab background (Milky Way, Gaia, 2MASS, DSS2) now loads through the app. Each tile is saved in the `hips_cache` folder the first time it is shown and read from disk after that, so the map gets faster the more you use it and keeps working with no internet.
- "Save tiles" button next to the background menu: downloads the whole sky at overview detail plus fine detail around the part of the sky you are looking at and around where the telescope points. It runs in the background and shows progress in the line under the map. Size on disk is not limited.
- Aladin Lite itself is saved after its first download (`/lib/aladin.js`), so the Sky tab can start offline. If that fails the page falls back to the internet copy.

**Notes**
- The first time a survey is used the app asks the CDS directory where it lives and remembers it (`hips_cache/_bases.json`). A survey you never opened while online has nothing to show offline.

---

## Version 84: Export part of the Atlas as a JPEG, PNG or FITS file
*The page updates by itself; the file saving needs an app restart (Python change).*

**Added**
- "Select & export" on the Atlas tab: drag a box on the map, pick JPEG, PNG or FITS, press Export. The picture is made at the Atlas's own full resolution (about 2.5 arcsec per pixel), looks exactly like the viewer at full zoom, and follows the brightness slider. Files go to the `exports` folder in the app folder, named with the centre of the box and its size.
- FITS export saves the linear, background-subtracted data as three colour planes (red, green, blue) with a proper sky grid (RA---CAR / DEC--CAR), north up, so Siril, PixInsight and other tools know where every pixel is. It is checked against the Atlas coordinates.
- The bridge has an `export_atlas` tool (centre, size, format) so Claude can make the same files.

**Limits**
- A picture can be up to 120 million pixels, a FITS file up to 40 million. The JPEG is made by the page (quality 95), so no extra program needs installing.

---

## Version 83: Restart the app from a button, or from Claude
*Needs one last manual restart to switch on. After that it restarts itself.*

**Added**
- A "Restart" button in the header closes the app and opens it again with the same settings, so program updates take effect without finding the start file. It asks once; if you confirm, it stops whatever the scope is doing (pictures, the playlist, focusing) and releases it before closing.
- `/api/restart` does the same thing, and the bridge has a `restart_app` tool. It refuses during a capture or a running playlist unless forced, so a night's work is never cut short by accident.
- The new copy waits until the old one has let go of its port before it starts, and the scope is released cleanly first.

---

## Version 82: Automatic skyline, found from your own photos
*Needs an app restart (Python change) and a restart of Claude Desktop (the bridge gained two tools).*

**Added**
- The app now looks for roofs, trees and walls in every light frame it takes. Each frame knows where it points, so a smooth bright or dark patch rising from the bottom of the picture, with no stars in it, is turned into a real compass direction and height. Results are saved in `captures/_horizon/skyline_auto.json` in 2 degree bins, and a bin only counts once three frames agree on it, so one odd frame cannot invent a roof.
- The automatic skyline is joined to the horizon you traced by hand (whichever is higher wins), so the target list marks sky behind your roofline as blocked. It never changes what you traced.
- New `/api/horizon/auto` shows what was found, and `/api/horizon/auto/scan` looks back through frames already on disk (one target or all, every Nth frame). The bridge has matching tools `get_auto_horizon` and `scan_auto_horizon`.

**Changed**
- `horizon_alt` understands automatic points (flagged `auto`): they are treated as isolated bumps and not joined up with a line.

**Known limits**
- A frame that is completely blocked (all dark or all bright, no sky at all) cannot be told apart from thick cloud, so it is not used. Only the edge of a roofline inside a frame is found.

---

## Version 81: Atlas colours no longer wash out busy fields like Orion
*Needs an app restart (Python change). Then Reset the Atlas and add your stacks again, because tiles now remember how bumpy their sky is.*

**Fixed**
- Orion looked orange and streaky in the Atlas while its own stack looked fine. The Atlas used one brightness scale for the whole sky, set by the many quiet fields (Beehive, M81), so the brighter, glowier Orion sky was shown as if it were all signal. Each tile now remembers how bumpy its own sky is, and the display uses that where it is higher than the shared scale. The sky goes back to grey and the nebula keeps its colour.

**Changed**
- Tiles written from now on carry an extra "sky spread" layer (older tiles still draw, with the old scale, until re-added).

---

## Version 80: Claude can take a screenshot of the app
*Needs an app restart (Python change) and a restart of Claude Desktop (the bridge gained a tool).*

**Added**
- New bridge tool `screenshot_app`: Claude can ask for a picture of the app's own window exactly as it looks on screen right now, so it can see what you are describing (the Atlas, the library, a chart, an error). Ask for the pop-out live view window with `window="live"`.
- The picture is taken by the app itself (new `/api/screenshot` and `backend/screenshot.py`), Windows only. The window has to be open and not minimized. It is not saved anywhere; it goes straight back to Claude.
- If Windows paints the window black, the app falls back to copying the pixels from the screen, which needs the window to be visible and not covered by another window.

---

## Version 79: Atlas stitches the panels together all at once and stops turning sky glow orange
*Needs an app restart (Python and config change). After restarting, press Reset and then Add new stacks in the Atlas.*

**Fixed**
- Orion (and any big mosaic) came out solid orange and red in the Atlas, with black patches between panels, even though each stack looked fine on its own. Three things were behind it, and all three are fixed below.
- The Atlas showed colour everywhere, including the faint glow of the sky, so any leftover red showed up as orange. It now shows colour only where there is real signal, exactly as the stack previews do, so a faint sky glow stays grey. This only changes how the map is drawn; nothing stored is touched.
- Panels were matched to their neighbours one after another, so small errors piled up from panel to panel (in the Orion mosaic panel 3 ended up about 240 units too red and panel 4 about 320). Panels added together are now matched in one go, using every overlapping pixel at once, and tiles already in the Atlas stay fixed as the reference. Adding a single panel later still matches it to what is already there.
- The background fit treated the middle of a panel's glow as "object" and ignored it, so each panel kept a big dome of leftover colour. There is a new stronger flattening (level 3) that looks at the darker sky in each block and fits a finer curve, which follows that dome.

**Added**
- Atlas flattening level 3 (the default now, set in config.json as "atlas_flatten": 3). Level 1 is the old gentle tilt, level 2 a curve, level 0 turns it off.
- Frames that are rejected for star trails (see version 78) are left out of the stack before it goes into the Atlas, so restack those panels first.

**Changed**
- Very large, faint nebulosity can be flattened a little by level 3. If you would rather keep it, set "atlas_flatten" to 2 and rebuild.

---

## Version 78: Star trails now lower a frame's rating
*Needs an app restart (Python change).*

**Added**
- Every light frame is now also measured for star stretch (how oval the stars are). Round stars read about 1.05; a frame with wind or tracking trails reads higher.
- Frames with trailed stars are rated 2 (clearly trailed) or 3 (slightly trailed) with the reason shown, so Auto-reject (set to 2) catches them.

**Changed**
- "Measure frames" on a target now also re-measures older frames that have no star-stretch reading, and fills it in without touching the rest of their record.
- Auto-reject is still off until you turn it on in the Frames panel.

---

## Version 77: Strip mosaic (a line between two points)
*Needs an app restart (Python change); the planner screen loads by itself.*

**Added**
- Strip mode in the Atlas mosaic planner. Tick "Strip", press Pick start and click the map, press Pick end and click the map, then Preview. It lays panels along the straight line between the two spots on the map, from the start to the end, each overlapping the next by the overlap you set (in true sky angle, even for tilted lines and lines running far north). "Panels across" 1 is a single row; 2 or 3 make a wider band centred on the line.
- Panels stay square to the sky, like every other mosaic. Dragging the preview moves the whole strip, Add to playlist and Replace playlist work as usual, and the first panel sits on the start point and the last on the end point.

## Version 76: Auto mosaic
*Needs an app restart (Python change); the planner screen loads by itself.*

**Added**
- Auto mode in the Atlas mosaic planner. Tick "Auto: grow outward from the centre", pick a spot (Pick on map, Map centre, or a target), and give either a time budget ("for hours") or a number of panels. It starts with one panel at the spot and adds panels in rings around it, always next to the last one, so the picture grows evenly in every direction. The number of panels is however many fit in the time, counting exposure, downloads and about 75 s per panel for the slew and plate solve (6 hours of 30 frames at 30 s comes to 20 panels).
- The preview, dragging the whole mosaic around, Add to playlist and Replace playlist all work the same as the normal planner. Press Stop on the playlist whenever you like; panels not yet shot just stay in it.

## Version 75: the playlist tells you what it did (and what it skipped)
*Needs an app restart (Python change); the Session log wording loads by itself.*

**Added**
- Every panel in a playlist now leaves a line in the Session log: the plate solve result (attempt and how far off it was), the number of frames it finished ("30 of 30"), and a clear SHORT or SKIPPED line with the reason if something went wrong.
- The Session log shows these messages in plain words.

**Fixed**
- How each panel starts. The camera quietly ignores a start request while the last capture is still winding down, and the old frame count from the previous panel could make the playlist think the new panel was already finished, so it moved straight on. That is the most likely cause of the missing Orion panel 3. The playlist now waits for the camera to be idle, starts, checks the exposures really began, and tries once more before skipping with a note.
- Autofocus chart: points are drawn in focuser order, so a second round no longer draws a long line back to the first round.

## Version 74: drag the mosaic on the Atlas
*Screen changes only (loads by itself; no restart needed).*

**Added**
- The orange mosaic preview on the Atlas can be dragged as one piece. Grab any panel and move the whole template; the RA and Dec centre fields follow, and the panels are re-planned at the new spot with the same width, height, overlap and shooting order. The map doesn't jump while you drag. Then press Add to playlist (or Replace playlist) as before. A plain click on a panel changes nothing.

---

## Version 73: pictures with the bridge answers
*Bridge only. Replace the bridge file and restart Claude Desktop; the app itself is unchanged.*

**Added**
- `get_status`, `get_activity` and `get_queue_state` take `with_image=True`; the answer then carries a picture of the latest frame as well as the text. If there is no frame yet, the text comes back with a note saying so.
- `take_picture(exposure_s, camera)`: one fresh test exposure sent straight back as a picture. Nothing is saved or stacked, so it leaves no stray frames in a target's folder. Not while a capture, the playlist or autofocus is running. The bridge now has 70 tools.

---

## Version 72: bigger catalog and object categories
*Needs one app restart for the back-end changes. The screen changes load by themselves.*

**Added**
- The sky map, sky view and best-targets list now use about 3,900 deep-sky objects instead of 129: the Messier list plus galaxies, clusters and nebulae from the OpenNGC catalogue (NGC and IC, brighter than magnitude 13.5, or big nebulae with no magnitude), including Markarian's Chain, the Eyes, the Rosette and the Orion nebulae. Your brightness and size sliders still decide how many show. New `backend/catalog_ngc.json`, built by `tools/build_catalog.py` (OpenNGC, CC BY-SA 4.0).
- "Show:" category checkboxes above the map: Galaxies, Open clusters, Globular clusters, Nebulae, Planetary nebulae, Supernova remnants and Other, each with a count of how many pass the sliders, plus All and None buttons. They apply to the map, the sky view and the best-targets list, and are remembered between runs.

---

## Version 71: Atlas orientation and automatic position hints
*Tested with the real M81/M82 panel stacks and a stand-in solver. Needs one app restart. Then press Reset in the Atlas and Add new stacks to rebuild it.*

**Fixed**
- Atlas images were placed upside down. ASTAP counts rows from the top of our saved FITS, but the Atlas assumed it counted from the bottom, so every stack was mirrored top to bottom. A single stack looked plausible, but two overlapping panels showed doubled objects (two cores of M81, two of M82). Solved stacks are now placed with the right orientation. Stacks that already carry their own WCS keep the old convention.
- Existing Atlas contents (Orion, M35, the Bode's Galaxy panels) are still mirrored until you reset the Atlas and add the stacks again.

**Added**
- "Add new stacks" now finds each stack's position by itself. It reads the pointing (RA/DEC) saved in the first light frame of the same target and uses it as the plate-solve hint, so solves no longer fail with "No solution found" when no hint is typed. An explicit hint still wins.

---

## Version 70: live updates
*Tested with a stub server and the browser. Needs one app restart to load; after that, page changes reload the window by themselves.*

**Added**
- The open window now follows changes made from anywhere (Claude, the Atlas planner, another window). The server counts every change; the window checks every 1.2 s and re-reads the playlist, log, calibration library, frames, targets, settings, Browse and the Atlas.
- The window reloads itself when the page files (`index.html`, `app.js`, `style.css`) change on disk, so new screen code appears without a restart. Back-end (Python) changes still need an app restart.
- A reload button (⟳) in the header. F5 and Ctrl+R now work in the desktop window.
- `GET /api/rev`.

**Added** (cont.)
- Atlas map shows the Observe tab playlist as numbered cyan panel boxes (new "Playlist" checkbox, on by default), so a mosaic queued from anywhere, including by Claude, appears on the map. "Fit my data" includes them. They update by themselves as the playlist changes.

- The playlist is saved to `playlist.json` next to `user_state.json` every time it changes, and loaded when the app starts, so a restart no longer wipes it.

- Re-stack: stack a target's saved lights again with the current stacker (dark and flat calibration, banding fix, colour balance). Select a target's "lights" folder in Library > Browse and press **Re-stack…**. It uses the most common exposure on file (mixed exposures can't share a stack), runs in the background, and saves a NEW stack beside the old ones; nothing is deleted. New `backend/restack.py`, `POST /api/stack/restack`, `GET /api/stack/restack/state`, and bridge tools `restack_target` and `get_restack_state` (69 tools). Atlas note: the old stack stays in the Atlas until you reset it and add the new one.

**Fixed**
- Playlist started exposing before plate solving and centring had finished. It now waits for the solve after each slew (phase shows "plate solving", up to 6 minutes) and only then takes frames. If the solve fails or times out it carries on and records a `queue_solve_warning` in the session log. The solve is also marked as running the instant the slew starts, so the playlist can't mistake the previous finished solve for this one (`server._run_queue`, `alpaca_link.slew`). Needs an app restart.
- Playlist stopped at once with "SET_SCOPE_SET_TRACK_STATE fail ... pointed below the horizon (0x4ff)" when it was started right after a calibration run. The scope refused "tracking on" while settling, although the target was well above the horizon. Slews now retry tracking up to 4 times, 1.5 s apart, and carry on if it still refuses, since the slew itself turns tracking on (`alpaca_link.slew`). Needs an app restart.
- The playlist on the Observe tab showed stale entries after it was changed or cleared elsewhere.
- Pages are now served with `no-cache`, so a reload picks up new code instead of an old cached copy.
- Library Browse: thumbnails still ran under the Frames card on the Library tab. The column was squeezing the Browse card. Cards keep their size, the thumbnail grid has its own scrolling height, and the tab scrolls (`style.css`).

---

## Version 69: mosaic planner
*Tested with a stub server and the browser on the planner box and playlist; not yet run on a real mosaic.*

**Added**
- Mosaic planner on the Atlas tab. Give it a target (pick a catalogue object or click the map), the area to cover in degrees, and the overlap. It splits the area into overlapping portrait panels (1.35° × 2.4°) and draws them as numbered orange boxes on the map.
- Add to playlist / Replace playlist. Each panel becomes a playlist entry named `<target> P01`, `P02`…, in serpentine order (up one RA column, down the next) so the scope makes the fewest long moves. Each panel keeps its own folder, so its frames stack on their own and drop into the Atlas.
- Shows the panel count, the area actually covered and the total exposure time. Refuses plans over 60 panels.
- New back end `backend/mosaic.py` and route `POST /api/mosaic/plan` (plans only, or queues with `add`/`replace`).

**Changed**
- A planned mosaic is recorded in the session log.

---

## Version 68: full-access bridge
*Not yet loaded in Claude Desktop; restart it after replacing the bridge file.*

**Added**
- The Claude Desktop bridge now covers the whole app (67 tools, up from 7): read everything, look at any saved frame or stack, run the telescope, capture, focus, playlist, calibration frames, live view, stack and Atlas controls.

**Fixed**
- Library Browse: thumbnails ran underneath the Frames panel when Browse sat in a small dock panel. The panel's fixed minimum height pushed the grid past its edge. The grid now fits the panel and scrolls inside it (`style.css`).
- Bridge: `view_file` failed with a Python error (the picture helper's `path` argument clashed with the file path).

**Changed**
- Safety: a slew near the Sun is still refused until the solar filter is confirmed in the app itself, and simulator/real mode switching is not exposed.

---

## Version 67: image quality, library browser, sky map menu
*Tested offline on real Orion frames; not yet run in the live app. Stacks saved before this keep the dark band, so re-stack them.*

**Fixed**
- Dark vertical band down the middle of Orion stacks. The stacker's whole-column banding step erased faint nebulosity running down the frame. It now removes only fine banding, measured on sky pixels (`stacker.prep`).
- The same banding step in the single-frame live preview (`pngutil.debayer_preview`).
- Green colour cast on single frames. The star-based colour balance (`pngutil._star_gains`) found no usable stars when the bright nebula core filled its candidate list and silently applied no correction. It now uses unsaturated local peaks only.
- Sky map full screen: the Targets and Sky view panels no longer show on top (`style.css`).

**Added**
- Dark and flat calibration in the live stacker. New `backend/master_cal.py` builds master dark and per-Bayer-plane master flat frames from the `_calibration` library, caches them, and applies them to every frame before alignment. It removes hot pixels and the roughly 6 percent vignette, and balances the colour channels. On by default.
- Switch for calibration: `POST /api/stack/calibrate`, or `"calibrate_stack": false` in `config.json`. Stack status reports what was applied, and saved stack FITS gain a `CALIBRAT` header.
- Library Browse panel (a tab beside Sky map, Sky view and Horizon): thumbnails of every lights, rejected, stacks, darks, bias and flats file, a folder filter, a night filter, and a full-size viewer with zoom, pan and Prev/Next (arrow keys). New `backend/browse.py` and read-only `/api/browse/*` routes; previews are cached in `captures/_thumbs`.
- "Browse this night" button in the Session log.
- Sky map right-click menu: RA/Dec under the cursor, Slew here, Slew to nearest object, Add to playlist, Show details, Center map here, Copy RA/Dec, Copy degrees.

**Changed**
- `alpaca_link.py` passes the gain along with each frame so the right dark and flat are chosen.

---

## Version 66: sky atlas
*Tested on a synthetic sky only.*

**Added**
- Atlas tab: stitches your saved stacks into one tiled RA/Dec sky map (plate solve, reproject, feather, match background, blend).
- New `backend/atlas.py`, `/api/atlas/*` routes and `tools/atlas_selftest.py`.

**Changed**
- `plate_solve.py` gains `solve_wcs()`.

---

## Versions 60 to 65: UI visuals
**Changed**
- Updated visuals across the app.

## Version 63: live feed
**Added**
- Live feed of incoming frames, the first piece of the horizon tracing flow.

## Version 59: focuser connections
**Fixed**
- Both focusers retry their connection (25 second waits, three tries, then a second pass) and report their own errors in the Devices window.

## Version 58: status check
**Fixed**
- The status check no longer shows "scope busy" during normal image downloads; the live frame count and phase stay current.

## Version 57: live stack enhancement
**Added**
- Trail and hot pixel rejection, background flattening, noise reduction, stretch and colour controls.

## Version 56: mount mode
**Changed**
- Equatorial is the default mount mode.

## Version 55: live stacking
**Added**
- Live stacking like the Seestar app, with a Single frame and Stack view.
- Auto-rejection of frames that do not match.
- Save stack to FITS and PNG.

## Version 54: connection hiccups
**Fixed**
- Tolerates brief connection hiccups; fixed the dead Capture button and periodic disconnects.

## Version 53: weather cloud map
**Added**
- Weather tab cloud map: live GOES satellite imagery plus an hourly cloud forecast slider.

## Version 52: camera connect
**Fixed**
- Longer camera connect timeouts and retries, with clearer errors for the wide camera.

## Version 51: sync after solve
**Fixed**
- Sync after plate solve, so slews land centered (0.07 degrees off on the Pleiades test, down from about 2.8).

## Version 50: panel resizing
**Added**
- Drag-to-resize panels.

## Versions 46 to 49: tabbed layout
**Added**
- Tabbed layout (Observe, Sky, Horizon, Library, Weather).

**Fixed**
- Sky view sizing.
