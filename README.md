# Omarchy Tablet

Turns an old Android tablet into a desk companion for an [Omarchy](https://omarchy.org/) PC.

![The dashboard, with example data](preview.png)

- **Extra monitor:** a real Hyprland screen you can drag windows onto, with touch.
- **Dashboard:** clock, calendar, weather, PC stats, media, volume, workspaces and app
  buttons, in the colors of the current Omarchy theme.
- **Webcam:** the tablet's front or back camera, as a normal webcam on the PC.

The tablet shows the dashboard until you switch it to monitor mode.

```
Monitor    Hyprland headless output ─▶ Sunshine ─▶ Wi-Fi ─▶ Moonlight on the tablet
Dashboard  dashboard/server.py ◀─▶ USB (adb reverse) ◀─▶ Chrome on the tablet
Webcam     tablet camera ─▶ Chrome's live encoder ─▶ USB ─▶ ffmpeg ─▶ /dev/video10
```

Built and tested on a Lenovo Tab P10 (TB-X705L, Android 8.1, 1920x1200) with an NVIDIA PC.
Other tablets should work, but expect to adjust the screen size.

## Install

On the tablet, turn on **USB debugging** in Developer options, connect it to the PC and
allow the computer. Install [Moonlight](https://github.com/moonlight-stream/moonlight-android)
for monitor mode. Then, on the PC:

```bash
omarchy install service sunshine   # for monitor mode, if you don't have it yet
git clone https://github.com/ramous19/omarchy-tablet ~/Work/omarchy-tablet
~/Work/omarchy-tablet/install.sh
```

`install.sh` links this checkout into place, so keep the folder where it is. It asks for your
password only to set up the virtual webcam driver.

Add a shortcut to `~/.config/hypr/bindings.lua`:

```lua
o.bind("SUPER + CTRL + M", "Tablet monitor on/off", "tablet-monitor toggle")
```

### Set up the monitor

1. Run `tablet-monitor on`, then place the `TABLET` screen. Either save a layout in your
   display manager while it is on, or add this to `~/.config/hypr/monitors.lua`:

   ```lua
   hl.monitor({ output = "TABLET", mode = "1920x1200@60", position = "auto-right", scale = 1.5 })
   ```

   Keep every screen at a position of 0 or more. Sunshine ignores negative positions when it
   maps touches, so they would land in the wrong place.
2. In Moonlight's settings, choose the native resolution and turn off
   "Use the touchscreen as a trackpad".
3. Tap **Desk Tablet** in Moonlight. Enter the PIN it shows at <https://localhost:48990>, using
   the name and password in `~/.config/sunshine-tablet/web-login`.

This runs a second Sunshine next to your normal one, with its own port, pairings and settings.

### Set up the webcam

Tap **Camera** on the dashboard and allow the camera when Chrome asks. The webcam appears as
**Tablet Camera** while it is on.

## Use

| Command | What it does |
|---|---|
| `tablet-monitor toggle` | Switch between monitor and dashboard |
| `tablet-monitor on` / `off` | Go to one of them |
| `tablet-monitor status` | Say whether the monitor is on |

- The monitor uses Wi-Fi, so it keeps working when the tablet is unplugged. The dashboard and
  webcam need the cable.
- The webcam stops in monitor mode, because it runs inside the dashboard page.
- The camera slows down in a dim room. More light gives a smoother picture.
- Monitor mode keeps the graphics card awake, about 25 W on an RTX 4070 SUPER.

## Change it

| File | What it is |
|---|---|
| `dashboard/index.html` | How the dashboard looks and behaves |
| `dashboard/server.py` | PC stats, and the commands behind the buttons (`APPS`, `COMMANDS`) |
| `bin/tablet-monitor` | Switching between monitor and dashboard |

A change to `index.html` shows up when the page reloads (`tablet-monitor dashboard`). After
changing `server.py`, run `systemctl --user restart desk-dashboard`.

## Privacy

- The dashboard listens on `127.0.0.1` only, and refuses requests from other websites.
- Buttons can only run the commands listed in `server.py`.
- Your tablet's serial number, passwords and pairing keys stay in `~/.config/omarchy-tablet`
  and `~/.config/sunshine-tablet`, outside this repo.

## License

[MIT](LICENSE)
