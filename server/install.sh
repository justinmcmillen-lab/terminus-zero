#!/usr/bin/env bash
# Install Terminus Zero on Terminus.  Run:  sudo bash install.sh
set -e
cd "$(dirname "$0")"
[ "$(id -u)" = 0 ] || { echo "Run with sudo: sudo bash install.sh"; exit 1; }

CFG=/etc/terminus-zero/config.json
mkdir -p /opt/terminus-zero /etc/terminus-zero /var/lib/terminus-zero
install -m 755 terminus_zero_server.py /opt/terminus-zero/terminus_zero_server.py

if [ ! -f "$CFG" ]; then
  echo "Looking for your services..."
  python3 /opt/terminus-zero/terminus_zero_server.py --autoconfig
else
  echo "Kept your existing $CFG"
  echo "(to re-scan for apps:  sudo terminus-scan)"
fi

cat > /usr/local/bin/terminus-scan <<'EOF'
#!/bin/sh
# terminus-scan - find apps for Terminus Zero and offer to turn hand-started ones into services
[ "$(id -u)" = 0 ] || exec sudo "$0" "$@"
exec /usr/bin/python3 /opt/terminus-zero/terminus_zero_server.py --autoconfig "$@"
EOF
chmod 755 /usr/local/bin/terminus-scan

install -m 755 ../lobby/make_lobby.py /opt/terminus-zero/make_lobby.py
cat > /usr/local/bin/terminus-lobby <<EOF
#!/bin/sh
# terminus-lobby - rebuild the TERMINUS ARCADE lobby page for the games server
[ "\$(id -u)" = 0 ] || exec sudo "\$0" "\$@"
exec /usr/bin/python3 /opt/terminus-zero/make_lobby.py "\$@"
EOF
chmod 755 /usr/local/bin/terminus-lobby

install -m 644 terminus-zero.service /etc/systemd/system/terminus-zero.service
systemctl daemon-reload
systemctl enable terminus-zero
systemctl restart terminus-zero

echo
echo "=================================================="
echo " Terminus Zero is running on port $(python3 -c 'import json;print(json.load(open("'"$CFG"'")).get("port",8765))')"
echo " Your token (type this into the Cardputer setup):"
echo
python3 -c 'import json; print("   ", json.load(open("'"$CFG"'"))["token"])'
echo "=================================================="
