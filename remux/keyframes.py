"""Keyframe index of a remote MKV/WebM or MP4/MOV file, via a few HTTP range requests.

MKV: the Cues element (CueTime per video keyframe). MP4: stss + stts (+ ctts/elst)
of the video track. Returns keyframe times in seconds (source timeline), or None
when the file has no usable index (MPEG-TS, fragmented MP4, broken files...).

With a keyframe list, the sidecar can publish a complete VOD HLS playlist whose
segments start exactly on keyframes, so stream copy needs no re-encoding and any
segment can be produced on demand.

MKV also gives where each keyframe's cluster starts in the file, so a seek can skip
ffmpeg's own search (several range requests, each through the provider's redirects):
the file's header and one range request from that cluster are all it needs (`read`).
"""

import urllib.request

UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130 Safari/537.36"
HEAD_BYTES = 256 * 1024
MAX_INDEX_BYTES = 64 * 1024 * 1024


class Remote:
    """Range reader that sticks to the final URL after the first redirect chain
    (Dispatcharr's session URL, a provider's CDN address), so later reads don't
    open new upstream sessions."""

    def __init__(self, url, timeout=20):
        self.url, self.size, self.timeout = url, None, timeout

    def read(self, start, length):
        if length <= 0:
            return b""
        req = urllib.request.Request(self.url, headers={
            "Range": f"bytes={start}-{start + length - 1}", "User-Agent": UA})
        with urllib.request.urlopen(req, timeout=self.timeout) as r:
            self.url = r.geturl()
            cr = r.headers.get("Content-Range") or ""
            if "/" in cr and cr.rsplit("/", 1)[1].isdigit():
                self.size = int(cr.rsplit("/", 1)[1])
            elif r.status == 200:
                if start:
                    raise IOError("server ignores range requests")
                self.size = int(r.headers.get("Content-Length") or 0) or None
            return r.read(length)


# ---------------------------------------------------------------- matroska

def _vint(buf, pos, marker=False):
    first = buf[pos]
    mask, length = 0x80, 1
    while length <= 8 and not first & mask:
        mask >>= 1
        length += 1
    if length > 8:
        raise ValueError("bad EBML vint")
    value = first if marker else first & (mask - 1)
    for i in range(1, length):
        value = (value << 8) | buf[pos + i]
    unknown = not marker and value == (1 << (7 * length)) - 1
    return value, length, unknown


def _children(buf, start, end):
    p = start
    while p < end:
        eid, n, _ = _vint(buf, p, True)
        p += n
        size, n, unknown = _vint(buf, p)
        p += n
        # Real end (may lie past `end` when buf only holds the start of the file).
        yield eid, p, end if unknown else p + size
        if unknown:
            return
        p = p + size


def _top_level(head, seg):
    """Segment children whose headers fit in `head` (stops at the first that doesn't)."""
    for item in _children(head, seg, len(head)):
        yield item
        if item[2] >= len(head):
            return


def _uint(buf, a, b):
    return int.from_bytes(buf[a:b], "big")


SEGMENT, SEEKHEAD, SEEK, SEEK_ID, SEEK_POS = 0x18538067, 0x114D9B74, 0x4DBB, 0x53AB, 0x53AC
INFO, TIMESCALE, TRACKS, TRACK, TRACK_NUM, TRACK_TYPE = 0x1549A966, 0x2AD7B1, 0x1654AE6B, 0xAE, 0xD7, 0x83
CUES, CUEPOINT, CUETIME, CUEPOS, CUETRACK, CLUSTER = 0x1C53BB6B, 0xBB, 0xB3, 0xB7, 0xF7, 0x1F43B675
CUECLUSTER, CUERELATIVE = 0xF1, 0xF0


def _element_at(rem, offset, head, head_start=0):
    """(id, body bytes) of the element at absolute offset, reusing `head` when it covers it."""
    rel = offset - head_start
    if 0 <= rel and rel + 12 <= len(head):
        buf, base = head, rel
    else:
        buf, base = rem.read(offset, 16), 0
    eid, n, _ = _vint(buf, base, True)
    size, m, unknown = _vint(buf, base + n)
    if unknown or size > MAX_INDEX_BYTES:
        return eid, None
    body_off = offset + n + m
    if 0 <= body_off - head_start and body_off - head_start + size <= len(head):
        return eid, head[body_off - head_start: body_off - head_start + size]
    return eid, rem.read(body_off, size)


def mkv_keyframes(rem, head):
    return mkv_index(rem, head)[0]


def mkv_index(rem, head):
    """(keyframe times, jumps): jumps is {"head": the bytes before the first cluster,
    "at": {time: byte offset of its cluster}}, or None when the header doesn't fit in `head`."""
    if head[:4] != b"\x1a\x45\xdf\xa3":
        return None, None
    eid, n, _ = _vint(head, 0, True)
    size, m, _ = _vint(head, n)
    p = n + m + size
    eid, n, _ = _vint(head, p, True)
    if eid != SEGMENT:
        return None
    _, m, _ = _vint(head, p + n)
    seg = p + n + m  # positions in SeekHead are relative to here

    found = {}
    try:
        top = list(_top_level(head, seg))
    except IndexError:
        top = []
    first_cluster, at = None, seg  # elements follow each other, so each starts where the last ended
    for cid, a, b in top:
        if cid == CLUSTER:
            first_cluster = at
            break
        at = b
        if b <= len(head):
            found[cid] = (a, b)
        if cid == SEEKHEAD and b <= len(head):
            for sid, sa, sb in _children(head, a, b):
                if sid != SEEK:
                    continue
                target = pos = None
                for f, fa, fb in _children(head, sa, sb):
                    if f == SEEK_ID:
                        target = _uint(head, fa, fb)
                    elif f == SEEK_POS:
                        pos = _uint(head, fa, fb)
                if target is not None and pos is not None:
                    found.setdefault(("seek", target), seg + pos)

    def body(eid):
        if eid in found:
            a, b = found[eid]
            return head[a:b]
        off = found.get(("seek", eid))
        if off is None:
            return None
        got, data = _element_at(rem, off, head)
        return data if got == eid else None

    scale = 1_000_000
    info = body(INFO)
    if info:
        for cid, a, b in _children(info, 0, len(info)):
            if cid == TIMESCALE:
                scale = _uint(info, a, b)
    video_track = None
    tracks = body(TRACKS)
    if tracks:
        for cid, a, b in _children(tracks, 0, len(tracks)):
            if cid != TRACK:
                continue
            num = kind = None
            for f, fa, fb in _children(tracks, a, b):
                if f == TRACK_NUM:
                    num = _uint(tracks, fa, fb)
                elif f == TRACK_TYPE:
                    kind = _uint(tracks, fa, fb)
            if kind == 1 and video_track is None:
                video_track = num
    cues = body(CUES)
    if not cues:
        return None, None
    times, where = [], {}
    for cid, a, b in _children(cues, 0, len(cues)):
        if cid != CUEPOINT:
            continue
        t, tracks_here, cluster = None, [], None
        for f, fa, fb in _children(cues, a, b):
            if f == CUETIME:
                t = _uint(cues, fa, fb)
            elif f == CUEPOS:
                pos = {g: _uint(cues, ga, gb) for g, ga, gb in _children(cues, fa, fb)}
                tracks_here.append(pos.get(CUETRACK))
                # Only a keyframe that opens its cluster (after nothing but the cluster's timecode
                # and maybe a CRC: 16 bytes at most): reading from one that doesn't could start on
                # frames that need earlier ones. mkvmerge's files say 4 or 5.
                if pos.get(CUETRACK) in (video_track, None) and pos.get(CUERELATIVE, 99) <= 16:
                    cluster = pos.get(CUECLUSTER)
        if t is not None and (video_track is None or not tracks_here or None in tracks_here or video_track in tracks_here):
            times.append(t * scale / 1e9)
            if cluster is not None:
                where[round(t * scale / 1e9, 6)] = seg + cluster
    jumps = {"head": bytes(head[:first_cluster]), "at": where} if first_cluster and where else None
    return sorted(set(times)) or None, jumps


# ---------------------------------------------------------------- mp4

def _boxes(buf, start, end):
    p = start
    while p + 8 <= end:
        size = int.from_bytes(buf[p:p + 4], "big")
        kind = buf[p + 4:p + 8]
        header = 8
        if size == 1:
            size = int.from_bytes(buf[p + 8:p + 16], "big")
            header = 16
        elif size == 0:
            size = end - p
        if size < header:
            return
        yield kind, p + header, min(end, p + size)
        p += size


def _find(buf, a, b, path):
    for kind, ca, cb in _boxes(buf, a, b):
        if kind == path[0]:
            return (ca, cb) if len(path) == 1 else _find(buf, ca, cb, path[1:])
    return None


def _video_track_keyframes(moov):
    for kind, a, b in _boxes(moov, 0, len(moov)):
        if kind != b"trak":
            continue
        hdlr = _find(moov, a, b, [b"mdia", b"hdlr"])
        if not hdlr or moov[hdlr[0] + 8:hdlr[0] + 12] != b"vide":
            continue
        mdhd = _find(moov, a, b, [b"mdia", b"mdhd"])
        v = moov[mdhd[0]]
        timescale = int.from_bytes(moov[mdhd[0] + (20 if v == 1 else 12):][:4], "big")
        stbl = _find(moov, a, b, [b"mdia", b"minf", b"stbl"])
        if not stbl or not timescale:
            return None
        stts = _find(moov, *stbl, [b"stts"])
        stss = _find(moov, *stbl, [b"stss"])
        ctts = _find(moov, *stbl, [b"ctts"])
        if not stts:
            return None
        if not stss:
            return None  # every frame is a keyframe (intra-only); not worth indexing
        dts, t = [], 0
        n = int.from_bytes(moov[stts[0] + 4:stts[0] + 8], "big")
        for i in range(n):
            o = stts[0] + 8 + i * 8
            count, delta = int.from_bytes(moov[o:o + 4], "big"), int.from_bytes(moov[o + 4:o + 8], "big")
            for _ in range(count):
                dts.append(t)
                t += delta
        offsets = None
        if ctts:
            signed = moov[ctts[0]] == 1
            offsets = []
            n = int.from_bytes(moov[ctts[0] + 4:ctts[0] + 8], "big")
            for i in range(n):
                o = ctts[0] + 8 + i * 8
                count = int.from_bytes(moov[o:o + 4], "big")
                off = int.from_bytes(moov[o + 4:o + 8], "big", signed=signed)
                offsets.extend([off] * count)
        shift = 0
        elst = _find(moov, a, b, [b"edts", b"elst"])
        if elst:
            v, count = moov[elst[0]], int.from_bytes(moov[elst[0] + 4:elst[0] + 8], "big")
            o = elst[0] + 8
            for _ in range(count):
                media_time = int.from_bytes(moov[o + (8 if v == 1 else 4):][:8 if v == 1 else 4], "big", signed=True)
                if media_time >= 0:
                    shift = media_time
                    break
                o += 20 if v == 1 else 12
        n = int.from_bytes(moov[stss[0] + 4:stss[0] + 8], "big")
        times = []
        for i in range(n):
            s = int.from_bytes(moov[stss[0] + 8 + i * 4:][:4], "big") - 1
            if 0 <= s < len(dts):
                pts = dts[s] + (offsets[s] if offsets and s < len(offsets) else 0) - shift
                times.append(max(0, pts) / timescale)
        return sorted(set(times)) or None
    return None


def mp4_keyframes(rem, head):
    if head[4:8] not in (b"ftyp", b"styp", b"moov", b"free", b"wide", b"mdat"):
        return None
    off = 0
    for _ in range(64):
        if off + 16 <= len(head):
            hdr = head[off:off + 16]
        else:
            hdr = rem.read(off, 16)
        if len(hdr) < 8:
            return None
        size, kind, header = int.from_bytes(hdr[:4], "big"), hdr[4:8], 8
        if size == 1:
            size, header = int.from_bytes(hdr[8:16], "big"), 16
        elif size == 0:
            size = (rem.size or 0) - off
        if size < header:
            return None
        if kind == b"moof":
            return None  # fragmented: no global index
        if kind == b"moov":
            if size > MAX_INDEX_BYTES:
                return None
            moov = head[off + header:off + size] if off + size <= len(head) else rem.read(off + header, size - header)
            return _video_track_keyframes(moov)
        off += size
        if rem.size and off >= rem.size:
            return None
    return None


def keyframes(url):
    """Keyframe times (seconds) for the file at url, or None."""
    return read(url)[0]


def read(url):
    """(keyframe times or None, MKV jumps or None: see mkv_index)."""
    rem = Remote(url)
    head = rem.read(0, HEAD_BYTES)
    if head[:4] == b"\x1a\x45\xdf\xa3":
        return mkv_index(rem, head)
    return mp4_keyframes(rem, head), None


# Where playback begins, the first segments are shorter (about 2 s, then 4 s, then `target`):
# the first picture needs less video read from the source.
RAMP = (2.0, 4.0)


def plan_segments(keys, duration, target=6.0, start=0.0):
    """Split [0, duration) into segments that start on keyframes, about `target` long, with
    short ones (RAMP) from the keyframe at or before `start`, where playback begins."""
    if not keys or not duration:
        return None
    keys = [k for k in keys if 0 <= k < duration - 0.5]
    begin = max([k for k in keys if k <= start] or [0.0])
    bounds = [0.0]
    for k in keys:
        if k == begin and k > bounds[-1]:
            bounds.append(round(k, 6))  # playback's segment starts right at its keyframe
            continue
        since = sum(1 for b in bounds if b >= begin) - 1  # segments made since playback's start
        want = min(RAMP[since], target) if 0 <= since < len(RAMP) else target
        if k - bounds[-1] >= want:
            bounds.append(round(k, 6))
    segments = [(bounds[i], bounds[i + 1] if i + 1 < len(bounds) else duration) for i in range(len(bounds))]
    if len(segments) > 1 and segments[-1][1] - segments[-1][0] < 1.0:  # fold a tiny tail into the previous one
        segments[-2:] = [(segments[-2][0], segments[-1][1])]
    return segments
