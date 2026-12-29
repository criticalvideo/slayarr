"""A tiny fake Jellyfin (or Emby, or Plex) for testing several sources: python3 fake_media.py PORT
MEDIA_FILE [jellyfin|plex]. Two movies and a show with two episodes, each playing MEDIA_FILE
(Range requests answered, so players can seek). The key is "secret" (api_key= for Jellyfin and
Emby, X-Plex-Token for Plex), as on the real ones. FAKE_HOST=0.0.0.0 to be reached from an
emulator or a phone. Only the calls slayarr makes are here. A Plex library's /all pages as Plex's
does (X-Plex-Container-Start and -Size, as parameters or headers, with totalSize) and sorts newest
first with sort=addedAt:desc; tests give Handler other libraries (plex_sections, plex_items)."""

import json
import os
import re
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

PORT, MEDIA, KIND = 8096, None, "jellyfin"  # from the command line (below)
KEY = "secret"
# A 1x1 PNG, for posters.
PNG = bytes.fromhex("89504e470d0a1a0a0000000d4948445200000001000000010806000000"
                    "1f15c4890000000d49444154789c6360f8cfc0f01f0005000201e2d5b5e60000000049454e44ae426082")
MOVIES = [("a1b2c3", "Heat", 1995), ("d4e5f6", "Big Buck Bunny", 2008)]
SHOW = ("s1s1s1", "Elephants Dream", 2006)
EPISODES = [("e1e1e1", 1, "Emo"), ("e2e2e2", 2, "Proog")]


def plex_part(i):
    return [{"videoResolution": "1080", "container": "mp4", "Part": [{"key": f"/library/parts/{i}/file.mp4", "container": "mp4"}]}]


def video(width=1920):
    return [{"Container": "mp4", "MediaStreams": [{"Type": "Video", "Width": width}]}]


class Handler(BaseHTTPRequestHandler):
    kind = "jellyfin"
    plex_sections = [{"key": "1", "type": "movie", "title": "Movies"}, {"key": "2", "type": "show", "title": "TV Shows"}]
    plex_items = {
        "1": [{"ratingKey": str(n + 10), "title": t, "year": y, "addedAt": 1735787045, "thumb": f"/library/metadata/{n + 10}/thumb/1",
               "Media": plex_part(n + 10)} for n, (_, t, y) in enumerate(MOVIES)],
        "2": [{"ratingKey": "30", "title": SHOW[1], "year": SHOW[2], "thumb": "/library/metadata/30/thumb/1"}],
    }

    def log_message(self, *a):
        pass

    def send(self, code, body, ctype="application/json"):
        body = json.dumps(body).encode() if not isinstance(body, bytes) else body
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def file(self):
        if not MEDIA:
            return self.send(404, {"error": "no media file"})
        size = os.path.getsize(MEDIA)
        r = re.fullmatch(r"bytes=(\d*)-(\d*)", self.headers.get("Range") or "")
        start = int(r[1]) if r and r[1] else 0
        end = int(r[2]) if r and r[2] else size - 1
        self.send_response(206 if r else 200)
        self.send_header("Content-Type", "video/mp4")
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(end - start + 1))
        if r:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.end_headers()
        with open(MEDIA, "rb") as f:
            f.seek(start)
            left = end - start + 1
            try:
                while left > 0:
                    chunk = f.read(min(left, 1 << 16))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    left -= len(chunk)
            except (BrokenPipeError, ConnectionResetError):
                pass

    def do_GET(self):
        u = urlsplit(self.path)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        given = q.get("api_key") or q.get("X-Plex-Token") or self.headers.get("X-Plex-Token")
        if given != KEY:
            return self.send(401, {"error": "bad key"})
        return (self.plex if self.kind == "plex" else self.jellyfin)(u.path, q)

    def jellyfin(self, path, q):
        if path == "/System/Info":
            return self.send(200, {"ServerName": "fake", "Version": "10.10.0"})
        if path == "/Users":
            return self.send(200, [{"Id": "u1", "Name": "admin", "Policy": {"IsAdministrator": True}}])
        if path == "/Items":
            if q.get("IncludeItemTypes") == "Movie":
                items = [{"Id": i, "Name": n, "ProductionYear": y, "DateCreated": "2025-01-02T03:04:05.0000000Z",
                          "ImageTags": {"Primary": "x"}, "MediaSources": video()} for i, n, y in MOVIES]
            else:
                items = [{"Id": SHOW[0], "Name": SHOW[1], "ProductionYear": SHOW[2], "ImageTags": {"Primary": "x"}}]
            return self.send(200, {"Items": items, "TotalRecordCount": len(items)})
        if path == f"/Shows/{SHOW[0]}/Episodes":
            return self.send(200, {"Items": [{"Id": i, "IndexNumber": n, "ParentIndexNumber": 1, "Name": t, "RunTimeTicks": 10 * 600000000,
                                              "MediaSources": video()} for i, n, t in EPISODES]})
        if re.fullmatch(r"/Items/\w+/Images/Primary", path):
            return self.send(200, PNG, "image/png")
        if re.fullmatch(r"/Videos/\w+/stream(\.\w+)?", path):
            return self.file()
        self.send(404, {"error": "not here"})

    def plex(self, path, q):
        mc = lambda **kw: self.send(200, {"MediaContainer": kw})  # noqa: E731
        if path == "/identity":
            return mc(machineIdentifier="fake")
        if path == "/library/sections":
            return mc(Directory=self.plex_sections)
        sec = re.fullmatch(r"/library/sections/(\w+)/all", path)
        if sec and sec[1] in self.plex_items:
            items = self.plex_items[sec[1]]
            if q.get("sort") == "addedAt:desc":
                items = sorted(items, key=lambda it: -(it.get("addedAt") or 0))
            start = q.get("X-Plex-Container-Start", self.headers.get("X-Plex-Container-Start"))
            size = q.get("X-Plex-Container-Size", self.headers.get("X-Plex-Container-Size"))
            if start is None and size is None:
                return mc(Metadata=items)
            start = int(start or 0)
            size = len(items) if size is None else int(size)
            return mc(Metadata=items[start:start + size], offset=start, size=len(items[start:start + size]), totalSize=len(items))
        if path == "/library/metadata/30/allLeaves":
            return mc(Metadata=[{"ratingKey": str(40 + n), "index": n, "parentIndex": 1, "title": t, "duration": 600000, "Media": plex_part(40 + n)}
                                for _, n, t in EPISODES])
        if path.startswith("/library/parts/"):
            return self.file()
        if path == "/photo/:/transcode":
            return self.send(200, PNG, "image/png")
        self.send(404, {"error": "not here"})


if __name__ == "__main__":
    PORT = int(sys.argv[1]) if len(sys.argv) > 1 else PORT
    MEDIA = sys.argv[2] if len(sys.argv) > 2 else MEDIA
    KIND = Handler.kind = sys.argv[3] if len(sys.argv) > 3 else KIND
    print(f"fake {KIND} on :{PORT}, key {KEY}", flush=True)
    ThreadingHTTPServer((os.environ.get("FAKE_HOST", "127.0.0.1"), PORT), Handler).serve_forever()
