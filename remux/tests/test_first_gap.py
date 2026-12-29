"""first_gap: a TV's live segment whose first two pictures are stamped under a 60th of a second
apart gets the first one's stamp moved, and nothing else. The onn Roku TV flashed single frames
over AirPlay from such a start (2026-12-05). The segments here are made by hand: tables, then one
packet a picture with only its stamps.
Run: cd remux && python3 -m unittest discover -s tests -p test_first_gap.py"""

import os
import shutil
import sys
import tempfile
import threading
import unittest
import urllib.request
from http.server import ThreadingHTTPServer

os.environ.setdefault("VIDEO_ENCODER", "x264")  # no GPU probe at import
os.environ.setdefault("WORK_DIR", tempfile.mkdtemp())
os.environ.setdefault("AUTH", "none")
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import server  # noqa: E402

VIDEO, SOUND = 0x100, 0x101


def packet(pid, payload, start=True):
    return bytes([0x47, (0x40 if start else 0) | pid >> 8, pid & 0xff, 0x10]) + payload.ljust(184, b"\xff")


def stamp(prefix, t):
    return bytes([prefix << 4 | (t >> 29 & 0x0e) | 1, t >> 22 & 0xff, (t >> 14 & 0xfe) | 1, t >> 7 & 0xff, (t << 1 & 0xfe) | 1])


def picture(pts, dts=None, pid=VIDEO):
    if dts is None:
        return packet(pid, b"\x00\x00\x01\xe0\x00\x00\x80\x80\x05" + stamp(2, pts) + b"picture")
    return packet(pid, b"\x00\x00\x01\xe0\x00\x00\x80\xc0\x0a" + stamp(3, pts) + stamp(1, dts) + b"picture")


def segment(pictures, kind=0x1b):
    """Tables, a sound packet, then the pictures in decoding order: (PTS, DTS) each."""
    pat = b"\x00\x00\xb0\x0d\x00\x01\xc1\x00\x00\x00\x01\xf0\x00" + b"crc."
    pmt = (b"\x00\x02\xb0\x17\x00\x01\xc1\x00\x00\xe1\x00\xf0\x00"
           + bytes([0x0f, 0xe0 | SOUND >> 8, SOUND & 0xff, 0xf0, 0x00, kind, 0xe0 | VIDEO >> 8, VIDEO & 0xff, 0xf0, 0x00]) + b"crc.")
    return (packet(0, pat) + packet(0x1000, pmt) + picture(pictures[0][0] - 3000, pid=SOUND)
            + b"".join(picture(*p) + packet(VIDEO, b"more of it", start=False) for p in pictures))


def stamps(data):
    """Each picture's (PTS, DTS), read back."""
    out = []
    for at in range(0, len(data), 188):
        p = data[at:at + 188]
        if p[1] & 0x40 and (p[1] & 0x1f) << 8 | p[2] == VIDEO:
            q = p[4:]
            out.append((server._ts_stamp(q, 9), server._ts_stamp(q, 14) if q[7] & 0x40 else None))
    return out


# 59.94 pictures a second stamped in whole milliseconds, as one provider sends WKRN: a keyframe,
# then P, B, b. Shown: the keyframe, B (third here), b, P.
def wkrn(first_gap, t=410250):
    dts = t - 1530
    return [(t, dts), (t + first_gap + 3060, dts + 1530), (t + first_gap, dts + 2970), (t + first_gap + 1530, dts + 4500),
            (t + first_gap + 7560, dts + 6030)]


class FirstGap(unittest.TestCase):
    def test_16_ms_apart_becomes_17(self):
        seg = segment(wkrn(1440))
        out = server.first_gap(seg)
        self.assertEqual(len(out), len(seg))
        self.assertEqual(stamps(out)[0], (410250 - 90, 410250 - 1530))  # a millisecond earlier, its DTS as it was
        self.assertEqual(stamps(out)[1:], stamps(seg)[1:])
        self.assertEqual([i for i in range(len(seg)) if seg[i] != out[i]][0] // 188, 3)  # only in the keyframe's packet
        self.assertLessEqual(sum(a != b for a, b in zip(seg, out)), 5)
        self.assertIs(server.first_gap(out), out)  # and then it's fine

    def test_17_ms_apart_is_left_alone(self):
        seg = segment(wkrn(1530))
        self.assertIs(server.first_gap(seg), seg)

    def test_an_even_59_94_is_left_alone(self):
        seg = segment(wkrn(1501))
        self.assertIs(server.first_gap(seg), seg)

    def test_30_and_50_a_second_are_left_alone(self):
        for gap in (2970, 3060, 1800):
            seg = segment(wkrn(gap))
            self.assertIs(server.first_gap(seg), seg)

    def test_hevc_in_mpeg_ts_too(self):
        seg = segment(wkrn(1440), kind=0x24)
        self.assertEqual(stamps(server.first_gap(seg))[0][0], 410250 - 90)

    def test_never_before_its_own_decoding_stamp(self):
        # No B-frames: every picture is shown when it's decoded, and there's no room to move one.
        seg = segment([(9000, 9000), (10440, 10440), (11970, 11970)])
        self.assertIs(server.first_gap(seg), seg)
        seg = segment([(9000, None), (10440, None)])
        self.assertIs(server.first_gap(seg), seg)

    def test_what_isnt_a_segment_is_left_alone(self):
        seg = segment(wkrn(1440))
        for data in (b"", b"seg", b"\x47" + b"\xff" * 400, seg[:188 * 4 + 20], seg[:188 * 3], b"x" + seg,
                     segment(wkrn(1440)[:1]), bytes(188 * 5)):
            self.assertIs(server.first_gap(data), data)


class Fill:
    """As much of a LiveFill as handing out a segment needs."""

    def __init__(self, tv):
        self.tv, self.stamped = tv, False

    def reader(self, ua):
        pass

    tick = asked = reader


class Handed(unittest.TestCase):
    """Over HTTP: a TV gets the stamp moved, a phone gets the file as ffmpeg wrote it."""

    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.mkdtemp()
        cls.seg = segment(wkrn(1440))
        with open(os.path.join(cls.dir, "seg00001.ts"), "wb") as f:
            f.write(cls.seg)
        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.at = f"http://127.0.0.1:{cls.srv.server_address[1]}"

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()
        shutil.rmtree(cls.dir, ignore_errors=True)

    def get(self, sid, fill):
        s = server.Session(sid, None, None, self.dir)
        s.fill = fill
        server._sessions[sid] = s
        self.addCleanup(server._sessions.pop, sid, None)
        with urllib.request.urlopen(f"{self.at}/hls/{sid}/seg00001.ts", timeout=5) as r:
            return r.read()

    def test_a_tv_gets_the_stamp_moved(self):
        fill = Fill(tv=True)
        out = self.get("gaptv", fill)
        self.assertFalse(out == self.seg)
        self.assertEqual(stamps(out)[0][0], 410250 - 90)
        self.assertTrue(fill.stamped)

    def test_a_phone_gets_the_file_as_it_is(self):
        self.assertTrue(self.get("gapphone", Fill(tv=False)) == self.seg)

    def test_with_no_list_of_ours_its_as_it_is(self):
        self.assertTrue(self.get("gapplain", None) == self.seg)


if __name__ == "__main__":
    unittest.main()
