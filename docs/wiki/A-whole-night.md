# A whole night

The playlist photographs several targets one after another without you.

## Build the list

1. On the **Sky** tab, press **+** next to a target, or **Add to queue** on its details.
2. On the **Library** tab, find **Sequence playlist**.
3. Set the frames, exposure, gain and filter of each target.
4. Put them in order with **▲** and **▼**. **✕** removes one.

![The playlist](images/playlist.png)

**Choosing an order:** shoot what is setting in the west first, and what is rising in the east last. Drag **Time** on the sky view to check where each one will be.

**How long it takes:** frames times exposure, plus roughly a minute or two per target for moving and centring, plus a few seconds per frame. 180 frames of 10 seconds is half an hour of exposure.

## Before you walk away

- Focus, and check one test frame.
- Turn the **Dew heater** on if the air is damp. It uses more battery.
- Plug in the scope for a long run, or check the battery in the **Telescope** panel.
- Set Windows so that the PC does not sleep, and keep it plugged in.
- Check the [Weather](Weather.md) tab.
- Remove any target that needs the solar filter. The playlist stops if a target is near the Sun.

Then press **Run queue** and leave the app open.

## What happens

For each target the app points, centres with ASTAP, sets the filter, takes the frames and moves on.

- A target that is too low or behind [your horizon](Horizon.md) when its turn comes is **skipped**, not waited for.
- If centring fails, the app takes the pictures anyway and writes a note in the log.
- If the camera does not start after two tries, that target is skipped.
- If a capture fails part way, the playlist stops and shows the reason.

The playlist does not start at a set time and does not park the scope at the end.

## In the morning

Open **Session log** on the **Library** tab. It shows the frames per target, and which ones were skipped and why. **Build missing stacks** then makes a stack for every target that has none.

Pressing **Stop queue** ends the run at any time. Frames already taken are kept.
