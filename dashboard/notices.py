"""Keeps the PC's recent notifications by watching the notification calls on the session bus.

The Omarchy shell shows them as usual; this only listens, and can close one through the
standard CloseNotification call.
"""
import html
import json
import re
import subprocess
import threading
import time
from collections import deque

KEEP = 40
NOTIFY_IFACE = "org.freedesktop.Notifications"


def plain(text, limit):
    text = html.unescape(re.sub(r"<[^>]*>", "", text or ""))
    return re.sub(r"\s+", " ", text).strip()[:limit]


class Notices:
    def __init__(self, icon_for, on_new=lambda item: None):
        self.icon_for = icon_for
        self.on_new = on_new
        self.items = deque(maxlen=KEEP)
        self.lock = threading.Lock()
        self.pending = {}
        # Keys keep growing across restarts, so the tablet can remember which it has seen.
        self.counter = int(time.time() * 1000)

    def owner(self):
        text = subprocess.run(["busctl", "--user", "call", "org.freedesktop.DBus", "/org/freedesktop/DBus",
                               "org.freedesktop.DBus", "GetNameOwner", "s", NOTIFY_IFACE],
                              capture_output=True, text=True).stdout
        found = re.search(r'"(:[\d.]+)"', text)
        return found[1] if found else None

    def loop(self):
        while True:
            owner = self.owner()
            if not owner:
                time.sleep(5)
                continue
            # The server's replies carry the id each notification gets. A new owner (the shell
            # restarted) ends this watch, so the next one follows the new server.
            proc = subprocess.Popen(
                ["busctl", "--user", "monitor", "--json=short",
                 "--match", f"type=method_call,interface={NOTIFY_IFACE},member=Notify",
                 "--match", f"type=method_return,sender={owner}",
                 "--match", f"type=signal,sender={owner},interface={NOTIFY_IFACE},member=NotificationClosed",
                 "--match", f"type=signal,sender=org.freedesktop.DBus,member=NameOwnerChanged,arg0={NOTIFY_IFACE}"],
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
            try:
                for line in proc.stdout:
                    try:
                        message = json.loads(line)
                    except ValueError:
                        continue
                    if message.get("member") == "NameOwnerChanged":
                        break
                    self.handle(message)
            finally:
                proc.kill()
                proc.wait()
            time.sleep(1)

    def handle(self, m):
        kind, data = m.get("type"), (m.get("payload") or {}).get("data") or []
        if kind == "method_call" and len(data) >= 7:
            app, replaces, icon, summary, body, _actions, hints = data[:7]
            hint = lambda k: (hints.get(k) or {}).get("data") if isinstance(hints, dict) else None
            if hint("transient"):
                return
            entry = hint("desktop-entry") or ""
            image = hint("image-path") or icon or ""
            fresh = True
            with self.lock:
                self.counter += 1
                item = {
                    "key": self.counter, "id": None, "app": plain(app, 60) or "Notification",
                    "title": plain(summary, 160), "body": plain(body, 400),
                    "time": time.time(), "urgent": hint("urgency") == 2,
                    "entry": entry if re.fullmatch(r"[\w.-]{1,100}", entry) else "",
                    "icon": self.icon_for(entry, image if re.fullmatch(r"[\w.+-]{1,100}", image) else "", app),
                }
                if replaces:
                    old = next((i for i in self.items if i["id"] == replaces), None)
                    if old:
                        self.items.remove(old)
                        item["key"], item["id"] = old["key"], replaces
                        fresh = False
                self.items.appendleft(item)
                self.pending[(m.get("sender"), m.get("cookie"))] = item
                if len(self.pending) > 100:
                    self.pending.pop(next(iter(self.pending)))
            # Updates to a notification already shown (a download's progress) aren't news.
            if fresh:
                try:
                    self.on_new(item)
                except Exception as e:  # forwarding must never stop this watch
                    print(f"notices: forwarding failed: {e}", flush=True)
        elif kind == "method_return":
            with self.lock:
                item = self.pending.pop((m.get("destination"), m.get("reply_cookie")), None)
                if item and data and isinstance(data[0], int):
                    item["id"] = data[0]
        elif kind == "signal" and m.get("member") == "NotificationClosed" and data:
            with self.lock:
                for item in self.items:
                    if item["id"] == data[0]:
                        item["id"] = None

    def newest(self):
        with self.lock:
            return self.items[0]["key"] if self.items else 0

    def list(self):
        with self.lock:
            return [{k: v for k, v in i.items() if k != "id"} for i in self.items]

    def take(self, key):
        """Removes a notification and returns it, with the id it still has on the PC."""
        with self.lock:
            item = next((i for i in self.items if i["key"] == key), None)
            if item:
                self.items.remove(item)
            return item

    def take_all(self):
        with self.lock:
            items = list(self.items)
            self.items.clear()
            return items
