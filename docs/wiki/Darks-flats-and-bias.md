# Darks, flats and bias

Calibration frames remove flaws that come from the camera, not the sky. They are optional. **Darks are worth it first.**

| Kind | Removes | When to make them |
| --- | --- | --- |
| Darks | Hot pixels and sensor glow | Once per exposure and gain, and again when it gets much colder or warmer |
| Flats | Dark corners and dust rings | When you see them, for each filter you use |
| Bias | A small offset inside the flats | Once per gain, only if you make flats |

All of it is on the **Library** tab, under **Calibration**, with the scope connected. The app then uses matching frames by itself when it stacks.

## Darks

1. Set the exposure and gain you use for your pictures on the **Observe** tab.
2. Under **Calibration**, press **Use capture settings**, then **Shoot darks**.

The scope uses its own dark filter, so there is nothing to cover. 30 frames of 10 seconds takes several minutes. A good time is the end of the night, while the scope is still cold.

## Flats

1. Put an even light over the lens, such as a tablet showing a white screen.
2. Pick the filter and set the same gain as your pictures.
3. Tick **The light source is over the lens** and press **Shoot flats**.

The app finds the exposure by itself. If it reports that it cannot reach half brightness, make the light brighter or dimmer.

## Bias

Set the gain and press **Shoot bias**. It takes very short frames with the dark filter.

## Check that they match

**On file** lists what you have. **Your lights vs the library** shows a tick or a cross for each kind of picture you took. Darks must have the same exposure and gain, and should be within 5 °C.

The stacker picks darks by exposure and gain only. If the temperature shows a cross, shoot new ones.
