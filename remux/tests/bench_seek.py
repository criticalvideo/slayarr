"""How long starts and seeks take, the same way every run: python3 bench_seek.py [MOVIE_NAME_PART] [SECONDS...]

Starts fake_xtream.py (acting like the provider: two redirects, 0.15 s each way, 8 MB/s, two
connections) on the media library (make_media.py, ~/Assets/slayarr-media) and this sidecar next to
it, then times, for one movie:
  hls     /hls/start, then the first segment at each spot (a jump), then the next two (read ahead),
          then the jump's segment again (going back: already made)
  stream  /stream from each spot, to its first bytes (what mpegts.js waits for)
Default movie: the movie-length Tears of Steel; default spots: 600 1200 3000 300.
Not part of the unit tests (it takes a minute and needs the media); run it before and after a change.
FAKE_RATE / FAKE_DELAY / FAKE_HOPS override the provider's manners.
"""

import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
LIBRARY = os.path.expanduser(os.environ.get("FAKE_LIBRARY", "~/Assets/slayarr-media/library.json"))


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def wait_up(url):
    for _ in range(100):
        try:
            urllib.request.urlopen(url, timeout=1).read()
            return
        except OSError:
            time.sleep(0.1)
    raise SystemExit(f"{url} didn't come up")


def get(url, timeout=120):
    t = time.time()
    with urllib.request.urlopen(url, timeout=timeout) as r:
        body = r.read()
    return body, time.time() - t


def main():
    want = sys.argv[1] if len(sys.argv) > 1 else "Long"
    spots = [float(x) for x in sys.argv[2:]] or [600, 1200, 3000, 300]
    fake_port, side_port = free_port(), free_port()
    work = tempfile.mkdtemp(prefix="bench-")
    env = dict(os.environ, FAKE_LIBRARY=LIBRARY, FAKE_HOPS=os.environ.get("FAKE_HOPS", "2"),
               FAKE_DELAY=os.environ.get("FAKE_DELAY", "0.15"), FAKE_RATE=os.environ.get("FAKE_RATE", "8"),
               FAKE_CONNECTIONS="2", LISTEN=f"127.0.0.1:{side_port}", AUTH="none", WORK_DIR=work, PACE_AHEAD="30")
    procs = [subprocess.Popen([sys.executable, os.path.join(HERE, "..", "..", "indexer", "tests", "fake_xtream.py"), str(fake_port)],
                              env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL),
             subprocess.Popen([sys.executable, os.path.join(HERE, "..", "server.py")], env=env,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)]
    try:
        base, side = f"http://127.0.0.1:{fake_port}", f"http://127.0.0.1:{side_port}"
        wait_up(base + "/logo.png")
        wait_up(side + "/health")
        movies, _ = get(base + "/player_api.php?username=tester&password=secret&action=get_vod_streams")
        movie = next((m for m in json.loads(movies) if want.lower() in m["name"].lower()), None)
        if not movie:
            raise SystemExit(f"no movie with {want!r} in its name")
        src = f"{base}/movie/tester/secret/{movie['stream_id']}.{movie['container_extension']}"
        q = lambda **k: urllib.parse.urlencode(dict(src=src, audio=-1, hevc=1, **k))  # noqa: E731
        print(f"{movie['name']}  (provider: {env['FAKE_HOPS']} redirects, {env['FAKE_DELAY']} s, {env['FAKE_RATE']} MB/s)")

        body, dt = get(f"{side}/hls/start?{q(sid='benchhls', t=0)}")
        ans = json.loads(body)
        print(f"hls     start {dt:5.2f} s  ({'vod' if ans.get('vod') else 'growing playlist'}, video {ans['video']}, audio {ans['audio']})")
        if ans.get("vod"):
            root = ans["playlist"].rsplit("/", 1)[0]
            playlist, _ = get(f"{side}/{root}/video.m3u8" if ans.get("subtitles") else f"{side}/{ans['playlist']}")
            lines = playlist.decode().splitlines()
            segs, names, a = [], [], 0.0
            for i, line in enumerate(lines):
                if line.startswith("#EXTINF"):
                    d = float(line[8:].split(",")[0])
                    segs.append(a)
                    names.append(lines[i + 1])
                    a += d
            for t in spots:
                j = max(i for i, s in enumerate(segs) if s <= t)
                _, jump = get(f"{side}/{root}/{names[j]}")
                _, n1 = get(f"{side}/{root}/{names[j + 1]}")
                _, n2 = get(f"{side}/{root}/{names[j + 2]}")
                _, back = get(f"{side}/{root}/{names[j]}")
                print(f"hls     {t:6.0f} s  jump {jump:5.2f} s   next two {n1:4.2f} {n2:4.2f} s   back to it {back:4.2f} s")
            get(f"{side}/hls/stop?sid=benchhls")

        for t in [0.0] + spots:
            start = time.time()
            with urllib.request.urlopen(f"{side}/stream?{q(sid='benchts', t=t)}", timeout=120) as r:
                r.read(65536)
                first = time.time() - start
            print(f"stream  {t:6.0f} s  first bytes {first:5.2f} s")
            time.sleep(0.5)
    finally:
        for p in procs:
            p.terminate()
        for p in procs:
            p.wait()
        shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    main()
