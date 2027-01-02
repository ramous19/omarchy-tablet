#!/usr/bin/python3
"""Desk dashboard for the USB-attached tablet, and the API of the Desk phone app.

Listens on 127.0.0.1 only. The tablet reaches port 8777 through `adb reverse`; paired phones
reach port 8779 through `tailscale serve`, which adds HTTPS and admits only your own devices.
adb picks the tablet from ANDROID_SERIAL, set in ~/.config/omarchy-tablet/config.
"""
import base64
import functools
import glob
import hashlib
import json
import os
import re
import struct
import subprocess
import threading
import time
import tomllib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import unquote, urlparse

from gi.repository import Gio, GLib

from calendars import Calendars
from machine import Machine
from network import Network
from notices import Notices
from phones import Phones
from pointer import Pointer
from push import Push, clean_prefs, valid_subscription

PORT = 8777
PHONE_PORT = 8779
HELPER_KEYS = "/data/local/tmp/desk-helper.keys"
HOME = os.path.expanduser("~")
HERE = os.path.dirname(os.path.abspath(__file__))
TABLET = f"{HOME}/.local/bin/tablet-monitor"
THEME = f"{HOME}/.local/state/omarchy/current/theme/colors.toml"
HOSTS = {f"localhost:{PORT}", f"127.0.0.1:{PORT}"}
CAMERA = "/dev/video10"
MESSAGE_MAX = 4_000_000
INPUT_MESSAGE_MAX = 4000
INPUT_TIMEOUT = 40
SINK, SOURCE = "@DEFAULT_AUDIO_SINK@", "@DEFAULT_AUDIO_SOURCE@"
VOLUME_MAX = 150
CONFIG = f"{HOME}/.config/omarchy-tablet"
SETTINGS = f"{CONFIG}/dashboard.json"
PHONE_APP = f"{CONFIG}/phone-app.json"
DECK = f"{CONFIG}/deck.toml"
DEFAULT_DECK = os.path.join(os.path.dirname(os.path.realpath(__file__)), "..", "config", "deck.toml")
# The dashboard's own settings, changed from the tablet.
DEFAULTS = {
    "away": {"on": False, "lock": True, "pause": True, "minutes": 3},
    "night": {"on": True, "from": 23, "to": 7},
}
IDLE_REPORT = 30

APPS = {
    "browser": ["omarchy", "launch", "browser"],
    "terminal": ["omarchy", "launch", "terminal"],
    "files": ["omarchy", "launch", "files"],
    "discord": ["uwsm-app", "--", "discord"],
    "whatsapp": ["uwsm-app", "--", "WhatsApp.desktop"],
    "youtube": ["uwsm-app", "--", "YouTube.desktop"],
    "steam": ["uwsm-app", "--", "steam"],
    "copilot": ["omarchy", "launch", "or", "focus", "tui", "copilot"],
}
COMMANDS = {
    "mute": ["wpctl", "set-mute", SINK, "toggle"],
    "mic": ["omarchy", "audio", "input", "mute"],
    "night": ["omarchy", "toggle", "nightlight"],
    "dnd": ["omarchy", "toggle", "notification", "silencing"],
    "lock": ["omarchy-system-lock"],
    "monitor": [TABLET, "on"],
    "monitor-off": [TABLET, "off"],
    # The same actions as Omarchy's system menu.
    "screensaver": ["omarchy-launch-screensaver", "force"],
    "suspend": ["systemctl", "suspend"],
    "logout": ["omarchy-system", "logout"],
    "reboot": ["omarchy-system", "reboot"],
    "firmware": ["omarchy-system", "firmware"],
    "shutdown": ["omarchy-system", "shutdown"],
    "shot-region": ["omarchy", "capture", "screenshot", "region"],
    "shot-window": ["omarchy", "capture", "screenshot", "windows"],
    "shot-full": ["omarchy", "capture", "screenshot", "fullscreen"],
    "ocr": ["omarchy", "capture", "text"],
    "update": ["omarchy-launch-floating-terminal-with-presentation", "omarchy-update"],
}
RECORD = ["omarchy", "capture", "screenrecording"]
ICON_DIRS = [f"{HOME}/.local/share/icons", "/var/lib/flatpak/exports/share/icons", "/usr/share/icons"]
DESKTOP_DIRS = [f"{HOME}/.local/share/applications", "/var/lib/flatpak/exports/share/applications",
                "/usr/share/applications"]
ICON_SIZES = ["scalable", "256x256", "512x512", "128x128", "96x96", "64x64", "48x48"]
PLAYER = "org.mpris.MediaPlayer2.Player"
PLAYER_PREFIX = "org.mpris.MediaPlayer2."
bus = Gio.bus_get_sync(Gio.BusType.SESSION)


def out(cmd, timeout=5):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout).stdout
    except (OSError, subprocess.TimeoutExpired):
        return ""


def spawn(cmd):
    proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, start_new_session=True)
    threading.Thread(target=proc.wait, daemon=True).start()


def cached(seconds):
    def wrap(fn):
        lock, box = threading.Lock(), {"at": -1e9, "value": None}

        def inner():
            with lock:
                if time.monotonic() - box["at"] >= seconds:
                    box["value"], box["at"] = fn(), time.monotonic()
                return box["value"]
        return inner
    return wrap


def read(path):
    with open(path) as f:
        return f.read()


def hwmon(*chips):
    for name in glob.glob("/sys/class/hwmon/hwmon*/name"):
        if read(name).strip() in chips:
            return os.path.join(os.path.dirname(name), "temp1_input")
    return None


CPU_TEMP = hwmon("k10temp", "zenpower", "coretemp")
last = {"cpu": None, "net": None}


@cached(1.5)
def system():
    fields = [int(x) for x in read("/proc/stat").split("\n", 1)[0].split()[1:9]]
    idle, total = fields[3] + fields[4], sum(fields)
    prev, last["cpu"] = last["cpu"], (idle, total)
    use = 0
    if prev and total > prev[1]:
        use = 100 * (1 - (idle - prev[0]) / (total - prev[1]))

    mem = dict(re.findall(r"^(\w+):\s+(\d+)", read("/proc/meminfo"), re.M))
    mem_total, mem_free = int(mem["MemTotal"]), int(mem["MemAvailable"])

    down = up = 0
    for line in read("/proc/net/dev").splitlines()[2:]:
        name, data = line.split(":")
        if re.match(r"\s*(en|wl|eth)", name):
            cols = data.split()
            down, up = down + int(cols[0]), up + int(cols[8])
    now = time.monotonic()
    prev, last["net"] = last["net"], (now, down, up)
    net = {"down": 0, "up": 0}
    if prev:
        span = now - prev[0]
        net = {"down": max(0, (down - prev[1]) / span), "up": max(0, (up - prev[2]) / span)}

    return {
        "cpu": {"use": round(use), "temp": round(int(read(CPU_TEMP)) / 1000) if CPU_TEMP else None},
        "mem": {"used": (mem_total - mem_free) / 1048576, "total": mem_total / 1048576},
        "net": net,
    }


@cached(2)
def gpu():
    row = out(["nvidia-smi", "--format=csv,noheader,nounits",
               "--query-gpu=temperature.gpu,utilization.gpu,memory.used,memory.total,power.draw"])
    try:
        *numbers, power = row.splitlines()[0].split(",")
        temp, use, used, total = (float(x) for x in numbers)
    except (IndexError, ValueError):
        return None
    # Many laptops report their power draw as [N/A].
    watts = re.fullmatch(r"\s*([\d.]+)\s*", power)
    return {"temp": round(temp), "use": round(use), "used": used / 1024, "total": total / 1024,
            "power": round(float(watts[1])) if watts else None}


def volume(target):
    text = out(["wpctl", "get-volume", target])
    level = re.search(r"[\d.]+", text)
    return {"level": round(float(level[0]) * 100) if level else 0, "muted": "MUTED" in text}


@cached(1)
def audio():
    return {"out": volume(SINK), "mic": volume(SOURCE)}


def pactl(*args):
    try:
        return json.loads(out(["pactl", "-f", "json", *args]) or "[]")
    except ValueError:
        return []


def pactl_level(entry):
    values = [int(v["value_percent"].rstrip("%")) for v in (entry.get("volume") or {}).values()]
    return round(sum(values) / len(values)) if values else 0


@cached(600)
def desktop_icons():
    """Maps desktop file names, then commands and window classes, to their Icon= line."""
    by_file, by_command = {}, {}
    for folder in DESKTOP_DIRS:
        for path in glob.glob(f"{folder}/*.desktop"):
            try:
                text = read(path)[:20000]
            except (OSError, UnicodeDecodeError):
                continue
            icon = re.search(r"^Icon=(.+)$", text, re.M)
            if not icon:
                continue
            by_file.setdefault(os.path.basename(path)[:-8].lower(), icon[1].strip())
            keys = []
            command = re.search(r"^Exec=(?:\S*env \S+ )?\"?(\S+?)\"?(?:\s|$)", text, re.M)
            if command:
                keys.append(os.path.basename(command[1]))
            wm_class = re.search(r"^StartupWMClass=(.+)$", text, re.M)
            if wm_class:
                keys.append(wm_class[1])
            for key in keys:
                by_command.setdefault(key.strip().lower(), icon[1].strip())
    return by_file, by_command


def icon_file(icon):
    if icon.startswith("/"):
        return icon if icon.endswith((".png", ".svg")) and os.path.isfile(icon) else None
    if not re.fullmatch(r"[\w.+-]{1,100}", icon):
        return None
    for base in ICON_DIRS:
        for size in ICON_SIZES:
            for kind in ("svg", "png"):
                path = f"{base}/hicolor/{size}/apps/{icon}.{kind}"
                if os.path.isfile(path):
                    return path
    for kind in ("svg", "png"):
        if os.path.isfile(f"/usr/share/pixmaps/{icon}.{kind}"):
            return f"/usr/share/pixmaps/{icon}.{kind}"
    return None


icon_paths, icon_guesses = {}, {}


def app_icon(*names):
    """Finds an app's icon and returns a key for /icon, so the page never names a file itself."""
    names = tuple(n.lower() for n in names if n)
    if names not in icon_guesses:
        by_file, by_command = desktop_icons()
        guesses = [lambda n: icon_file(n), lambda n: by_file.get(n), lambda n: by_command.get(n),
                   # Brave's stream says "brave" while its desktop file is brave-origin.
                   lambda n: next((by_file[k] for k in sorted(by_file) if k.startswith(f"{n}-")), None)]
        path = next((icon_file(found) for guess in guesses for name in names
                     for found in [guess(name)] if found and icon_file(found)), None)
        key = None
        if path:
            key = hashlib.sha1(path.encode()).hexdigest()[:16]
            icon_paths[key] = path
        icon_guesses[names] = key
    return icon_guesses[names]


@cached(0.4)
def mixer():
    default = out(["pactl", "get-default-sink"]).strip()
    outputs = [{"name": s["name"], "label": s.get("description") or s["name"], "on": s["name"] == default}
               for s in pactl("list", "sinks")]
    default_input = out(["pactl", "get-default-source"]).strip()
    inputs = [{"name": s["name"], "label": s.get("description") or s["name"], "on": s["name"] == default_input}
              for s in pactl("list", "sources")
              if not s["name"].endswith(".monitor") and (s.get("properties") or {}).get("device.class") != "monitor"]
    apps = []
    for stream in pactl("list", "sink-inputs"):
        p = stream.get("properties") or {}
        if str(p.get("node.name", "")).startswith("omarchy_speaker_tuning"):
            continue
        name = p.get("application.name") or p.get("application.process.binary") or "Unknown"
        apps.append({
            "id": stream["index"], "name": name, "detail": p.get("media.name") or "",
            "level": pactl_level(stream), "muted": bool(stream.get("mute")),
            "icon": app_icon(p.get("application.icon_name"), p.get("application.process.binary"), name),
        })
    return {"outputs": outputs, "inputs": inputs, "apps": apps, **audio()}


@cached(30)
def power():
    can_sleep = subprocess.run(["omarchy-toggle-enabled", "suspend-off"], capture_output=True).returncode != 0 \
        and subprocess.run(["omarchy-sleep-disabled"], capture_output=True).returncode != 0
    seconds = int(float(read("/proc/uptime").split()[0]))
    return {"suspend": can_sleep, "firmware": os.path.isdir("/sys/firmware/efi"),
            "uptime": [seconds // 86400, seconds // 3600 % 24, seconds // 60 % 60]}


@cached(5)
def night():
    try:
        return bool(json.loads(out(["omarchy", "toggle", "nightlight", "--status"]))["enabled"])
    except (ValueError, KeyError):
        return False


@cached(1)
def workspaces():
    try:
        monitors = json.loads(out(["hyprctl", "-j", "monitors"]))
        spaces = json.loads(out(["hyprctl", "-j", "workspaces"]))
    except ValueError:
        return None
    focused = next((m for m in monitors if m["focused"]), None)
    if not focused:
        return None
    slot = lambda n: (n - 1) % 10 + 1
    return {
        "active": slot(focused["activeWorkspace"]["id"]),
        "used": [slot(w["id"]) for w in spaces
                 if w["monitor"] == focused["name"] and w["id"] > 0 and w["windows"]],
    }


weather_now = {}


def weather_loop():
    while True:
        parts = [p.strip() for p in out(["omarchy", "weather", "status"], 30).split("·")]
        temp = re.search(r"-?\d+°\w?", " ".join(parts))
        if temp:
            weather_now.update(
                place=parts[0], temp=temp[0],
                wind=next((p.split(" ", 1)[1] for p in parts if p.startswith("Wind ")), ""),
                icon=out(["omarchy", "weather", "icon"], 30).strip())
        time.sleep(600 if temp else 60)


def dbus(dest, path, iface, method, args=None):
    return bus.call_sync(dest, path, iface, method, args, None, Gio.DBusCallFlags.NONE, 1500, None).unpack()


def media_controls(name, props):
    # Shairport advertises transport controls even when it can't control the sender.
    if name[len(PLAYER_PREFIX):].split(".")[0].lower() == "shairportsync" or not props.get("CanControl"):
        return {}
    toggle = ("CanPause", "Pause") if props["PlaybackStatus"] == "Playing" else ("CanPlay", "Play")
    return {action: method for action, (flag, method) in (
        ("PlayPause", toggle), ("Next", ("CanGoNext", "Next")), ("Previous", ("CanGoPrevious", "Previous"))
    ) if props.get(flag)}


def player():
    names = dbus("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus", "ListNames")[0]
    best, best_rank = None, (False, False)
    for name in names:
        if not name.startswith(PLAYER_PREFIX):
            continue
        try:
            props = dbus(name, "/org/mpris/MediaPlayer2", "org.freedesktop.DBus.Properties",
                         "GetAll", GLib.Variant("(s)", (PLAYER,)))[0]
        except GLib.Error:
            continue
        status = props.get("PlaybackStatus")
        if status not in ("Playing", "Paused"):
            continue
        rank = (status == "Playing", bool(media_controls(name, props)))
        if rank == (True, True):
            return name, props
        if not best or rank > best_rank:
            best, best_rank = (name, props), rank
    return best


def media():
    try:
        found = player()
    except GLib.Error:
        found = None
    if not found:
        return None
    name, props = found
    meta = props.get("Metadata", {})
    art = meta.get("mpris:artUrl") or ""
    if art.startswith("file://"):
        art = f"/art?{abs(hash(art + str(meta.get('xesam:title'))))}"
    elif not art.startswith("https://"):
        art = ""
    artist = meta.get("xesam:artist") or []
    return {
        "player": name,
        "playing": props["PlaybackStatus"] == "Playing",
        "controls": list(media_controls(name, props)),
        "title": meta.get("xesam:title") or name.split(".")[3].capitalize(),
        "artist": ", ".join(artist) if isinstance(artist, list) else str(artist),
        "art": art,
    }


def local_art():
    found = player()
    url = urlparse((found[1].get("Metadata", {}).get("mpris:artUrl") or "") if found else "")
    if url.scheme != "file":
        return None
    path = unquote(url.path)
    if not os.path.isfile(path) or os.path.getsize(path) > 8_000_000:
        return None
    with open(path, "rb") as f:
        data = f.read()
    for magic, kind in ((b"\x89PNG", "image/png"), (b"\xff\xd8\xff", "image/jpeg"), (b"RIFF", "image/webp")):
        if data.startswith(magic):
            return kind, data
    return None


class Camera:
    """Plays VP8 frames from the tablet into the v4l2loopback webcam."""

    def __init__(self):
        self.lock = threading.Lock()
        self.proc = None

    def open(self):
        with self.lock:
            self._kill(self.proc)
            self.proc = subprocess.Popen(
                ["ffmpeg", "-hide_banner", "-loglevel", "error", "-flags", "low_delay",
                 "-probesize", "32", "-analyzeduration", "0", "-f", "ivf", "-i", "pipe:0",
                 "-vf", "scale=1280:720:force_original_aspect_ratio=increase,crop=1280:720,format=yuv420p",
                 "-fps_mode", "passthrough", "-f", "v4l2", CAMERA],
                stdin=subprocess.PIPE, stdout=subprocess.DEVNULL)
            return self.proc

    def close(self, proc):
        with self.lock:
            self._kill(proc)
            if self.proc is proc:
                self.proc = None

    @staticmethod
    def _kill(proc):
        if proc:
            proc.kill()
            proc.wait()


camera = Camera()
pointer = Pointer()


def websocket_messages(stream, limit=MESSAGE_MAX):
    """Yields the payload of each data frame until the browser closes the socket."""
    while True:
        head = stream.read(2)
        if len(head) < 2:
            return
        opcode, length = head[0] & 15, head[1] & 127
        if length == 126:
            length = int.from_bytes(stream.read(2), "big")
        elif length == 127:
            length = int.from_bytes(stream.read(8), "big")
        if opcode == 8 or not head[1] & 128 or length > limit:
            return
        mask, data = stream.read(4), stream.read(length)
        if len(data) < length:
            return
        if opcode <= 2 and length:
            key = (mask * (length // 4 + 1))[:length]
            yield (int.from_bytes(data, "big") ^ int.from_bytes(key, "big")).to_bytes(length, "big")


@cached(2)
def tablet():
    """Status for the bar widget. Without a tablet, adb prints nothing to stdout."""
    battery = dict(re.findall(r"^  (level|status): (\d+)", out(["adb", "shell", "dumpsys", "battery"]), re.M))
    return {
        "connected": "level" in battery,
        "battery": int(battery.get("level", -1)),
        "charging": battery.get("status") in ("2", "5"),
    }


def theme():
    try:
        with open(THEME, "rb") as f:
            return {k: v for k, v in tomllib.load(f).items()
                    if isinstance(v, str) and re.fullmatch(r"#[0-9a-fA-F]{6,8}", v)}
    except (OSError, tomllib.TOMLDecodeError):
        return {}


@functools.lru_cache
def font(style):
    path = out(["fc-match", "-f", "%{file}", f"JetBrainsMono Nerd Font:style={style}"])
    with open(path, "rb") as f:
        return f.read()


def load_settings():
    try:
        with open(SETTINGS) as f:
            saved = json.load(f)
    except (OSError, ValueError):
        saved = {}
    return {group: {key: saved.get(group, {}).get(key, value) if isinstance(saved.get(group), dict) else value
                    for key, value in values.items()} for group, values in DEFAULTS.items()}


settings = load_settings()
SETTING_RULES = {
    "away.on": bool, "away.lock": bool, "away.pause": bool, "away.minutes": (1, 30),
    "night.on": bool, "night.from": (0, 23), "night.to": (0, 23),
}


def change_setting(name, value):
    rule = SETTING_RULES.get(name)
    if rule is bool and type(value) is not bool:
        return False
    if isinstance(rule, tuple) and not (type(value) is int and rule[0] <= value <= rule[1]):
        return False
    if not rule:
        return False
    group, key = name.split(".")
    settings[group][key] = value
    os.makedirs(CONFIG, exist_ok=True)
    with open(f"{SETTINGS}.new", "w") as f:
        json.dump(settings, f, indent=2)
    os.replace(f"{SETTINGS}.new", SETTINGS)
    return True


def notify(title, body="", urgent=False):
    spawn(["notify-send", "-a", "Desk", "-i", "alarm-symbolic", *(["-u", "critical"] if urgent else []), title, body])


class Timer:
    """A countdown, or Pomodoro rounds of 25 minutes of focus and 5 minutes of break."""
    FOCUS, BREAK, LONG_BREAK, ROUNDS = 25, 5, 15, 4

    def __init__(self):
        self.lock = threading.Lock()
        self.kind = self.phase = None
        self.ends = self.paused = None
        self.total, self.round, self.alerts, self.alert = 0, 0, 0, ""

    def begin(self, kind, phase, minutes):
        self.kind, self.phase, self.total = kind, phase, minutes * 60
        self.ends, self.paused = time.time() + self.total, None

    def left(self):
        if not self.kind:
            return 0
        return self.paused if self.paused is not None else max(0, self.ends - time.time())

    def act(self, name, arg):
        with self.lock:
            if name == "timer-start" and type(arg) is int and 1 <= arg <= 600:
                self.round = 0
                self.begin("timer", "timer", arg)
            elif name == "timer-pomodoro":
                self.round = 1
                self.begin("pomodoro", "focus", self.FOCUS)
            elif name == "timer-pause" and self.kind and self.paused is None:
                self.paused = self.left()
            elif name == "timer-resume" and self.kind and self.paused is not None:
                self.ends, self.paused = time.time() + self.paused, None
            elif name == "timer-add" and self.kind and type(arg) is int and 1 <= arg <= 60:
                self.total += arg * 60
                if self.paused is not None:
                    self.paused += arg * 60
                else:
                    self.ends += arg * 60
            elif name == "timer-skip" and self.kind == "pomodoro":
                self.finish(quiet=True)
            elif name == "timer-stop":
                self.kind = None
            else:
                return False
            return True

    def finish(self, quiet=False):
        if self.kind == "timer":
            self.kind, self.alert = None, "Time's up"
            notify("Time's up", "The timer on the desk tablet has finished.", urgent=True)
        elif self.phase == "focus":
            long = self.round % self.ROUNDS == 0
            self.begin("pomodoro", "break", self.LONG_BREAK if long else self.BREAK)
            self.alert = "Take a long break" if long else "Take a break"
            if not quiet:
                notify(self.alert, f"Focus round {self.round} is done.")
        else:
            self.round += 1
            self.begin("pomodoro", "focus", self.FOCUS)
            self.alert = "Back to focus"
            if not quiet:
                notify(self.alert, f"Round {self.round} has started.")
        if not quiet:
            self.alerts += 1

    def loop(self):
        while True:
            with self.lock:
                if self.kind and self.paused is None and time.time() >= self.ends:
                    self.finish()
            time.sleep(0.5)

    def view(self):
        with self.lock:
            return {"kind": self.kind, "phase": self.phase, "left": round(self.left()), "total": self.total,
                    "paused": self.paused is not None, "round": self.round,
                    "alerts": self.alerts, "alert": self.alert}


timer = Timer()


@cached(1)
def recording():
    return subprocess.run([*RECORD, "--status"], capture_output=True).returncode == 0


def deck_buttons():
    """Macro buttons from deck.toml. Each needs a label and one of run, shell, text, keys, url or workspace."""
    path = DECK if os.path.exists(DECK) else DEFAULT_DECK
    try:
        with open(path, "rb") as f:
            entries = tomllib.load(f).get("button", [])
    except (OSError, tomllib.TOMLDecodeError) as e:
        return {"buttons": [], "custom": path == DECK, "error": str(e)[:200]}
    buttons = []
    for entry in entries if isinstance(entries, list) else []:
        if not isinstance(entry, dict) or not isinstance(entry.get("label"), str):
            continue
        kind = next((k for k in ("run", "shell", "text", "keys", "url", "workspace") if k in entry), None)
        value = entry.get(kind)
        valid = {
            "run": isinstance(value, list) and value and all(isinstance(x, str) for x in value),
            "shell": isinstance(value, str), "text": isinstance(value, str),
            "keys": isinstance(value, str) and re.fullmatch(r"[\w]+(\+[\w]+)*", value or ""),
            "url": isinstance(value, str) and re.match(r"https?://", value or ""),
            "workspace": type(value) is int and 1 <= value <= 10,
        }.get(kind)
        if not valid:
            continue
        glyph = entry.get("icon", "f0e1a")
        try:
            glyph = int(glyph, 16) if isinstance(glyph, str) and len(glyph) > 1 else ord(glyph or "?")
        except (TypeError, ValueError):
            glyph = 0xF0E1A
        buttons.append({"label": entry["label"][:30], "icon": glyph, "kind": kind, "value": value,
                        "color": entry.get("color") if isinstance(entry.get("color"), str)
                        and re.fullmatch(r"#[0-9a-fA-F]{6}", entry["color"]) else None})
    return {"buttons": buttons[:40], "custom": path == DECK, "error": None}


KEY_MODS = {"super": "logo", "win": "logo", "logo": "logo", "ctrl": "ctrl", "control": "ctrl",
            "shift": "shift", "alt": "alt", "altgr": "altgr"}


def press_deck(index):
    buttons = deck_buttons()["buttons"]
    if not 0 <= index < len(buttons):
        return False
    b = buttons[index]
    kind, value = b["kind"], b["value"]
    if kind == "run":
        spawn(value)
    elif kind == "shell":
        spawn(["bash", "-c", value])
    elif kind == "text":
        spawn(["wtype", "--", value])
    elif kind == "keys":
        *mods, key = value.split("+")
        mods = [KEY_MODS.get(m.lower()) for m in mods]
        if None in mods:
            return False
        spawn(["wtype", *(a for m in mods for a in ("-M", m)), "-k", key, *(a for m in reversed(mods) for a in ("-m", m))])
    elif kind == "url":
        spawn(["xdg-open", value])
    elif kind == "workspace":
        out(["hyprctl", "dispatch", f"o.workspaces.focus({value})"])
    return True


notices = Notices(lambda entry, image, app: app_icon(entry, image, app), lambda item: forward_notice(item))
calendars = Calendars(os.path.join(CONFIG, "calendars.toml"))
machine = Machine(lambda name: app_icon(name))
network = Network()
phones = Phones(f"{CONFIG}/phones.json", lambda: push_wake_keys_soon())
push = Push(f"{CONFIG}/push-key.pem", phones)


def forward_notice(item):
    """Sends a new PC notification to the phones: timer alerts always, others while you're away."""
    if item["app"] == "Desk":
        return push.notify("timer", item["title"], item["body"], tag="timer", urgent=True)
    title = f"{item['app']}: {item['title']}" if item["title"] else item["app"]
    push.notify("notice", title, item["body"], tag=f"n{item['key']}", urgent=item["urgent"],
                away_for=input_idle_for(), app=item["app"])


def power_loop():
    """Tells the phones the PC is on after it starts or wakes. Time asleep shows up as a jump
    between the clock that counts suspend and the one that doesn't."""
    if float(read("/proc/uptime").split()[0]) < 600:
        push.notify("pc_on", "PC is on", "It has started up.", tag="pc")
    gap = time.clock_gettime(time.CLOCK_BOOTTIME) - time.monotonic()
    while True:
        time.sleep(10)
        now = time.clock_gettime(time.CLOCK_BOOTTIME) - time.monotonic()
        if now - gap > 30:
            push.notify("pc_on", "PC is on", "It has woken from sleep.", tag="pc")
        gap = now
input_state = {"idle": None, "since": 0.0, "heard": 0.0}


def input_idle_for():
    """Seconds since the last keyboard or mouse input on the PC, or None without the bar widget."""
    if time.monotonic() - input_state["heard"] > 3 * IDLE_REPORT + 60:
        return None
    if not input_state["idle"]:
        return 0
    return round(time.monotonic() - input_state["since"] + IDLE_REPORT)


def open_notice(item):
    """Focuses the app a notification came from, or starts it from its desktop file."""
    names = [n.lower() for n in (item["entry"], item["app"]) if n]
    try:
        clients = json.loads(out(["hyprctl", "-j", "clients"]) or "[]")
    except ValueError:
        clients = []
    for client in clients:
        classes = {str(client.get("class", "")).lower(), str(client.get("initialClass", "")).lower()}
        if any(n in c or c in n for n in names for c in classes if c):
            address = client["address"]
            if not out(["hyprctl", "dispatch", f'hl.dsp.focus({{ window = "address:{address}" }})']).strip().startswith("ok"):
                out(["hyprctl", "dispatch", "focuswindow", f"address:{address}"])
            return
    if item["entry"] and any(os.path.exists(f"{d}/{item['entry']}.desktop") for d in DESKTOP_DIRS):
        spawn(["gtk-launch", item["entry"]])


def close_notice(item):
    if item and item.get("id"):
        try:
            dbus("org.freedesktop.Notifications", "/org/freedesktop/Notifications", "org.freedesktop.Notifications",
                 "CloseNotification", GLib.Variant("(u)", (item["id"],)))
        except GLib.Error:
            pass


def pause_media():
    names = dbus("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus", "ListNames")[0]
    for name in names:
        if not name.startswith(PLAYER_PREFIX):
            continue
        try:
            props = dbus(name, "/org/mpris/MediaPlayer2", "org.freedesktop.DBus.Properties",
                         "GetAll", GLib.Variant("(s)", (PLAYER,)))[0]
            if props.get("PlaybackStatus") == "Playing" and "Pause" in media_controls(name, props).values():
                dbus(name, "/org/mpris/MediaPlayer2", PLAYER, "Pause")
        except GLib.Error:
            continue


def push_wake_keys():
    """Gives the tablet's helper the wake keys of the paired phones, and notes its Tailscale address."""
    keys = "".join(f"{h}\n" for h in phones.wake_hashes())
    done = subprocess.run(["adb", "shell", f"cat > {HELPER_KEYS}.new && chmod 600 {HELPER_KEYS}.new && mv {HELPER_KEYS}.new {HELPER_KEYS}"],
                          input=keys, capture_output=True, text=True, timeout=15)
    addresses = re.findall(r"inet (100\.\d+\.\d+\.\d+)/", out(["adb", "shell", "ip -4 -o addr"]))
    if addresses:
        write_json(PHONE_APP, {**read_json(PHONE_APP), "tablet": addresses[0]})
    return done.returncode == 0


def push_wake_keys_soon():
    threading.Thread(target=lambda: push_wake_keys() if tablet()["connected"] else None, daemon=True).start()


def read_json(path):
    try:
        with open(path) as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def write_json(path, data):
    with open(f"{path}.new", "w") as f:
        json.dump(data, f, indent=2)
    os.replace(f"{path}.new", path)


@cached(60)
def tailnet_name():
    """This PC's name on the Tailscale network, such as desk-pc.tail1234.ts.net."""
    try:
        me = json.loads(out(["tailscale", "status", "--json"]) or "{}").get("Self") or {}
    except ValueError:
        return None
    return (me.get("DNSName") or "").rstrip(".") or None


@cached(2)
def monitor_on():
    return '"name": "TABLET"' in out(["hyprctl", "monitors", "-j"])


def state():
    return {**system(), "gpu": gpu(), "audio": audio(), "night": night(), "ws": workspaces(),
            "weather": weather_now, "media": media(), "theme": theme(), "mixer": mixer(),
            "timer": timer.view(), "recording": recording(), "noticeKey": notices.newest(),
            "idle": input_idle_for(), "settings": settings}


def act(name, arg):
    if name == "suspend" and not power()["suspend"]:
        return False
    if name in COMMANDS:
        spawn(COMMANDS[name])
    elif name == "app" and arg in APPS:
        spawn(APPS[arg])
    elif name in ("volume", "mic-volume") and type(arg) is int and 0 <= arg <= VOLUME_MAX:
        target = SINK if name == "volume" else SOURCE
        out(["wpctl", "set-volume", target, f"{arg / 100:.2f}"])
    elif name == "app-volume" and isinstance(arg, list) and len(arg) == 2 \
            and all(type(x) is int for x in arg) and arg[0] >= 0 and 0 <= arg[1] <= VOLUME_MAX:
        out(["pactl", "set-sink-input-volume", str(arg[0]), f"{arg[1]}%"])
    elif name == "app-mute" and type(arg) is int and arg >= 0:
        out(["pactl", "set-sink-input-mute", str(arg), "toggle"])
    elif name == "output" and any(o["name"] == arg for o in mixer()["outputs"]):
        out(["pactl", "set-default-sink", arg])
    elif name == "input" and any(i["name"] == arg for i in mixer()["inputs"]):
        out(["pactl", "set-default-source", arg])
    elif name == "record":
        spawn([*RECORD, "--stop-recording"] if recording() else
              [*RECORD, "--with-desktop-audio", *(["--fullscreen"] if arg == "screen" else [])])
    elif name.startswith("timer-"):
        return timer.act(name, arg)
    elif name == "deck" and type(arg) is int:
        return press_deck(arg)
    elif name == "notice-open" and type(arg) is int:
        item = notices.take(arg)
        if not item:
            return False
        close_notice(item)
        open_notice(item)
    elif name == "notice-dismiss" and type(arg) is int:
        close_notice(notices.take(arg))
    elif name == "notices-clear":
        for item in notices.take_all():
            close_notice(item)
    elif name == "calendar-refresh":
        calendars.wake.set()
    elif name == "end-app" and isinstance(arg, str):
        return machine.end(arg)
    elif name == "updates-check":
        threading.Thread(target=machine.check_updates, daemon=True).start()
    elif name == "speedtest":
        network.speed_test()
    elif name == "setting" and isinstance(arg, list) and len(arg) == 2 and isinstance(arg[0], str):
        return change_setting(*arg)
    elif name == "input-idle" and type(arg) is bool:
        if arg != input_state["idle"]:
            input_state["since"] = time.monotonic()
        input_state.update(idle=arg, heard=time.monotonic())
    elif name == "away":
        # The page sees no one in front of the tablet; the PC's own input has to agree.
        idle = input_idle_for()
        if not settings["away"]["on"] or (idle is not None and idle < settings["away"]["minutes"] * 60):
            return False
        if settings["away"]["pause"]:
            pause_media()
        if settings["away"]["lock"]:
            spawn(COMMANDS["lock"])
    elif name == "pair-start":
        return phones.start()
    elif name == "pair-cancel":
        return phones.cancel()
    elif name == "phone-remove" and isinstance(arg, str):
        return phones.remove(arg)
    elif name == "brightness" and type(arg) is int and 10 <= arg <= 255:
        out(["adb", "shell", f"settings put system screen_brightness_mode 0; settings put system screen_brightness {arg}"])
    elif name == "workspace" and type(arg) is int and 1 <= arg <= 10:
        out(["hyprctl", "dispatch", f"o.workspaces.focus({arg})"])
    elif name == "media" and isinstance(arg, list) and len(arg) == 2 and all(isinstance(x, str) for x in arg):
        player_name, action = arg
        found = player()
        if not found or found[0] != player_name:
            return False
        method = media_controls(*found).get(action)
        if not method:
            return False
        dbus(player_name, "/org/mpris/MediaPlayer2", PLAYER, method)
    else:
        return False
    return True


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def reply(self, code, kind="application/json", body=b"{}", cache="no-store"):
        self.send_response(code)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        # Checking Host stops other websites from reaching this through DNS rebinding.
        if self.headers.get("Host") not in HOSTS:
            return self.reply(403)
        path = urlparse(self.path).path
        if path == "/":
            with open(f"{HERE}/index.html", "rb") as f:
                return self.reply(200, "text/html; charset=utf-8", f.read())
        if path == "/sw.js":
            with open(f"{HERE}/sw.js", "rb") as f:
                return self.reply(200, "text/javascript", f.read())
        if path == "/state":
            return self.reply(200, body=json.dumps(state()).encode())
        if path == "/tablet":
            return self.reply(200, body=json.dumps({**tablet(), "webcam": camera.proc is not None}).encode())
        if path == "/mixer":
            return self.reply(200, body=json.dumps(mixer()).encode())
        if path == "/power":
            return self.reply(200, body=json.dumps(power()).encode())
        if path == "/today":
            return self.reply(200, body=json.dumps({"calendar": calendars.state, "notices": notices.list()}).encode())
        if path == "/system":
            return self.reply(200, body=json.dumps(machine.state()).encode())
        if path == "/network":
            return self.reply(200, body=json.dumps(network.state()).encode())
        if path == "/phones":
            return self.reply(200, body=json.dumps({**phones.view(), "address": tailnet_name()}).encode())
        if path == "/deck":
            deck = deck_buttons()
            for b in deck["buttons"]:
                b.pop("value")
            return self.reply(200, body=json.dumps(deck).encode())
        if path == "/icon":
            icon = icon_paths.get(urlparse(self.path).query)
            if not icon:
                return self.reply(404)
            with open(icon, "rb") as f:
                return self.reply(200, "image/svg+xml" if icon.endswith(".svg") else "image/png", f.read(), "max-age=86400")
        if path == "/camera":
            return self.camera_feed()
        if path in ("/font", "/font-bold"):
            return self.reply(200, "font/ttf", font("Bold" if path == "/font-bold" else "Regular"), "max-age=604800")
        if path == "/art":
            art = local_art()
            return self.reply(200, *art) if art else self.reply(404)
        self.reply(404)

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        # A custom header can't be sent cross-origin without a preflight, which is never granted here.
        if self.headers.get("Host") not in HOSTS or self.headers.get("X-Desk") != "1" or not 0 <= length <= 1000:
            self.close_connection = True
            return self.reply(403)
        body = self.rfile.read(length)
        try:
            data = json.loads(body)
            ok = self.path == "/do" and act(data.get("name"), data.get("arg"))
        except (ValueError, AttributeError, TypeError, GLib.Error):
            ok = False
        self.reply(200 if ok else 400)

    def camera_feed(self):
        key = self.headers.get("Sec-WebSocket-Key")
        # WebSockets skip CORS, so the page's origin has to be checked here.
        if not key or urlparse(self.headers.get("Origin") or "").netloc not in HOSTS:
            return self.reply(403)
        accept = hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest()
        self.send_response(101)
        self.send_header("Upgrade", "websocket")
        self.send_header("Connection", "Upgrade")
        self.send_header("Sec-WebSocket-Accept", base64.b64encode(accept).decode())
        self.end_headers()
        self.close_connection = True
        proc = camera.open()
        # Each message is a 4-byte timestamp and one VP8 frame. IVF states every frame's size,
        # so ffmpeg can show a frame at once instead of waiting for the next one to begin.
        try:
            proc.stdin.write(struct.pack("<4sHH4sHHIIII", b"DKIF", 0, 32, b"VP80", 1280, 720, 90000, 1, 0, 0))
            for data in websocket_messages(self.rfile):
                stamp, frame = int.from_bytes(data[:4], "little"), data[4:]
                proc.stdin.write(struct.pack("<IQ", len(frame), stamp) + frame)
                proc.stdin.flush()
        except OSError:
            pass
        finally:
            camera.close(proc)


# What a paired phone may do: the dashboard's actions, less the tablet's own (its screen,
# camera and pairing).
PHONE_ACTIONS = set(COMMANDS) | {
    "app", "volume", "mic-volume", "app-volume", "app-mute", "output", "input", "record", "deck",
    "notice-open", "notice-dismiss", "notices-clear", "calendar-refresh", "end-app", "updates-check",
    "speedtest", "workspace", "media", "timer-start", "timer-pomodoro", "timer-pause", "timer-resume",
    "timer-stop", "timer-skip", "timer-add",
}
PHONE_FILES = {
    "/": ("phone.html", "text/html; charset=utf-8"),
    "/manifest.webmanifest": ("phone.webmanifest", "application/manifest+json"),
    "/sw.js": ("phone-sw.js", "text/javascript"),
    "/icon.png": ("phone-icon.png", "image/png"),
}
PHONE_CSP = ("default-src 'self'; img-src 'self' data: blob:; style-src 'self' 'unsafe-inline'; "
             "script-src 'self' 'unsafe-inline'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'")


def phone_state():
    return {**system(), "gpu": gpu(), "audio": audio(), "media": media(), "theme": theme(),
            "timer": timer.view(), "recording": recording(), "noticeKey": notices.newest(),
            "monitor": monitor_on(), "ws": workspaces()}


class PhoneHandler(Handler):
    """The phone app's API. Only `tailscale serve` reaches this port, and it only admits devices
    on your Tailscale network; each request then needs a paired phone's token."""

    def reply(self, code, kind="application/json", body=b"{}", cache="no-store"):
        self.send_response(code)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", PHONE_CSP)
        self.send_header("Referrer-Policy", "no-referrer")
        self.end_headers()
        self.wfile.write(body)

    def trusted(self):
        # tailscale serve names the Tailscale user; anything else reaching this port is refused.
        name = tailnet_name()
        return bool(name) and self.headers.get("Host") == name and bool(self.headers.get("Tailscale-User-Login"))

    def phone(self):
        auth = self.headers.get("Authorization") or ""
        return phones.check(auth[7:]) if auth.startswith("Bearer ") else None

    def send_json(self, data):
        self.reply(200, body=json.dumps(data).encode())

    def do_GET(self):
        if not self.trusted():
            return self.reply(403)
        path = urlparse(self.path).path
        if path in PHONE_FILES:
            name, kind = PHONE_FILES[path]
            with open(f"{HERE}/{name}", "rb") as f:
                return self.reply(200, kind, f.read(), "no-cache")
        if path in ("/font", "/font-bold"):
            return self.reply(200, "font/ttf", font("Bold" if path == "/font-bold" else "Regular"), "max-age=604800")
        if path == "/api/input":
            return self.input_feed()
        if not path.startswith("/api/"):
            return self.reply(404)
        if not self.phone():
            return self.reply(401)
        path = path[4:]
        if path == "/state":
            return self.send_json(phone_state())
        if path == "/mixer":
            return self.send_json(mixer())
        if path == "/power":
            return self.send_json(power())
        if path == "/today":
            return self.send_json({"calendar": calendars.state, "notices": notices.list()})
        if path == "/system":
            return self.send_json(machine.state())
        if path == "/network":
            return self.send_json(network.state())
        if path == "/deck":
            deck = deck_buttons()
            for b in deck["buttons"]:
                b.pop("value")
            return self.send_json(deck)
        if path == "/info":
            return self.send_json({"tablet": read_json(PHONE_APP).get("tablet"), "app": f"https://{tailnet_name()}/"})
        if path == "/push":
            phone = self.phone()
            return self.send_json({"key": push.public, "on": bool(phone.get("push")), "prefs": clean_prefs(phone.get("prefs"))})
        if path == "/icon":
            icon = icon_paths.get(urlparse(self.path).query)
            if not icon:
                return self.reply(404)
            with open(icon, "rb") as f:
                return self.reply(200, "image/svg+xml" if icon.endswith(".svg") else "image/png", f.read(), "max-age=86400")
        if path == "/art":
            art = local_art()
            return self.reply(200, *art) if art else self.reply(404)
        self.reply(404)

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        if not self.trusted() or not 0 <= length <= 2000:
            self.close_connection = True
            return self.reply(403)
        try:
            data = json.loads(self.rfile.read(length))
            if not isinstance(data, dict):
                raise ValueError
        except ValueError:
            return self.reply(400)
        path = urlparse(self.path).path
        if path == "/api/pair":
            keys = phones.pair(data.get("code"), data.get("name") or "Phone")
            if not keys:
                time.sleep(1)
                return self.reply(401)
            return self.send_json({**keys, "tablet": read_json(PHONE_APP).get("tablet"), "app": f"https://{tailnet_name()}/"})
        phone = self.phone()
        if not phone:
            return self.reply(401)
        if path == "/api/unpair":
            return self.reply(200 if phones.remove(phone["id"]) else 400)
        if path == "/api/push":
            # {"sub": the phone's subscription, or null to stop, "prefs": which events it wants}
            sub = data.get("sub", phone.get("push"))
            if sub is not None and not valid_subscription(sub):
                return self.reply(400)
            if sub is not None:
                sub = {"endpoint": sub["endpoint"], "keys": {"p256dh": sub["keys"]["p256dh"], "auth": sub["keys"]["auth"]}}
            ok = phones.set_push(phone["id"], sub, clean_prefs(data.get("prefs"), clean_prefs(phone.get("prefs"))))
            return self.reply(200 if ok else 400)
        if path == "/api/push-test":
            return self.reply(200 if push.test(phone) else 400)
        name = data.get("name")
        try:
            ok = path == "/api/do" and name in PHONE_ACTIONS and act(name, data.get("arg"))
        except (ValueError, AttributeError, TypeError, GLib.Error):
            ok = False
        self.reply(200 if ok else 400)

    def input_feed(self):
        """The trackpad: a WebSocket whose first message is the phone's token, then one small
        JSON message per movement, click, key or piece of text."""
        key = self.headers.get("Sec-WebSocket-Key")
        # WebSockets skip CORS, so the page's origin has to be checked here.
        if not key or self.headers.get("Origin") != f"https://{tailnet_name()}":
            return self.reply(403)
        accept = hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest()
        self.send_response(101)
        self.send_header("Upgrade", "websocket")
        self.send_header("Connection", "Upgrade")
        self.send_header("Sec-WebSocket-Accept", base64.b64encode(accept).decode())
        self.end_headers()
        self.close_connection = True
        # The phone sends a keepalive every 15 s; a phone that went to sleep frees the device.
        self.connection.settimeout(INPUT_TIMEOUT)
        messages = websocket_messages(self.rfile, INPUT_MESSAGE_MAX)
        try:
            if not phones.check(next(messages, b"").decode(errors="replace")):
                time.sleep(1)
                return
            pointer.open()
        except OSError:
            # /dev/uinput needs the input group; the phone shows what to do.
            note = b'{"error":"uinput"}'
            self.wfile.write(bytes([0x81, len(note)]) + note)
            return
        try:
            for data in messages:
                try:
                    pointer.handle(json.loads(data))
                except (ValueError, OSError, subprocess.SubprocessError):
                    pass
        except OSError:
            pass
        finally:
            pointer.close()


def tablet_loop():
    while True:
        if subprocess.run(["adb", "wait-for-usb-device"], capture_output=True).returncode == 0:
            time.sleep(2)
            subprocess.run([TABLET, "plugged"], stdin=subprocess.DEVNULL)
            push_wake_keys()
            subprocess.run(["adb", "wait-for-usb-disconnect"], capture_output=True)
        time.sleep(3)


if __name__ == "__main__":
    server = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    phone_server = ThreadingHTTPServer(("127.0.0.1", PHONE_PORT), PhoneHandler)
    threading.Thread(target=phone_server.serve_forever, daemon=True).start()
    threading.Thread(target=weather_loop, daemon=True).start()
    threading.Thread(target=tablet_loop, daemon=True).start()
    threading.Thread(target=power_loop, daemon=True).start()
    for loop in (timer.loop, notices.loop, calendars.loop, machine.updates_loop, network.traffic_loop, network.ping_loop):
        threading.Thread(target=loop, daemon=True).start()
    server.serve_forever()
