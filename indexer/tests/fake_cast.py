"""A fake Chromecast, to try the iPhone app's Cast without waking a
real TV: python3 fake_cast.py [NAME]. It shows up on the Wi-Fi as a Chromecast (dns-sd, so macOS
only), takes TLS on port 8009 as one does (a throwaway certificate made with openssl), and answers
the Default Media Receiver's messages: LAUNCH, LOAD, PLAY, PAUSE, SEEK, STOP, the heartbeat.

What a real one would do with a LOAD it checks the way a real one would: it fetches the URL (and
for HLS the playlist it points to, and its first segment, with an Origin as a Chromecast's player
sends one) and prints what came back, so a URL the TV couldn't reach or wouldn't be allowed to
read shows up here. Then it pretends to play, its clock running. FINISH=SECONDS ends each video
that long after it starts (to try the next episode)."""

import http.server
import json
import os
import re
import socket
import ssl
import struct
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request

NAME = sys.argv[1] if len(sys.argv) > 1 else "Fake TV"
PORT = 8009
FINISH = float(os.environ.get("FINISH", "0"))
APP = "CC1AD845"


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


def varint(n):
    out = b""
    while True:
        b, n = n & 0x7F, n >> 7
        out += bytes([b | (0x80 if n else 0)])
        if not n:
            return out


def message(src, dst, ns, payload):
    def field(num, s):
        b = s.encode()
        return bytes([num << 3 | 2]) + varint(len(b)) + b
    m = b"\x08\x00" + field(2, src) + field(3, dst) + field(4, ns) + b"\x28\x00" + field(6, json.dumps(payload))
    return struct.pack(">I", len(m)) + m


def parse(m):
    out, i = {}, 0

    def read_varint():
        nonlocal i
        v = shift = 0
        while True:
            b = m[i]
            i += 1
            v |= (b & 0x7F) << shift
            if not b & 0x80:
                return v
            shift += 7
    while i < len(m):
        key = read_varint()
        if key & 7 == 0:
            read_varint()
        elif key & 7 == 2:
            n = read_varint()
            out[key >> 3] = m[i:i + n].decode(errors="replace")
            i += n
        else:
            break
    return out


# What a Chromecast's player sends (Cloudflare turns Python's own user agent away).
UA = "Mozilla/5.0 (X11; Linux aarch64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/114.0.0.0 Safari/537.36 CrKey/1.56.500000"


def fetch(url, origin=True):
    req = urllib.request.Request(url, headers={"User-Agent": UA, **({"Origin": "https://www.gstatic.com"} if origin else {})})
    with urllib.request.urlopen(req, timeout=10) as r:
        return r.status, r.headers, r.read(400_000)


# What the TV would get from a LOAD: the URL, and for HLS its media playlist and first segment.
def check(media):
    url, kind = media.get("contentId", ""), media.get("contentType", "")
    log("LOAD", kind, media.get("streamType"), "fmp4" if media.get("hlsSegmentFormat") == "fmp4" else "", url[:140])
    try:
        status, h, body = fetch(url, origin="mpegurl" in kind)
        cors = h.get("Access-Control-Allow-Origin")
        log(f"  {status} {h.get('Content-Type')} {len(body)} bytes" + (f", CORS {cors}" if "mpegurl" in kind else ""))
        if "mpegurl" in kind:
            if not cors:
                log("  !! no Access-Control-Allow-Origin: a real Chromecast can't read this playlist")
            text = body.decode(errors="replace")
            for _ in range(2):  # main playlist -> media playlist -> a segment
                lines = [l for l in text.splitlines() if l and not l.startswith("#")]
                if not lines:
                    break
                nxt = urllib.parse.urljoin(url, lines[0])
                status, h, body = fetch(nxt)
                log(f"  {status} {lines[0][:60]} {h.get('Content-Type')} {len(body)} bytes, CORS {h.get('Access-Control-Allow-Origin')}")
                if not lines[0].endswith(".m3u8") and ".m3u8?" not in lines[0]:
                    break
                url, text = nxt, body.decode(errors="replace")
            if "#EXT-X-MAP" in text and media.get("hlsSegmentFormat") != "fmp4":
                log("  !! fMP4 segments but LOAD didn't say hlsSegmentFormat fmp4")
        return True
    except Exception as e:
        log("  !! couldn't fetch:", e)
        return False


class Session:
    def __init__(self, sock):
        self.sock = sock
        self.lock = threading.Lock()
        self.app = None  # running receiver: {sessionId, transportId}
        self.media = None
        self.time, self.at, self.state = 0.0, time.time(), "IDLE"
        self.finish = None

    def send(self, src, dst, ns, payload):
        with self.lock:
            self.sock.sendall(message(src, dst, ns, payload))

    def now(self):
        return self.time + (time.time() - self.at if self.state == "PLAYING" else 0)

    def receiver_status(self, dst, rid=0):
        apps = [{"appId": APP, "displayName": "Default Media Receiver", **self.app}] if self.app else []
        self.send("receiver-0", dst, "urn:x-cast:com.google.cast.receiver",
                  {"type": "RECEIVER_STATUS", "requestId": rid, "status": {"applications": apps, "volume": {"level": 1, "muted": False}}})

    def media_status(self, dst, rid=0, idle=None):
        s = {"mediaSessionId": 1, "playerState": "IDLE" if idle else self.state, "currentTime": self.now(),
             "media": {"duration": self.media.get("duration", 600)} if self.media else {}}
        if idle:
            s["idleReason"] = idle
        self.send(self.app["transportId"], dst, "urn:x-cast:com.google.cast.media", {"type": "MEDIA_STATUS", "requestId": rid, "status": [s]})

    def handle(self, src, dst, ns, j):
        t, rid = j.get("type"), j.get("requestId", 0)
        if ns.endswith("heartbeat"):
            if t == "PING":
                self.send(dst, src, ns, {"type": "PONG"})
            return
        if t != "GET_STATUS":
            log(src, "->", dst, t, json.dumps({k: v for k, v in j.items() if k not in ("type", "media")})[:120])
        if ns.endswith("receiver"):
            if t == "LAUNCH":
                self.app = {"sessionId": "fake-session", "transportId": "web-1"}
            elif t == "STOP":
                self.app, self.media, self.state = None, None, "IDLE"
            self.receiver_status(src, rid)
        elif ns.endswith("media") and self.app:
            if t == "LOAD":
                self.media = j.get("media", {})
                ok = check(self.media)
                if not ok:
                    return self.send(self.app["transportId"], src, ns, {"type": "LOAD_FAILED", "requestId": rid})
                self.time, self.at, self.state = float(j.get("currentTime") or 0), time.time(), "PLAYING"
                if FINISH:
                    me = self.finish = object()

                    def end():
                        if self.finish is me and self.app:
                            log("FINISHED")
                            self.state = "IDLE"
                            self.media_status(src, 0, idle="FINISHED")
                    threading.Timer(FINISH, end).start()
            elif t in ("PLAY", "PAUSE"):
                self.time, self.at = self.now(), time.time()
                self.state = "PLAYING" if t == "PLAY" else "PAUSED"
            elif t == "SEEK":
                self.time, self.at = float(j.get("currentTime", 0)), time.time()
            elif t == "STOP":
                self.media, self.state = None, "IDLE"
                return self.media_status(src, rid, idle="CANCELLED")
            if self.media:
                self.media_status(src, rid)


def serve(conn):
    s = Session(conn)
    buf = b""
    try:
        while True:
            data = conn.recv(65536)
            if not data:
                break
            buf += data
            while len(buf) >= 4:
                n = struct.unpack(">I", buf[:4])[0]
                if len(buf) < 4 + n:
                    break
                f, buf = parse(buf[4:4 + n]), buf[4 + n:]
                try:
                    j = json.loads(f.get(6, "{}"))
                except ValueError:
                    continue  # binary payloads (device auth from Android's prober): not ours
                s.handle(f.get(2, ""), f.get(3, ""), f.get(4, ""), j)
    except (OSError, ssl.SSLError) as e:
        log("connection:", e)
    log("sender gone")


def main():
    d = tempfile.mkdtemp()
    cert, key = os.path.join(d, "c.pem"), os.path.join(d, "k.pem")
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1", "-subj", "/CN=fake-cast",
                    "-keyout", key, "-out", cert], check=True, capture_output=True)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(cert, key)
    srv = socket.create_server(("0.0.0.0", PORT), reuse_port=True)
    ad = subprocess.Popen(["dns-sd", "-R", "Fake-" + re.sub(r"\W", "", NAME), "_googlecast._tcp", "local", str(PORT),
                           f"fn={NAME}", "md=Chromecast", "id=fakecast0000"], stdout=subprocess.DEVNULL)
    log(f"{NAME}: a Chromecast on port {PORT}")
    # Its setup page on 8008, as a real one has: how the server's cast container (cast/) names a
    # Chromecast it was given by address (CAST_DEVICES) where mDNS can't reach (Docker Desktop).
    class Setup(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            body = json.dumps({"name": NAME, "ssdp_udn": "fakecast-0000"}).encode()
            self.send_response(200 if self.path.startswith("/setup/eureka_info") else 404)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass
    try:
        threading.Thread(target=http.server.ThreadingHTTPServer(("0.0.0.0", 8008), Setup).serve_forever, daemon=True).start()
    except OSError as e:
        log("setup page (8008):", e)
    try:
        while True:
            c, a = srv.accept()
            log("sender from", a[0])
            try:
                c = ctx.wrap_socket(c, server_side=True)
            except ssl.SSLError as e:
                log("TLS:", e)
                continue
            threading.Thread(target=serve, args=(c,), daemon=True).start()
    finally:
        ad.terminate()


if __name__ == "__main__":
    main()
