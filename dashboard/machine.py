"""The System page: busiest apps, disks, pending updates and some facts about the PC."""
import os
import re
import platform
import signal
import subprocess
import threading
import time

PAGE = os.sysconf("SC_PAGE_SIZE")
TICKS = os.sysconf("SC_CLK_TCK")
CORES = os.cpu_count() or 1
ME = os.getuid()
# Ending any of these takes the desktop, the sound or this dashboard with it.
PROTECTED = {
    "Hyprland", "hyprland", "quickshell", "qs", "omarchy-shell", "systemd", "uwsm", "dbus-broker",
    "dbus-broker-launch", "dbus-daemon", "pipewire", "pipewire-pulse", "wireplumber", "xdg-desktop-portal",
    "xdg-desktop-portal-hyprland", "Xwayland", "python3", "adb", "sunshine", "login", "sshd", "sudo",
}
# Scripts share these programs, so their own process names say more.
INTERPRETER = re.compile(r"(python|perl|ruby|node|bash|sh|dash|zsh|fish|java|bun|deno)[\d.]*$")
KERNEL_THREAD = 0x00200000
FILESYSTEMS = {"ext4", "ext3", "btrfs", "xfs", "f2fs", "vfat", "exfat", "ntfs", "ntfs3", "fuseblk", "zfs", "bcachefs"}


def read(path):
    with open(path) as f:
        return f.read()


class Machine:
    def __init__(self, icon_for):
        self.icon_for = icon_for
        self.last = {}
        self.lock = threading.Lock()
        self.cache = (0, None)
        self.updates = {"checked": None, "available": None, "items": [], "checking": False}

    @staticmethod
    def name(pid, comm):
        """A process can rename itself (to "MainThread", say), so its program file names it better."""
        try:
            program = os.path.basename(os.readlink(f"/proc/{pid}/exe")).removesuffix(" (deleted)")
        except OSError:
            program = ""
        if program and not INTERPRETER.match(program):
            return program
        if len(comm) >= 15:
            try:
                full = os.path.basename(read(f"/proc/{pid}/cmdline").split("\0")[0])
                if full.startswith(comm):
                    return full
            except OSError:
                pass
        return comm

    def processes(self):
        with self.lock:
            if time.monotonic() - self.cache[0] < 2 and self.cache[1]:
                return self.cache[1]
            now, seen, groups = time.monotonic(), {}, {}
            for pid in os.listdir("/proc"):
                if not pid.isdigit():
                    continue
                try:
                    stat = read(f"/proc/{pid}/stat")
                    uid = os.stat(f"/proc/{pid}").st_uid
                    rss = int(read(f"/proc/{pid}/statm").split()[1]) * PAGE
                except (OSError, ValueError, IndexError):
                    continue
                name = stat[stat.index("(") + 1:stat.rindex(")")]
                fields = stat[stat.rindex(")") + 2:].split()
                if int(fields[6]) & KERNEL_THREAD:
                    continue
                ticks = int(fields[11]) + int(fields[12])
                name = self.name(pid, name)
                seen[pid] = ticks
                before = self.last.get(pid)
                used = ticks - before[0] if before else 0
                span = now - before[1] if before else 0
                group = groups.setdefault(name, {"name": name, "cpu": 0.0, "mem": 0, "pids": [], "mine": True})
                if span > 0:
                    group["cpu"] += used / TICKS / span / CORES * 100
                group["mem"] += rss
                group["pids"].append(int(pid))
                group["mine"] = group["mine"] and uid == ME
            self.last = {pid: (ticks, now) for pid, ticks in seen.items()}
            items = [{"name": g["name"], "cpu": round(g["cpu"], 1), "mem": g["mem"], "count": len(g["pids"]),
                      "kill": g["mine"] and g["name"] not in PROTECTED} for g in groups.values()]
            for item in sorted(items, key=lambda g: -g["cpu"])[:12] + sorted(items, key=lambda g: -g["mem"])[:12]:
                item["icon"] = self.icon_for(item["name"])
            result = {
                "cpu": sorted(items, key=lambda g: -g["cpu"])[:12],
                "mem": sorted(items, key=lambda g: -g["mem"])[:12],
                "groups": {g["name"]: g["pids"] for g in groups.values() if g["mine"] and g["name"] not in PROTECTED},
            }
            self.cache = (time.monotonic(), result)
            return result

    def end(self, name):
        """Asks every process of one of the user's apps to quit."""
        pids = self.processes()["groups"].get(name)
        if not pids:
            return False
        for pid in pids:
            try:
                os.kill(pid, signal.SIGTERM)
            except OSError:
                pass
        with self.lock:
            self.cache = (0, None)
        return True

    def disks(self):
        found, devices = [], set()
        for line in read("/proc/mounts").splitlines():
            device, mount, kind = line.split()[:3]
            if kind not in FILESYSTEMS or device in devices:
                continue
            mount = mount.replace("\\040", " ")
            try:
                s = os.statvfs(mount)
            except OSError:
                continue
            total = s.f_blocks * s.f_frsize
            if total < 2 * 1024 ** 3:
                continue
            devices.add(device)
            found.append({"mount": mount, "total": total, "used": total - s.f_bavail * s.f_frsize})
        return found

    def check_updates(self):
        if self.updates["checking"]:
            return
        self.updates["checking"] = True
        try:
            done = subprocess.run(["omarchy-update-available"], capture_output=True, text=True, timeout=180)
            lines = [line for line in done.stdout.splitlines() if line.strip()]
            self.updates.update(available=done.returncode == 0,
                                items=lines[:30] if done.returncode == 0 else [], checked=time.time())
        except (OSError, subprocess.TimeoutExpired):
            pass
        finally:
            self.updates["checking"] = False

    def updates_loop(self):
        while True:
            self.check_updates()
            time.sleep(3600)

    def about(self):
        version = subprocess.run(["omarchy", "version"], capture_output=True, text=True).stdout.strip()
        seconds = int(float(read("/proc/uptime").split()[0]))
        return {"host": platform.node(), "kernel": platform.release(), "omarchy": version,
                "load": [round(x, 2) for x in os.getloadavg()], "cores": CORES,
                "uptime": [seconds // 86400, seconds // 3600 % 24, seconds // 60 % 60]}

    def state(self):
        p = self.processes()
        return {"cpu": p["cpu"], "mem": p["mem"], "disks": self.disks(), "updates": self.updates,
                "about": self.about()}
