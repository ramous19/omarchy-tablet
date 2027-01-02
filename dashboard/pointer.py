"""A virtual trackpad and keyboard for the phone app, made with /dev/uinput.

The device exists only while a phone has the trackpad open, so nothing runs otherwise.
Writing to /dev/uinput needs the `input` group. Text goes through wtype, which types any
character whatever the keyboard layout.
"""
import fcntl
import os
import struct
import subprocess
import threading
import time

UI_SET_EVBIT, UI_SET_KEYBIT, UI_SET_RELBIT = 0x40045564, 0x40045565, 0x40045566
UI_DEV_SETUP, UI_DEV_CREATE, UI_DEV_DESTROY = 0x405C5503, 0x5501, 0x5502
EV_SYN, EV_KEY, EV_REL = 0, 1, 2
REL_X, REL_Y, REL_HWHEEL, REL_WHEEL, REL_WHEEL_HI_RES, REL_HWHEEL_HI_RES = 0, 1, 6, 8, 11, 12
NOTCH = 120
MOVE_MAX = 2000
TEXT_MAX = 500

BUTTONS = {"left": 0x110, "right": 0x111, "middle": 0x112}
KEYS = {
    "esc": 1, "backspace": 14, "tab": 15, "enter": 28, "space": 57, "delete": 111,
    "ctrl": 29, "shift": 42, "alt": 56, "super": 125,
    "home": 102, "up": 103, "pageup": 104, "left": 105, "right": 106, "end": 107, "down": 108, "pagedown": 109,
    **{c: code for c, code in zip("1234567890", range(2, 12))},
    **{c: code for c, code in zip("qwertyuiop", range(16, 26))},
    **{c: code for c, code in zip("asdfghjkl", range(30, 39))},
    **{c: code for c, code in zip("zxcvbnm", range(44, 51))},
    **{f"f{n}": 58 + n for n in range(1, 11)}, "f11": 87, "f12": 88,
}
MODIFIERS = ("ctrl", "shift", "alt", "super")


class Pointer:
    def __init__(self, name="Desk phone"):
        self.name = name
        self.lock = threading.Lock()
        self.fd = None
        self.users = 0
        self.wheel = [0, 0]

    def open(self):
        with self.lock:
            self.users += 1
            if self.fd is not None:
                return
            fd = os.open("/dev/uinput", os.O_WRONLY | os.O_NONBLOCK)
            try:
                for ev in (EV_KEY, EV_REL):
                    fcntl.ioctl(fd, UI_SET_EVBIT, ev)
                for code in (*BUTTONS.values(), *KEYS.values()):
                    fcntl.ioctl(fd, UI_SET_KEYBIT, code)
                for code in (REL_X, REL_Y, REL_WHEEL, REL_HWHEEL, REL_WHEEL_HI_RES, REL_HWHEEL_HI_RES):
                    fcntl.ioctl(fd, UI_SET_RELBIT, code)
                # struct uinput_setup: input_id (bus, vendor, product, version), name[80], ff_effects_max
                fcntl.ioctl(fd, UI_DEV_SETUP, struct.pack("HHHH80sI", 0x06, 0x1209, 0xD35C, 1, self.name.encode(), 0))
                fcntl.ioctl(fd, UI_DEV_CREATE)
            except OSError:
                os.close(fd)
                self.users -= 1
                raise
            self.fd = fd
        # The compositor needs a moment to pick up a new device before its first events.
        time.sleep(0.25)

    def close(self):
        with self.lock:
            self.users -= 1
            if self.users > 0 or self.fd is None:
                return
            try:
                fcntl.ioctl(self.fd, UI_DEV_DESTROY)
            finally:
                os.close(self.fd)
                self.fd = None

    def emit(self, *events):
        data = b"".join(struct.pack("llHHi", 0, 0, t, c, v) for t, c, v in (*events, (EV_SYN, 0, 0)))
        with self.lock:
            if self.fd is not None:
                os.write(self.fd, data)

    def move(self, dx, dy):
        self.emit((EV_REL, REL_X, clamp(dx)), (EV_REL, REL_Y, clamp(dy)))

    def scroll(self, dx, dy):
        """Scrolls by 1/120ths of a wheel notch; whole notches are sent for apps that count them."""
        events = []
        for i, (amount, hi, low) in enumerate(((clamp(dy), REL_WHEEL_HI_RES, REL_WHEEL), (clamp(dx), REL_HWHEEL_HI_RES, REL_HWHEEL))):
            if not amount:
                continue
            events.append((EV_REL, hi, amount))
            self.wheel[i] += amount
            notches = int(self.wheel[i] / NOTCH)
            if notches:
                self.wheel[i] -= notches * NOTCH
                events.append((EV_REL, low, notches))
        if events:
            self.emit(*events)

    def button(self, name, down):
        self.emit((EV_KEY, BUTTONS[name], int(down)))

    def click(self, name):
        self.button(name, True)
        self.button(name, False)

    def keys(self, names):
        """Presses a key with any modifiers before it, like ["ctrl", "shift", "t"]."""
        codes = [KEYS[n] for n in names]
        for code in codes:
            self.emit((EV_KEY, code, 1))
        for code in reversed(codes):
            self.emit((EV_KEY, code, 0))

    def handle(self, message):
        """Runs one message from the phone. Returns False for one it doesn't understand."""
        if not isinstance(message, list) or not message or not isinstance(message[0], str):
            return False
        kind, args = message[0], message[1:]
        if kind in ("m", "s") and len(args) == 2 and all(type(a) is int for a in args):
            (self.move if kind == "m" else self.scroll)(*args)
        elif kind in ("c", "d", "u") and len(args) == 1 and args[0] in BUTTONS:
            self.click(args[0]) if kind == "c" else self.button(args[0], kind == "d")
        elif (kind == "k" and 1 <= len(args) <= 5 and all(a in KEYS for a in args)
              and all(a in MODIFIERS for a in args[:-1])):
            self.keys(args)
        elif kind == "t" and len(args) == 1 and isinstance(args[0], str) and 0 < len(args[0]) <= TEXT_MAX:
            subprocess.run(["wtype", "--", args[0]], stdin=subprocess.DEVNULL, capture_output=True, timeout=10)
        else:
            return False
        return True


def clamp(value):
    return max(-MOVE_MAX, min(MOVE_MAX, value))
