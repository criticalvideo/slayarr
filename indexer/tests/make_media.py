"""Builds the test media library that fake_xtream.py serves (FAKE_LIBRARY): python3 make_media.py [DIR]

DIR (default ~/Assets/slayarr-media) holds downloads/ (fetched from download-list.txt: Blender's open
movies from the Internet Archive and xiph.org, CC BY; Jellyfin's test clips, CC BY-SA) and gets
library/ and library.json. Files are made like the provider's: MKVs by mkvmerge (its cluster layout
is what seeking relies on), 5.1 audio, several subtitle tracks, a movie-length file, and the odd
ones (an old AVI, an MP4 with its index at the end, MPEG-2, DTS, TrueHD, HEVC, HDR, Dolby Vision).
Needs ffmpeg and mkvmerge (brew install ffmpeg mkvtoolnix). Skips anything already made.
"""

import json
import os
import subprocess
import sys

ROOT = os.path.expanduser(sys.argv[1] if len(sys.argv) > 1 else "~/Assets/slayarr-media")
DL, LIB = os.path.join(ROOT, "downloads"), os.path.join(ROOT, "library")
FF = ["ffmpeg", "-v", "error", "-y"]


def make(out, *cmds):
    """Run cmds (lists) to make library/out, unless it's there already."""
    path = os.path.join(LIB, out)
    if os.path.exists(path):
        return path
    print("making", out, flush=True)
    tmp = path + ".tmp" + os.path.splitext(out)[1]
    for cmd in cmds:
        subprocess.run([c.replace("{out}", tmp) for c in cmd], check=True)
    os.replace(tmp, path)
    return path


def dl(*parts):
    return os.path.join(DL, *parts)


def main():
    os.makedirs(LIB, exist_ok=True)
    subs = [(dl("subtitles", f"TOS-{k}.srt"), lang) for k, lang in (("en", "eng"), ("es", "spa"), ("fr", "fre"))]
    sub_args = []
    for path, lang in subs:
        sub_args += ["--language", f"0:{lang}", path]

    # Tears of Steel: its 1080p WebM (VP8) made H.264 and HEVC 10-bit with the Mac's encoder,
    # a keyframe every 2 s as providers' files mostly have, with the film's own Dolby 5.1 track.
    tos264 = make("tos-h264.mp4", FF + ["-i", dl("films", "tears_of_steel_1080p.webm"), "-an", "-c:v", "h264_videotoolbox",
                                        "-b:v", "6M", "-g", "48", "-profile:v", "high", "{out}"])
    tos265 = make("tos-hevc10.mp4", FF + ["-i", dl("films", "tears_of_steel_1080p.webm"), "-an", "-c:v", "hevc_videotoolbox",
                                          "-b:v", "5M", "-g", "48", "-profile:v", "main10", "-pix_fmt", "p010le",
                                          "-tag:v", "hvc1", "{out}"])
    ac3 = dl("films", "tears_of_steel_surround.ac3")
    tos = make("Tears of Steel (2012).mkv", ["mkvmerge", "-q", "-o", "{out}", tos264, "--language", "0:eng", ac3] + sub_args)
    make("Tears of Steel (2012) HEVC.mkv", ["mkvmerge", "-q", "-o", "{out}", tos265, "--language", "0:eng", ac3] + sub_args)
    # A movie's length (eight times over, about 100 minutes): where seeking is measured.
    make("Tears of Steel (2012) Long.mkv", ["mkvmerge", "-q", "-o", "{out}"] + [x for i in range(8) for x in ([tos] if not i else ["+", tos])])

    # Sintel and Elephants Dream: H.264 + AAC as published, put in MKVs by mkvmerge.
    make("Sintel (2010).mkv", ["mkvmerge", "-q", "-o", "{out}", dl("films", "sintel-2048-surround.mp4")])
    make("Elephants Dream (2006).mkv", ["mkvmerge", "-q", "-o", "{out}", dl("films", "ed_hd.mp4")])
    # Big Buck Bunny: the real AVI from 2008, and an MP4 with its index (moov) at the end.
    make("Big Buck Bunny (2008).avi", ["cp", dl("films", "big_buck_bunny_720p_surround.avi"), "{out}"])
    make("Big Buck Bunny (2008).mp4", FF + ["-i", dl("films", "big_buck_bunny_720p_surround.mp4"), "-c", "copy", "{out}"])
    # Like a DVD: MPEG-2 video, AC-3 audio.
    make("Big Buck Bunny (2008) DVD.mkv", FF + ["-i", dl("films", "big_buck_bunny_720p_surround.mp4"), "-t", "300",
                                                "-c:v", "mpeg2video", "-b:v", "6M", "-s", "720x480", "-c:a", "ac3", "{out}"])
    # Other surround formats: DTS and TrueHD (ffmpeg's encoders for these are experimental: fine for tests).
    for name, codec in (("DTS", "dca"), ("TrueHD", "truehd")):
        make(f"Tears of Steel (2012) {name}.mkv",
             FF + ["-i", tos264, "-i", ac3, "-t", "300", "-map", "0:v", "-map", "1:a", "-c:v", "copy",
                   "-c:a", codec, "-strict", "-2", "{out}.mka"],
             ["mkvmerge", "-q", "-o", "{out}", "{out}.mka"],
             ["rm", "{out}.mka"])

    # Jellyfin's clips (30 s each), as MKVs: what each codec and HDR kind does in our players.
    clips = sorted(f for f in os.listdir(dl("clips")) if f.endswith(".mp4"))
    for f in clips:
        make(f"clip-{f[:-4]}.mkv", ["mkvmerge", "-q", "-o", "{out}", dl("clips", f)])

    lib = {
        "movies": [
            {"name": "EN - Tears of Steel (2012)", "file": "library/Tears of Steel (2012).mkv", "category": "EN| OPEN MOVIES", "tmdb": "133701"},
            {"name": "EN - Tears of Steel (2012) [HEVC]", "file": "library/Tears of Steel (2012) HEVC.mkv", "category": "EN| OPEN MOVIES", "tmdb": "133701"},
            {"name": "EN - Sintel (2010)", "file": "library/Sintel (2010).mkv", "category": "EN| OPEN MOVIES", "tmdb": "45745"},
            {"name": "EN - Elephants Dream (2006)", "file": "library/Elephants Dream (2006).mkv", "category": "EN| OPEN MOVIES", "tmdb": "9761"},
            {"name": "EN - Big Buck Bunny (2008)", "file": "library/Big Buck Bunny (2008).mp4", "category": "EN| OPEN MOVIES", "tmdb": "10378"},
            {"name": "TEST - Tears of Steel Long", "file": "library/Tears of Steel (2012) Long.mkv", "category": "TEST| CODECS"},
            {"name": "TEST - Big Buck Bunny AVI", "file": "library/Big Buck Bunny (2008).avi", "category": "TEST| CODECS"},
            {"name": "TEST - Big Buck Bunny DVD MPEG-2", "file": "library/Big Buck Bunny (2008) DVD.mkv", "category": "TEST| CODECS"},
            {"name": "TEST - Tears of Steel DTS", "file": "library/Tears of Steel (2012) DTS.mkv", "category": "TEST| CODECS"},
            {"name": "TEST - Tears of Steel TrueHD", "file": "library/Tears of Steel (2012) TrueHD.mkv", "category": "TEST| CODECS"},
        ],
        "series_category": "EN| OPEN SERIES",
        "series": [
            {"name": "EN - Blender Open Movies (2006)", "seasons": {"1": [
                {"title": "Elephants Dream", "file": "library/Elephants Dream (2006).mkv"},
                {"title": "Big Buck Bunny", "file": "library/Big Buck Bunny (2008).mp4"},
                {"title": "Sintel", "file": "library/Sintel (2010).mkv"},
                {"title": "Tears of Steel", "file": "library/Tears of Steel (2012).mkv"}]}},
            {"name": "TEST - Codec Clips", "seasons": {"1": [
                {"title": f[:-4], "file": f"library/clip-{f[:-4]}.mkv"} for f in clips]}},
        ],
    }
    with open(os.path.join(ROOT, "library.json"), "w") as f:
        json.dump(lib, f, indent=1)
    print("library.json:", len(lib["movies"]), "movies,", sum(len(e) for s in lib["series"] for e in s["seasons"].values()), "episodes")


if __name__ == "__main__":
    main()
