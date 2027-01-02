# Desk Tablet

An [Omarchy](https://omarchy.org/) plugin that turns an old Android tablet into a desk
companion for your PC.

![The dashboard, with example data](preview.png)

- **Extra monitor:** a real Hyprland screen you can drag windows onto, with touch.
- **Dashboard:** clock, calendar, weather, PC stats, media, volume, workspaces and app
  buttons, in the colors of the current Omarchy theme. More pages:
  - **Today:** your calendars' agenda, a timer and Pomodoro, and the PC's notifications.
  - **Audio:** a mixer with a fader for each app playing sound.
  - **Deck:** screenshot and recording buttons, and your own macro buttons.
  - **System:** the busiest apps with a button to end one, disks, and Omarchy updates.
  - **Network:** live traffic, latency, connection details and a speed test.
  - **Power:** lock, suspend, reboot or shut down the PC, and the away and night settings.
- **Away lock:** lock the PC and pause media when you leave the desk.
- **Night clock:** a dim clock in place of the dashboard at night.
- **Webcam:** the tablet's front or back camera, as a normal webcam on the PC.
- **Power button:** turn the PC on from the tablet when it is off.
- **Bar widget:** switch between monitor and dashboard, and see the battery and webcam.
- **Phone app:** turn the PC on or off, see its stats, control media, volume and the timer,
  press Deck buttons, use the phone as a trackpad and keyboard, and get the timer's alerts and
  the PC's notifications while you're away from it, at home or away, over
  [Tailscale](https://tailscale.com).

<p><img src="audio.png" alt="The audio page" width="49%"> <img src="power.png" alt="The power page" width="49%"></p>

![The bar widget's card](card.png)

The tablet shows the dashboard until you switch it to monitor mode.

```
Monitor    Hyprland headless output ─▶ Sunshine ─▶ Wi-Fi ─▶ Moonlight on the tablet
Dashboard  dashboard/server.py ◀─▶ USB (adb reverse) ◀─▶ Chrome on the tablet
Webcam     tablet camera ─▶ Chrome's live encoder ─▶ USB ─▶ ffmpeg ─▶ /dev/video10
Power on   dashboard's offline copy ─▶ helper on the tablet ─▶ Wi-Fi ─▶ Wake-on-LAN
Phone      phone app ─▶ Tailscale ─▶ tailscale serve (https) ─▶ dashboard/server.py
Phone, PC off  phone app's offline copy ─▶ Tailscale ─▶ helper on the tablet ─▶ Wake-on-LAN
```

Built and tested on a Lenovo Tab P10 (TB-X705L, Android 8.1, 1920x1200) with an AMD processor
and an NVIDIA graphics card. Other setups should work, but expect to adjust the screen size.

## Requirements

| Needed for | On the PC | On the tablet |
|---|---|---|
| Everything | Omarchy with its Quickshell bar, `android-tools`, `python-gobject`, `python-dateutil`, `python-cryptography`, `wtype` | USB debugging, a USB cable |
| Dashboard | | Chrome |
| Monitor | [Sunshine](https://github.com/LizardByte/Sunshine) | [Moonlight](https://github.com/moonlight-stream/moonlight-android), the same network as the PC |
| Webcam | `ffmpeg`, `v4l2loopback` | Chrome with camera access |
| Turning the PC on | `go` to build the helper, a wired network card with Wake-on-LAN | Wi-Fi on the same network |
| Phone app | `tailscale`; your user in the `input` group for the trackpad | |

The setup installs the PC packages, except Sunshine. The dashboard reads the temperature of AMD
and Intel processors, and shows graphics card stats for NVIDIA only.

## Install

On the tablet, turn on **USB debugging** in Developer options, connect it to the PC and
allow the computer. Install Moonlight for monitor mode. Then, on the PC:

```bash
omarchy install service sunshine   # for monitor mode, if you don't have it yet
omarchy plugin add https://github.com/ramous19/omarchy-tablet --enable
```

Click the tablet icon in the bar and choose **Run setup**. It installs what the tablet needs and
asks for your password only to set up the virtual webcam driver. You can also run `install.sh`
yourself.

For a keyboard shortcut, add this to `~/.config/hypr/bindings.lua`:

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

### Set up turning the PC on

Setup asks whether the tablet may turn the PC on. To say yes later, run `install.sh --wake`. It
builds a small helper that runs on the tablet, and turns on Wake-on-LAN for the PC's wired
connection in NetworkManager.

Your BIOS has to allow it too. Look for **Wake on LAN** (on) and **ErP** (off), usually among the
power settings. An encrypted disk still asks for its password on the PC.

On a tablet rooted with Magisk (with **Shell** allowed under Superuser), the helper starts by
itself whenever the tablet restarts. Without root it stops when the tablet restarts, and when
Android restarts USB debugging, which can happen after you change the tablet's USB mode. The
button is then missing until the PC has seen the tablet again.

### Set up a charge limit (optional, needs root)

A tablet that lives on the charger wears its battery out at 100%. On a tablet rooted with
[Magisk](https://github.com/topjohnwu/Magisk), allow **Shell** under Superuser (the **+** button)
in the Magisk app, then run:

```bash
tablet-monitor charge-limit 80 75
```

Charging stops at 80% and starts again at 75%, also after a restart. The tablet keeps running on
USB power meanwhile, so a full battery only comes down to 80% when it runs unplugged for a while.
Run it again with other numbers to change them. It works on tablets whose charger exposes
`battery_charging_enabled` or `charging_enabled`, as Qualcomm ones do.

### Add your calendars (optional)

The Today page and the calendar on the home page show events from as many calendars as you like,
from any mix of providers. List them in `~/.config/omarchy-tablet/calendars.toml`.

**iCloud (the iPhone's Calendar app), Fastmail, Yahoo, Nextcloud and other CalDAV servers:** add
the account once, and every calendar in it shows up with the color it has on your iPhone.

```toml
[[account]]
provider = "icloud"                # or "fastmail", "yahoo", or url = "https://..." for others
username = "you@icloud.com"        # your Apple Account email
password = "abcd-efgh-ijkl-mnop"   # an app-specific password, not your Apple Account password
# calendars = ["Home", "Work"]     # optional: only these calendars
# password_command = "pass show icloud-calendar"   # instead of password, to keep it out of the file
```

For iCloud, make the app-specific password at [account.apple.com](https://account.apple.com),
under **Sign-In and Security**, **App-Specific Passwords**. Fastmail and Yahoo make them in their
account security settings. Add one `[[account]]` per account.

**Google, Outlook, Proton and others:** add each calendar's private iCal (`.ics`) link.

```toml
[[calendar]]
name = "Personal"
url = "https://calendar.google.com/calendar/ical/.../basic.ics"
color = "#7aa2f7"
```

| Provider | Where to find the link |
|---|---|
| Google | Calendar settings, the calendar, **Integrate calendar**, **Secret address in iCal format** |
| Outlook | Outlook on the web, Settings, Calendar, **Shared calendars**, **Publish a calendar**, the ICS link |
| Proton and others | The calendar's share or export settings, a read-only iCal link |

Google or Outlook calendars that your iPhone also shows don't come through the iCloud account,
so add them with their iCal links.

The dashboard reads the calendars every 15 minutes, or when you tap **Refresh**, and keeps showing
the last copy when one can't be reached. It only reads them, never changes them. The file holds
passwords and private links, so keep it to yourself: `chmod 600 ~/.config/omarchy-tablet/calendars.toml`.

### Make your own buttons (optional)

The Deck page has buttons for screenshots, recording and text from the screen, and a grid of
macro buttons. Copy [`config/deck.toml`](config/deck.toml) to `~/.config/omarchy-tablet/deck.toml`
and change it. Each button can run a program, run a line in bash, type text, press a shortcut,
open a link or switch workspace; the file explains each one. The page picks up changes when you
open it.

### Set up the phone app (optional)

The phone app is a web app you add to your phone's Home Screen. It reaches the PC over
[Tailscale](https://tailscale.com), a private network of your own devices, so it works away from
home too and nothing is opened on your router.

1. Install Tailscale on the PC and sign in, then let your user manage it and publish the app on
   your Tailscale network only:

   ```bash
   omarchy pkg add tailscale
   sudo systemctl enable --now tailscaled
   sudo tailscale set --operator=$USER
   tailscale up
   tailscale serve --bg --https=443 http://127.0.0.1:8779
   ```

   The first `tailscale serve` asks you to turn on Serve and HTTPS for your network, with a link.
2. Install Tailscale on your phone and on the tablet, signed in to the same account. On the
   tablet, turn on **Always-on VPN** for Tailscale in Android's VPN settings, so the phone can
   reach it to turn the PC on.
3. On the tablet's **Power** page, tap **Phones**. It shows the app's address. Open it in Safari on
   the phone, tap **Share**, **Add to Home Screen**, and open **Desk** from the Home Screen.
4. On the tablet, tap **Pair a phone** and type the 6-digit code into the phone. The code works for
   two minutes. Each phone gets its own keys, and **Phones** can remove any of them.

**Play on iPhone** opens [Moonlight](https://apps.apple.com/app/moonlight-game-streaming/id1000551566)
through a Shortcut, as Moonlight has no link of its own: in the Shortcuts app, make one named
`Moonlight` with the single action **Open App**, Moonlight. Add the PC in Moonlight by its
Tailscale name to stream away from home too.

While the PC is off, the app still opens, and **Turn on PC** asks the tablet to wake it. The PC's
disk password, if it has one, still has to be typed on the PC.

**Trackpad & keyboard** on the Home page turns the phone into a trackpad: move with one finger and
tap to click, scroll with two fingers and tap them to right-click, and hold still before moving to
drag. The keyboard button opens the phone's keyboard, which types in any language, and the keys
above the pad add Esc, Tab, arrows and sticky Ctrl, Alt, Shift and Super for shortcuts. Its speed
is set on the More page. It needs your user in the `input` group
(`sudo usermod -aG input $USER`, then log in again).

**Notifications** are turned on from the More page (iOS 16.4 or later, in the Home Screen app).
The phone then gets the timer's alerts, the PC's notifications once you've left it for a few
minutes, and a note when the PC turns on. Each can be turned off, and the PC's notifications can
show only the app's name. **Send a test** checks that they arrive.

To send files, use [LocalSend](https://localsend.org) on both. Away from home, add the PC in
LocalSend's favorites by its Tailscale address, since finding devices only works on the same Wi-Fi.

## Use

Click the tablet icon in the bar for the card, or right-click it to switch modes at once. The bar
is on the tablet's screen too, so you can go back to the dashboard by touch.

| Command | What it does |
|---|---|
| `tablet-monitor toggle` | Switch between monitor and dashboard |
| `tablet-monitor on` / `off` | Go to one of them |
| `tablet-monitor status` | Say whether the monitor is on |
| `tablet-monitor charge-limit 80 75` | Keep the battery between 75% and 80% (rooted tablets) |

- The monitor uses Wi-Fi, so it keeps working when the tablet is unplugged. The dashboard and
  webcam need the cable.
- Leaving monitor mode moves the tablet's windows to the screen closest to it.
- Move between the dashboard's pages with the rail on the left, or swipe sideways.
- The **Today** page lists today's and the coming days' events, runs a timer or a Pomodoro (25
  minutes of focus, 5 of break, a long break every fourth round), and shows the PC's notifications.
  Tap one to go to its app, or the cross to dismiss it on the PC too. A dot on **Today** marks new
  ones, and a finished timer shows a message with a chime and sends a notification.
- The **Deck** page has screenshot (region, window, screen), recording and text-from-screen buttons,
  and your macro buttons. **REC** shows on the rail while the screen is recording.
- The **System** page lists the apps using the most processor or memory. Hold **End** for a second
  to close one. It also shows the disks and whether an Omarchy update is waiting; **Update** opens
  it in a terminal.
- The **Network** page shows traffic, latency to the router and the internet, the connection and a
  speed test against Cloudflare.
- The **Audio** page shows the active output and microphone, lets you switch devices, and sets
  output, mic and app levels up to 150%. Swipe across the fader cards to scroll when they don't fit;
  drag the slider itself up or down to change its level.
- The **Power** page has the actions of Omarchy's system menu. Lock and Screensaver go on a tap;
  Suspend, Log out, Reboot and Shut down need a press held for a second, so a brush can't trigger
  them.
- **Lock when I leave the desk**, on the Power page, is off until you turn it on there. Then the
  front camera watches for movement. Once no one
  has moved in front of it and the PC's keyboard and mouse have been idle for the chosen minutes,
  the dashboard pauses media and locks the PC (it never shuts it down). It needs the bar widget running to know the PC is
  idle. The camera sees movement, not faces, so sitting very still for the whole time counts as
  away.
- **Night clock**, on the Power page: between 23:00 and 07:00, two minutes without a touch turn
  the dashboard into a dim clock. A tap brings it back.
- While the PC is off, the dashboard shows a button to turn it on.
- While the PC is on, the dashboard keeps the tablet's screen on. Once the PC is off, the screen
  turns off after the tablet's usual timeout.
- The tablet has no light sensor, so the dashboard checks the room's light with the front camera
  once a minute and sets the screen brightness from it: full in a lit room, lower in a dim one.
  The limits are `LIGHT` in `index.html`.
- The webcam stops in monitor mode, because it runs inside the dashboard page.
- The camera slows down in a dim room. More light gives a smoother picture.
- Monitor mode keeps the graphics card awake, about 25 W on an RTX 4070 SUPER.

## Change it

| File | What it is |
|---|---|
| `dashboard/index.html` | How the dashboard looks and behaves |
| `dashboard/server.py` | PC stats, and the commands behind the buttons (`APPS`, `COMMANDS`) |
| `dashboard/calendars.py` | Reads the iCal links and CalDAV accounts in `calendars.toml` |
| `dashboard/notices.py` | Keeps the PC's recent notifications |
| `dashboard/machine.py` | Apps, disks and updates for the System page |
| `dashboard/network.py` | Traffic, latency and the speed test for the Network page |
| `config/deck.toml` | The Deck page's buttons, until you copy it to `~/.config/omarchy-tablet` |
| `dashboard/sw.js` | Keeps a copy of the dashboard on the tablet for when the PC is off |
| `dashboard/phone.html` | The phone app |
| `dashboard/phones.py` | Pairing phones, and their keys |
| `dashboard/pointer.py` | The phone's trackpad and keyboard, as a virtual device on the PC |
| `dashboard/push.py` | Notifications to the phones, with Web Push |
| `dashboard/phone-sw.js` | Keeps a copy of the phone app on the phone for when the PC is off |
| `helper/main.go` | The tablet's helper that turns the PC on, for the dashboard and paired phones |
| `helper/wake.html` | The helper's page that a paired phone opens to turn the PC on |
| `tablet/charge-limit.sh` | The rooted tablet's boot script that stops charging at the limit |
| `tablet/desk-helper.sh` | The rooted tablet's boot script that starts the helper |
| `bin/tablet-monitor` | Switching between monitor and dashboard |
| `plugin/BarWidget.qml` | The bar icon and its card |
| `plugin/i18n/` | The widget's text, one file per language |

To work on a checkout of your own, link it in and run its setup:

```bash
git clone https://github.com/ramous19/omarchy-tablet ~/Work/omarchy-tablet
ln -s ~/Work/omarchy-tablet ~/.config/omarchy/plugins/io.github.ramous19.tablet
~/Work/omarchy-tablet/install.sh
omarchy plugin enable io.github.ramous19.tablet
```

| After changing | Run |
|---|---|
| `index.html` | `tablet-monitor dashboard` |
| `phone.html` | Close and reopen the app on the phone |
| `helper/main.go` or `wake.html` | `install.sh --wake` |
| `server.py` or another `.py` file | `systemctl --user restart desk-dashboard` |
| anything in `plugin/` | `omarchy restart shell` |

## Remove

```bash
tablet-monitor off
adb shell "su -c 'pkill -x desk-helper; rm -f /data/adb/service.d/desk-helper.sh /data/adb/desk-helper.conf'"  # rooted tablet
adb shell 'pkill desk-helper; rm -f /data/local/tmp/desk-helper'
systemctl --user disable --now desk-dashboard
rm ~/.local/bin/tablet-monitor ~/.local/share/desk-dashboard
rm ~/.config/systemd/user/{desk-dashboard,sunshine-tablet}.service
omarchy plugin remove io.github.ramous19.tablet
sudo rm /etc/modprobe.d/tablet-camera.conf /etc/modules-load.d/tablet-camera.conf
```

If you let the tablet turn the PC on, also delete `~/.local/share/omarchy-tablet` and run
`nmcli connection modify "<your wired connection>" 802-3-ethernet.wake-on-lan default`.

If you set up the phone app, run `tailscale serve --https=443 off`, and remove Tailscale if you
don't use it otherwise: `sudo systemctl disable --now tailscaled`, `omarchy pkg remove tailscale`.

If you set a charge limit, remove it with
`adb shell "su -c 'rm /data/adb/service.d/charge-limit.sh /data/adb/charge-limit.*'"` and restart
the tablet.

Your settings and pairings stay in `~/.config/omarchy-tablet` and `~/.config/sunshine-tablet`
until you delete those folders.

## Privacy

- The dashboard listens on `127.0.0.1` only, and refuses requests from other websites.
- Buttons can only run the commands listed in `server.py`.
- The helper on the tablet accepts requests from the dashboard only. It can check whether the PC is
  on and send the signal that turns it on, nothing else.
- The bar widget asks the dashboard for its status only while its card is open. To tell the
  dashboard whether the PC is in use, it reports how long the keyboard and mouse have been idle,
  never what was typed.
- The light check and the away check read the camera's picture on the tablet and send only a
  brightness level, or "away", to the PC, never a picture.
- The Network page contacts Cloudflare for your public address, once every 10 minutes while the
  page is open, and for the speed test only when you start it. The calendars are read from their
  own links and servers, over https, and only read.
- The dashboard keeps your last 40 notifications in memory to show them, and nowhere else.
- The phone app's port listens on `127.0.0.1` only, and `tailscale serve` is the only way in: it
  adds HTTPS and admits only devices signed in to your Tailscale account. Each request also needs a
  paired phone's key, and phones can't use the tablet's own actions (pairing, its screen, its
  camera). The PC keeps only SHA-256 hashes of the keys, in `~/.config/omarchy-tablet/phones.json`.
- The helper on the tablet answers phones only from Tailscale addresses, and only with a paired
  phone's wake key. Removing a phone removes its key from the tablet too.
- Notifications to a phone are encrypted on the PC for that phone alone and delivered by its push
  service (Apple's, for an iPhone), which can't read them. They're sent only as things happen, and
  only to the push services of Apple, Google, Mozilla and Microsoft. The PC's signing key is in
  `~/.config/omarchy-tablet/push-key.pem`.
- The trackpad's virtual mouse and keyboard exist only while a paired phone has it open, and go
  away within 40 seconds of the phone going quiet. It can type anything, so pair only your own
  phones.
- Your tablet's serial number, passwords and pairing keys stay in `~/.config/omarchy-tablet`
  and `~/.config/sunshine-tablet`, outside this repo.

## License

[MIT](LICENSE)
