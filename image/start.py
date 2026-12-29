"""Starts slayarr's parts in the one image and stays as their parent: the catalog server, the
converter, cast, the gateway, and the Cloudflare tunnel when TUNNEL_TOKEN is set. If one stops,
everything stops, and Docker starts the container again.

It starts as root only to make /data writable, then runs everything as PUID:PGID (99:100 on
Unraid; "nobody" otherwise), so a folder mounted from the NAS works without chown by hand."""
import os
import signal
import subprocess
import sys
import time

env = os.environ
uid, gid = int(env.get("PUID") or 65534), int(env.get("PGID") or 65534)
data = env.get("DATA_DIR", "/data")
recs = data + "/recordings"
if os.path.isdir(data + "/dvr") and not os.path.exists(recs):
    os.rename(data + "/dvr", recs)  # its name until 2026-12-29
port = lambda name, default: env.get(name) or default
IDX, REMUX, CAST = port("INDEXER_PORT", "9193"), port("REMUX_PORT", "9192"), port("CAST_PORT", "9195")
site = env.get("SITE_ADDRESS") or ":" + (env.get("PORT") or "8080")

if os.getuid() == 0:
    for d in (data, data + "/caddy", recs, "/tmp/remux"):
        os.makedirs(d, exist_ok=True)
        if os.stat(d).st_uid != uid:
            os.chown(d, uid, gid)
    for name in os.listdir(data):  # what an earlier run, or another user, left there
        p = os.path.join(data, name)
        if os.stat(p).st_uid != uid and name != "caddy":
            os.chown(p, uid, gid)
    drop = {"user": uid, "group": gid, "extra_groups": []}
    # Many home routers answer only one of the two lookups made at once for a name (IPv4 and IPv6,
    # from one socket): in a container that asks the router itself, every such name then takes 10 s
    # and fails, while the machine it runs on is fine (2026-11-30, a bridge network behind a home
    # router: no team logos, "Temporary failure in name resolution"). One at a time works everywhere.
    try:
        with open("/etc/resolv.conf") as f:
            asked = f.read()
        if "single-request" not in asked:
            with open("/etc/resolv.conf", "a") as f:
                f.write("\noptions single-request\n")
    except OSError:
        pass
else:
    drop = {}  # started with --user: as that user
    os.makedirs(recs, exist_ok=True)

# SLAYARR_ONE: the pages say "give the container NAME=value" where a Compose install says ".env",
# and name the port a tunnel inside the container reaches the server on.
common = {**env, "SLAYARR_ONE": site.rpartition(":")[2] if site.startswith(":") else "8080", "HOME": data, "XDG_DATA_HOME": data + "/caddy", "XDG_CONFIG_HOME": data + "/caddy",
          "INDEXER_PORT": IDX, "REMUX_PORT": REMUX, "CAST_PORT": CAST, "SITE_ADDRESS": site}
idx_url = f"http://127.0.0.1:{IDX}"
parts = {
    "home": (["sh", "/app/home.sh"], {"HOMEVIDEO_DIR": data + "/homevideo"}),  # its https address at home
    "indexer": (["python3", "/app/indexer/server.py"], {"LISTEN": f"127.0.0.1:{IDX}", "REMUX_URL": f"http://127.0.0.1:{REMUX}",
                                                       "CAST_URL": f"http://127.0.0.1:{CAST}", "WEB_DIR": "/web", "DATA_DIR": data}),
    "remux": (["python3", "/app/remux/server.py"], {"LISTEN": f"127.0.0.1:{REMUX}", "UPSTREAM": env.get("DISPATCHARR_URL", ""),
                                                   "UPSTREAM_ROUTES": f"/idx/={idx_url}", "INDEXER_URL": idx_url + "/idx",
                                                   "ACCESS_KEY": env.get("APP_KEY", ""), "DVR_DIR": recs}),
    "cast": (["python3", "/app/cast/server.py"], {"LISTEN": f"127.0.0.1:{CAST}", "INDEXER_URL": idx_url + "/idx", "ACCESS_KEY": env.get("APP_KEY", "")}),
    "gateway": (["caddy", "run", "--config", "/etc/caddy/Caddyfile", "--adapter", "caddyfile"], {}),
}
if env.get("TUNNEL_TOKEN"):
    # Tried again when it stops: a mistyped token mustn't take the server at home down with it.
    parts["tunnel"] = (["sh", "-c", 'while :; do cloudflared tunnel --no-autoupdate run; '
                        'echo "start: the tunnel stopped (is TUNNEL_TOKEN right?); trying again in 30 seconds"; sleep 30; done'], {})
    print(f"start: the Cloudflare tunnel is on. Point its public hostname at http://localhost{site if site.startswith(':') else ':8080'}", flush=True)

running = {}
for name, (cmd, more) in parts.items():
    cwd = os.path.dirname(cmd[1]) if cmd[0] == "python3" else data
    running[subprocess.Popen(cmd, env={**common, **more}, cwd=cwd, **drop).pid] = name


def stop(*_):
    for pid in running:
        try:
            os.kill(pid, signal.SIGTERM)
        except ProcessLookupError:
            pass


signal.signal(signal.SIGTERM, stop)
signal.signal(signal.SIGINT, stop)
code = 0
while running:
    try:
        pid, status = os.wait()  # ours, and ffmpeg's leftovers that end up here as pid 1
    except ChildProcessError:
        break
    if pid in running:
        name = running.pop(pid)
        if running and not code:
            print(f"start: {name} stopped ({status}); stopping the rest", flush=True)
            code = 1
            stop()
            signal.signal(signal.SIGALRM, lambda *_: [os.kill(p, signal.SIGKILL) for p in running])
            signal.alarm(10)
sys.exit(code)
