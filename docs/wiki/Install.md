# Install

You need a 64-bit Windows 10 or 11 PC and an internet connection.

1. On the repository's main page press **Code**, then **Download ZIP**.
2. Right-click the ZIP and choose **Extract All**. Do not run the app from inside the ZIP.
3. In the extracted folder, double-click `setup.bat`. If Windows warns about an unknown publisher, choose **More info**, then **Run anyway**.
4. Answer the four questions below. Press Enter to accept the answer in [brackets].

If the PC has no Python, setup offers to install it first.

## The four questions

1. **Where do you observe from?** Type a town, a postal code or your coordinates. The app needs this to know what is up in your sky. A town or postal code is sent to open-meteo.com to look it up. Your location is saved in `config.json` on your PC, and the app sends it to the weather services to get your forecast.
2. **Your Seestar.** Pick your Seestar or the simulator. You can switch later at the top of the window. If you pick the Seestar, setup can search the network for it.
3. **How is it mounted?** Flat on its tripod is alt-az, the way it comes. Tilted on a wedge is equatorial.
4. **ASTAP.** A free program that recognises star fields. Say yes: the app uses it to centre targets exactly and to build the Atlas. You click through two installers, one for ASTAP and one for its star database. Keep the folders they suggest.

Setup then downloads what the app needs, which takes a few minutes the first time.

## Open the app

Double-click `start.bat`. The app opens in the mode you used last. Switch between **Real telescope** and **Simulator** in the menu at the top of the window.

The black window that opens with the app belongs to it. Closing it closes the app.

## Change your answers or repair the install

Run `setup.bat` again. It offers your earlier answers, and it does not touch your pictures.

## Update to a newer version

1. Close the app.
2. Download the new ZIP and extract it over the old folder, replacing files when Windows asks. Your settings and pictures are not in the ZIP, so they stay.
3. Run `setup.bat` once, in case the new version needs something extra.

## Remove it

Move your `captures`, `atlas` and `exports` folders somewhere safe, then delete the app's folder. Python and ASTAP are separate programs; remove them in Windows Settings if nothing else uses them.

Next: [Connect your Seestar](Connect-your-Seestar.md)
