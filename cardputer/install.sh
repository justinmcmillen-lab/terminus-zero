#!/bin/sh
# Add Terminus Zero to the CardputerZero launcher (home screen).
# Run from this folder:   sudo sh install.sh
set -e

if [ "$(id -u)" -ne 0 ]; then
  echo "Please run with sudo:  sudo sh install.sh"; exit 1
fi
HERE="$(cd "$(dirname "$0")" && pwd)"
APPUSER="${SUDO_USER:-pi}"
USERHOME="$(getent passwd "$APPUSER" | cut -d: -f6)"
ROOT=/usr/share/APPLaunch

if [ ! -d "$ROOT" ]; then
  echo "Can't find the launcher at $ROOT - is this the CardputerZero?"; exit 1
fi

echo "== Checking Python parts =="
if ! python3 -c "import PIL, numpy, evdev" 2>/dev/null; then
  apt-get update && apt-get install -y python3-pil python3-numpy python3-evdev fonts-dejavu-core
fi

echo "== Copying Terminus Zero =="
install -d "$ROOT/share/terminus-zero" "$ROOT/bin" "$ROOT/applications" "$ROOT/share/images"
install -m 755 "$HERE/terminus_zero.py" "$ROOT/share/terminus-zero/terminus_zero.py"
install -m 644 "$HERE/zerofb.py" "$ROOT/share/terminus-zero/zerofb.py"
install -m 644 "$HERE/terminus-zero.png" "$ROOT/share/images/terminus-zero.png"

cat > "$ROOT/bin/run-terminus-zero" <<EOF
#!/bin/sh
# Use $APPUSER's settings even if the launcher runs apps as another user.
export TZERO_CONFIG="$USERHOME/.config/terminus-zero.json"
export LANG=C.UTF-8 LC_ALL=C.UTF-8
exec /usr/bin/python3 /usr/share/APPLaunch/share/terminus-zero/terminus_zero.py --fb "\$@" >>"\$HOME/terminus-zero.log" 2>&1
EOF
chmod 755 "$ROOT/bin/run-terminus-zero"

cat > "$ROOT/applications/terminus-zero.desktop" <<'EOF'
[Desktop Entry]
Type=Application
Name=Terminus Zero
Comment=Switch Terminus services on/off + system monitor
Exec=bin/run-terminus-zero
Icon=share/images/terminus-zero.png
Terminal=false
EOF

echo "== Adding the 'terminus' command for terminals =="
rm -f /usr/local/bin/tz   # older name
cat > /usr/local/bin/terminus <<EOF
#!/bin/sh
# terminus - run Terminus Zero in this terminal (terminus --fb draws on the LCD instead)
export TZERO_CONFIG="\${TZERO_CONFIG:-$USERHOME/.config/terminus-zero.json}"
exec /usr/bin/python3 /usr/share/APPLaunch/share/terminus-zero/terminus_zero.py "\$@"
EOF
chmod 755 /usr/local/bin/terminus

echo "== Adding the 'terminus-backup' command (B key) =="
command -v rsync >/dev/null || apt-get install -y rsync openssh-client
install -m 755 "$HERE/terminus_backup.py" "$ROOT/share/terminus-zero/terminus_backup.py"
cat > /usr/local/bin/terminus-backup <<EOF
#!/bin/sh
# terminus-backup - back up this CardputerZero to Terminus (settings: bash setup-backup.sh)
exec /usr/bin/python3 /usr/share/APPLaunch/share/terminus-zero/terminus_backup.py --config "$USERHOME/.config/terminus-zero.json" "\$@"
EOF
chmod 755 /usr/local/bin/terminus-backup
# Lets Terminus Zero start a backup without asking for a password (only this one command)
SUDOERS=/etc/sudoers.d/terminus-backup
echo "$APPUSER ALL=(root) NOPASSWD: /usr/local/bin/terminus-backup" > "$SUDOERS.tmp"
chmod 440 "$SUDOERS.tmp"
if visudo -cf "$SUDOERS.tmp" >/dev/null 2>&1; then
  mv "$SUDOERS.tmp" "$SUDOERS"
else
  rm -f "$SUDOERS.tmp"; echo "(couldn't add the sudo rule - the B key will need the app run as root)"
fi

echo "== Permissions for $APPUSER (screen, keyboard) =="
for g in video input; do
  getent group "$g" >/dev/null && usermod -aG "$g" "$APPUSER" || true
done
cat > /etc/udev/rules.d/90-terminus-zero-backlight.rules <<'EOF'
SUBSYSTEM=="backlight", RUN+="/bin/chgrp video /sys%p/brightness", RUN+="/bin/chmod g+w /sys%p/brightness"
EOF
udevadm control --reload-rules 2>/dev/null || true
udevadm trigger --subsystem-match=backlight 2>/dev/null || true

echo
echo "Done! Terminus Zero is on the home screen."
echo "In a terminal, just type:  terminus"
if [ ! -f "$USERHOME/.config/terminus-zero.json" ]; then
  echo "You haven't connected it to Terminus yet - run:  bash setup.sh"
elif ! grep -q '"backup"' "$USERHOME/.config/terminus-zero.json"; then
  echo "To turn on backups (B key), run:  bash setup-backup.sh"
fi
echo "If the icon doesn't show up yet, restart:  sudo reboot"
echo "Updating later:  git pull && sudo sh install.sh"
