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

install -m 755 ../lobby/terminus_games.py /opt/terminus-zero/terminus_games.py
cat > /usr/local/bin/terminus-games <<EOF
#!/bin/sh
# terminus-games - install games from GitHub on the games server and keep them updated
[ "\$(id -u)" = 0 ] || exec sudo "\$0" "\$@"
exec /usr/bin/python3 /opt/terminus-zero/terminus_games.py "\$@"
EOF
chmod 755 /usr/local/bin/terminus-games

# pull game updates from GitHub every 15 minutes
cat > /etc/systemd/system/terminus-games.service <<'EOF'
[Unit]
Description=Update Terminus games from GitHub
After=network-online.target docker.service
[Service]
Type=oneshot
ExecStart=/usr/bin/python3 /opt/terminus-zero/terminus_games.py update --quiet
EOF
cat > /etc/systemd/system/terminus-games.timer <<'EOF'
[Unit]
Description=Update Terminus games from GitHub every 15 minutes
[Timer]
OnBootSec=3min
OnUnitActiveSec=15min
[Install]
WantedBy=timers.target
EOF

install -m 644 terminus-zero.service /etc/systemd/system/terminus-zero.service
systemctl daemon-reload
systemctl enable terminus-zero
systemctl restart terminus-zero
systemctl enable --now terminus-games.timer >/dev/null 2>&1

echo
echo "=================================================="
echo " Terminus Zero is running on port $(python3 -c 'import json;print(json.load(open("'"$CFG"'")).get("port",8765))')"
echo " Your token (type this into the Cardputer setup):"
echo
python3 -c 'import json; print("   ", json.load(open("'"$CFG"'"))["token"])'
echo "=================================================="
