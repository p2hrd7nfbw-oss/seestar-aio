# Troubleshooting

Start with **Errors** at the top of the window. It lists what went wrong, in words.

## Installing and starting

| Problem | Try |
| --- | --- |
| Windows blocks `setup.bat` | Choose **More info**, then **Run anyway** |
| Setup cannot install Python | Install it from [python.org](https://www.python.org/downloads/), then run `setup.bat` again |
| The window stays empty or does not open | Install Microsoft's [WebView2 Runtime](https://developer.microsoft.com/microsoft-edge/webview2/) |
| "The app could not start" | Run `setup.bat` again. It repairs the install |
| It worked before and now does not start | Check that it is not already open. Otherwise change `port` in [config.json](Settings.md) |

## Connecting

| Problem | Try |
| --- | --- |
| The Seestar is not found | Check station mode, the same Wi-Fi, and that **Seestar Alpaca** is still on. See [Connect your Seestar](Connect-your-Seestar.md) |
| It worked yesterday | The scope may have restarted with Alpaca switched off, or its IP address changed. If you typed an address in setup, run `setup.bat` again |
| Contact is lost during the night | Move the scope closer to the router, or add a Wi-Fi extender near it |
| One device shows an error | Press **Devices**, then **Reconnect all** |

## Pointing

| Problem | Try |
| --- | --- |
| "Below its horizon limit" | Open the arm in the phone app, or pick a higher target |
| It points far off | Check your location in **Settings**. Pointing also needs a clear view of the stars |
| "Solve failed" | Usually cloud, poor focus or a missing star database. Focus, then install the database with `setup.bat` |
| "Correction … solve may be bad" | The scope was more than 5 degrees off. Slew again. If it repeats, check your location and that the scope stands level |
| ASTAP not found | Run `setup.bat` again, or type the path to `astap.exe` in **Settings** |

## Pictures

| Problem | Try |
| --- | --- |
| Stars are fat or like rings | [Focus](Focusing.md) again |
| Stars are streaks | Shorten the exposure, and check for wind and a firm tripod |
| Fewer and fewer stars | Cloud or dew. Look at the lens and turn on the dew heater |
| The live stack does not grow | The frames have too few stars to line up. Check cloud and focus |
| The picture is all white | Shorten the exposure or lower the gain |
| The Library is empty | The simulator saves no pictures. With the real scope, change **show** from Calibration to Lights |

## The rest

| Problem | Try |
| --- | --- |
| Only the Sun and Moon show, no planets | The planet file did not download. Restart the app with the internet on |
| The sky map does not load | It needs the internet. The sky view below it works without |
| The target list is empty | Raise **Brighter than mag** and press **All** on the [Sky tab](Finding-targets.md) |
| No forecast | It only covers the United States. The cloud map's forecast works everywhere |
| Something is stuck | Press **Restart** at the top. It stops what is running, so press **Connect** again afterwards |

## Report a problem

If none of this helps, open an issue on the repository. Say what you pressed, what you expected and what happened, and copy the text from **Errors**. Remove your location and IP address before you post.
