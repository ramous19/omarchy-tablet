#!/system/bin/sh
# Keeps the battery of a tablet that lives on the charger between START and STOP percent.
# Needs root: install it as a Magisk boot script with `tablet-monitor charge-limit`.
# The tablet keeps running on USB power while the battery rests.

STOP=80
START=75
conf=/data/adb/charge-limit.conf
[ -f $conf ] && . $conf

battery=/sys/class/power_supply/battery
switch=$battery/battery_charging_enabled
[ -w $switch ] || switch=$battery/charging_enabled

pidfile=/data/adb/charge-limit.pid
old=$(cat $pidfile 2>/dev/null)
grep -q charge-limit "/proc/$old/cmdline" 2>/dev/null && kill -9 "$old"
echo $$ > $pidfile

level=$(cat $battery/capacity)
[ "$level" -lt "$STOP" ] && echo 1 > $switch

while true; do
  level=$(cat $battery/capacity)
  if [ "$level" -ge "$STOP" ]; then echo 0 > $switch
  elif [ "$level" -le "$START" ]; then echo 1 > $switch
  fi
  # While charging, keep the CPU awake so the limit is noticed before the battery fills.
  if [ "$(cat $switch)" = 1 ] && [ "$(cat /sys/class/power_supply/usb/online)" = 1 ]; then
    echo charge-limit > /sys/power/wake_lock
  else
    echo charge-limit > /sys/power/wake_unlock 2>/dev/null
  fi
  sleep 60
done
