# Seestar Claude Desktop bridge (full access, v2)

Lets Claude Desktop see and operate the Seestar app directly: read scope status, device errors, the sky and
targets, the playlist, the library and any frame or stack as a picture, and also run the telescope, capture,
focus, calibration and the Sky Atlas. It wraps the app's existing local HTTP API; it adds no new control path,
so every action goes through the same checks as the app's own buttons.

Two things are deliberately left out: confirming the solar filter (a slew near the Sun is refused until you
confirm in the app itself) and switching between simulator and real-scope mode.

## Setup

1. Install the dependencies (this pins `mcp` below 2.0 — version 2 renamed `FastMCP` to `MCPServer` and
   changed its API, so pinning keeps this script working across an `mcp` upgrade):

   ```
   pip install -r requirements.txt
   ```

2. Make sure the Seestar app itself is runnable (this bridge talks to it over HTTP; it does not start
   it — run the app separately, the same way you already do).

3. Open Claude Desktop's config file:
   - Windows: `%APPDATA%\Claude\claude_desktop_config.json`
   - macOS: `~/Library/Application Support/Claude/claude_desktop_config.json`

   Add an entry under `"mcpServers"` (create that key if it isn't there yet):

   ```json
   {
     "mcpServers": {
       "seestar": {
         "command": "python",
         "args": ["C:/path/to/seestar-app/mcp-bridge/seestar_bridge.py"]
       }
     }
   }
   ```

   Use the real path to this file on your computer. If the app runs on a different port or a different
   machine than the default `http://127.0.0.1:8765`, add an `"env"` entry:

   ```json
   "env": { "SEESTAR_APP_URL": "http://127.0.0.1:8765" }
   ```

4. Optional: double-click `install-launcher.bat` in this folder. It lets Claude start and stop the app, and starts
   with Windows. `uninstall-launcher.bat` removes it.

5. Restart Claude Desktop. Start the Seestar app before you ask Claude about it — the bridge has
   nothing to read until the app is running.

## What Claude can do with it (70 tools)

**See and read**
- `get_status`, `get_devices`, `get_activity` (`get_status`, `get_activity` and `get_queue_state` take `with_image=True` to send a picture of the latest frame too), `get_config`, `get_camera_info`, `get_focus_state`, `get_daytime_focus_state`, `get_solve_status`, `get_live_state`, `get_horizon_state`
- `get_targets`, `search_catalog`, `get_weather`, `get_solar_system`
- `get_queue`, `get_queue_state`, `get_session_log`, `get_calibration_library`, `get_calibration_state`, `get_frames`, `get_stack_status`
- `browse_groups`, `browse_list`, `get_atlas_info`, `get_atlas_stacks`, `get_atlas_state`
- `look_at_sky`, `look_at_live_view`, `take_picture` (one fresh test exposure sent straight back; nothing saved), `view_file` (a picture of any saved frame, stack or calibration frame), `screenshot_app` (a picture of the app's own window as it looks on screen right now, so Claude can see what you are describing; the window has to be open and not minimized)

**Run the telescope**
- `connect_scope`, `disconnect_scope`, `reconnect_device`, `slew`, `slew_to_object`, `nudge`, `abort_slew`, `set_target_name`, `set_tracking_rate`, `select_camera`
- `start_capture`, `stop_capture`, `focus_move`, `focus_halt`, `start_autofocus`, `stop_autofocus`, `start_daytime_focus`, `stop_daytime_focus`, `start_live_view`, `stop_live_view`
- `set_queue`, `add_to_queue`, `clear_queue`, `run_queue`, `stop_queue`
- `start_calibration` (flats need `light_source_ready`, only after you say a light source is over the lens), `stop_calibration`, `start_horizon_scan`, `stop_horizon_scan`

**Stack, frames and atlas**
- `stack_reset`, `stack_enable`, `stack_reject`, `stack_calibrate`, `stack_save`, `reject_frame`, `measure_frames`, `atlas_add`, `atlas_reset` (needs `confirm`)

After you replace the bridge file, restart Claude Desktop so it picks up the new tools.
