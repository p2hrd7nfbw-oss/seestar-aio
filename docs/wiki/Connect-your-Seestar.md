# Connect your Seestar

## Try it without a telescope

Pick **Simulator** at the top of the window and press **Connect**. The buttons work as they do with a real scope, with made-up stars. The simulator does not save pictures, so the Library stays empty and there is no live stack.

## The real telescope

1. Turn the Seestar on.
2. In the Seestar phone app, put it in **station mode**, on the same Wi-Fi network as your PC.
3. In the phone app's advanced settings, turn on **Seestar Alpaca**. It is off by default, and it can switch off when the scope restarts. Wait about two minutes.
4. Open the arm in the phone app, then close the phone app so that only one app controls the scope.
5. In this app, pick **Real telescope** at the top and press **Connect**.

The first search can take a while. When it works, the label at the top says connected, and the **Telescope** panel on the **Observe** tab shows where it points, its battery and its sensor temperature.

## See what is connected

Press **Devices** at the top. It lists the telescope, the cameras, the focusers and the dew heater, with a reason next to anything that did not connect. **Reconnect all** tries again without restarting.

## When you are done

Press **Disconnect** or close the window. Both stop what is running and release the telescope, so the phone app can take over again. Park the arm and turn the scope off from the phone app.

## If it is not found

Check these in order:

1. Station mode is on, and the PC is on the same network. A guest network often blocks devices from seeing each other.
2. **Seestar Alpaca** is still on in the phone app, and two minutes have passed.
3. Windows allowed Python on private networks when it asked.
4. Run `setup.bat` again, choose **Type its address**, and enter the IP address that the phone app shows.

More in [Troubleshooting](Troubleshooting.md).
