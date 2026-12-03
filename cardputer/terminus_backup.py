#!/usr/bin/env python3
"""
terminus-backup - back up this CardputerZero to Terminus.

Copies /home, /root, /etc, /opt, /usr/local, the launcher (/usr/share/APPLaunch)
and the cron jobs to Terminus over SSH with rsync. Each backup is a dated
snapshot folder. Files that didn't change are hard links to the previous
snapshot, so every snapshot is complete but only changed files take new space.
The newest one is always called "latest". The oldest are deleted after "keep".

On Terminus it looks like:
    /srv/backups/cardputer/2026-12-03_0045/home/...
    /srv/backups/cardputer/latest -> 2026-12-03_0045

Run it:          sudo terminus-backup
Terminus Zero:   press B   (runs  sudo -n terminus-backup --machine)

Settings live in the "backup" part of ~/.config/terminus-zero.json and are
written by  bash setup-backup.sh :
    "backup": {"target": "justin@192.168.1.50", "dest": "/srv/backups/cardputer",
               "key": "/home/pi/.ssh/id_ed25519", "keep": 7}

--machine prints simple lines for the app:  @step text / @pct 45 1.2MB/s 0:00:12 /
@ok text / @warn text / @err text
"""
import json
import os
import re
import shlex
import signal
import subprocess
import sys
import time

SOURCES = ["/home", "/root", "/etc", "/opt", "/usr/local", "/usr/share/APPLaunch",
           "/var/spool/cron", "/var/backups/installed-packages.txt"]
EXCLUDES = [".cache", "__pycache__", "*.pyc", ".Trash*", ".local/share/Trash",
            "*.swp", "lost+found"]
PKG_LIST = "/var/backups/installed-packages.txt"
OK_TARGET = re.compile(r"^[A-Za-z0-9._-]+@[A-Za-z0-9._:-]+$")
OK_DEST = re.compile(r"^[A-Za-z0-9._/~-]+$")
MACHINE = "--machine" in sys.argv
_mid_bar = [False]


def out(kind, text):
    if MACHINE:
        print(f"@{kind} {text}", flush=True)
    elif kind == "pct":
        pct, speed, eta = (text.split() + ["", "", ""])[:3]
        print(f"\r  [{'#' * (int(pct) // 4):<25}] {pct:>3}%  {speed}  {eta}   ",
              end="", flush=True)
        _mid_bar[0] = True
    else:
        label = {"step": "==", "ok": "OK", "warn": "!!", "err": "ERR"}[kind]
        print(("\n" if _mid_bar[0] else "") + f"{label} {text}", flush=True)
        _mid_bar[0] = False


def config_path():
    for i, a in enumerate(sys.argv):
        if a == "--config" and i + 1 < len(sys.argv):
            return sys.argv[i + 1]
    return os.environ.get("TZERO_CONFIG") or os.path.expanduser("~/.config/terminus-zero.json")


def load():
    path = config_path()
    try:
        with open(path) as f:
            b = json.load(f).get("backup")
    except (OSError, ValueError):
        b = None
    if not b:
        out("err", "backups aren't set up yet - run: bash setup-backup.sh")
        sys.exit(2)
    target, dest = b.get("target", ""), b.get("dest", "")
    key = b.get("key") or ""
    keep = int(b.get("keep", 7))
    if not OK_TARGET.match(target) or not OK_DEST.match(dest) or ".." in dest:
        out("err", "backup target or folder in the config looks wrong")
        sys.exit(2)
    if not os.path.isfile(key):
        out("err", f"SSH key not found: {key}")
        sys.exit(2)
    return target, dest.rstrip("/") or "/", key, max(1, keep)


def ssh_cmd(key):
    kh = os.path.join(os.path.dirname(key), "known_hosts")
    return ["ssh", "-i", key, "-o", "IdentitiesOnly=yes", "-o", "BatchMode=yes",
            "-o", "ConnectTimeout=8", "-o", f"UserKnownHostsFile={kh}",
            "-o", "StrictHostKeyChecking=accept-new"]


def remote(ssh, target, command, timeout=60):
    return subprocess.run(ssh + [target, command], capture_output=True, text=True,
                          timeout=timeout, stdin=subprocess.DEVNULL)


def main():
    if os.geteuid() != 0:
        out("err", "needs root to read every file - run: sudo terminus-backup")
        sys.exit(2)
    target, dest, key, keep = load()
    ssh = ssh_cmd(key)
    stamp = time.strftime("%Y-%m-%d_%H%M")
    host = target.split("@", 1)[1]

    out("step", f"linking {host}")
    try:
        r = remote(ssh, target, f"mkdir -p {shlex.quote(dest)} && command -v rsync", timeout=20)
    except subprocess.TimeoutExpired:
        out("err", f"no answer from {host}")
        sys.exit(1)
    if r.returncode != 0:
        msg = (r.stderr.strip().splitlines() or ["?"])[-1]
        if "rsync" not in r.stdout and r.returncode == 1 and not r.stderr.strip():
            msg = "rsync isn't installed on Terminus (sudo apt install rsync)"
        out("err", msg[:120])
        sys.exit(1)

    out("step", "saving package list")
    try:
        with open(PKG_LIST, "w") as f:
            subprocess.run(["dpkg", "--get-selections"], stdout=f, check=False)
    except OSError:
        pass

    out("step", "copying files")
    sources = [s for s in SOURCES if os.path.exists(s)]
    cmd = ["rsync", "-aHR", "--numeric-ids", "--info=progress2", "--no-inc-recursive",
           "--stats", "--link-dest=../latest", "-e", " ".join(shlex.quote(a) for a in ssh)]
    cmd += [f"--exclude={e}" for e in EXCLUDES]
    cmd += sources + [f"{target}:{dest}/{stamp}/"]
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                         stdin=subprocess.DEVNULL)

    def cancel(*_):                     # Terminus Zero's cancel key sends SIGTERM
        p.terminate()
        out("err", "cancelled - the half-done copy is left out of 'latest'")
        sys.exit(130)
    signal.signal(signal.SIGTERM, cancel)
    signal.signal(signal.SIGINT, cancel)
    buf, errors, stats, last = b"", [], {}, 0.0
    prog = re.compile(rb"(\d+)%\s+(\S+/s)\s+(\d+:\d\d:\d\d)")
    while True:
        chunk = p.stdout.read1(4096) if hasattr(p.stdout, "read1") else p.stdout.read(4096)
        if not chunk:
            break
        buf += chunk
        parts = re.split(rb"[\r\n]", buf)
        buf = parts.pop()
        for line in parts:
            m = prog.search(line)
            if m:
                if time.time() - last > 0.4 or m.group(1) == b"100":
                    out("pct", " ".join(g.decode() for g in m.groups()))
                    last = time.time()
                continue
            text = line.decode(errors="replace").strip()
            if text.startswith(("rsync:", "rsync error", "ssh:", "file has vanished")):
                if "link-dest arg does not exist" not in text:
                    errors.append(text)
            for name, label in (("files", "Number of regular files transferred"),
                                 ("bytes", "Total transferred file size")):
                if text.startswith(label):
                    stats[name] = int(re.sub(r"\D", "", text.split(":", 1)[1].split("bytes")[0]) or 0)
    rc = p.wait()

    # 0 = fine, 24 = some files vanished while copying (normal), 23 = some files skipped
    if rc not in (0, 23, 24):
        out("err", (errors[-1] if errors else f"rsync stopped (code {rc})")[:120])
        sys.exit(1)

    out("step", "updating latest + cleanup")
    clean = (f"cd {shlex.quote(dest)} && ln -sfn {stamp} latest && "
             f"ls -1d 20??-??-??_???? 2>/dev/null | sort | head -n -{keep} | xargs -r rm -rf --")
    try:
        remote(ssh, target, clean, timeout=600)
    except subprocess.TimeoutExpired:
        pass

    n, size = stats.get("files", 0), stats.get("bytes", 0)
    sz = f"{size / 1024 ** 2:.1f}M" if size >= 1024 ** 2 else f"{size / 1024:.0f}K"
    if rc == 23:
        out("warn", f"{stamp}: {n} files, {sz} - some skipped: {(errors or ['?'])[-1][:60]}")
    else:
        out("ok", f"{stamp}: {n} files, {sz} sent")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        out("err", "cancelled")
        sys.exit(130)
