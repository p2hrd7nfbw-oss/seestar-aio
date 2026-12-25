# Using All-in-One Seestar

## Try it without a telescope

Pick **Simulator** at the top of the window and press **Connect**. The buttons work as they do with a real scope, with made-up stars. The simulator does not save pictures.

## Connect your Seestar

1. Turn the Seestar on. In the Seestar phone app, put it in station mode on the same Wi-Fi network as this PC.
2. In the phone app's advanced settings, turn on **Seestar Alpaca**. It is off by default and can switch off when the scope restarts. Wait about two minutes.
3. Close the phone app, so that only one app controls the scope.
4. Here, pick **Real telescope** at the top and press **Connect**. The first search can take a while.

## Your first picture

1. Open the **Sky** tab. **Targets** lists what is best placed tonight.
2. Click a target, then press **Slew to it**. With ASTAP installed, the app checks where the scope really points and corrects it.
3. Open the **Observe** tab. Under **Autofocus**, press **Run autofocus** while the scope points at a field with many stars.
4. Below the picture, start with 10 seconds, gain 80 and 1 frame, and press **Start capture**.
5. If the stars are sharp, set **Frames** higher. 0 means keep going until you stop it.
6. Press **Live stack** to watch the frames add up, and **Save stack** when you like the result.

## A whole night

1. In the **Sky** tab, click each target and press **Add to queue**.
2. In the **Library** tab, set the frames, exposure, gain and filter of each one under **Sequence playlist**.
3. Press **Run queue**. Keep the app open and the PC awake until it is done.

## Darks

Darks remove sensor noise. In the **Library** tab, under **Calibration**, press **Use capture settings** and then **Shoot darks**. The scope uses its own dark filter, so there is nothing to cover. Shoot new ones when you change exposure or gain, or when the night gets much colder.

## Moon, planets and Sun

Set **Mode** below the picture to Moon, Planet or Sun. It changes the exposure, gain and tracking to a good starting point.

**Never point at the Sun without the solar filter on the scope.** The app asks you before it points near the Sun, but it cannot see whether the filter is on.

## The other tabs

- **Horizon**: mark the trees and buildings around you, so blocked targets are not suggested.
- **Library**: every picture you took, with a quality rating, stacking and the session log.
- **Atlas**: your saved stacks on one map of the sky. It needs ASTAP.
- **Weather**: cloud and wind for the next hours. The forecast covers the United States only.

Your pictures are in the `captures` folder next to the app, sorted by target.

## If something does not work

- **The Seestar is not found**: check station mode, the same Wi-Fi network, and that Seestar Alpaca is still on. If Windows asks, allow Python on private networks. You can also run `setup.bat` again and type the scope's IP address, which the phone app shows.
- **It connects, but pointing is far off**: check your location under **Settings**. Pointing needs a clear view of the stars.
- **"Below its horizon limit"**: open the arm in the phone app first, or pick a higher target.
- **ASTAP not found**: run `setup.bat` again, or type the path to `astap.exe` under **Settings**.
- **Only the Sun and Moon show, no planets**: the planet file did not download. Restart the app with the internet on.
- **The window stays empty or does not open**: install Microsoft's [WebView2 Runtime](https://developer.microsoft.com/microsoft-edge/webview2/), then start the app again.
- **Anything else**: press **Errors** at the top for the messages, or run `setup.bat` again to repair the install.
