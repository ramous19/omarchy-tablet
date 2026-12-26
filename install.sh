#!/bin/bash
# Links this checkout into place, so `git pull` or an edit here changes the running setup.
# Safe to run again. Existing settings, passwords and pairings are kept.
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")"
repo=$PWD

omarchy-pkg-add android-tools ffmpeg python-gobject

settings=~/.config/omarchy-tablet/config
if [[ ! -f $settings ]]; then
  mapfile -t tablets < <(adb devices | awk '$2 == "device" { print $1 }')
  if (( ${#tablets[@]} != 1 )); then
    echo "Connect one tablet over USB with USB debugging allowed, then run this again (found ${#tablets[@]})." >&2
    exit 1
  fi
  mkdir -p "$(dirname "$settings")"
  echo "ANDROID_SERIAL=${tablets[0]}" >"$settings"
fi

link() {
  mkdir -p "$(dirname "$2")"
  if [[ -e $2 && ! -L $2 ]]; then mv "$2" "$2.bak.$(date +%s)"; fi
  ln -sfn "$1" "$2"
}
link "$repo/bin/tablet-monitor" ~/.local/bin/tablet-monitor
link "$repo/dashboard" ~/.local/share/desk-dashboard
link "$repo/systemd/desk-dashboard.service" ~/.config/systemd/user/desk-dashboard.service
link "$repo/systemd/sunshine-tablet.service" ~/.config/systemd/user/sunshine-tablet.service

if command -v sunshine >/dev/null; then
  sunshine_dir=~/.config/sunshine-tablet
  if [[ ! -f $sunshine_dir/sunshine.conf ]]; then
    (
      umask 077
      mkdir -p "$sunshine_dir/credentials"
      sed "s|@HOME@|$HOME|g" config/sunshine.conf.in >"$sunshine_dir/sunshine.conf"
      cp config/sunshine-apps.json "$sunshine_dir/apps.json"
      password=$(openssl rand -hex 16)
      echo "tablet $password" >"$sunshine_dir/web-login"
      sunshine "$sunshine_dir/sunshine.conf" --creds tablet "$password" >/dev/null 2>&1
    )
  fi
else
  echo "Sunshine is missing, so monitor mode won't work yet. Run 'omarchy install service sunshine', then this again."
fi

if [[ ! -e /etc/modprobe.d/tablet-camera.conf ]]; then
  echo "Installing the virtual webcam driver..."
  if ! modinfo v4l2loopback &>/dev/null; then
    # Omarchy's kernels have a ready-made driver each; any other kernel builds its own.
    kernel=$(<"/usr/lib/modules/$(uname -r)/pkgbase")
    if pacman -Si "$kernel-v4l2loopback" &>/dev/null; then
      omarchy-pkg-add "$kernel-v4l2loopback"
    else
      omarchy-pkg-add "$kernel-headers" v4l2loopback-dkms
    fi
  fi
  sudo install -m 644 config/modprobe-tablet-camera.conf /etc/modprobe.d/tablet-camera.conf
  sudo install -m 644 config/modules-load-tablet-camera.conf /etc/modules-load.d/tablet-camera.conf
  sudo modprobe v4l2loopback
fi

systemctl --user daemon-reload
systemctl --user enable desk-dashboard.service
systemctl --user restart desk-dashboard.service
echo "Done. The dashboard opens on the tablet in a few seconds."
