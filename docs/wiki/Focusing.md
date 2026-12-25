# Focusing

The controls are in the **Focus** panel on the **Observe** tab. Stop any capture first: the focuser does not move while pictures are being taken.

## Autofocus on stars

1. Point at a field with many stars. A star cluster or the Milky Way works well.
2. Press **Run autofocus** and wait.

The app takes a picture at several focus positions, measures the star size in each, and moves to the sharpest. The size is called HFR, and lower is sharper.

![A finished autofocus run: the lowest point of the curve is best focus](images/focus.png)

A good run draws a V or U shape with the lowest point inside it. **Return to** puts the focuser back where it started.

**When to repeat it:** at the start of each night, when the temperature has changed noticeably, and when the frame ratings mention soft stars.

| Setting | Normal | Change it when |
| --- | --- | --- |
| **step** | 10 | The curve is flat: raise it |
| **each side** | 6 | The lowest point is at the edge: raise it |
| **exp s** | 2 | It finds no stars: raise it |
| **wide search first** | On | You are already close to focus: turn it off to save time |

## By hand

The **-100** to **+100** buttons move the focuser. **go to** moves to a position you type, which is useful if you wrote down a good one.

## In daylight

**Daytime focus** sharpens on a distant landscape instead of stars. Point at something far away with detail and keep the exposure very short, such as 0.001 s. Never point near the Sun. Focus on stars again after dark.

## "No stars detected"

Usually cloud, too few stars, or focus that is very far off. Check the latest exposure, move to a richer field, and raise **exp s** to 4 or 5. The focuser returns to where it started after a failed run.
