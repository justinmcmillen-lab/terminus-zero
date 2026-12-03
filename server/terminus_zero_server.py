#!/usr/bin/env python3
"""
Terminus Zero - tiny control server for turning services on/off.

Runs on Terminus as root (so it can use systemctl and docker), but it will
ONLY touch the services listed in its config file. It never runs arbitrary
commands. Every request needs the token from the config.

  sudo python3 terminus_zero_server.py              # run the server
  sudo python3 terminus_zero_server.py --discover   # list services/containers to help fill in config

Config: /etc/terminus-zero/config.json  (override with TZERO_CONFIG=/path)
Python standard library only - nothing to install.
"""
import hmac
import json
import re
import os
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

CONFIG_PATH = os.environ.get("TZERO_CONFIG", "/etc/terminus-zero/config.json")
STATE_PATH = os.environ.get("TZERO_STATE", "/var/lib/terminus-zero/state.json")
LOCK = threading.Lock()


# ---------------------------------------------------------------- helpers
def run(cmd, timeout=60):
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return p.returncode, (p.stdout + p.stderr).strip()
    except FileNotFoundError:
        return 127, f"{cmd[0]} not found"
    except subprocess.TimeoutExpired:
        return 124, "timed out"


def load_config():
    with open(CONFIG_PATH) as f:
        cfg = json.load(f)
    ids = set()
    for s in cfg.get("services", []):
        if s["kind"] not in ("systemd", "docker", "compose"):
            raise ValueError(f"{s['id']}: kind must be systemd, docker or compose")
        if s["id"] in ids:
            raise ValueError(f"duplicate id {s['id']}")
        ids.add(s["id"])
    return cfg


def load_state():
    try:
        with open(STATE_PATH) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {"lean_stopped": []}


def save_state(state):
    os.makedirs(os.path.dirname(STATE_PATH), exist_ok=True)
    with open(STATE_PATH, "w") as f:
        json.dump(state, f)


def meminfo():
    info = {}
    with open("/proc/meminfo") as f:
        for line in f:
            k, v = line.split(":", 1)
            info[k] = int(v.split()[0]) * 1024  # kB -> bytes
    return {
        "total": info.get("MemTotal", 0),
        "available": info.get("MemAvailable", 0),
        "swap_total": info.get("SwapTotal", 0),
        "swap_free": info.get("SwapFree", 0),
    }


def read_int(path):
    try:
        with open(path) as f:
            return int(f.read().strip())
    except (OSError, ValueError):
        return None


# ------------------------------------------------------------ system monitor
HISTORY_LEN = 90          # samples kept (90 x 2s = 3 minutes)
SAMPLE_SECS = 2
STATS = {"cpu": [], "mem": [], "rx": [], "tx": [], "cores": []}
STATS_LOCK = threading.Lock()


def _cpu_times():
    """Return {name: (busy, total)} for 'cpu' and each core from /proc/stat."""
    out = {}
    with open("/proc/stat") as f:
        for line in f:
            if not line.startswith("cpu"):
                break
            parts = line.split()
            vals = list(map(int, parts[1:]))
            idle = vals[3] + (vals[4] if len(vals) > 4 else 0)  # idle + iowait
            total = sum(vals[:8])
            out[parts[0]] = (total - idle, total)
    return out


def _net_bytes():
    rx = tx = 0
    with open("/proc/net/dev") as f:
        for line in f.readlines()[2:]:
            name, data = line.split(":", 1)
            name = name.strip()
            if name == "lo" or name.startswith(("docker", "veth", "br-")):
                continue
            v = data.split()
            rx += int(v[0])
            tx += int(v[8])
    return rx, tx


def _push(key, val):
    lst = STATS[key]
    lst.append(val)
    del lst[:-HISTORY_LEN]


def sampler():
    prev_cpu, prev_net, prev_t = _cpu_times(), _net_bytes(), time.time()
    while True:
        time.sleep(SAMPLE_SECS)
        try:
            cpu, net, t = _cpu_times(), _net_bytes(), time.time()
            dt = max(t - prev_t, 0.001)

            def pct(name):
                b0, t0 = prev_cpu.get(name, (0, 0))
                b1, t1 = cpu.get(name, (0, 0))
                return round(100 * (b1 - b0) / (t1 - t0), 1) if t1 > t0 else 0.0

            m = meminfo()
            with STATS_LOCK:
                _push("cpu", pct("cpu"))
                STATS["cores"] = [pct(k) for k in sorted(cpu) if k != "cpu"]
                _push("mem", round(100 * (m["total"] - m["available"]) / m["total"], 1))
                _push("rx", int((net[0] - prev_net[0]) / dt))
                _push("tx", int((net[1] - prev_net[1]) / dt))
            prev_cpu, prev_net, prev_t = cpu, net, t
        except Exception as e:  # never let the sampler die
            sys.stderr.write(f"sampler: {e}\n")


def temps():
    """Best-effort CPU temperature in C (coretemp on the Mac mini)."""
    best = None
    base = "/sys/class/hwmon"
    try:
        for hw in os.listdir(base):
            p = os.path.join(base, hw)
            try:
                name = open(os.path.join(p, "name")).read().strip()
            except OSError:
                name = ""
            for fn in os.listdir(p):
                if fn.startswith("temp") and fn.endswith("_input"):
                    v = read_int(os.path.join(p, fn))
                    if v and (name in ("coretemp", "k10temp", "cpu_thermal") or best is None):
                        best = max(best or 0, v / 1000)
    except OSError:
        pass
    if best is None:
        v = read_int("/sys/class/thermal/thermal_zone0/temp")
        best = v / 1000 if v else None
    return round(best, 1) if best else None


def disks():
    out = []
    seen = set()
    with open("/proc/mounts") as f:
        for line in f:
            dev, mnt, fs = line.split()[:3]
            if not dev.startswith("/dev/") or fs in ("squashfs", "iso9660") or dev in seen:
                continue
            if mnt.startswith(("/boot", "/snap", "/var/lib/docker", "/run")):
                continue
            seen.add(dev)
            st = os.statvfs(mnt)
            total = st.f_blocks * st.f_frsize
            free = st.f_bavail * st.f_frsize
            if total:
                out.append({"mount": mnt, "total": total, "used": total - free})
    return out


def stats_payload():
    with open("/proc/uptime") as f:
        up = float(f.read().split()[0])
    load = os.getloadavg()
    with STATS_LOCK:
        hist = {k: list(v) for k, v in STATS.items()}
    return {
        "host": os.uname().nodename,
        "uptime": int(up),
        "load": [round(x, 2) for x in load],
        "ncpu": os.cpu_count(),
        "temp": temps(),
        "mem": meminfo(),
        "disks": disks(),
        "history": hist,
        "sample_secs": SAMPLE_SECS,
    }


# ---------------------------------------------------------- per-kind logic
def systemd_status(unit):
    code, out = run(["systemctl", "show", unit, "-p", "ActiveState", "-p", "MemoryCurrent"])
    props = dict(l.split("=", 1) for l in out.splitlines() if "=" in l)
    state = props.get("ActiveState", "unknown")
    mem = props.get("MemoryCurrent", "")
    mem = int(mem) if mem.isdigit() else None
    return state == "active", state, mem


def docker_status(name):
    code, out = run(["docker", "inspect", "-f", "{{.State.Status}} {{.Id}}", name])
    if code != 0:
        return False, "missing", None
    status, cid = (out.split() + ["", ""])[:2]
    mem = None
    if status == "running":
        # cgroup v2 (Debian 12) first, then cgroup v1
        for p in (f"/sys/fs/cgroup/system.slice/docker-{cid}.scope/memory.current",
                  f"/sys/fs/cgroup/memory/docker/{cid}/memory.usage_in_bytes"):
            mem = read_int(p)
            if mem is not None:
                break
    return status == "running", status, mem


def compose_containers(target):
    """Containers of a Docker Compose project. target = project name, or its folder."""
    label = ("com.docker.compose.project.working_dir=" if target.startswith("/")
             else "com.docker.compose.project=") + target
    code, out = run(["docker", "ps", "-a", "-q", "--filter", "label=" + label])
    return out.split() if code == 0 else []


def compose_status(path):
    ids = compose_containers(path)
    if not ids:
        return False, "stopped", None
    running, mem = 0, 0
    for cid in ids:
        on, _, m = docker_status(cid)
        running += on
        mem += m or 0
    if running == 0:
        return False, "stopped", None
    state = "running" if running == len(ids) else f"partial {running}/{len(ids)}"
    return True, state, mem or None


def service_status(s):
    kind, target = s["kind"], s["target"]
    if kind == "systemd":
        return systemd_status(target)
    if kind == "docker":
        return docker_status(target)
    return compose_status(target)


def service_action(s, action):
    kind, target = s["kind"], s["target"]
    if kind == "systemd":
        return run(["systemctl", action, target], timeout=120)
    if kind == "docker":
        return run(["docker", action, target], timeout=120)
    # compose: act on every container in the project (no compose plugin needed)
    ids = compose_containers(target)
    if not ids:
        return 1, f"no containers found for compose project {target}"
    return run(["docker", action] + ids, timeout=180)


# ------------------------------------------------------------- endpoints
def status_payload(cfg):
    out = []
    for s in cfg["services"]:
        on, state, mem = service_status(s)
        out.append({
            "id": s["id"], "name": s.get("name", s["id"]),
            "on": on, "state": state, "mem": mem,
            "lean": bool(s.get("lean", False)),
            "locked": bool(s.get("locked", False)),
        })
    st = load_state()
    return {"host": os.uname().nodename, "mem": meminfo(),
            "services": out, "lean_mode": bool(st.get("lean_stopped"))}


def do_lean(cfg):
    """Stop every running service marked lean:true and remember which ones."""
    stopped, errors = [], []
    for s in cfg["services"]:
        if not s.get("lean") or s.get("locked"):
            continue
        on, _, _ = service_status(s)
        if on:
            code, out = service_action(s, "stop")
            if code == 0:
                stopped.append(s["id"])
            else:
                errors.append(f"{s['id']}: {out}")
    st = load_state()
    st["lean_stopped"] = sorted(set(st.get("lean_stopped", [])) | set(stopped))
    save_state(st)
    return {"ok": not errors, "stopped": stopped, "errors": errors}


def do_restore(cfg):
    """Start back up whatever lean mode stopped."""
    st = load_state()
    by_id = {s["id"]: s for s in cfg["services"]}
    started, errors = [], []
    for sid in st.get("lean_stopped", []):
        s = by_id.get(sid)
        if not s:
            continue
        code, out = service_action(s, "start")
        if code == 0:
            started.append(sid)
        else:
            errors.append(f"{sid}: {out}")
    st["lean_stopped"] = []
    save_state(st)
    return {"ok": not errors, "started": started, "errors": errors}


class Handler(BaseHTTPRequestHandler):
    server_version = "TerminusZero/1.0"

    def log_message(self, fmt, *args):
        sys.stderr.write("%s %s\n" % (self.address_string(), fmt % args))

    def send(self, code, obj):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def authed(self, cfg):
        got = self.headers.get("Authorization", "")
        want = "Bearer " + cfg["token"]
        if hmac.compare_digest(got.encode(), want.encode()):
            return True
        self.send(401, {"ok": False, "error": "bad token"})
        return False

    def do_GET(self):
        cfg = load_config()
        if not self.authed(cfg):
            return
        if self.path == "/status":
            return self.send(200, status_payload(cfg))
        if self.path == "/stats":
            return self.send(200, stats_payload())
        self.send(404, {"ok": False, "error": "not found"})

    def do_POST(self):
        cfg = load_config()
        if not self.authed(cfg):
            return
        parts = self.path.strip("/").split("/")
        with LOCK:
            if parts == ["lean"]:
                return self.send(200, do_lean(cfg))
            if parts == ["restore"]:
                return self.send(200, do_restore(cfg))
            if parts == ["scan"]:
                return self.send(200, scan(quiet=True))
            if len(parts) == 3 and parts[0] == "service" and parts[2] in ("start", "stop", "restart"):
                s = next((x for x in cfg["services"] if x["id"] == parts[1]), None)
                if not s:
                    return self.send(404, {"ok": False, "error": "unknown service"})
                if s.get("locked") and parts[2] == "stop":
                    return self.send(403, {"ok": False, "error": f"{s['id']} is locked on"})
                code, out = service_action(s, parts[2])
                if code == 0 and parts[2] == "start":
                    st = load_state()
                    if s["id"] in st.get("lean_stopped", []):
                        st["lean_stopped"].remove(s["id"])
                        save_state(st)
                return self.send(200 if code == 0 else 500,
                                 {"ok": code == 0, "output": out[-400:]})
        self.send(404, {"ok": False, "error": "not found"})


# --------------------------------------------------------------- discover
def discover():
    print("== systemd services that are running (skip the system ones) ==")
    code, out = run(["systemctl", "list-units", "--type=service", "--state=running",
                     "--no-legend", "--no-pager", "--plain"])
    for line in out.splitlines():
        print("  ", line.split()[0])
    print("\n== docker containers (incl. CasaOS apps) ==")
    code, out = run(["docker", "ps", "-a", "--format",
                     "{{.Names}}\t{{.Status}}\t{{.Label \"com.docker.compose.project.working_dir\"}}"])
    print(out if code == 0 else "   (docker not available)")
    print("\n== what's listening on which port ==")
    code, out = run(["ss", "-tlnp"])
    print(out)


# ------------------------------------------------------------ autoconfig
# (id, display name, regex to look for, stopped by Lean mode, locked on)
# The regex is checked against service/container/project names, the folders a
# container serves from, and the command line + folder of running programs.
KNOWN_APPS = [
    ("ponddrop", "Pond Drop", r"pond|^games$", True, False),
    ("gulch", "Dusty Gulch", r"gulch|dusty", True, False),
    ("ragnar", "Ragnar", r"ragnar", True, False),
    ("uptimekuma", "Uptime Kuma", r"uptime.?kuma", False, False),
    ("nomad", "N.O.M.A.D.", r"nomad", False, False),
    ("websites", "Websites", r"caddy", False, True),
    ("reticulum", "Reticulum", r"rnsd|reticulum", False, False),
    ("tallybook", "Tally Book", r"tally", False, True),
    ("terminuslab", "Terminus Lab", r"terminus.?lab", True, False),   # dashboard, Neural Map and SIGNAL
]
UNIT_DIR = os.environ.get("TZERO_UNIT_DIR", "/etc/systemd/system")


def _systemd_units():
    units = set()
    for cmd in (["systemctl", "list-units", "--type=service", "--all", "--no-legend", "--plain", "--no-pager"],
                ["systemctl", "list-unit-files", "--type=service", "--no-legend", "--no-pager"]):
        code, out = run(cmd)
        if code == 0:
            for line in out.splitlines():
                parts = line.split()
                if parts and parts[0].endswith(".service") and "@" not in parts[0]:
                    units.add(parts[0])
    units.discard("terminus-zero.service")
    return sorted(units)


def _docker_containers():
    """[(name, compose project, 'what it serves' text)] for every container."""
    code, out = run(["docker", "ps", "-a", "--format",
                     '{{.Names}}\t{{.Label "com.docker.compose.project"}}'])
    if code != 0:
        return []
    rows = []
    for line in out.splitlines():
        name, _, project = line.partition("\t")
        name = name.strip()
        if not name:
            continue
        c2, mounts = run(["docker", "inspect", "-f",
                          "{{range .Mounts}}{{.Source}} {{end}}{{.Config.Image}}", name])
        rows.append((name, project.strip(), mounts if c2 == 0 else ""))
    return rows


def _processes():
    """Running programs: dicts with pid, args (list), cmd (text), cwd, user, unit."""
    import pwd
    procs = []
    for d in os.listdir("/proc"):
        if not d.isdigit() or int(d) == os.getpid():
            continue
        try:
            with open(f"/proc/{d}/cmdline", "rb") as f:
                args = [a.decode(errors="replace") for a in f.read().split(b"\0") if a]
            if not args:
                continue
            cwd = os.readlink(f"/proc/{d}/cwd")
            uid = os.stat(f"/proc/{d}").st_uid
            with open(f"/proc/{d}/cgroup") as f:
                cg = f.read()
        except OSError:
            continue
        try:
            user = pwd.getpwuid(uid).pw_name
        except KeyError:
            user = str(uid)
        unit = ""
        for part in cg.replace("\n", "/").split("/"):
            if part.endswith(".service") and "@" not in part:   # not user@1000.service etc.
                unit = part
        procs.append({"pid": int(d), "args": args, "cmd": " ".join(args),
                      "cwd": cwd, "user": user, "unit": unit})
    return procs


def _ask(question):
    if not sys.stdin.isatty():
        return False
    try:
        return input(question + " [Y/n] ").strip().lower() in ("", "y", "yes")
    except EOFError:
        return False


def adopt(proc, sid, name):
    """Turn a program that was started by hand into a systemd service."""
    import shlex
    import signal
    import re
    unit = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") + ".service"   # "Dusty Gulch" -> dusty-gulch.service
    exe = proc["args"][0]
    if not exe.startswith("/"):
        code, out = run(["sh", "-c", "command -v " + shlex.quote(exe)])
        if code == 0 and out.strip().startswith("/"):
            exe = out.strip()
    cmd = " ".join(shlex.quote(a) for a in [exe] + proc["args"][1:])
    lines = ["[Unit]", f"Description={name} (set up by Terminus Zero)",
             "After=network-online.target", "Wants=network-online.target", "",
             "[Service]"]
    if proc["user"] != "root":
        lines.append(f"User={proc['user']}")
    lines += [f"WorkingDirectory={proc['cwd']}", f"ExecStart={cmd}",
              "Restart=on-failure", "RestartSec=3", "",
              "[Install]", "WantedBy=multi-user.target", ""]
    path = os.path.join(UNIT_DIR, unit)
    with open(path, "w") as f:
        f.write("\n".join(lines))
    print(f"         wrote {path}")
    run(["systemctl", "daemon-reload"])
    # stop the hand-started copy so the service can take its port
    try:
        os.kill(proc["pid"], signal.SIGTERM)
        for _ in range(50):
            time.sleep(0.2)
            os.kill(proc["pid"], 0)
        os.kill(proc["pid"], signal.SIGKILL)
        time.sleep(0.5)
    except ProcessLookupError:
        pass
    code, out = run(["systemctl", "enable", "--now", unit], timeout=60)
    ok = code == 0 and systemd_status(unit)[0]
    print(f"         {'started' if ok else 'FAILED to start'} {unit}"
          + ("" if ok else f" - check:  journalctl -u {unit} -n 30"))
    return {"kind": "systemd", "target": unit}


# system pieces that never belong in the list
SKIP_UNITS = re.compile(r"^(terminus-zero|casaos|docker|containerd|tailscaled|ssh|sshd|smbd|nmbd|"
                        r"systemd-|getty|networking|NetworkManager|wpa_supplicant|cron|rsyslog|"
                        r"dbus|polkit|udisks|avahi|cups|bluetooth|ModemManager|lightdm|gdm|sddm)", re.I)


def _own_units():
    """systemd services you (or Claude) made by hand: files in /etc/systemd/system
    that no Debian package installed."""
    out = []
    try:
        names = os.listdir(UNIT_DIR)
    except OSError:
        return out
    for n in sorted(names):
        path = os.path.join(UNIT_DIR, n)
        if not n.endswith(".service") or "@" in n or os.path.islink(path) or SKIP_UNITS.match(n):
            continue
        code, _ = run(["dpkg", "-S", path])
        if code != 0:                    # not from a package -> hand-made
            out.append(n)
    return out


def _exists(svc):
    kind, target = svc["kind"], svc["target"]
    if kind == "systemd":
        code, out = run(["systemctl", "show", target, "-p", "LoadState"])
        return code == 0 and "not-found" not in out
    if kind == "docker":
        return run(["docker", "inspect", "-f", "{{.Id}}", target])[0] == 0
    return bool(compose_containers(target))


def _pretty(name):
    name = re.sub(r"\.service$", "", name)
    name = re.sub(r"[-_.]+", " ", name).strip()
    return name[:1].upper() + name[1:] if name else name


def scan(interactive=False, write=True, quiet=False):
    """Find apps on Terminus and merge them into the config.
    Keeps your edits (names, lean, locked), adds anything new, drops apps that
    no longer exist. With interactive=True it offers to turn hand-started apps
    into services."""
    import secrets
    say = (lambda *a: None) if quiet else print
    units = _systemd_units()
    containers = _docker_containers()
    projects = sorted({p for _, p, _ in containers if p})
    procs = [p for p in _processes() if "terminus_zero" not in p["cmd"]]

    try:
        with open(CONFIG_PATH) as f:
            old = json.load(f)
    except (OSError, ValueError):
        old = {}
    keep, removed = [], []
    for svc in old.get("services", []):
        (keep if _exists(svc) else removed).append(svc)
    for svc in removed:
        say(f"  gone   {svc.get('name', svc['id']):<12} ({svc['kind']}: {svc['target']}) - removed")
    have = {(s["kind"], s["target"]) for s in keep}
    ids = {s["id"] for s in keep}
    added, loose_left = [], []

    def add(sid, name, entry, lean=False, locked=False):
        if (entry["kind"], entry["target"]) in have:
            return
        base, n = sid, 2
        while sid in ids:
            sid, n = f"{base}{n}", n + 1
        e = {"id": sid, "name": name, **entry}
        if lean:
            e["lean"] = True
        if locked:
            e["locked"] = True
        keep.append(e)
        have.add((entry["kind"], entry["target"]))
        ids.add(sid)
        added.append(name)
        say(f"  new    {name:<12} -> {entry['kind']}: {entry['target']}")

    # 1) apps we know by name (nice names + Lean settings)
    for sid, name, pat, lean, locked in KNOWN_APPS:
        rx = re.compile(pat, re.I)
        cands = ([{"kind": "compose", "target": p} for p in projects if rx.search(p)]
                 + [{"kind": "docker", "target": n} for n, proj, serves in containers
                    if (rx.search(n) or rx.search(serves)) and not (proj and rx.search(proj))]
                 + [{"kind": "systemd", "target": u} for u in units if rx.search(u)])
        for p in procs:
            if p["unit"] and (rx.search(p["cmd"]) or rx.search(p["cwd"])):
                c = {"kind": "systemd", "target": p["unit"]}
                if c not in cands:
                    cands.append(c)
        if any((c["kind"], c["target"]) in have for c in cands):
            continue                                   # already in the list
        running = [c for c in cands if service_status(c)[0]]
        entry = running[0] if running else (cands[0] if cands else None)
        loose = [p for p in procs if not p["unit"] and (rx.search(p["cmd"]) or rx.search(p["cwd"]))
                 and not p["cmd"].startswith(("sudo ", "-bash", "bash", "sh ", "tmux", "screen", "SCREEN"))]
        loose.sort(key=lambda p: not rx.search(p["cmd"]))
        if entry and not running and loose:
            entry = None                               # stopped leftover; the real one runs by hand
        if not entry and loose:
            say(f"  LOOSE  {name:<12} started by hand: {loose[0]['cmd'][:58]}")
            if interactive and _ask(f"         Turn {name} into a service so Terminus Zero can switch it?"):
                entry = adopt(loose[0], sid, name)
            else:
                loose_left.append(name)
                continue
        if entry:
            add(sid, name, entry, lean, locked)

    # 2) everything else: other containers / CasaOS apps, and services you made
    for proj in projects:
        members = [n for n, pj, _ in containers if pj == proj]
        if any(("docker", n) in have for n in members):
            continue                     # one of its containers is already listed on its own
        add(re.sub(r"[^a-z0-9]+", "", proj.lower()) or "app", _pretty(proj),
            {"kind": "compose", "target": proj})
    for n, proj, _ in containers:
        if not proj:
            add(re.sub(r"[^a-z0-9]+", "", n.lower()) or "app", _pretty(n),
                {"kind": "docker", "target": n})
    for u in _own_units():
        add(re.sub(r"[^a-z0-9]+", "", u[:-8].lower()) or "app", _pretty(u),
            {"kind": "systemd", "target": u})

    cfg = {
        "token": old.get("token") or secrets.token_urlsafe(24),
        "bind": old.get("bind", "0.0.0.0"),
        "port": old.get("port", 8765),
        "services": keep,
    }
    if write:
        os.makedirs(os.path.dirname(CONFIG_PATH), exist_ok=True)
        if old:
            with open(CONFIG_PATH + ".bak", "w") as f:
                json.dump(old, f, indent=2)
        fd = os.open(CONFIG_PATH, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump(cfg, f, indent=2)
    say(f"\n{len(keep)} services in the list: {len(added)} new, {len(removed)} removed")
    if loose_left:
        say("Started by hand (can't switch yet): " + ", ".join(loose_left))
        say("Run  sudo terminus-scan  and answer Y.")
    return {"ok": True, "added": added, "removed": [s.get("name", s["id"]) for s in removed],
            "loose": loose_left, "total": len(keep)}


def autoconfig():
    return scan(interactive=True)


def main():
    if "--discover" in sys.argv:
        return discover()
    if "--autoconfig" in sys.argv:
        return autoconfig()
    cfg = load_config()
    host = cfg.get("bind", "0.0.0.0")
    port = int(cfg.get("port", 8765))
    threading.Thread(target=sampler, daemon=True).start()
    print(f"Terminus Zero on {host}:{port} - {len(cfg['services'])} services", flush=True)
    ThreadingHTTPServer((host, port), Handler).serve_forever()


if __name__ == "__main__":
    main()
