# Your pictures

The **Library** tab shows everything on disk. The files are in the `captures` folder next to the app:

```
captures/
  M31/
    lights/     every frame you took
    rejected/   frames that were set aside
    stacks/     saved stacks
  _calibration/ darks, flats and bias, shared by all targets
```

FITS files hold the full data and open in programs such as Siril and PixInsight. PNG files open anywhere and are the ones to share.

## Browse

Set **show** to Stacks, Lights or Calibration, then pick a folder and a night. Click a picture to enlarge it and use the arrow keys to step through.

It starts on calibration frames, so change **show** if you do not see your pictures.

## Frame ratings

Each new frame gets one to five stars, compared with the other frames of that target that night. Ratings start after three frames. A low rating names the reason: fewer stars usually means cloud or dew, and soft stars mean focus.

- Open **Show every frame of this target** to reject or restore frames one by one.
- **auto-reject** sets bad frames aside as they arrive. Nothing is deleted.
- A red warning at the top means that the last three frames were all poor. Look at the sky and the lens.

## Stack again

- **Re-stack…** appears when you show the lights of one target. It makes a new stack from the saved frames, for example after you rejected some or added darks. The old stack stays.
- **Build missing stacks** does it for every target that has no stack yet.
- Frames from several nights of the same target are stacked together. One stack uses one exposure length, the one you used most.

## Session log

What you shot each night, what went wrong, and the total time per target over all nights.

## Free up space

Open **Target folders (delete)** to see the size of each target. **Delete…** removes that folder, **for good**: it does not go to the Recycle Bin. Copy the stacks you like somewhere else first.

## Back up

Copy the `captures` folder. Add `atlas` if you use the Atlas, and `config.json` and `user_state.json` for your settings, favourites and horizon.
