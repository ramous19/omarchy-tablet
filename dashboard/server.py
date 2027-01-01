#!/usr/bin/python3
"""Desk dashboard for the USB-attached tablet.

Listens on 127.0.0.1 only; the tablet reaches it through `adb reverse`.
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

PORT = 8777
HOME = os.path.expanduser("~")
HERE = os.path.dirname(os.path.abspath(__file__))
TABLET = f"{HOME}/.local/bin/tablet-monitor"
THEME = f"{HOME}/.local/state/omarchy/current/theme/colors.toml"
HOSTS = {f"localhost:{PORT}", f"127.0.0.1:{PORT}"}
CAMERA = "/dev/video10"
MESSAGE_MAX = 4_000_000
SINK, SOURCE = "@DEFAULT_AUDIO_SINK@", "@DEFAULT_AUDIO_SOURCE@"
VOLUME_MAX = 150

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
    # The same actions as Omarchy's system menu.
    "screensaver": ["omarchy-launch-screensaver", "force"],
    "suspend": ["systemctl", "suspend"],
    "logout": ["omarchy-system", "logout"],
    "reboot": ["omarchy-system", "reboot"],
    "firmware": ["omarchy-system", "firmware"],
    "shutdown": ["omarchy-system", "shutdown"],
}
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


def websocket_messages(stream):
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
        if opcode == 8 or not head[1] & 128 or length > MESSAGE_MAX:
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


def state():
    return {**system(), "gpu": gpu(), "audio": audio(), "night": night(), "ws": workspaces(),
            "weather": weather_now, "media": media(), "theme": theme(), "mixer": mixer()}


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


def tablet_loop():
    while True:
        if subprocess.run(["adb", "wait-for-usb-device"], capture_output=True).returncode == 0:
            time.sleep(2)
            subprocess.run([TABLET, "plugged"], stdin=subprocess.DEVNULL)
            subprocess.run(["adb", "wait-for-usb-disconnect"], capture_output=True)
        time.sleep(3)


if __name__ == "__main__":
    server = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    threading.Thread(target=weather_loop, daemon=True).start()
    threading.Thread(target=tablet_loop, daemon=True).start()
    server.serve_forever()
