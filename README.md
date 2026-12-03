# Terminus Zero

<img src="screenshots/icon.png" width="96" align="right" alt="Terminus Zero icon">

Turn Terminus services on and off from the CardputerZero, so you can free up RAM before running something heavy. Hacker styled: a boot sequence, a `root@terminus:~#` prompt, gradient graphs, and four color themes (press **T**): **matrix** (green), **cyber** (cyan/magenta), **amber** (old-school terminal) and **rainbow**. Your theme choice is remembered.

![Boot screen](screenshots/boot.png)

![All four themes: Services on the left, Monitor on the right](screenshots/themes.png)

- `◆` on / `◇` off, with how much RAM each service is using right now
- `~` = gets stopped by **Lean mode**, `*` = locked on (can't be stopped from the Cardputer)

Press **M** (or Tab) for the **Monitor** screen:

- **CPU**: total %, a bar for each core, and a scrolling graph
- **RAM**: % used, GB used of total, load average, and a scrolling graph
- **SWAP / DISK**: fill bars (if swap is filling up, Terminus is short on RAM and it's time for Lean mode)
- **NET**: download/upload speed with a mini graph
- **Uptime and temperature** in the title bar (the temperature is highlighted in red at 70°C or more)
- Graphs shade from cool to hot colors as usage climbs
- Updates every 2 seconds. Terminus keeps the last 3 minutes of history, so the graphs are already full when you open the screen. On a bigger terminal, the graphs get taller automatically.

## Two pieces

| Folder | Goes on | What it does |
|---|---|---|
| `server/` | Terminus | Small web service on port 8765. It only touches the services listed in its config, and every request needs your token. |
| `cardputer/` | CardputerZero | The app, plus the `terminus-backup` command for the B key. |

Both are plain Python 3, so there's nothing to install.

## 1. Set up Terminus

```
git clone https://github.com/justinmcmillen-lab/terminus-zero.git
cd terminus-zero/server
sudo bash install.sh
```

The installer finds your apps by itself and prints a **token** at the end. Keep the token, because the Cardputer needs it.

**What it finds:**
- Your known apps by their real names: Pond Drop, Dusty Gulch, Ragnar, Uptime Kuma, N.O.M.A.D., the websites, Reticulum, the tally book and Terminus Lab (the dashboard, Neural Map and SIGNAL; Lean mode switches it off). It finds them whether they run as services, Docker containers or Compose projects, and even when the container has a different name (Pond Drop lives in the `games` container).
- Every other Docker container, which covers all CasaOS apps.
- Any systemd service you've set up yourself. System services (ssh, Docker, CasaOS and anything installed as a Debian package) are left out.

If an app was **started by hand** (in a terminal, tmux or screen), the scan shows it as **LOOSE** and asks whether to turn it into a service. Answer **Y** and it does the work for you: it writes the systemd service, stops the hand-started copy and starts the service. From then on, Terminus Zero can switch it on and off, and it also comes back by itself after a reboot.

### Installed something new?

Press **S** on the Cardputer. Terminus scans again, adds new apps, drops ones you've uninstalled and shows what changed (for example `scan: +Jellyfin`). Your names and Lean/locked settings are kept. New apps start out **not** in Lean mode.

To run the same scan on Terminus (it can also turn hand-started apps into services):

```
sudo terminus-scan
```

Forgot the command? Press **H** on the Cardputer: the help screen shows it.

### Changing the list by hand (optional)

```
sudo nano /etc/terminus-zero/config.json
```

Each entry looks like this:

```json
{ "id": "ponddrop", "name": "Pond Drop", "kind": "systemd", "target": "pond-drop.service", "lean": true }
```

- `kind` tells the app how the service runs. Use `systemd` for a systemd service (`target` = the unit name), `docker` for a single container (`target` = the container name), or `compose` for a Docker Compose project such as N.O.M.A.D. or a CasaOS app (`target` = the project name).
- `"lean": true` means Lean mode will stop it.
- `"locked": true` means it can't be turned off from the Cardputer (good for the websites).

The config is re-read on every request, so you don't need to restart anything after editing it. To see everything running on Terminus, use `--discover` instead of `--autoconfig`.

## 2. Set up the CardputerZero

```
git clone https://github.com/justinmcmillen-lab/terminus-zero.git
cd terminus-zero/cardputer
bash setup.sh
```

It asks two things:

1. **Terminus address.** Press Enter to use `terminus` (works when the Cardputer is on Tailscale), or type Terminus's Wi-Fi IP, such as `192.168.1.50`. Run `hostname -I` on Terminus to find it.
2. **Token.** Type the one the installer printed.

It then tests the link and says `[ OK ]` or tells you what's wrong. Run `bash setup.sh` again any time to change either one.

Then put it on the home screen:

```
sudo sh install.sh
```

**Terminus Zero** now shows in the launcher with its own icon. From the launcher it draws straight onto the Cardputer's screen, the same way Gravy does. If the icon doesn't show up right away, run `sudo reboot`.

In any terminal on the Cardputer (or over SSH), just type:

```
terminus
```

**Updating:** run `git pull && sudo sh install.sh` in `terminus-zero/cardputer`. Your settings and theme are kept.

## 3. Backups (B key)

Press **B** and the Cardputer backs itself up to Terminus. You'll see a progress bar, the speed, the time left, and how many files were sent.

**What gets saved:** `/home` (your apps: Gravy, Pocket Sand, ZeroClaw and the rest), `/root`, `/etc` (Wi-Fi and system settings), `/opt`, `/usr/local`, the launcher with your themes and splash screens (`/usr/share/APPLaunch`), your cron jobs and a list of every installed package. Caches and trash are skipped.

**How it's stored:** each backup is a dated folder on Terminus, and `latest` always points to the newest one. Files that didn't change are shared with the backup before, so every folder is a full copy but only the changes take new space. The oldest backups are deleted once you have more than 7 (you can change that number).

```
/srv/backups/cardputer/2026-12-03_0045/home/...
/srv/backups/cardputer/latest -> 2026-12-03_0045
```

**Set it up once** on the Cardputer (without sudo):

```
cd terminus-zero/cardputer
bash setup-backup.sh
sudo sh install.sh
```

It asks for your Terminus username, makes an SSH key if you don't have one and puts it on Terminus. That's the only time you type your Terminus password. If `/srv/backups/cardputer` already exists and you can write to it, it's used. Otherwise the backups go in `backups/cardputer` in your home folder on Terminus. `install.sh` adds the `terminus-backup` command and a sudo rule that lets Terminus Zero run that one command without a password. Terminus needs `rsync` (`sudo apt install rsync`).

**From a terminal:** `sudo terminus-backup` does the same backup with a text progress bar.

**Getting files back:** copy them from Terminus, for example to restore Gravy's folder:

```
sudo rsync -a YOURUSER@terminus:/srv/backups/cardputer/latest/home/pi/Gravy/ /home/pi/Gravy/
```

To reinstall every program after a fresh install, use the saved package list:

```
sudo dpkg --set-selections < installed-packages.txt && sudo apt-get dselect-upgrade
```

(The package list is in `var/backups/` inside each backup.)

- Press **Q** during a backup to cancel. The half-done copy is never marked `latest`.
- The backup includes ZeroClaw's API key and your Wi-Fi passwords, so keep the backup folder private and out of any public repo.

## Games lobby (TERMINUS ARCADE)

![Games lobby](screenshots/lobby.png)

A cyberpunk arcade lobby for the `games` web server, so `http://terminus:8081/` shows a neon city full of game signs instead of "403 Forbidden". A rainy skyline with a synthwave sun, lit windows, blinking antennas and neon signs on the buildings sits behind a flickering **TERMINUS ARCADE** sign. Every game hangs as its own neon sign. Build it on Terminus:

```
sudo terminus-lobby
```

- It finds every game folder (any folder with an `index.html`) and takes each game's name, description, icon and color from its own page.
- **Logos:** Pond Drop and Dusty Gulch have hand-drawn neon logos: a drop of pond water with microbes swimming in it, and a Vegas-style arrow sign with chasing bulbs and a cactus. Other games get their icon in a neon frame, or their name as a neon sign. Want your own? Put a `logo.svg` or `logo.png` in the game's folder.
- **Dusty Gulch** runs on its own port (8080), so it's listed as an extra. Its sign says **OPEN** when it's running. When Terminus Zero switches it off, the sign goes dark and says **CLOSED**.
- The arrow keys move between games, which makes it work with a PS5 controller in the PS5's browser. It fits phones too, and it calms down (no rain or flicker) on devices set to reduce motion.
- **Added a game?** Run `sudo terminus-lobby` again.
- **Change the title, add more extras or hide a folder:** edit `lobby.json`. It sits next to the games, or in `/opt/terminus-zero/lobby-config/` if the games live inside the container. Then run it again.

## Games from GitHub (`terminus-games`)

Put a game that lives in its own GitHub repo on the games server with one command:

```
sudo terminus-games add https://github.com/justinmcmillen-lab/Stay-Blurry.git
sudo terminus-games add https://github.com/justinmcmillen-lab/Belt-Runner.git
```

- Each game is served at `http://terminus:8081/<folder>/`. The folder is the repo name in lowercase (`stay-blurry`, `belt-runner`), and the lobby is rebuilt for you.
- **Updates are automatic.** A timer pulls every game from GitHub every 15 minutes, so a push shows up on Terminus by itself. To pull right away, run `sudo terminus-games update`.
- `sudo terminus-games list` shows what it manages, and `sudo terminus-games remove <folder>` stops updating one.
- Pond Drop can be managed the same way: `sudo terminus-games add https://github.com/justinmcmillen-lab/Pond-Drop-Primordia.git pond-drop`.
- It works whether the games server uses a folder on Terminus or keeps the games inside the container. The `.git` folder is never copied to where the web server can see it.

## Keys

| Key | Does |
|---|---|
| `F` / `X` or Space (or arrows) | move up / down |
| `Z` / `C` (or arrows) | left = Services screen, right = Monitor screen |
| Enter | turn the selected service on or off (asks y/n before stopping) |
| `L` | **Lean mode**: stops every `~` service that's running |
| `N` | **Normal**: starts back up only what Lean mode stopped |
| `S` | **Scan** Terminus for new apps (and drop uninstalled ones) |
| `B` | **Backup**: back up the Cardputer to Terminus (see section 3) |
| `H` | **Help**: all the keys, plus the `sudo terminus-scan` reminder |
| `M` or Tab | switch between Services and Monitor |
| `T` | next color theme |
| `R` | refresh (Services refreshes every 10 seconds on its own, Monitor every 2) |
| `Q` | quit |

## Good to know

- **Updating:** run `git pull` in the `terminus-zero` folder on each machine. On Terminus, also run `sudo bash install.sh` again from `server/`. It keeps your config and token, and restarts the service for you.
- **If the repo is private,** `git clone` will ask you to sign in. Use your GitHub username and a personal access token as the password (GitHub → Settings → Developer settings → Personal access tokens).
- **Colors look flat?** The full gradients need a 256-color terminal. If the Cardputer's terminal only has 8 colors, the app uses a simpler version on its own. You can try running it with `TERM=xterm-256color python3 terminus_zero.py`.
- **Graphs show as dots or `#` instead of blocks?** The Cardputer's terminal isn't in UTF-8 mode. The app falls back to plain characters on its own, so it still works.

- **Stopped stays stopped until you start it.** Docker containers with the usual `unless-stopped` restart policy stay off. A stopped systemd service comes back on its own after a reboot if it's enabled, which is usually what you want.
- **Security.** The server runs as root because it needs `systemctl` and `docker`. It can only start, stop or restart the services in your list, and nothing else. Keep port 8765 off the internet and reach it only over Tailscale or your home Wi-Fi. If you want it to answer *only* on Tailscale, set `"bind"` to Terminus's Tailscale IP (`tailscale ip -4`).
- **Quick test from any computer:**
  `curl -H "Authorization: Bearer YOUR-TOKEN" http://terminus:8765/status`

---
By Justin McMillen
