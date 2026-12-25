# Your first picture

Do this after dark, with a clear view of the sky and the scope [connected](Connect-your-Seestar.md).

## 1. Point at something

1. Open the **Sky** tab. **Targets** lists what is best placed right now.
2. Click a name. Its details open below the list.
3. Press **Slew to it**.

With ASTAP installed, the app takes a short picture after the move, works out where the scope really points, and corrects it until the target is centred. The **Telescope** panel shows how that is going. Wait for it to finish.

**Abort slew** at the top stops the movement at any time. It also stops a running playlist.

## 2. Focus

On the **Observe** tab, under **Autofocus**, press **Run autofocus**. It needs a field with plenty of stars. See [Focusing](Focusing.md) if it fails.

## 3. Take a test frame

The row below the picture holds the camera settings. Start with:

| Setting | Start with | What it does |
| --- | --- | --- |
| **Mode** | Deep sky | Switches the other boxes to suit the target |
| **Exp (s)** | 10 | Seconds per frame. Longer collects more light, but stars may trail |
| **Gain** | 80 | Amplification. Higher shows faint things sooner and burns out bright ones sooner |
| **Frames** | 1 | How many to take. 0 means keep going until you stop it |
| **Filter** | See below | Which built-in filter to use |
| **Target** | Leave empty | Names the folder. Empty uses the target's own name |

Press **Start capture**. When the frame appears, press **Enlarge** and look at the stars. They should be small and round.

**Which filter?**

- **LP (dual-band)** suits glowing gas clouds such as the Orion Nebula, and helps under city lights.
- **IR (UV/IR cut)** suits galaxies, star clusters and anything where natural star colour matters.
- **Dark** blocks the light. Do not use it for pictures.

## 4. Take many frames

One frame looks noisy. The picture comes from adding many together.

1. Set **Frames** to 60, or to 0 to keep going.
2. Press **Start capture**.
3. Press **Live stack** above the camera settings and watch the picture improve.
4. When you like it, press **Save stack**.

Ten minutes shows a bright target well. Faint ones gain from an hour or more.

## Where it went

In the `captures` folder next to the app, in a folder named after the target. The **Library** tab shows the same files. See [Your pictures](Your-pictures.md).

Next: [Live stacking](Live-stacking.md) or [A whole night](A-whole-night.md)
