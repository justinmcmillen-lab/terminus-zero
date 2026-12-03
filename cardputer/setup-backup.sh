#!/usr/bin/env bash
# Set up backups from this CardputerZero to Terminus.   Run:  bash setup-backup.sh
# (Not with sudo: the SSH key belongs to you.)
# Makes an SSH key if you don't have one, puts it on Terminus (asks for your
# Terminus password once), picks the backup folder and saves it all in
# ~/.config/terminus-zero.json. After this, press B in Terminus Zero.
cd "$(dirname "$0")"
CFG="$HOME/.config/terminus-zero.json"
KEY="$HOME/.ssh/id_ed25519"
mkdir -p "$HOME/.config" "$HOME/.ssh"
chmod 700 "$HOME/.ssh"

if [ "$(id -u)" -eq 0 ]; then
  echo "Run this without sudo:  bash setup-backup.sh"; exit 1
fi
for p in rsync ssh ssh-copy-id; do
  command -v "$p" >/dev/null || NEED=1
done
if [ -n "$NEED" ]; then
  echo "== Installing rsync and ssh =="
  sudo apt-get install -y rsync openssh-client || exit 1
fi

echo "== Terminus Zero backup setup =="
# Default host: the one Terminus Zero already talks to
HOST=$(python3 -c "import json,re;u=json.load(open('$CFG'))['url'];print(re.sub(r'^https?://|:\d+$|/.*$','',u))" 2>/dev/null)
read -r -p "Terminus address [${HOST:-terminus}]: " H
HOST=${H:-${HOST:-terminus}}
read -r -p "Your username on Terminus: " TUSER
[ -n "$TUSER" ] || { echo "No username entered. Run bash setup-backup.sh again."; exit 1; }
TARGET="$TUSER@$HOST"

if [ ! -f "$KEY" ]; then
  echo "== Making an SSH key =="
  ssh-keygen -t ed25519 -N "" -f "$KEY" -C "cardputer-backup" >/dev/null
fi

SSH=(ssh -i "$KEY" -o IdentitiesOnly=yes -o ConnectTimeout=8 -o StrictHostKeyChecking=accept-new)
if ! "${SSH[@]}" -o BatchMode=yes "$TARGET" true 2>/dev/null; then
  echo "== Putting the key on Terminus (type your Terminus password once) =="
  ssh-copy-id -i "$KEY.pub" -o StrictHostKeyChecking=accept-new "$TARGET" || {
    echo "[FAIL] couldn't log in to $TARGET. Check the address and username."; exit 1; }
fi
"${SSH[@]}" -o BatchMode=yes "$TARGET" true || { echo "[FAIL] key login to $TARGET doesn't work."; exit 1; }
echo "[ OK ] logged in to $TARGET with the key"

if ! "${SSH[@]}" -o BatchMode=yes "$TARGET" "command -v rsync" >/dev/null; then
  echo "[!!] rsync isn't installed on Terminus. On Terminus run:  sudo apt install rsync"
fi

# Use /srv/backups/cardputer if it's already there and yours, otherwise a folder in your Terminus home
if "${SSH[@]}" -o BatchMode=yes "$TARGET" "test -w /srv/backups/cardputer"; then
  DEF=/srv/backups/cardputer
else
  DEF="backups/cardputer"
fi
read -r -p "Backup folder on Terminus [$DEF]: " DEST
DEST=${DEST:-$DEF}
read -r -p "How many backups to keep [7]: " KEEP
KEEP=${KEEP:-7}

python3 - "$CFG" "$TARGET" "$DEST" "$KEY" "$KEEP" <<'EOF'
import json, os, sys
path, target, dest, key, keep = sys.argv[1:]
try:
    c = json.load(open(path))
except (OSError, ValueError):
    c = {}
c["backup"] = {"target": target, "dest": dest, "key": key, "keep": int(keep or 7)}
old = os.umask(0o077)
with open(path, "w") as f:
    json.dump(c, f, indent=1)
os.umask(old)
print(f"Saved backup settings in {path}")
EOF

echo
if [ -x /usr/local/bin/terminus-backup ]; then
  echo "All set. Press B in Terminus Zero, or run:  sudo terminus-backup"
else
  echo "Last step, adds the backup command:  sudo sh install.sh"
  echo "Then press B in Terminus Zero, or run:  sudo terminus-backup"
fi
