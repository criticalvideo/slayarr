"""Recordings: a live channel written to disk as HLS, watchable while it's still being recorded.

A recording is a folder, DVR_DIR/<rec_id>, and what's in it is what plays: nothing is converted when
it ends, and no ffmpeg runs to play it. The channel comes from the same shared RawChannel its viewers
use (ingest.py), so recording what someone is watching takes no second provider connection.

Each stretch of the channel without a break is a run, k, of one ffmpeg (video copied, sound to AAC):
    r{k}.m3u8                   the run's own list, as ffmpeg writes it
    r{k}_00000.ts (.m4s)        its segments; init{k}.mp4, their header, for HEVC
A dropped connection, a restart or a jump in the provider's timestamps starts the next run, so
nothing already recorded is ever written over. index.m3u8, what players open, is all the lists put
together here, with EXT-X-DISCONTINUITY between runs: an EVENT playlist, which gets its
EXT-X-ENDLIST when the recording ends. It's always made again from the lists on disk, so after a
restart it's put back by reading the folder. meta.json says how it ended and what's in it, never
where it came from: the link holds a play pass.

server.py hands in what it knows how to do (Recordings.__init__); this file never imports it.
Stdlib only.
"""

import collections
import json
import math
import os
import re
import select
import shutil
import subprocess
import threading
import time

ID_RE = re.compile(r"[a-f0-9]{32}")
FILE_RE = re.compile(r"index\.m3u8|init\d*\.mp4|r\d+_\d+\.(?:ts|m4s)")  # all a player may fetch
# What it may fetch of one in fMP4 as well: sound and picture as two playlists (server.py dvr_split_file).
SPLIT_RE = re.compile(r"main\.m3u8|[va]\.m3u8|[va]_(?:init\d+\.mp4|r\d+_\d+\.m4s)")
SEGMENT_RE = re.compile(r"r(\d+)_\d+\.(?:ts|m4s)")
RETRY = (2, 4, 8, 15, 30)  # s before asking for the channel again, after 1, 2... tries that recorded nothing
GUARD = 30.0       # a segment longer than this, or 0 s or less, is the provider's timestamps jumping
# RFC 8216 says EXT-X-TARGETDURATION never changes. It starts at what a channel's longest segment is
# likely to be (server.py LIVE_TV_TARGET, the same reason), and only goes up for one that's longer.
TARGET = 6
STALL = 30.0       # s of bytes with no new segment before the provider's connection is dropped and asked again
STALL_RESTART = 90.0  # and before this recording's own ffmpeg is started again
META_EVERY = 15.0  # s between writes of meta.json while it's recorded
END_WAIT = 10.0    # s ffmpeg gets to write its last segment before it's killed


def write_atomic(path, text):
    with open(path + ".tmp", "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(path + ".tmp", path)


def read_run(folder, k):
    """([(seconds, segment name)], clean) of run k's list. It stops before a segment of impossible
    length (clean False): what follows one in the same run is on another clock."""
    try:
        with open(os.path.join(folder, f"r{k}.m3u8"), encoding="utf-8") as f:
            lines = f.read().splitlines()
    except FileNotFoundError:
        return [], True
    segs, dur = [], None
    for line in lines:
        if line.startswith("#EXTINF:"):
            try:
                dur = float(line[8:].split(",")[0])
            except ValueError:
                dur = 0.0
        elif dur is not None and not line.startswith("#"):
            m = SEGMENT_RE.fullmatch(line.strip())
            if m and int(m[1]) == k:
                if not 0 < dur <= GUARD:
                    return segs, False
                segs.append((dur, line.strip()))
            dur = None
    return segs, True


def read_runs(folder):
    """[(k, segments)] of every run on disk that has any, leaving out files that aren't there (or are
    empty, after a power cut)."""
    def there(name):
        try:
            return os.path.getsize(os.path.join(folder, name)) > 0
        except OSError:
            return False
    out = []
    for k in sorted(int(m[1]) for m in (re.fullmatch(r"r(\d+)\.m3u8", n) for n in os.listdir(folder)) if m):
        segs = [s for s in read_run(folder, k)[0] if there(s[1])]
        if segs:
            out.append((k, segs))
    return out


def next_run(folder):
    """The first run number no file here has used, listed or not."""
    used = [int(m[1]) for m in (re.match(r"(?:r|init)(\d+)[._]", n) for n in os.listdir(folder)) if m]
    return max(used, default=-1) + 1


def stitch(runs, ended):
    """index.m3u8 for [(k, [(seconds, name)])]."""
    fmp4 = any(name.endswith(".m4s") for _, segs in runs for _, name in segs[:1])
    longest = max((dur for _, segs in runs for dur, _ in segs), default=0.0)
    lines = ["#EXTM3U", f"#EXT-X-VERSION:{7 if fmp4 else 6}", f"#EXT-X-TARGETDURATION:{max(TARGET, math.ceil(longest))}",
             "#EXT-X-MEDIA-SEQUENCE:0", "#EXT-X-PLAYLIST-TYPE:EVENT", "#EXT-X-INDEPENDENT-SEGMENTS"]
    for i, (k, segs) in enumerate(runs):
        if i:
            lines.append("#EXT-X-DISCONTINUITY")
        if fmp4:
            lines.append(f'#EXT-X-MAP:URI="init{k}.mp4"')
        for dur, name in segs:
            lines += [f"#EXTINF:{dur:.6f},", name]
    if ended:
        lines.append("#EXT-X-ENDLIST")
    return "\n".join(lines) + "\n"


def folder_bytes(folder):
    total = 0
    with os.scandir(folder) as it:
        for e in it:
            try:
                total += e.stat(follow_symlinks=False).st_size
            except FileNotFoundError:
                pass  # a .tmp renamed meanwhile
    return total


class Recorder:
    """One recording being made: a thread that feeds a shared RawChannel to ffmpeg, run by run. It's
    also the RawChannel's subscriber, which is how server.py knows a channel is being recorded."""

    def __init__(self, owner, rec_id, src, stop_at, new):
        self.owner, self.id, self.src, self.stop_at, self.new = owner, rec_id, src, stop_at, new
        self.dir = owner.folder(rec_id)
        self.label = f"dvr-{rec_id[:6]}"
        self.stderr, self.progress = collections.deque(maxlen=40), {}  # filled in by server.watch_stderr
        self.raw, self.cursor = None, 0
        self.runs, self.k = [], 0      # finished runs, and the number of the one being made
        self.segs, self.listed = [], None  # that one's segments, and its list's (time, size) when read
        self.behind = False            # index.m3u8 doesn't have all of them yet
        self.kind = None               # "ts" or "fmp4", from the first run that made anything on
        self.facts = {}                # codecs and size, for meta.json
        self.bytes, self.duration, self.seq = 0, 0.0, 0
        self.last_seg_at = time.time()
        self.meta_at = 0.0             # when meta.json was last written
        self.error = ""
        self.halted = threading.Event()
        self.keep_open = False         # the server is going down: leave it for a start to go on with
        self.closed = False            # past taking a later stop_at
        self.thread = threading.Thread(target=self._loop, name=self.label, daemon=True)

    def join_channel(self):
        """Onto the channel, opened if need be. As much of it as is still held comes too: up to 35 s
        from before now, when someone's watching it."""
        raw = self.owner.join(self.src, self, self.new)
        self.raw, self.cursor = raw, raw.subscribe()

    def load(self):
        """What an earlier start of this recording left behind, to go on from."""
        os.makedirs(self.dir, exist_ok=True)
        self.runs, self.k = read_runs(self.dir), next_run(self.dir)
        if self.runs:
            self.kind = "fmp4" if self.runs[0][1][0][1].endswith(".m4s") else "ts"
            self.facts = self.owner.meta(self.id)
            self.bytes = folder_bytes(self.dir)
            self.seq = sum(len(segs) for _, segs in self.runs)
            self.duration = sum(dur for _, segs in self.runs for dur, _ in segs)
            self._write()
        self.owner.write_meta(self.id, self.facts, self.state())

    def halt(self, keep_open=False):
        self.keep_open = self.keep_open or keep_open
        self.halted.set()

    def state(self):
        return {"status": "recording", "bytes": self.bytes, "duration": round(self.duration, 3), "growing": True,
                "segments": self.seq, **({"error": self.error} if self.error else {})}

    # -- its thread

    def _over(self):
        return self.halted.is_set() or time.time() >= self.stop_at

    def _loop(self):
        fails = 0
        try:
            while True:
                with self.owner.lock:  # (start() moves stop_at under it, so a later one is never missed)
                    if self._over():
                        self.closed = True
                        break
                got = False
                try:
                    if self.raw is None or self.raw.stopped:
                        self.join_channel()
                    got = self._run(self.raw)
                except Exception as e:  # noqa: BLE001 - whatever it was, the next try may do better
                    self.error = self.owner.explain(e)
                    self.owner.log(f"[{self.label}] {self.error}")
                fails = 0 if got else fails + 1
                if fails:
                    self.halted.wait(max(0.0, min(RETRY[min(fails, len(RETRY)) - 1], self.stop_at - time.time())))
        finally:
            self.closed = True
            try:
                if not self.keep_open:
                    if self.raw is not None:
                        self.raw.detach(self)
                    done = self.owner.finish(self.id)
                    self.owner.log(f"[{self.label}] recording {done['status']}: {done['duration']:.0f} s, {done['bytes'] / 1e6:.0f} MB")
            except OSError as e:
                self.owner.log(f"[{self.label}] couldn't finish the recording ({self.owner.explain(e)})")
            finally:
                self.owner.forget(self)

    def _wait_for_video(self, raw):
        """True once there are bytes to record that haven't been."""
        since = time.time()
        while not self._over() and not raw.stopped:
            if raw.read_next(self.cursor, timeout=1.0, known_ended_era=raw.ended_era)[1]:
                return True
            if time.time() - since > 15:
                self.error = "The channel isn't sending video"
        if raw.stopped and not self._over():
            self.error = "The channel couldn't be opened" + (f" ({raw.last_error})" if raw.last_error else "")
        return False

    def _run(self, raw):
        """One run: True if it recorded anything."""
        if not self._wait_for_video(raw):
            return False
        info = self.owner.probe(raw, self._over)
        if info is None:
            return False
        kind = self.kind or ("fmp4" if (info["video"] or {}).get("codec") == "hevc" else "ts")
        cmd, facts = self.owner.command(info, self.k, self.dir, kind)
        if not self.seq:
            self.facts = facts
        self.segs, self.listed = [], None
        self.last_seg_at = time.time()
        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, bufsize=0)
        why = "failed"
        try:
            self.owner.watch(self, proc)
            why = self._feed(raw, proc)
        finally:  # whatever happened (a full disk), this run's number is never used again
            self._end(proc)
            try:
                self._sync()
            finally:
                got = bool(self.segs)
                self.owner.log(f"[{self.label}] run {self.k} ended ({len(self.segs)} segments): {why}")
                if got:
                    self.kind = kind
                    self.runs.append((self.k, self.segs))
                self.segs, self.k = [], self.k + 1
        if not got and not self._over():
            self.error = "Nothing could be recorded from the channel"
        return got

    def _feed(self, raw, proc):
        """The channel into ffmpeg until this run is over; returns why. A run is never fed two
        connections' bytes (or bytes with a hole in them): the next run starts at the boundary."""
        run_era = None
        while not self._over():
            if proc.poll() is not None:
                return f"ffmpeg quit (exit {proc.returncode})"
            nxt, batch, ended, skipped, era_ended = raw.read_next(
                self.cursor, timeout=1.0, known_ended_era=raw.ended_era if run_era is None else run_era - 1)
            if skipped and run_era is not None:
                self.cursor = batch[0][0] if batch else nxt
                return "fell behind the channel"
            for seq, era, _at, data in batch:
                if run_era is None:
                    run_era = era
                elif era != run_era:
                    self.cursor = seq
                    return "the provider's connection was replaced"
                self.cursor = seq + 1  # first: a chunk ffmpeg dies on isn't given to the next one
                why = self._give(proc, data)
                if why:
                    return why
            if not self._sync():
                return "the provider's timestamps jumped"
            if ended or (run_era is not None and era_ended >= run_era):
                return "the provider's connection ended"
            silent = time.time() - self.last_seg_at
            if silent >= STALL_RESTART:
                return f"no segment for {silent:.0f} s"
            if silent >= STALL:
                self.owner.nudge(raw, silent, self.label)
        return "stopped"

    def _give(self, proc, data):
        """One chunk into ffmpeg; returns why not, or None. Never waits on ffmpeg for more than a
        second at a time: this thread is also what ends the recording at stop_at, and what notices
        an ffmpeg that's stuck."""
        fd, left = proc.stdin.fileno(), memoryview(data)
        os.set_blocking(fd, False)
        while left:
            if self._over():
                return "stopped"
            if time.time() - self.last_seg_at >= STALL_RESTART:
                return "ffmpeg is stuck"
            try:
                if select.select([], [fd], [], 1.0)[1]:
                    left = left[os.write(fd, left):]
            except BlockingIOError:
                pass
            except OSError:
                return "ffmpeg stopped reading"
        return None

    def _end(self, proc):
        """Lets ffmpeg write the segment it's in the middle of."""
        try:
            proc.stdin.close()
        except OSError:
            pass
        try:
            proc.wait(timeout=2 if self.keep_open else END_WAIT)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()

    def _sync(self):
        """Puts what ffmpeg has listed since last time into index.m3u8. False when the run has to
        end: its timestamps jumped."""
        try:
            st = os.stat(os.path.join(self.dir, f"r{self.k}.m3u8"))
        except FileNotFoundError:
            return True
        if (st.st_mtime_ns, st.st_size) == self.listed:
            return True
        segs, clean = read_run(self.dir, self.k)
        fresh = segs[len(self.segs):]
        if fresh:
            self.bytes += sum(os.path.getsize(os.path.join(self.dir, name)) for _, name in fresh)
            self.duration += sum(dur for dur, _ in fresh)
            self.segs, self.behind = segs, True
            self.seq += len(fresh)
            self.last_seg_at, self.error = time.time(), ""
        if self.behind:
            self._write()
            self.behind = False
            if time.time() - self.meta_at >= META_EVERY:
                self.owner.write_meta(self.id, self.facts, self.state())
                self.meta_at = time.time()
        self.listed = (st.st_mtime_ns, st.st_size)
        return clean

    def _write(self):
        runs = self.runs + ([(self.k, self.segs)] if self.segs else [])
        write_atomic(os.path.join(self.dir, "index.m3u8"), stitch(runs, False))


class Deleted(Exception):
    """A start for a recording that's been deleted."""


class Recordings:
    """Every recording under root: the ones being made, and what's on disk.

    join(src, recorder, new)   the channel's RawChannel with the recorder on it (raises when it can't)
    probe(raw, over)           what's in it, as server.summarize says it, or None
    command(info, k, dir, kind)  (ffmpeg's command for run k, the facts for meta.json)
    watch(recorder, proc)      reads ffmpeg's stderr
    nudge(raw, silent, label)  drops a connection that brings bytes but no video
    explain(error)             what went wrong, in words with no link in them"""

    def __init__(self, root, join, probe, command, watch, nudge, explain, log):
        self.root = root
        self.join, self.probe, self.command, self.watch = join, probe, command, watch
        self.nudge, self.explain, self.log = nudge, explain, log
        self.active = {}  # rec_id -> Recorder
        self.deleted = set()  # ids never to start again (guarded by ops); a restart forgets them, and drops late starts too
        self.lock = threading.Lock()  # guards active, and a Recorder's stop_at against its end
        self.ops = threading.Lock()   # one start, stop or delete at a time

    def folder(self, rec_id):
        if not ID_RE.fullmatch(rec_id):
            raise ValueError("bad rec_id")
        return os.path.join(self.root, rec_id)

    # -- on disk

    def meta(self, rec_id):
        try:
            with open(os.path.join(self.folder(rec_id), "meta.json"), encoding="utf-8") as f:
                got = json.load(f)
            return got if isinstance(got, dict) else {}
        except (OSError, ValueError):
            return {}

    def write_meta(self, rec_id, facts, state):
        facts = {k: facts.get(k) for k in ("fmp4", "vcodec", "width", "height", "fps", "acodec", "channels")}
        meta = {"id": rec_id, **{k: state[k] for k in ("status", "bytes", "duration", "growing", "segments")}, **facts}
        write_atomic(os.path.join(self.folder(rec_id), "meta.json"), json.dumps(meta))
        return meta

    def finish(self, rec_id):
        """Ends a recording nothing is making any more: EXT-X-ENDLIST, and meta.json. Works from the
        folder alone, so one a restart cut off ends the same way."""
        folder = self.folder(rec_id)
        state = {"status": "empty", "bytes": 0, "duration": 0.0, "growing": False, "segments": 0}
        if not os.path.isdir(folder):
            return state
        for name in os.listdir(folder):
            if name.endswith(".tmp"):
                os.remove(os.path.join(folder, name))
        runs = read_runs(folder)
        if runs:
            write_atomic(os.path.join(folder, "index.m3u8"), stitch(runs, True))
            state.update(status="done", duration=round(sum(dur for _, segs in runs for dur, _ in segs), 3),
                         segments=sum(len(segs) for _, segs in runs))
        state["bytes"] = folder_bytes(folder)
        return self.write_meta(rec_id, self.meta(rec_id), state)

    def look(self, rec_id):
        """A recording as it is now, with what's in it (meta.json), or None if there's none."""
        with self.lock:
            rec = self.active.get(rec_id)
        if rec:
            return {"id": rec_id, **rec.facts, **rec.state()}
        if not os.path.isdir(self.folder(rec_id)):
            return None
        meta = self.meta(rec_id)
        if meta.get("status") in ("done", "empty"):
            return meta
        runs = read_runs(self.folder(rec_id))
        return {**meta, "id": rec_id, "status": "interrupted", "bytes": folder_bytes(self.folder(rec_id)), "growing": False,
                "duration": round(sum(dur for _, segs in runs for dur, _ in segs), 3),
                "segments": sum(len(segs) for _, segs in runs)}

    def status(self):
        try:
            ids = {n for n in os.listdir(self.root) if ID_RE.fullmatch(n)}
        except OSError:
            ids = set()  # no folder yet: nothing recorded
        with self.lock:
            ids |= set(self.active)
        out = {}
        for rec_id in sorted(ids):
            try:
                got = self.look(rec_id)
            except OSError:
                got = None  # deleted meanwhile
            if got:
                out[rec_id] = {k: got[k] for k in ("status", "bytes", "duration", "growing", "segments", "error") if k in got}
        try:
            free = shutil.disk_usage(self.root).free
        except OSError:
            free = None
        return {"used_bytes": sum(r["bytes"] for r in out.values()), "free_bytes": free, "recordings": out}

    # -- asked for by the indexer

    def start(self, rec_id, src, stop_at, new=True):
        """Starts recording, or goes on with a recording a restart cut off. One that's already being
        made only gets the new stop_at. One that's been deleted is refused (Deleted): the indexer has
        forgotten it, so a start held up on the way would record with nobody to stop or delete it."""
        self.folder(rec_id)
        with self.ops:
            if rec_id in self.deleted:
                raise Deleted(rec_id)
            with self.lock:
                rec = self.active.get(rec_id)
                if rec and not rec.closed:
                    rec.stop_at, rec.new = stop_at, rec.new or new
                    return
            if rec:
                self._wait_out(rec)  # it was just ending
            rec = Recorder(self, rec_id, src, stop_at, new)
            rec.join_channel()
            try:
                rec.load()
                with self.lock:
                    self.active[rec_id] = rec
                rec.thread.start()
            except Exception:
                self.forget(rec)
                rec.raw.detach(rec)
                raise
            self.log(f"[{rec.label}] recording{f' on, from {rec.duration:.0f} s' if rec.runs else ''}")

    def stop(self, rec_id):
        self.folder(rec_id)
        with self.ops:
            self._halt(rec_id)
            meta = self.meta(rec_id)
            return meta if meta.get("status") in ("done", "empty") else self.finish(rec_id)

    def delete(self, rec_id):
        folder = self.folder(rec_id)
        with self.ops:
            self.deleted.add(rec_id)  # first, so it holds when the rest fails: the indexer asks again
            self._halt(rec_id, keep_open=True)
            if os.path.isdir(folder):
                shutil.rmtree(folder)

    def _halt(self, rec_id, keep_open=False):
        with self.lock:
            rec = self.active.get(rec_id)
        if rec:
            rec.halt(keep_open)
            self._wait_out(rec)
            if keep_open and rec.raw is not None:
                rec.raw.detach(rec)

    def _wait_out(self, rec):
        rec.thread.join(40)  # it ends by itself within about 15 s, an ffprobe or a stuck ffmpeg included
        if rec.thread.is_alive():
            raise RuntimeError("the recording didn't stop")

    def forget(self, rec):
        with self.lock:
            if self.active.get(rec.id) is rec:
                del self.active[rec.id]

    def shutdown(self):
        """The server is going down: the segments being written are kept and the recordings left
        open, for a start to go on with."""
        with self.lock:
            recs = list(self.active.values())
        for rec in recs:
            rec.halt(keep_open=True)
        until = time.time() + 5
        for rec in recs:
            rec.thread.join(max(0.0, until - time.time()))
