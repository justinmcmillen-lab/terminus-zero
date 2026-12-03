#!/usr/bin/env bash
# Set up Terminus Zero on the CardputerZero.  Run:  bash setup.sh
# Asks for the token, writes ~/.config/terminus-zero.json, and tests the link.
cd "$(dirname "$0")"
CFG="$HOME/.config/terminus-zero.json"
mkdir -p "$HOME/.config"

echo "== Terminus Zero setup =="
read -r -p "Terminus address [http://terminus:8765]: " URL
URL=${URL:-http://terminus:8765}
case "$URL" in http*) ;; *) URL="http://$URL" ;; esac
case "$URL" in *:[0-9]*) ;; *) URL="$URL:8765" ;; esac

read -r -p "Token from Terminus: " TOKEN
TOKEN=$(echo "$TOKEN" | tr -d '[:space:]')
[ -n "$TOKEN" ] || { echo "No token entered. Run bash setup.sh again."; exit 1; }

umask 077
# Keep anything else already in the config (like the backup settings)
python3 - "$CFG" "$URL" "$TOKEN" <<'EOF'
import json, sys
path, url, token = sys.argv[1:]
try:
    c = json.load(open(path))
except (OSError, ValueError):
    c = {}
c.update(url=url, token=token)
with open(path, "w") as f:
    json.dump(c, f, indent=1)
EOF
echo "Saved $CFG"

echo "Testing link to Terminus..."
python3 - "$CFG" <<'EOF'
import json, sys, urllib.request, urllib.error
c = json.load(open(sys.argv[1]))
req = urllib.request.Request(c["url"].rstrip("/") + "/status",
                             headers={"Authorization": "Bearer " + c["token"]})
try:
    d = json.load(urllib.request.urlopen(req, timeout=6))
    print(f"[ OK ] connected to {d['host']} - {len(d['services'])} services")
except urllib.error.HTTPError as e:
    print("[FAIL] Terminus answered but said the token is wrong." if e.code == 401
          else f"[FAIL] Terminus answered with error {e.code}.")
    print("       Run  bash setup.sh  again and re-type the token.")
except Exception as e:
    print(f"[FAIL] can't reach {c['url']} ({getattr(e, 'reason', e)})")
    print("       Is Tailscale on? If not, run setup again and use Terminus's Wi-Fi IP,")
    print("       e.g. 192.168.1.50 (find it on Terminus with:  hostname -I)")
EOF

chmod +x terminus_zero.py 2>/dev/null
echo
if ! grep -q '"backup"' "$CFG" 2>/dev/null; then
  read -r -p "Set up backups to Terminus too (B key)? [Y/n] " YN
  case "$YN" in [nN]*) ;; *) bash ./setup-backup.sh; echo ;; esac
fi
echo "Add it to the home screen (and the terminus command):  sudo sh install.sh"
echo "Or run it here:             python3 $(pwd)/terminus_zero.py"
