"""One raw-byte live fetcher and shared ring buffer per channel (stdlib only).

Why: many IPTV providers allow one reader per channel, so opening a second upstream
connection when a second viewer needs different audio, video, or effects kicks both
viewers into a 5-second reconnect loop. RawChannel holds the single upstream HTTP
connection (following redirects like ffmpeg), keeps a bounded ring of 188-byte-aligned
MPEG-TS chunks tagged with a monotonic connection era, and serves any number of
independent downstream subscribers (live probing and per-format HLS assemblers).

Note: reconnect overlap PTS deduplication is intentionally left to a follow-up step;
for now each reconnect increments `era` and signals `ended_era` so downstream assemblers
close their current ffmpeg run immediately and start a fresh run behind EXT-X-DISCONTINUITY.
"""

import collections
import http.client
import select
import socket
import ssl
import subprocess
import threading
import time
from urllib.parse import urljoin, urlsplit

UA = "Lavf/62.12.104"  # matches remux's ffmpeg 8.1 User-Agent (pinned in remux/Dockerfile; measured in capture/rawrec.py)
READ_SIZE = 65536
TS_PACKET = 188
TIMEOUT = 20.0
POLL_STEP = 1.0
RING_SECONDS = 35.0
RING_MAX_BYTES = 80 * 1024 * 1024  # ~35 s at ~18 Mbit/s (enough for 32 s TV reserve)
RETRY = (0, 2, 4, 8, 10)
MIN_STEADY = 10.0  # s a connection must stay up before resetting retry backoff
MAX_REDIRECTS = 6
DEFAULT_LINGER = 5.0

# Match remux's ffmpeg 8.1 default (-tls_verify false) so IPTV providers with expired
# or self-signed certificates that play via ffmpeg keep working here.
_UNVERIFIED_SSL = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
_UNVERIFIED_SSL.check_hostname = False
_UNVERIFIED_SSL.verify_mode = ssl.CERT_NONE


def align_ts(carry, data, synced=False):
    """Append `data` onto `carry` and return `(aligned_bytes, leftover_carry, synced)` on
    188-byte MPEG-TS packet boundaries (0x47 sync byte).

    Requires at least two consecutive 0x47 sync bytes (376 bytes) before publishing from an
    unsynced connection so a lone junk 0x47 byte can never emit misaligned packets. Also
    verifies every 188-byte boundary inside the chunk and resyncs if alignment drifts mid-chunk."""
    buf = carry + data
    n = len(buf)
    if n < TS_PACKET or (not synced and n < TS_PACKET * 2):
        return b"", buf, synced

    # Fast path: offset 0 looks aligned; verify every 188th byte in C speed.
    if buf[0] == 0x47 and (synced or buf[TS_PACKET] == 0x47):
        cut = n - (n % TS_PACKET)
        n_pkts = cut // TS_PACKET
        if buf[0:cut:TS_PACKET] == b"\x47" * n_pkts:
            return buf[:cut], buf[cut:], True
        # Mid-chunk alignment drift: keep the verified prefix, resync on the remainder.
        syncs = buf[0:cut:TS_PACKET]
        bad = next(i for i, b in enumerate(syncs) if b != 0x47)
        good_end = bad * TS_PACKET
        tail_aligned, tail_carry, tail_synced = align_ts(b"", buf[good_end:], synced=False)
        return buf[:good_end] + tail_aligned, tail_carry, tail_synced

    # Resync: require 3 consecutive sync bytes when enough data is buffered, else 2.
    checks = 3 if n >= TS_PACKET * 3 else 2
    limit = n - TS_PACKET * (checks - 1)
    start = 0
    while start < limit:
        pos = buf.find(0x47, start, limit)
        if pos < 0:
            break
        if all(buf[pos + k * TS_PACKET] == 0x47 for k in range(1, checks)):
            return align_ts(b"", buf[pos:], synced=True)
        start = pos + 1

    keep = TS_PACKET * 2
    return b"", buf[-keep:] if n > keep else buf, False


def is_hls_response(url, content_type):
    path = (urlsplit(url).path or "").lower()
    ct = (content_type or "").lower()
    return path.endswith(".m3u8") or "mpegurl" in ct


def _close_quiet(obj):
    if obj is None:
        return
    try:
        obj.close()
    except Exception:
        pass


def _abort_io(conn, resp, sock):
    """Force-close the underlying TCP socket (whether still owned by HTTPConnection or
    transferred to HTTPResponse for close-delimited bodies) so blocked reads unblock at once."""
    seen = set()
    raw_sock = getattr(getattr(getattr(resp, "fp", None), "raw", None), "_sock", None)
    for s in (sock, getattr(conn, "sock", None), raw_sock):
        if s is not None and id(s) not in seen:
            seen.add(id(s))
            try:
                s.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            _close_quiet(s)
    _close_quiet(resp)
    _close_quiet(conn)


def _abort_proc(proc):
    if proc is None:
        return
    try:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                proc.kill()
                try:
                    proc.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    pass
    except Exception:
        pass


class RawChannel:
    """One upstream live reader per channel feeding a shared in-memory ring of TS chunks.

    Each chunk in the ring is `(seq, era, at, data)`:
    - `seq`: monotonically increasing chunk number (never resets across reconnects)
    - `era`: connection number (increments on every new upstream connection so downstream
      assemblers know exactly where a reconnect boundary is)
    - `at`: `time.monotonic()` arrival time
    - `data`: 188-byte-aligned raw MPEG-TS bytes
    """

    def __init__(self, url, fid, source_key=None, timeout=TIMEOUT, retry=RETRY,
                 ring_seconds=RING_SECONDS, max_bytes=RING_MAX_BYTES,
                 linger=DEFAULT_LINGER, min_steady=MIN_STEADY,
                 ffmpeg="ffmpeg", log_fn=None, on_stop=None, ssl_context=_UNVERIFIED_SSL):
        self.url = url
        self.fid = fid
        self.source_key = source_key
        self.timeout = timeout
        self.retry = retry or (0,)
        self.ring_seconds = ring_seconds
        self.max_bytes = max_bytes
        self.linger = linger
        self.min_steady = min_steady
        self.ffmpeg = ffmpeg
        self.log = log_fn or (lambda *a: None)
        self.on_stop = on_stop
        self.ssl_context = ssl_context
        self.info = None  # cached ffprobe summary once probed from buffered bytes

        self.lock = threading.Lock()
        self.cv = threading.Condition(self.lock)
        self.ring = collections.deque()  # (seq, era, at, data)
        self.ring_bytes = 0
        self.seq = 0
        self.era = 0
        self.ended_era = 0  # last era whose upstream connection closed/timed out
        self._cur_era_in_ring = 0
        self._era_start_seq = 0
        self.total_bytes = 0
        self.last_byte_at = 0.0
        self.last_error = None
        self.failed = False
        self.stopped = False
        self.subscribers = set()
        self.idle_since = None
        self._last_nudge = 0.0
        self._nudge_why = None

        self._conn = None
        self._resp = None
        self._sock = None
        self._proc = None
        self._thread = None
        self._linger_timer = None
        self._on_stop_fired = False

    def start(self):
        with self.lock:
            if self._thread is not None or self.stopped:
                return
            self._thread = threading.Thread(target=self._run, name=f"raw-{self.fid}", daemon=True)
            self._thread.start()

    def _fire_on_stop(self):
        with self.lock:
            if self._on_stop_fired:
                return
            self._on_stop_fired = True
        if self.on_stop:
            try:
                self.on_stop(self)
            except Exception:
                pass

    def stop(self, wait=False):
        with self.lock:
            self.stopped = True
            conn, self._conn = self._conn, None
            resp, self._resp = self._resp, None
            sock, self._sock = self._sock, None
            proc, self._proc = self._proc, None
            timer, self._linger_timer = self._linger_timer, None
            thread = self._thread
            self.cv.notify_all()
        if timer is not None:
            timer.cancel()
        _abort_io(conn, resp, sock)
        _abort_proc(proc)
        if thread is None:
            self._fire_on_stop()
        elif wait and thread is not threading.current_thread():
            thread.join(timeout=3.0)

    def upgrade_url(self, new_url):
        """Ask for the channel with this link from the next connection on. A recording joining a
        viewer's channel brings the server's own pass: the viewer's may be a timed one, and once it
        ran out a dropped connection would never come back. The connection that's open stays."""
        with self.lock:
            self.url = new_url

    def nudge_stalled(self, expected_era, reason="stalled", cooldown=60.0):
        """Drop the current upstream connection ONCE when downstream assemblers see no playable
        video even though the TCP socket is still trickling bytes (e.g. a wedged restream).
        Guarded by expected_era, ended_era, and a per-channel cooldown so it can never loop."""
        with self.lock:
            if (self.stopped or self.era == 0 or self.era != expected_era
                    or self.ended_era >= expected_era):
                return False
            now = time.monotonic()
            if self._last_nudge and now - self._last_nudge < cooldown:
                return False
            self._last_nudge = now
            self._nudge_why = reason
            conn, resp, sock, proc = self._conn, self._resp, self._sock, self._proc
        _abort_io(conn, resp, sock)
        _abort_proc(proc)
        return True

    def attach(self, subscriber):
        timer = None
        with self.lock:
            if self.stopped:
                return False
            self.subscribers.add(subscriber)
            self.idle_since = None
            timer, self._linger_timer = self._linger_timer, None
        if timer is not None:
            timer.cancel()
        return True

    def detach(self, subscriber):
        stop_handles = None
        old_timer = None
        new_timer = None
        with self.lock:
            self.subscribers.discard(subscriber)
            if not self.subscribers and not self.stopped:
                if self.total_bytes == 0:
                    # Mark stopped atomically under self.lock so no new viewer can attach mid-close.
                    self.stopped = True
                    stop_handles = (self._conn, self._resp, self._sock, self._proc, self._thread)
                    self._conn = self._resp = self._sock = self._proc = None
                    old_timer, self._linger_timer = self._linger_timer, None
                    self.cv.notify_all()
                else:
                    self.idle_since = time.time()
                    old_timer = self._linger_timer
                    new_timer = threading.Timer(self.linger, self._expire_if_idle)
                    new_timer.daemon = True
                    self._linger_timer = new_timer
                    self.cv.notify_all()
        if old_timer is not None:
            old_timer.cancel()
        if stop_handles is not None:
            conn, resp, sock, proc, thread = stop_handles
            _abort_io(conn, resp, sock)
            _abort_proc(proc)
            if thread is None:
                self._fire_on_stop()
        elif new_timer is not None:
            new_timer.start()

    def _expire_if_idle(self):
        stop_handles = None
        with self.lock:
            if not self.stopped and self._idle_expired_locked():
                # Mark stopped atomically under self.lock so attach() cannot race with linger expiry.
                self.stopped = True
                stop_handles = (self._conn, self._resp, self._sock, self._proc, self._thread)
                self._conn = self._resp = self._sock = self._proc = None
                self._linger_timer = None
                self.cv.notify_all()
        if stop_handles is not None:
            conn, resp, sock, proc, thread = stop_handles
            _abort_io(conn, resp, sock)
            _abort_proc(proc)
            if thread is None:
                self._fire_on_stop()

    def _idle_expired_locked(self):
        return (not self.subscribers
                and self.idle_since is not None
                and (time.time() - self.idle_since) >= self.linger)

    def _idle_expired(self):
        with self.lock:
            return self._idle_expired_locked()

    def _push(self, era, data, now=None):
        if not data:
            return
        now = time.monotonic() if now is None else now
        with self.lock:
            if self.stopped:
                return
            if era != self._cur_era_in_ring:
                self._cur_era_in_ring = era
                self._era_start_seq = self.seq
            self.ring.append((self.seq, era, now, data))
            self.seq += 1
            self.ring_bytes += len(data)
            self.total_bytes += len(data)
            self.last_byte_at = now
            self.last_error = None
            cutoff = now - self.ring_seconds
            while len(self.ring) > 1 and (self.ring_bytes > self.max_bytes or self.ring[0][2] < cutoff):
                _, _, _, old = self.ring.popleft()
                self.ring_bytes -= len(old)
            self.cv.notify_all()

    def _collect_era_prefix_locked(self, max_bytes):
        if not self.ring:
            return [], 0
        oldest = self.ring[0][0]
        start_idx = max(0, self._era_start_seq - oldest)
        cur_era = self._cur_era_in_ring
        picked, have = [], 0
        n = len(self.ring)
        for i in range(start_idx, n):
            entry = self.ring[i]
            if entry[1] != cur_era:
                continue
            d = entry[3]
            picked.append(d)
            have += len(d)
            if have >= max_bytes:
                break
        return picked, have

    def wait_bytes(self, min_bytes, timeout=15.0, min_accept=None, settle=1.5):
        """Wait until at least `min_bytes` of the current era are available, returning up to
        `min_bytes` bytes (never joining the entire ring under the lock). If `min_accept` is set
        and at least that many bytes are buffered for `settle` s since the first byte arrived,
        returns early so low-bitrate SD channels don't stall waiting for 1.5 MB. Returns b'' if
        no bytes arrive before stop or timeout."""
        deadline = time.monotonic() + timeout
        first_seen = None
        picked = []
        with self.lock:
            while not self.stopped:
                picked, have = self._collect_era_prefix_locked(min_bytes)
                if have >= min_bytes:
                    break
                now = time.monotonic()
                if have > 0 and first_seen is None:
                    first_seen = now
                if (min_accept is not None and have >= min_accept
                        and first_seen is not None and now - first_seen >= settle):
                    break
                rem = deadline - now
                if rem <= 0:
                    break
                self.cv.wait(timeout=min(rem, 0.25))
            else:
                picked, _ = self._collect_era_prefix_locked(min_bytes)
        if not picked:
            return b""
        return b"".join(picked)[:min_bytes]

    def subscribe(self, back_seconds=None):
        """Return an initial `seq` cursor strictly within the current era so a newly attached
        viewer never starts in a previous connection's video.

        - `back_seconds is None`: earliest retained chunk of the current era (full opening burst).
        - `back_seconds <= 0`: newest chunk of the current era.
        - `back_seconds > 0`: walks back by chunk arrival time (`at`, not video PTS) within the
          current era."""
        with self.lock:
            if not self.ring:
                return self.seq
            cur_era = self.ring[-1][1]
            if back_seconds is not None and back_seconds <= 0:
                return self.ring[-1][0]
            target = (self.ring[-1][2] - back_seconds) if back_seconds is not None else -1.0
            cursor = self.ring[-1][0]
            for seq, era, at, _ in reversed(self.ring):
                if era != cur_era:
                    break
                cursor = seq
                if back_seconds is not None and at <= target:
                    break
            return cursor

    def read_next(self, cursor, timeout=1.0, known_ended_era=0):
        """Wait for chunks with `seq >= cursor`, or an upstream era end / channel stop.

        Returns `(next_cursor, chunks, ended, skipped, era_ended)`:
        - `chunks`: list of `(seq, era, at, data)` collected from the right in O(new chunks).
        - `ended`: True once the channel is stopped and no unread chunks remain.
        - `skipped`: True if `cursor` fell behind the oldest retained chunk (callers must
          treat this as a discontinuity rather than splicing across missing packets).
        - `era_ended`: snapshot of `self.ended_era` captured atomically under `self.lock`
          with `chunks`, so callers never close an era before draining its final chunk."""
        with self.lock:
            if (not self.stopped
                    and (not self.ring or self.ring[-1][0] < cursor)
                    and self.ended_era <= known_ended_era):
                self.cv.wait(timeout=timeout)
            era_ended = self.ended_era
            if not self.ring or self.ring[-1][0] < cursor:
                return cursor, [], self.stopped, False, era_ended
            oldest = self.ring[0][0]
            skipped = cursor < oldest
            want = oldest if skipped else cursor
            out = []
            for entry in reversed(self.ring):
                if entry[0] < want:
                    break
                out.append(entry)
            out.reverse()
            nxt = out[-1][0] + 1 if out else cursor
            return nxt, out, False, skipped, era_ended

    def _release_io(self, conn, resp, sock, mark_era_ended=None):
        with self.lock:
            if self._conn is conn:
                self._conn = None
            if self._resp is resp:
                self._resp = None
            if self._sock is sock:
                self._sock = None
            if mark_era_ended is not None:
                self.ended_era = mark_era_ended
                self.cv.notify_all()
        _abort_io(conn, resp, sock)

    def _open_stream(self):
        """Follow redirects while keeping the active connection/socket registered on self so
        stop() can interrupt DNS/connect/headers/body at any moment. Never drains redirect bodies."""
        with self.lock:
            cur = self.url
        for _ in range(MAX_REDIRECTS + 1):
            if self.stopped:
                return None, None, None, None
            s = urlsplit(cur)
            if s.scheme not in ("http", "https") or not s.hostname:
                raise OSError("unsupported scheme")
            if s.scheme == "https":
                conn = http.client.HTTPSConnection(s.hostname, s.port, timeout=self.timeout,
                                                   context=self.ssl_context)
            else:
                conn = http.client.HTTPConnection(s.hostname, s.port, timeout=self.timeout)
            with self.lock:
                if self.stopped:
                    _close_quiet(conn)
                    return None, None, None, None
                self._conn = conn
            sock = None
            resp = None
            try:
                conn.connect()
                sock = conn.sock
                with self.lock:
                    if self.stopped:
                        _abort_io(conn, None, sock)
                        return None, None, None, None
                    self._sock = sock
                target = (s.path or "/") + (f"?{s.query}" if s.query else "")
                headers = {"User-Agent": UA, "Accept": "*/*", "Range": "bytes=0-", "Connection": "close"}
                conn.request("GET", target, headers=headers)
                resp = conn.getresponse()
                with self.lock:
                    if self.stopped:
                        _abort_io(conn, resp, sock)
                        return None, None, None, None
                    self._resp = resp
            except Exception:
                self._release_io(conn, resp, sock)
                raise

            if resp.status in (301, 302, 303, 307, 308) and resp.getheader("Location"):
                nxt = urljoin(cur, resp.getheader("Location"))
                self._release_io(conn, resp, sock)
                cur = nxt
                continue
            return conn, resp, sock, cur
        raise OSError("too many redirects")

    def _run(self):
        fails = 0
        try:
            while not self.stopped:
                began = time.monotonic()
                got = 0
                why = "closed"
                try:
                    got, why = self._stream_once()
                except Exception as e:
                    why = type(e).__name__
                    with self.lock:
                        self.last_error = why
                if self.stopped:
                    break
                if self.total_bytes == 0:
                    # Dead channel (404 / refused / no playable TS): give up like LiveFeed instead
                    # of retrying forever.
                    with self.lock:
                        self.failed = True
                        self.last_error = why
                        self.stopped = True
                        self.cv.notify_all()
                    self.log(f"[raw-{self.fid}] start failed ({why}): stopped")
                    break
                dur = time.monotonic() - began
                # Only reset retry backoff if the connection stayed healthy past MIN_STEADY;
                # a short burst followed by a kick backs off instead of hammering at 0 s.
                fails = 0 if (got > 0 and dur >= self.min_steady) else fails + 1
                delay = self.retry[min(fails, len(self.retry) - 1)]
                self.log(f"[raw-{self.fid}] era {self.era} ended ({got / 1e6:.2f} MB in {dur:.1f} s, {why}); next in {delay} s")
                if delay > 0:
                    deadline = time.monotonic() + delay
                    with self.lock:
                        while not self.stopped:
                            rem = deadline - time.monotonic()
                            if rem <= 0:
                                break
                            self.cv.wait(timeout=min(rem, 0.5))
        finally:
            with self.lock:
                self.stopped = True
                conn, self._conn = self._conn, None
                resp, self._resp = self._resp, None
                sock, self._sock = self._sock, None
                proc, self._proc = self._proc, None
                timer, self._linger_timer = self._linger_timer, None
                self.cv.notify_all()
            if timer is not None:
                timer.cancel()
            _abort_io(conn, resp, sock)
            _abort_proc(proc)
            self._fire_on_stop()

    def _stream_once(self):
        conn, resp, sock, final_url = self._open_stream()
        if conn is None:
            return 0, "stopped"

        status = resp.status
        ct = resp.getheader("Content-Type") or ""
        if status not in (200, 206):
            self._release_io(conn, resp, sock)
            with self.lock:
                self.last_error = f"HTTP {status}"
            return 0, f"HTTP {status}"

        if is_hls_response(final_url, ct):
            self._release_io(conn, resp, sock)
            return self._stream_hls_ffmpeg()

        # Keep the full stream timeout on the socket (a short socket timeout poisons Python's
        # SocketIO on the next read after a normal provider lull). Idle linger is enforced via
        # _linger_timer -> stop(), which shuts down the socket immediately.
        with self.lock:
            if self.stopped:
                self._conn = self._resp = self._sock = None
                _abort_io(conn, resp, sock)
                return 0, "stopped"
            self.era += 1
            era = self.era
            self._nudge_why = None

        carry = b""
        synced = False
        got = 0
        first_read = True
        why = "closed by far side"
        fallback_hls = False
        try:
            while not self.stopped:
                try:
                    raw = resp.read1(READ_SIZE)
                except (TimeoutError, socket.timeout):
                    why = f"no bytes for {self.timeout:.0f} s"
                    break
                except (OSError, http.client.HTTPException, ValueError, AttributeError) as e:
                    why = "stopped" if self.stopped else type(e).__name__
                    break
                if not raw:
                    break
                if first_read:
                    first_read = False
                    if raw.lstrip().startswith(b"#EXTM3U"):
                        fallback_hls = True
                        break
                aligned, carry, synced = align_ts(carry, raw, synced=synced)
                if aligned:
                    got += len(aligned)
                    self._push(era, aligned)
        finally:
            with self.lock:
                if self._nudge_why:
                    why = self._nudge_why
                    self._nudge_why = None
                    self.last_error = why
            self._release_io(conn, resp, sock, mark_era_ended=None if fallback_hls else era)

        if fallback_hls:
            return self._stream_hls_ffmpeg()
        return got, why

    def _stream_hls_ffmpeg(self):
        """Fallback for upstream .m3u8 playlists: one copy-only ffmpeg remuxing a single
        program into raw MPEG-TS on stdout, feeding the exact same ring buffer. Passes self.url
        (not a resolved redirect URL) so provider credentials/tokens stay off ffmpeg's argv."""
        with self.lock:
            url = self.url
        cmd = [
            self.ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin",
            "-protocol_whitelist", "http,https,tcp,tls,crypto",
            "-rw_timeout", str(int(self.timeout * 1_000_000)),
            "-copyts", "-i", url,
            "-map", "0:p:0:v:0?", "-map", "0:p:0:a?",
            "-c", "copy", "-f", "mpegts", "pipe:1",
        ]
        proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        with self.lock:
            if self.stopped:
                _abort_proc(proc)
                _close_quiet(proc.stdout)
                return 0, "stopped"
            self._proc = proc
            self.era += 1
            era = self.era
            self._nudge_why = None

        carry = b""
        synced = False
        got = 0
        last_rx = time.monotonic()
        why = "hls source ended"
        try:
            while not self.stopped:
                try:
                    ready, _, _ = select.select([proc.stdout], [], [], min(self.timeout, POLL_STEP))
                except (ValueError, OSError):
                    break
                if not ready:
                    if proc.poll() is not None:
                        break
                    if time.monotonic() - last_rx >= self.timeout:
                        why = f"no bytes for {self.timeout:.0f} s"
                        break
                    continue
                raw = proc.stdout.read1(READ_SIZE)
                if not raw:
                    break
                last_rx = time.monotonic()
                aligned, carry, synced = align_ts(carry, raw, synced=synced)
                if aligned:
                    got += len(aligned)
                    self._push(era, aligned)
        except OSError as e:
            why = "stopped" if self.stopped else type(e).__name__
        finally:
            with self.lock:
                if self._nudge_why:
                    why = self._nudge_why
                    self._nudge_why = None
                    self.last_error = why
                if self._proc is proc:
                    self._proc = None
                self.ended_era = era
                self.cv.notify_all()
            _abort_proc(proc)
            _close_quiet(proc.stdout)
        return got, why
