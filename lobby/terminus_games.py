#!/usr/bin/env python3
"""
terminus_games.py - put games from GitHub on the Terminus games server and keep them updated.

  sudo terminus-games add <git-url> [folder]   install a game (or re-point an existing folder)
  sudo terminus-games update                    pull every game, copy changes, rebuild the lobby
  sudo terminus-games list                      show the games it manages
  sudo terminus-games remove <folder>           stop managing a game (leaves its files)

Each game is cloned into /opt/terminus-games/<folder>, then copied (without .git)
into the 'games' container's web folder, so it's served at http://terminus:8081/<folder>/.
A timer runs 'update' every 15 minutes, so a push to GitHub shows up on its own.
Python standard library only.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

CONTAINER = os.environ.get("LOBBY_CONTAINER", "games")
WEBROOT = "/usr/share/nginx/html"
SRC = "/opt/terminus-games"
LIST = "/etc/terminus-zero/games.json"
LOBBY = "/opt/terminus-zero/make_lobby.py"


def sh(cmd, cwd=None):
    p = subprocess.run(cmd, capture_output=True, text=True, cwd=cwd)
    return p.returncode, (p.stdout + p.stderr).strip()


def load():
    try:
        with open(LIST) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def save(games):
    os.makedirs(os.path.dirname(LIST), exist_ok=True)
    with open(LIST, "w") as f:
        json.dump(games, f, indent=2)


def games_dir():
    """Host folder mounted into the games container, or None if the games live inside it."""
    code, out = sh(["docker", "inspect", "-f",
                    '{{range .Mounts}}{{.Source}}|{{.Destination}}{{"\\n"}}{{end}}', CONTAINER])
    if code != 0:
        sys.exit(f"Can't find the '{CONTAINER}' container. Is it running?  sudo docker ps -a")
    for line in out.splitlines():
        src, _, dst = line.partition("|")
        if dst.rstrip("/") == WEBROOT and os.path.isdir(src):
            return src
    return None


def clean(name):
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")


def folder_from_url(url):
    parts = [x for x in re.split(r"[/:]", url) if x and x != ".git"]
    return clean(re.sub(r"\.git$", "", parts[-1])) if parts else ""


def publish(folder, root):
    """Copy the clone, minus .git and READMEs' extras, to where nginx serves it."""
    src = os.path.join(SRC, folder)
    ignore = shutil.ignore_patterns(".git", ".github", ".gitignore")
    if root:
        dst = os.path.join(root, folder)
        tmp = dst + ".new"
        shutil.rmtree(tmp, ignore_errors=True)
        shutil.copytree(src, tmp, ignore=ignore)
        for dp, dn, fn in os.walk(tmp):
            for n in dn:
                os.chmod(os.path.join(dp, n), 0o755)
            for n in fn:
                os.chmod(os.path.join(dp, n), 0o644)
        old = dst + ".old"
        shutil.rmtree(old, ignore_errors=True)
        if os.path.exists(dst):
            os.rename(dst, old)
        os.rename(tmp, dst)
        shutil.rmtree(old, ignore_errors=True)
    else:
        tmp = tempfile.mkdtemp()
        stage = os.path.join(tmp, folder)
        shutil.copytree(src, stage, ignore=ignore)
        sh(["docker", "exec", CONTAINER, "rm", "-rf", f"{WEBROOT}/{folder}"])
        code, out = sh(["docker", "cp", stage, f"{CONTAINER}:{WEBROOT}/{folder}"])
        sh(["docker", "exec", CONTAINER, "chmod", "-R", "a+rX", f"{WEBROOT}/{folder}"])
        shutil.rmtree(tmp, ignore_errors=True)
        if code != 0:
            sys.exit(f"Couldn't copy {folder} into the container: {out}")


def rebuild_lobby():
    if os.path.exists(LOBBY):
        code, out = sh([sys.executable, LOBBY])
        print(out.splitlines()[-1] if out else "Lobby rebuilt.")


def cmd_add(url, folder=None):
    folder = clean(folder) if folder else folder_from_url(url)
    if not folder:
        sys.exit("Couldn't work out a folder name from that URL. Add one:  terminus-games add <url> <folder>")
    games = load()
    clone = os.path.join(SRC, folder)
    os.makedirs(SRC, exist_ok=True)
    if os.path.isdir(os.path.join(clone, ".git")):
        sh(["git", "remote", "set-url", "origin", url], cwd=clone)
        code, out = sh(["git", "pull", "--ff-only"], cwd=clone)
    else:
        shutil.rmtree(clone, ignore_errors=True)
        print(f"Downloading {url} ...")
        code, out = sh(["git", "clone", "--depth", "1", url, clone])
    if code != 0:
        sys.exit("git failed:\n" + out)
    if not os.path.exists(os.path.join(clone, "index.html")):
        print("Warning: this repo has no index.html at its top level, so the browser may show 403.")
    root = games_dir()
    publish(folder, root)
    games[folder] = url
    save(games)
    print(f"{folder} is live at http://terminus:8081/{folder}/")
    rebuild_lobby()


def cmd_update(quiet=False):
    games = load()
    if not games:
        if not quiet:
            print("No games yet. Add one with:  sudo terminus-games add <git-url>")
        return
    root = None
    root_checked = False
    changed = 0
    for folder, url in games.items():
        clone = os.path.join(SRC, folder)
        if not os.path.isdir(os.path.join(clone, ".git")):
            code, out = sh(["git", "clone", "--depth", "1", url, clone])
            new = code == 0
        else:
            _, before = sh(["git", "rev-parse", "HEAD"], cwd=clone)
            code, out = sh(["git", "pull", "--ff-only"], cwd=clone)
            _, after = sh(["git", "rev-parse", "HEAD"], cwd=clone)
            new = code == 0 and before != after
        if code != 0:
            print(f"{folder}: couldn't update ({out.splitlines()[-1] if out else 'git error'})")
            continue
        if not root_checked:
            root, root_checked = games_dir(), True
        # also re-copy if the served copy went missing (e.g. container re-created)
        served = os.path.exists(os.path.join(root, folder, "index.html")) if root else \
            sh(["docker", "exec", CONTAINER, "test", "-e", f"{WEBROOT}/{folder}/index.html"])[0] == 0
        if new or not served:
            publish(folder, root)
            changed += 1
            print(f"{folder}: updated")
        elif not quiet:
            print(f"{folder}: up to date")
    if changed:
        rebuild_lobby()


def main():
    if os.geteuid() != 0:
        os.execvp("sudo", ["sudo", sys.executable] + sys.argv)
    a = sys.argv[1:]
    if not a or a[0] in ("-h", "--help", "help"):
        print(__doc__.strip())
    elif a[0] == "add" and len(a) in (2, 3):
        cmd_add(a[1], a[2] if len(a) == 3 else None)
    elif a[0] == "update":
        cmd_update(quiet="--quiet" in a)
    elif a[0] == "list":
        for folder, url in load().items():
            print(f"{folder:<20} {url}")
    elif a[0] == "remove" and len(a) == 2:
        games = load()
        games.pop(a[1], None)
        save(games)
        print(f"{a[1]} is no longer updated. Its files are still served; delete them by hand if you want it gone.")
    else:
        sys.exit(__doc__.strip())


if __name__ == "__main__":
    main()
