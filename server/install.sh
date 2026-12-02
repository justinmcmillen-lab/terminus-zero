#!/usr/bin/env bash
# Install Terminus Zero on Terminus.  Run:  sudo bash install.sh
set -e
cd "$(dirname "$0")"
[ "$(id -u)" = 0 ] || { echo "Run with sudo: sudo bash install.sh"; exit 1; }

mkdir -p /opt/terminus-zero /etc/terminus-zero /var/lib/terminus-zero
install -m 755 terminus_zero_server.py /opt/terminus-zero/terminus_zero_server.py

if [ ! -f /etc/terminus-zero/config.json ]; then
  TOKEN=$(python3 -c 'import secrets; print(secrets.token_urlsafe(24))')
  sed "s/CHANGE-ME-install-script-makes-one/$TOKEN/" config.example.json > /etc/terminus-zero/config.json
  chmod 600 /etc/terminus-zero/config.json
  echo "Made /etc/terminus-zero/config.json"
else
  echo "Kept your existing /etc/terminus-zero/config.json"
fi

install -m 644 terminus-zero.service /etc/systemd/system/terminus-zero.service
systemctl daemon-reload
systemctl enable terminus-zero
systemctl restart terminus-zero

echo
echo "Done. Your token (put it in the Cardputer app's config):"
python3 -c 'import json; print("   ", json.load(open("/etc/terminus-zero/config.json"))["token"])'
echo
echo "Next: run  sudo python3 /opt/terminus-zero/terminus_zero_server.py --discover"
echo "then fix the service names in /etc/terminus-zero/config.json"
echo "(config is re-read on every request, so no restart needed after editing)"
