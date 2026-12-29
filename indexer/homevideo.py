"""Video straight from the server when you're at home, though the page came through a tunnel
(Settings › Your server › Home traffic routing, docs/home-video.md). Stdlib and lancert's own program.

Through a tunnel, a video watched at home leaves the house and comes back: the server's upload is
the ceiling, and it's the tunnel's bandwidth. A browser on an https page only takes video from
another https address, so the server needs a certificate at home. lancert.dev gives a home address a
public name for that (quiet-otter.lancert.dev, answering 192.168.1.50), and its program gets the
name a Let's Encrypt certificate, whose key never leaves this machine. gateway/home.sh serves
slayarr with it on HOME_PORT, and the pages try that address first (atHome in web/index.html).

If lancert.dev is ever gone, the name stops answering and video goes the way it did before.
HOME_URL is for an owner with a name and certificate of their own: then lancert isn't asked.

In DATA_DIR/homevideo:
  state.json                   {"url", "ip", "on", "pages": [the public addresses the pages come from]}
  fullchain.pem, privkey.pem   what home.sh serves; not there: it serves nothing
  lancert/                     lancert's own: the name's credentials, its certificate
"""

import ipaddress
import os
import re
import shutil
import socket
import subprocess
import threading
import time

from access import atomic_write, load

HOUSE = [ipaddress.ip_network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")]
EVERY = 12 * 3600  # how often lancert is asked whether the certificate is due
LINE = re.compile(r"^(Hostname|Certificate|Private key): (\S.*)$", re.M)


def house_address(text):
    """A private IPv4 address as lancert takes one, or ""."""
    try:
        ip = ipaddress.IPv4Address((text or "").strip())
    except ValueError:
        return ""
    return str(ip) if any(ip in net for net in HOUSE) else ""


def lancert(folder, *args):
    """Run lancert's program; what it printed. RuntimeError with its last words when it fails."""
    try:
        r = subprocess.run(["lancert", "--config-dir", folder, *args], capture_output=True, text=True, timeout=300, stdin=subprocess.DEVNULL)
    except FileNotFoundError:
        raise RuntimeError("this server was built without lancert")
    except subprocess.TimeoutExpired:
        raise RuntimeError("lancert took too long; try again")
    if r.returncode:
        raise RuntimeError(((r.stderr or r.stdout).strip().splitlines() or ["lancert failed"])[-1][:300])
    return r.stdout


def known(name):
    """Does this network's DNS answer for the name?"""
    try:
        return bool(socket.getaddrinfo(name, None, socket.AF_INET))
    except OSError:
        return False


class HomeVideo:
    def __init__(self, data_dir, url="", port="8443", site=":8080", run=lancert, log=print):
        self.dir, self.given, self.port, self.run, self.log = os.path.join(data_dir, "homevideo"), url, port, run, log
        self.path, self.site = os.path.join(self.dir, "state.json"), site
        got = load(self.path, {})
        self.state = got if isinstance(got, dict) else {}
        self.lock = threading.Lock()
        self.busy, self.err = False, ""

    @property
    def url(self):
        """The server's https address at home, or ""."""
        return self.given or (self.state.get("url", "") if self.state.get("on") else "")

    @property
    def pages(self):
        return self.state.get("pages") or []

    def _keep(self, **new):
        with self.lock:
            self.state = {**self.state, **new}
            os.makedirs(self.dir, mode=0o700, exist_ok=True)
            atomic_write(self.path, self.state)

    def page(self, origin):
        """The owner opened slayarr at this public address: its pages may use the one at home."""
        if origin not in self.pages:
            self._keep(pages=[origin, *self.pages][:4])

    def public(self):
        """For Settings."""
        return {"url": self.url, "ip": self.state.get("ip", ""), "busy": self.busy, "err": self.err, "own": bool(self.given), "port": self.port}

    def hidden(self, known=known):
        """Is the router hiding the name? Many refuse public names that point into the house ("DNS
        rebinding protection"): then lancert.dev itself is found from here, and the server's name isn't."""
        name = self.url.partition("://")[2].split(":")[0]
        return name.endswith(".lancert.dev") and not known(name) and known("lancert.dev")

    def start(self, ip):
        """Get the address its name and certificate, in the background: it takes up to a minute."""
        ip = house_address(ip)
        if not ip:
            self.err = "that isn't an address on a home network (like 192.168.1.50)"
        elif self.given:
            self.err = "HOME_URL is set on the server, so that's the address it uses"
        elif not self.site.startswith(":"):
            self.err = "SITE_ADDRESS is a domain, so video doesn't go through a tunnel: there's nothing to go around"
        elif not self.busy:
            self.busy, self.err = True, ""
            threading.Thread(target=self._setup, args=(ip,), daemon=True).start()
        return self.public()

    def _setup(self, ip):
        try:
            os.makedirs(self.dir, mode=0o700, exist_ok=True)
            name = self._certificate(self.run(os.path.join(self.dir, "lancert"), "--accept-terms", ip))
            self._keep(url=f"https://{name}" + ("" if self.port == "443" else f":{self.port}"), ip=ip, on=True)
            self.log(f"video at home: {self.url} is this server at {ip}")
        except Exception as e:  # noqa: BLE001 - said in Settings, whatever it was
            self.err = str(e) or type(e).__name__
            self.log(f"video at home: {self.err}")
        finally:
            self.busy = False

    def _certificate(self, said):
        """Put the certificate where home.sh serves it (lancert printed where it is); its name."""
        got = dict(LINE.findall(said))
        if not {"Hostname", "Certificate", "Private key"} <= got.keys() or not re.fullmatch(r"[a-z0-9.-]+", got["Hostname"]):
            raise RuntimeError("lancert didn't say where its certificate is")
        # The key first: home.sh starts again when the certificate changes.
        for src, name in ((got["Private key"], "privkey.pem"), (got["Certificate"], "fullchain.pem")):
            to = os.path.join(self.dir, name)
            shutil.copyfile(src, to + ".new")
            os.chmod(to + ".new", 0o600)
            os.replace(to + ".new", to)
        return got["Hostname"]

    def off(self):
        """Video goes the public way again. The name stays lancert's, for turning it back on."""
        self.err = ""
        self._keep(on=False)
        for name in ("fullchain.pem", "privkey.pem"):
            try:
                os.remove(os.path.join(self.dir, name))
            except FileNotFoundError:
                pass
        return self.public()

    def renew(self):
        """Ask lancert to renew it if it's due (it knows when)."""
        if self.state.get("on") and not self.given and not self.busy:
            said = self.run(os.path.join(self.dir, "lancert"), "renew")
            for block in said.split("Certificate renewed.")[1:]:
                if self.state["url"].startswith(f"https://{dict(LINE.findall(block)).get('Hostname')}"):  # not a former address's
                    self._certificate(block)
                    self.log("video at home: the certificate was renewed")

    def loop(self):
        while True:
            try:
                self.renew()
            except Exception as e:  # noqa: BLE001 - tried again; the certificate has weeks left
                self.log(f"video at home: couldn't renew the certificate: {e}")
            time.sleep(EVERY)
