# Live stacking

Each frame is faint and noisy. Stacking lines the frames up on their stars and averages them, so the noise drops and the target stays. The app does this while you shoot.

## Watch it

On the **Observe** tab, press **Live stack** to see the stack, and **Single frame** to see the latest exposure. **Stack as frames arrive** must be ticked.

- **Reset stack** throws the stack away and starts over. Your saved frames are not touched.
- **Save stack** writes two files into the target's `stacks` folder: a FITS file with the clean data for other programs, and a PNG that looks like the screen.
- **A new target starts a new stack.** The old one is not saved by itself, so press **Save stack** before you move on. If you forget, your frames are still on disk and can be [stacked again](Your-pictures.md).

## Improve the picture

These controls change what you see and the saved PNG. They never change your frames or the FITS file, so try them freely.

| Control | Use it for |
| --- | --- |
| **Background** | Sky glow or a bright corner. Try Mild first: Strong can flatten large, faint nebulae |
| **Noise reduction** | Grain. High also softens fine detail |
| **Star reduction** | Letting a nebula stand out from a crowded field |
| **Stretch** | How strongly faint parts are brightened |
| **Colour** | More vivid colour |
| **Colour calib.** | A colour tint that is left over |
| **Protect bright cores** | A burnt-out middle, such as the centre of the Orion Nebula |
| **Sharpen** | A gentle sharpening at the end |
| **Levels…** | Setting black, middle and white by hand. **Auto** is a good start |

**A good order:** Background to Mild, then Stretch, then Noise reduction to Low, then Colour.

**Reject trails/outliers** is different. It works while stacking and leaves out satellite and plane trails, so keep it on.

## Calibration

If you have [darks and flats](Darks-flats-and-bias.md) with the same exposure, gain and filter, the stack uses them by itself.

## If frames are not added

The app cannot line up a frame with too few stars. Check for cloud, dew and focus.
