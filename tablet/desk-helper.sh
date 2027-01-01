#!/system/bin/sh
# Starts the helper that can turn the PC on at every boot, so it works before the PC is seen.
# Needs root: tablet-monitor installs it as a Magisk boot script when the tablet is rooted,
# and writes the PC's address to desk-helper.conf.

conf=/data/adb/desk-helper.conf
helper=/data/local/tmp/desk-helper

until [ "$(getprop sys.boot_completed)" = 1 ]; do sleep 5; done
[ -f $conf ] && [ -x $helper ] || exit 0
. $conf

pkill -x desk-helper
# The helper needs no root, so it runs as the user adb would start it as, with network access.
exec su -G 3003 -G 3004 2000 -c "exec $helper $MAC $PC $BROADCAST" </dev/null >/dev/null 2>&1
