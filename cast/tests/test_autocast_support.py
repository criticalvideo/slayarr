"""What Auto Cast (the indexer's) needs of the cast server: the TVs kept with what wakes them, waking
one, whether someone's using it, a muted start for trying it, and how a cast ended."""

import json
import os
import socket
import struct
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.dirname(__file__))
import airplay  # noqa: E402
import chromecast  # noqa: E402
import roku  # noqa: E402
import server  # noqa: E402
from test_cast import FakeAirPlayTV, FakeConverter, FakeRoku  # noqa: E402

MAC = "A4:5E:60:01:02:03"
BACKDROP = {"appId": "E8C28D3C", "displayName": "Backdrop", "isIdleScreen": True}
NETFLIX = {"appId": "CA5E8412", "displayName": "Netflix"}
UNSET = object()


def closed_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class FakeCast:
    """A Chromecast as far as a cast goes, without its TLS (chromecast._tls is left out): what's on it,
    its volume, and every message it was sent, in order."""

    def __init__(self, apps=(BACKDROP,), standby=False, control="master", port=0):
        self.apps, self.standby = list(apps), standby
        self.volume = {"level": 0.4, "muted": False, "controlType": control}
        self.got, self.media, self.silent = [], None, False
        self.loads = []  # the media objects each LOAD asked for
        self.media_reply = None  # what a media GET_STATUS answers with (e.g. {"status": []}); None stays silent
        self.media_noise = []  # messages to send before the reply: (src, dst, ns, payload)
        self.media_dst = chromecast.SENDER  # who the media reply is addressed to ("*" is a broadcast)
        self.media_raw = UNSET  # a raw payload (e.g. [] or None) to answer media GET_STATUS with
        self.receiver_raw = UNSET  # a raw payload to answer receiver GET_STATUS with
        self.mute = "yes"  # or "refused" (INVALID_REQUEST), or "ignored" (a status that isn't muted)
        self.srv = socket.create_server(("127.0.0.1", port))
        self.port = self.srv.getsockname()[1]
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self):
        while True:
            try:
                c, _ = self.srv.accept()
            except OSError:
                return
            threading.Thread(target=self._quietly, args=(c,), daemon=True).start()

    def _quietly(self, c):
        try:
            self._serve(c)
        except OSError:
            pass  # the server hung up

    def _serve(self, c):
        def say(ns, src, payload, dst=chromecast.SENDER):
            c.sendall(chromecast.encode(src, dst, ns, payload))
        with c, c.makefile("rb") as f:
            while head := f.read(4):
                m = chromecast.decode(f.read(struct.unpack(">I", head)[0]))
                msg = json.loads(m[6])
                t, rid = msg["type"], msg.get("requestId", 0)
                if t in ("PING", "CONNECT") or self.silent:
                    continue
                self.got.append(t)
                if m[4] == chromecast.NS_MEDIA:
                    if t == "LOAD":
                        self.loads.append(msg.get("media"))
                        self.close = lambda: say(chromecast.NS_CONN, "app-1", {"type": "CLOSE"})
                        self.status = lambda: say(chromecast.NS_RECV, "receiver-0", {"type": "RECEIVER_STATUS", "requestId": 0, "status": {
                            "applications": self.apps, "volume": self.volume}})
                        self.media = lambda state, rid=0, **kw: say(chromecast.NS_MEDIA, "app-1", {
                            "type": "MEDIA_STATUS", "requestId": rid,
                            "status": [{"mediaSessionId": 1, "playerState": state, "currentTime": 5, **kw}]})
                        self.media("PLAYING", rid)
                    elif t == "GET_STATUS":
                        for src, dst, ns, payload in self.media_noise:
                            say(ns, src, payload, dst)
                        if self.media_raw is not UNSET:
                            say(chromecast.NS_MEDIA, m[3], self.media_raw)
                        else:
                            reply = self.media_reply
                            if callable(reply):
                                reply = reply(m[3], msg)
                            if reply is not None:
                                say(chromecast.NS_MEDIA, m[3], {"type": "MEDIA_STATUS", "requestId": rid, **reply}, self.media_dst)
                    continue
                if t == "LAUNCH":
                    self.apps = [{"appId": chromecast.APP, "displayName": "Default Media Receiver", "transportId": "app-1", "sessionId": "s1"}]
                elif t == "STOP":
                    self.apps = [BACKDROP]
                elif t == "SET_VOLUME" and self.mute == "refused":
                    say(chromecast.NS_RECV, "receiver-0", {"type": "INVALID_REQUEST", "requestId": rid})
                    continue
                elif t == "SET_VOLUME" and self.mute == "yes":
                    if isinstance(self.volume, dict):
                        self.volume.update(msg["volume"])
                if self.receiver_raw is not UNSET:
                    say(chromecast.NS_RECV, "receiver-0", self.receiver_raw)
                else:
                    say(chromecast.NS_RECV, "receiver-0", {"type": "RECEIVER_STATUS", "requestId": rid, "status": {
                        "applications": self.apps, "volume": self.volume, "isStandBy": self.standby}})


class Case(unittest.TestCase):
    def swap(self, where, **kw):
        for k, v in kw.items():
            self.addCleanup(setattr, where, k, getattr(where, k))
            setattr(where, k, v)

    def setUp(self):
        self.swap(chromecast, _tls=lambda raw: raw)
        self.swap(server, DATA_DIR="", ARP="/nowhere", log=lambda *a: None, _saved=[""])
        for d in (server.DEVICES, server.CASTS, server.SESSIONS, server.LAST_END, server.STARTING):
            d.clear()
            self.addCleanup(d.clear)

    def finds(self, *tvs):
        """A look that finds these."""
        self.swap(server, mdns=lambda *a, **k: [dict(d) for d in tvs], rokus=lambda: [], listed=lambda: [], swept=lambda *a: [])
        server.look()


class TestKeptTVs(Case):
    def setUp(self):
        super().setUp()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        server.DATA_DIR = tmp.name
        self.file = os.path.join(tmp.name, "devices.json")
        self.tv = server.airplay_device("192.168.1.50", 7000, "Den", "VIZIO", MAC.lower(), airplay.FEATURE_HLS)
        self.other = server.cast_device("192.168.1.51", 8009, "Attic", "onn", "abc123")

    def restart(self):
        server.DEVICES.clear()
        server.load_devices()

    def test_a_tv_thats_off_is_still_known_after_a_restart(self):
        self.finds(self.tv)
        self.assertFalse(server.DEVICES[self.tv["id"]]["asleep"])
        self.restart()
        self.assertEqual(server.DEVICES, {self.tv["id"]: dict(self.tv, mac=MAC, asleep=True)})
        self.finds(self.tv)
        self.assertFalse(server.DEVICES[self.tv["id"]]["asleep"])
        self.finds(self.other)  # the next look misses it
        self.assertEqual([server.DEVICES[d["id"]]["asleep"] for d in (self.tv, self.other)], [True, False])

    def test_a_look_that_finds_no_mac_keeps_the_one_known(self):
        self.finds(self.tv)
        self.finds(dict(self.tv, mac=None, host="192.168.1.99"))
        d = server.DEVICES[self.tv["id"]]
        self.assertEqual((d["mac"], d["host"]), (MAC, "192.168.1.99"))
        self.assertEqual(json.load(open(self.file))[0]["host"], "192.168.1.99")  # it moved: kept too

    def test_the_machines_own_list_fills_in_a_mac(self):
        with open(os.path.join(server.DATA_DIR, "arp"), "w") as f:
            f.write("IP address       HW type     Flags       HW address            Mask     Device\n"
                    f"192.168.1.51     0x1         0x2         {MAC.lower()}     *        eth0\n"
                    "192.168.1.50     0x1         0x0         00:00:00:00:00:00     *        eth0\n")
        server.ARP = f.name
        self.finds(self.other, dict(self.tv, mac=None))
        self.assertEqual([server.DEVICES[d["id"]]["mac"] for d in (self.other, self.tv)], [MAC, None])

    def test_another_houses_tvs_are_not_kept(self):
        server.DEVICES["h1"] = {"id": "h1", "kind": "chromecast", "name": "Den (Bob's)", "model": "", "host": "", "port": 0, "helper": "b1", "uid": "x"}
        self.finds(self.tv)
        self.assertEqual([d["id"] for d in json.load(open(self.file))], [self.tv["id"]])
        self.assertNotIn("asleep", server.DEVICES["h1"])  # its helper says whether it's there

    def test_a_broken_file_or_nowhere_to_write_only_loses_the_keeping(self):
        for text in ("{", '{"a": 1}', '[1, {"id": "x"}, {"id": "x", "name": "n", "model": "", "host": "h", "kind": "toaster", "port": 1}]'):
            with open(self.file, "w") as f:
                f.write(text)
            self.restart()
            self.assertEqual(server.DEVICES, {})
        for where in ("", os.path.join(self.file, "no")):
            server.DATA_DIR = where
            self.finds(self.tv)
            self.assertIn(self.tv["id"], server.DEVICES)

    def test_what_is_a_mac(self):
        for text, mac in ((MAC, MAC), ("a4-5e-60-01-02-03", MAC), ("a45e60010203", MAC), ("", None), (None, None), ("A4:5E:60:01:02", None),
                          ("00:00:00:00:00:00", None), ("ff:ff:ff:ff:ff:ff", None), ("9f39931b-0d90-a72f", None)):
            self.assertEqual(server.mac_of(text), mac, text)

    def test_a_rokus_mac_is_the_connections_it_uses(self):
        tv = FakeRoku()
        self.swap(roku, PORT=tv.port, _get=lambda host, path, *a: f'<app id="{roku.APP}"/>' if path == "/query/apps" else
                  f"<serial-number>X</serial-number><wifi-mac>{MAC}</wifi-mac><ethernet-mac>a4:5e:60:09:09:09</ethernet-mac><network-type>{self.net}</network-type>")
        for self.net, mac in (("wifi", MAC), ("ethernet", "A4:5E:60:09:09:09")):
            self.assertEqual(server.roku_device(roku.device("127.0.0.1"))["mac"], mac)


class TestWaking(Case):
    def dev(self, port, kind="chromecast", **kw):
        return {"id": "tv1", "kind": kind, "name": "TV", "model": "", "host": "127.0.0.1", "port": port, "mac": MAC, "asleep": True, **kw}

    def setUp(self):
        super().setUp()
        self.woke = []
        self.real = server.wake_on_lan
        self.swap(server, wake_on_lan=lambda mac, host: self.woke.append(mac), WAKE_FOR=0.5)

    def test_the_packet(self):
        p = server.magic_packet(MAC)
        self.assertEqual((len(p), p[:6], p[6:12], p[-6:]), (102, b"\xff" * 6, bytes.fromhex("a45e60010203"), bytes.fromhex("a45e60010203")))

    def test_it_goes_to_everyone_on_the_network_and_the_tvs_range(self):
        sent = []

        class Sock:
            def __init__(self, *a): pass
            def __enter__(self): return self
            def __exit__(self, *a): pass
            def setsockopt(self, *a): self.opt = a
            def sendto(self, data, to):
                sent.append((to, data == server.magic_packet(MAC), self.opt))
                raise OSError("no network")  # one that won't go doesn't stop the other
        self.swap(server.socket, socket=Sock)
        opt = (socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        self.real(MAC, "192.168.1.50")
        self.assertEqual(sent, [(("255.255.255.255", 9), True, opt), (("192.168.1.255", 9), True, opt)])
        del sent[:]
        self.real(MAC, "tv.local")
        self.assertEqual([to for to, *_ in sent], [("255.255.255.255", 9)])

    def test_told_until_it_answers_and_no_longer(self):
        dev = self.dev(closed_port())
        server.wake(dev)
        self.assertEqual((set(self.woke), dev["asleep"]), ({MAC}, True))
        del self.woke[:]
        tries = iter((False, True))
        self.swap(server, _open=lambda *a: next(tries), WAKE_FOR=12)
        server.wake(dev)
        self.assertEqual((len(self.woke), dev["asleep"]), (2, False))

    def test_one_thats_awake_is_left_alone(self):
        server.wake(self.dev(FakeCast().port, asleep=False))
        tv = FakeRoku()
        server.wake(self.dev(tv.port, "roku", asleep=False))
        server.wake({"id": "h1", "helper": "b1", "host": "", "port": 0})  # another house's
        self.assertEqual((self.woke, tv.calls), ([], []))

    def test_a_roku_that_answers_with_its_screen_off_is_turned_on(self):
        tv = FakeRoku()
        tv.power = "Ready"
        server.wake(self.dev(tv.port, "roku", asleep=False, mac=None))
        self.assertEqual((tv.calls, self.woke), (["/keypress/PowerOn"], []))

    def test_a_chromecast_just_up_is_given_time_to_answer(self):
        tv = FakeCast()
        tv.silent = True
        self.swap(chromecast, probe=lambda host, port, *a, real=chromecast.probe: real(host, port, 0.2))
        self.swap(server, WAKE_FOR=5)
        threading.Timer(0.6, setattr, (tv, "silent", False)).start()
        server.wake(self.dev(tv.port))
        self.assertIn("GET_STATUS", tv.got)

    def test_no_step_outlasts_the_time_it_has(self):
        server.WAKE_FOR = 0.5
        silent = socket.create_server(("127.0.0.1", 0))  # it takes a connection and says nothing, whatever it's asked
        self.addCleanup(silent.close)
        at = silent.getsockname()[1]
        for kind, port in (("chromecast", at), ("roku", at), ("airplay", at), ("chromecast", closed_port())):
            with self.subTest(kind=kind, port=port):
                began = time.time()
                server.wake(self.dev(port, kind))
                self.assertLess(time.time() - began, 0.8)  # a probe alone has 3 s, a retry waits 1 s

        given = []
        self.swap(server, _open=lambda h, p, t: given.append(t) or True)
        self.swap(roku, probe=lambda h, p, t: given.append(t) or {"standby": True}, power_on=lambda h, p, t: given.append(t))
        server.wake(self.dev(1, "roku"))
        self.assertEqual((len(given), max(given) <= 0.5), (3, True), given)


class TestInUse(Case):
    def test_a_chromecast(self):
        vol = {"level": 0.4, "muted": False, "fixed": False}
        for apps, standby, busy, app in (((BACKDROP,), False, False, None), ((), None, False, None), ((NETFLIX,), False, True, "Netflix"),
                                         ((NETFLIX,), True, False, None), (({"appId": "00000000"}, NETFLIX), False, True, "Netflix"),
                                         (({"appId": "ABCD"},), False, True, "ABCD")):
            tv = FakeCast(apps, standby)
            self.assertEqual(chromecast.probe("127.0.0.1", tv.port), {"busy": busy, "app": app, "standby": standby, "volume": vol})
            self.assertEqual(tv.got, ["GET_STATUS"])  # nothing that shows on the TV
        self.assertTrue(chromecast.probe("127.0.0.1", FakeCast(control="fixed").port)["volume"]["fixed"])
        self.assertEqual(chromecast.probe("127.0.0.1", closed_port()),
                         {"busy": False, "app": None, "standby": True, "volume": {"level": None, "muted": None, "fixed": None}})

    def test_one_that_is_there_and_wont_say_is_not_called_free(self):
        tv = FakeCast()
        tv.silent = True
        with self.assertRaises(chromecast.CastError):
            chromecast.probe("127.0.0.1", tv.port, 0.2)
        limited = FakeRoku(limited=True)
        with self.assertRaises(roku.RokuError):
            roku.probe("127.0.0.1", limited.port)

    def test_a_roku(self):
        tv = FakeRoku()
        netflix = '<app id="12" type="appl" version="5.1">Netflix</app>'
        for active, app in (("<app>Roku</app>", None), ('<app id="562859" type="home">Home</app>', None), (netflix, "Netflix"),
                            ('<app id="13535" type="appl">Plex &amp; more</app>', "Plex & more"), ('<app id="5533" type="ssvr">Clock</app>', None),
                            ('<app>Roku</app><screensaver id="5533" type="ssvr">Clock</screensaver>', None), ("", None)):
            tv.active = active
            self.assertEqual(roku.probe("127.0.0.1", tv.port), {"busy": bool(app), "app": app, "standby": False}, active)
        tv.active, tv.power = netflix, "DisplayOff"
        off = {"busy": False, "app": None, "standby": True}
        self.assertEqual(roku.probe("127.0.0.1", tv.port), off)
        self.assertEqual(roku.probe("127.0.0.1", closed_port()), off)

    def test_an_airplay_tv_only_says_whether_its_there(self):
        self.assertEqual(airplay.probe("127.0.0.1", FakeAirPlayTV().port), {"busy": False, "app": None, "standby": False})
        self.assertEqual(airplay.probe("127.0.0.1", closed_port()), {"busy": False, "app": None, "standby": True})


class TestIdleBackgroundApps(Case):
    """An app left in the background on Android TV / Google TV can still be listed with no sender
    and no media playing. probe() asks it on the same connection instead of calling the TV busy."""

    def app(self, **kw):
        return {"appId": "CAD366A1", "displayName": "Spotify", "senderConnected": False,
                "transportId": "app-1", "namespaces": [{"name": chromecast.NS_MEDIA}], **kw}

    def volume(self):
        return {"level": 0.4, "muted": False, "fixed": False}

    def test_idle_spotify_android_tv_app_is_not_busy(self):
        tv = FakeCast([self.app()])
        tv.media_reply = {"status": []}
        self.assertEqual(chromecast.probe("127.0.0.1", tv.port),
                         {"busy": False, "app": None, "standby": False, "volume": self.volume()})
        self.assertEqual(tv.got, ["GET_STATUS", "GET_STATUS"])  # receiver status, then media status
        self.assertNotIn("LAUNCH", tv.got)

    def test_idle_media_app_with_idle_player_is_not_busy(self):
        tv = FakeCast([self.app(appId=chromecast.APP, displayName="Default Media Receiver")])
        tv.media_reply = {"status": [{"playerState": "IDLE"}]}
        self.assertEqual(chromecast.probe("127.0.0.1", tv.port),
                         {"busy": False, "app": None, "standby": False, "volume": self.volume()})

    def test_active_playback_and_paused_stay_busy(self):
        for state in ("PLAYING", "BUFFERING", "PAUSED"):
            with self.subTest(state=state):
                tv = FakeCast([self.app()])
                tv.media_reply = {"status": [{"playerState": state}]}
                self.assertEqual(chromecast.probe("127.0.0.1", tv.port),
                                 {"busy": True, "app": "Spotify", "standby": False, "volume": self.volume()})

    def test_connected_sender_with_no_media_is_not_busy(self):
        tv = FakeCast([self.app(senderConnected=True)])
        tv.media_reply = {"status": []}
        self.assertEqual(chromecast.probe("127.0.0.1", tv.port),
                         {"busy": False, "app": None, "standby": False, "volume": self.volume()})
        self.assertEqual(tv.got, ["GET_STATUS", "GET_STATUS"])

    def test_connected_sender_with_playing_media_stays_busy(self):
        tv = FakeCast([self.app(senderConnected=True)])
        tv.media_reply = {"status": [{"playerState": "PLAYING"}]}
        self.assertEqual(chromecast.probe("127.0.0.1", tv.port),
                         {"busy": True, "app": "Spotify", "standby": False, "volume": self.volume()})
        self.assertEqual(tv.got, ["GET_STATUS", "GET_STATUS"])

    def test_non_media_app_is_busy_without_asking_media(self):
        for app in (self.app(namespaces=[]), self.app(namespaces=[{"name": "urn:x-cast:other"}]),
                    self.app(namespaces="bad"), self.app(transportId=""), self.app(transportId=None),
                    self.app(transportId=123), {"appId": "ABCD", "displayName": "Other"}):
            with self.subTest(app=app):
                tv = FakeCast([app])
                self.assertEqual(chromecast.probe("127.0.0.1", tv.port),
                                 {"busy": True, "app": app.get("displayName") or app.get("appId"),
                                  "standby": False, "volume": self.volume()})
                self.assertEqual(tv.got, ["GET_STATUS"])

    def test_media_status_timeout_or_error_stays_busy(self):
        tv = FakeCast([self.app()])  # media_reply None: GET_STATUS gets no answer
        began = time.time()
        self.assertEqual(chromecast.probe("127.0.0.1", tv.port, timeout=0.25),
                         {"busy": True, "app": "Spotify", "standby": False, "volume": self.volume()})
        self.assertLess(time.time() - began, 0.8)

    def test_malformed_media_status_stays_busy(self):
        for reply in ({}, {"status": "bad"}, {"status": [123]}, {"status": None},
                      {"status": [{}]}, {"status": [{"playerState": None}]}, {"status": [{"playerState": 123}]}):
            with self.subTest(reply=reply):
                tv = FakeCast([self.app()])
                tv.media_reply = reply
                self.assertEqual(chromecast.probe("127.0.0.1", tv.port),
                                 {"busy": True, "app": "Spotify", "standby": False, "volume": self.volume()})

    def test_malformed_media_json_stays_busy(self):
        for raw in ([], None):
            with self.subTest(raw=raw):
                tv = FakeCast([self.app()])
                tv.media_raw = raw
                self.assertEqual(chromecast.probe("127.0.0.1", tv.port),
                                 {"busy": True, "app": "Spotify", "standby": False, "volume": self.volume()})

    def test_malformed_receiver_status_still_raises(self):
        for apps in (["external"], "external", ["not a dict"], [{"appId": "ABCD"}, "bad"]):
            with self.subTest(apps=apps):
                tv = FakeCast(apps)
                with self.assertRaises(chromecast.CastError):
                    chromecast.probe("127.0.0.1", tv.port)

    def test_malformed_receiver_json_still_raises(self):
        for raw in ([], None):
            with self.subTest(raw=raw):
                tv = FakeCast()
                tv.receiver_raw = raw
                with self.assertRaises(chromecast.CastError):
                    chromecast.probe("127.0.0.1", tv.port)

    def test_a_broadcast_media_reply_is_read(self):
        for reply, busy in (({"status": []}, False), ({"status": [{"playerState": "PLAYING"}]}, True)):
            with self.subTest(busy=busy):
                tv = FakeCast([self.app()])
                tv.media_dst = "*"
                tv.media_reply = reply
                self.assertEqual(chromecast.probe("127.0.0.1", tv.port)["busy"], busy)

    def test_unrelated_media_replies_are_ignored(self):
        app = self.app(transportId="app-1")
        noise = {
            "source": ("app-old", chromecast.SENDER, chromecast.NS_MEDIA, {"type": "MEDIA_STATUS", "requestId": 2, "status": []}),
            "destination": ("app-1", "someone-else", chromecast.NS_MEDIA, {"type": "MEDIA_STATUS", "requestId": 2, "status": []}),
            "namespace": ("app-1", chromecast.SENDER, chromecast.NS_CONN, {"type": "MEDIA_STATUS", "requestId": 2, "status": []}),
            "requestId": ("app-1", chromecast.SENDER, chromecast.NS_MEDIA, {"type": "MEDIA_STATUS", "requestId": 99, "status": []}),
        }
        for where, msg in noise.items():
            with self.subTest(ignored=where):
                tv = FakeCast([app])
                tv.media_noise = [msg]
                tv.media_reply = {"status": [{"playerState": "PLAYING"}]}
                self.assertEqual(chromecast.probe("127.0.0.1", tv.port),
                                 {"busy": True, "app": "Spotify", "standby": False, "volume": self.volume()})

    def test_delayed_empty_status_from_previous_app_does_not_clear_next_app(self):
        idle = self.app(appId="CAD366A1", displayName="Spotify", transportId="app-1")
        playing = self.app(appId=chromecast.APP, displayName="Default Media Receiver", transportId="app-2")
        tv = FakeCast([idle, playing])
        tv.media_noise = [("app-1", chromecast.SENDER, chromecast.NS_MEDIA,
                           {"type": "MEDIA_STATUS", "requestId": 2, "status": []})]
        tv.media_reply = lambda transport, msg: {"status": [{"playerState": "PLAYING" if transport == "app-2" else "IDLE"}]}
        self.assertEqual(chromecast.probe("127.0.0.1", tv.port),
                         {"busy": True, "app": "Default Media Receiver", "standby": False, "volume": self.volume()})

    def test_multiple_apps_check_each_until_one_is_busy(self):
        idle = self.app(appId="CAD366A1", displayName="Spotify", transportId="app-1")
        playing = self.app(appId=chromecast.APP, displayName="Default Media Receiver", transportId="app-2")
        tv = FakeCast([idle, playing])
        # first app is idle, second is playing: busy with the second
        tv.media_reply = lambda transport, msg: {"status": [{"playerState": "PLAYING"}]} if transport == "app-2" else {"status": []}
        self.assertEqual(chromecast.probe("127.0.0.1", tv.port),
                         {"busy": True, "app": "Default Media Receiver", "standby": False, "volume": self.volume()})
        # two idle apps are both not busy
        tv = FakeCast([idle, self.app(appId="CC1AD845", displayName="Default Media Receiver", transportId="app-2")])
        tv.media_reply = {"status": [{"playerState": "IDLE"}]}
        self.assertEqual(chromecast.probe("127.0.0.1", tv.port),
                         {"busy": False, "app": None, "standby": False, "volume": self.volume()})
        # standby stays not busy without asking media
        tv = FakeCast([idle], standby=True)
        self.assertEqual(chromecast.probe("127.0.0.1", tv.port),
                         {"busy": False, "app": None, "standby": True, "volume": self.volume()})
        self.assertEqual(tv.got, ["GET_STATUS"])


class TestMediaCheckDeadline(Case):
    def test_probe_closes_raw_when_expired_before_tls(self):
        closed, tls_calls = [], []

        class Raw:
            def __enter__(self): return self
            def __exit__(self, *a): self.close()
            def close(self): closed.append(True)
            def settimeout(self, t): pass

        class FakeSocket:
            create_connection = staticmethod(lambda *a, **k: Raw())
        self.swap(chromecast, socket=FakeSocket)
        self.swap(chromecast, _tls=lambda raw: tls_calls.append(raw) or raw)
        with self.assertRaises(chromecast.CastError):
            chromecast.probe("127.0.0.1", 1, timeout=-1)
        self.assertEqual((closed, tls_calls), ([True], []))

    def test_probe_expired_after_tls_sends_nothing_and_raises(self):
        tv = FakeCast()

        def slow_tls(raw):
            time.sleep(0.08)
            return raw
        self.swap(chromecast, _tls=slow_tls)
        with self.assertRaises(chromecast.CastError):
            chromecast.probe("127.0.0.1", tv.port, timeout=0.05)
        time.sleep(0.05)
        self.assertEqual(tv.got, [])

    def test_expired_probe_sends_nothing_to_the_app(self):
        sent = []

        class Sock:
            def settimeout(self, t): pass
            def sendall(self, b): sent.append(b)
        self.assertTrue(chromecast._media_busy(Sock(), None, "app-1", time.time() - 0.1))
        self.assertEqual(sent, [])

    def test_trickled_reply_respects_the_absolute_deadline(self):
        self.swap(chromecast, MEDIA_CHECK=0.2)
        data = chromecast.encode("app-1", chromecast.SENDER, chromecast.NS_MEDIA,
                                 {"type": "MEDIA_STATUS", "requestId": 2, "status": [{"playerState": "PLAYING"}]})

        class Trickle:
            def __init__(self, data):
                self.data = data

            def read1(self, n):
                time.sleep(0.02)
                out, self.data = self.data[:1], self.data[1:]
                return out

            def read(self, n):
                out = b""
                while len(out) < n and self.data:
                    time.sleep(0.02)
                    out += self.data[:1]
                    self.data = self.data[1:]
                return out

        class Sock:
            def settimeout(self, t): pass
            def sendall(self, b): pass
        began = time.time()
        self.assertTrue(chromecast._media_busy(Sock(), Trickle(data), "app-1", time.time() + 5))
        self.assertLess(time.time() - began, 0.7)


class TestPlaying(Case):
    """Over HTTP, as the indexer asks, on a Chromecast."""

    def setUp(self):
        super().setUp()
        self.conv = FakeConverter()
        self.swap(server, AUTH="none", LOOKED=[time.time()], base_for=lambda dev: self.conv.base)
        self.tv = self.add(FakeCast())
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)
        threading.Thread(target=self.srv.serve_forever, args=(0.05,), daemon=True).start()

    def add(self, tv, kind="chromecast", id="tv1"):
        server.DEVICES[id] = {"id": id, "kind": kind, "name": "TV", "model": "", "host": "127.0.0.1", "port": tv.port, "mac": None, "asleep": False,
                              **({"features": tv.features} if kind == "airplay" else {})}
        return tv

    def ask(self, path, body=None):
        req = urllib.request.Request(f"http://127.0.0.1:{self.srv.server_address[1]}/cast/{path}", data=None if body is None else json.dumps(body).encode())
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                return r.status, json.load(r)
        except urllib.error.HTTPError as e:
            return e.code, json.load(e)

    def play(self, more="", *names, live=False):
        return self.ask("play?device=tv1" + more, {"items": [{"src": f"https://tv.example/idx/play/{'live' if live else 'movie'}/{n}?p=x", "title": n,
                                                              "live": live, "ref": {"id": n}} for n in names or ("one",)]})

    def told(self, state, **kw):
        """The TV says so, and the server's watcher looks."""
        c = server.CASTS["tv1"]
        c.tick()  # it has seen it playing
        self.tv.media(state, **kw)
        time.sleep(0.1)
        c.tick()

    def end(self):
        e = self.ask("status?device=tv1")[1]["last_end"]
        return e and (e["reason"], e["source"], e["game_id"], (e["ref"] or {}).get("id"))

    def test_a_free_tv_is_played_to_and_says_whose_cast_it_is(self):
        code, st = self.play("&if_idle=1&wake=1&source=auto&game_id=g1")
        self.assertEqual((code, st["state"]), (200, "playing"))
        st = self.ask("status?device=tv1&probe=1")[1]
        self.assertEqual((st["source"], st["game_id"], st["last_end"], st["busy"], st["busy_reason"], st["busy_app"], st["standby"], st["volume"]),
                         ("auto", "g1", None, True, "slayarr_casting", None, False, {"level": 0.4, "muted": False, "fixed": False}))
        row = self.ask("devices")[1]["devices"][0]
        self.assertEqual({k: row[k] for k in ("mac", "asleep", "source", "game_id", "last_end")},
                         {"mac": None, "asleep": False, "source": "auto", "game_id": "g1", "last_end": None})

    def test_another_app_is_not_interrupted(self):
        self.tv.apps = [NETFLIX]
        self.assertEqual(self.play("&if_idle=1&wake=1&source=auto"), (409, {"busy": True, "reason": "external_app", "app": "Netflix"}))
        st = self.ask("status?device=tv1&probe=1")[1]
        self.assertEqual((st["state"], st["busy"], st["busy_reason"], st["busy_app"]), ("idle", True, "external_app", "Netflix"))
        self.assertNotIn("LAUNCH", self.tv.got)
        self.assertEqual((server.CASTS, self.conv.calls), ({}, []))
        self.assertEqual(self.play()[0], 200)  # a person's cast goes on as it always did

    def test_a_busy_probe_it_cant_read_is_not_called_free(self):
        for apps in (["external"], "external"):
            with self.subTest(apps=apps):
                self.tv.apps = apps
                with self.assertRaises(chromecast.CastError):
                    chromecast.probe("127.0.0.1", self.tv.port)
        self.tv.apps = ["external"]
        code, r = self.play("&if_idle=1&source=auto")
        self.assertEqual(code, 409)
        self.assertIn("error", r)
        self.assertNotIn("LAUNCH", self.tv.got)
        self.assertNotIn("LOAD", self.tv.got)
        self.assertEqual(server.CASTS, {})

    def test_a_tv_that_wont_say_is_an_error_and_not_busy(self):
        self.tv.silent = True
        self.swap(server.chromecast, probe=lambda host, port, *a, real=chromecast.probe: real(host, port, 0.2))
        code, r = self.play("&if_idle=1")
        self.assertEqual((code, sorted(r)), (409, ["error"]))

    def test_an_automatic_cast_replaces_only_an_automatic_one(self):
        self.play("&source=auto&game_id=g1")
        busy = (409, {"busy": True, "reason": "slayarr_casting", "title": "one"})
        self.assertEqual(self.play("&if_idle=1&source=auto&game_id=g2", "two"), busy)
        code, st = self.play("&if_idle=1&replace_autocast=1&source=auto&game_id=g2", "two")
        self.assertEqual((code, st["title"], server.CASTS["tv1"].game_id), (200, "two", "g2"))
        self.assertIsNone(self.end())  # the first's end went as the second started
        self.play("", "mine")
        self.assertEqual(self.play("&if_idle=1&replace_autocast=1&source=auto", "three"), (409, dict(busy[1], title="mine")))

    def test_only_the_cast_it_names_is_replaced(self):
        again = "&if_idle=1&replace_autocast=1&source=auto"
        cast = lambda: (server.CASTS["tv1"].cast_id, server.CASTS["tv1"].items[0]["title"])  # noqa: E731
        shown = lambda: (self.ask("status?device=tv1")[1]["cast_id"], self.ask("devices")[1]["devices"][0]["cast_id"])  # noqa: E731
        self.assertEqual(shown(), (None, None))
        self.play("&source=auto&cast_id=c_1-A", "one")
        self.assertEqual(shown(), ("c_1-A", "c_1-A"))
        busy = (409, {"busy": True, "reason": "slayarr_casting", "title": "one"})
        for other in ("c_2", "c_1-a", "not%20an%20id"):
            self.assertEqual(self.play(f"{again}&cast_id=c_3&replace_cast_id={other}", "two"), busy)
        self.assertEqual((cast(), self.tv.got.count("LOAD")), (("c_1-A", "one"), 1))
        self.assertEqual(self.play(f"{again}&cast_id=c_2&replace_cast_id=c_1-A", "two")[0], 200)
        self.assertEqual(cast(), ("c_2", "two"))
        self.assertEqual(self.play(f"{again}", "three")[0], 200)  # none named: any automatic one
        self.assertEqual(cast(), (None, "three"))
        self.assertEqual(self.play(f"{again}&cast_id=c_4&replace_cast_id=c_9", "four")[0], 200)  # one with no id to compare
        self.assertEqual(cast(), ("c_4", "four"))
        self.play("&cast_id=c_4", "mine")  # a person's, whatever it's called
        self.assertEqual(self.play(f"{again}&replace_cast_id=c_4"), (409, dict(busy[1], title="mine")))
        for bad in ("a" * 33, "a%20b", "a/b", "%0A", "a%0A"):
            self.play(f"&cast_id={bad}")
            self.assertIsNone(server.CASTS["tv1"].cast_id, bad)

    def test_someone_who_casts_while_the_tv_is_asked_keeps_it(self):
        def probe(*a, real=chromecast.probe):
            server.CASTS["tv1"] = server.Cast(server.DEVICES["tv1"], [{"title": "mine"}])
            return real(*a)
        self.swap(chromecast, probe=probe)
        self.assertEqual(self.play("&if_idle=1&source=auto"), (409, {"busy": True, "reason": "slayarr_casting", "title": "mine"}))

    def mine(self, *a):
        """Someone casts to it."""
        server.CASTS["tv1"] = server.Cast(server.DEVICES["tv1"], [{"title": "mine"}])

    def test_someone_who_casts_while_the_mute_is_checked_keeps_it(self):
        mine = (409, {"busy": True, "reason": "slayarr_casting", "title": "mine"})
        self.play("&source=auto&cast_id=c_1", "one")
        self.swap(chromecast, probe=lambda *a, real=chromecast.probe: self.mine() or real(*a))
        self.assertEqual(self.play("&if_idle=1&replace_autocast=1&replace_cast_id=c_1&source=auto&cast_id=c_2&muted=1", "two"), mine)
        self.assertEqual((server.CASTS["tv1"].items, self.tv.got.count("LOAD"), "SET_VOLUME" in self.tv.got), ([{"title": "mine"}], 1, False))
        self.assertIsNone(self.end())  # nothing was replaced
        server.CASTS.clear()
        server.SESSIONS.clear()
        self.tv.apps = [BACKDROP]
        self.swap(server, in_use=lambda *a: None)  # so the only one asked is the mute's
        self.assertEqual(self.play("&if_idle=1&source=auto&muted=1"), mine)

    def test_an_app_opened_while_the_mute_is_checked_is_not_interrupted(self):
        asked = []

        def probe(*a, real=chromecast.probe):
            asked.append(1)
            if len(asked) == 2:  # the first is whether it's in use, the second the mute's
                self.tv.apps = [NETFLIX]
            return real(*a)
        self.swap(chromecast, probe=probe)
        self.assertEqual(self.play("&if_idle=1&source=auto&muted=1"), (409, {"busy": True, "reason": "external_app", "app": "Netflix"}))
        self.assertEqual((set(self.tv.got), server.CASTS), ({"GET_STATUS"}, {}))

    def test_another_automatic_cast_that_got_there_first_isnt_the_one_named(self):
        other = server.Cast(server.DEVICES["tv1"], [{"title": "other"}], source="auto", cast_id="c_9")
        self.swap(server, in_use=lambda *a: server.CASTS.update(tv1=other))  # right after the last thing asked
        self.assertEqual(self.play("&if_idle=1&replace_autocast=1&replace_cast_id=c_1&source=auto&cast_id=c_2"),
                         (409, {"busy": True, "reason": "slayarr_casting", "title": "other"}))
        self.assertEqual((server.CASTS["tv1"], self.tv.got), (other, []))

    def test_only_one_of_many_at_once_gets_it(self):
        ready, got = threading.Barrier(6), []
        self.swap(server, in_use=lambda *a: ready.wait(5) and None)  # all have been told it's free
        ts = [threading.Thread(target=lambda n=n: got.append(self.play(f"&if_idle=1&source=auto&cast_id=c_{n}", str(n)))) for n in range(6)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        self.assertEqual(sorted(code for code, _ in got), [200] + [409] * 5)
        won = next(st["title"] for code, st in got if code == 200)
        self.assertEqual((server.CASTS["tv1"].cast_id, self.tv.got.count("LOAD")), (f"c_{won}", 1))

    def test_one_that_lost_the_tv_while_it_was_made_ready_doesnt_start(self):
        self.swap(server, ask=lambda *a, real=server.ask: self.mine() or real(*a))  # while the converter works
        air, tv = FakeAirPlayTV(), FakeRoku()
        self.swap(roku, PORT=tv.port)
        for kind, fake, live in (("chromecast", self.tv, False), ("chromecast", self.tv, True), ("airplay", air, False), ("roku", tv, False)):
            with self.subTest(kind=kind, live=live):
                server.CASTS.clear()
                server.SESSIONS.clear()
                self.add(fake, kind)
                code, st = self.play("&source=auto", live=live)
                self.assertEqual((code, st["state"], server.CASTS["tv1"].items), (200, "error", [{"title": "mine"}]))
                self.assertIsNone(self.end())
        self.assertEqual((self.tv.got, air.playing, tv.calls), ([], None, []))

    def test_a_url_being_put_on_counts_before_the_tv_says_so(self):
        got = []

        class Slow:  # a TV in another house: its state is the last its helper told
            status = staticmethod(lambda: {"state": "idle"})
            play = staticmethod(lambda *a: got.append(self.play("&if_idle=1&source=auto")) or {"state": "playing"})
        server.SESSIONS["tv1"] = Slow()
        self.ask("play?device=tv1&url=http://x/a.mp4&title=Mine")
        self.assertEqual((got, server.STARTING), ([(409, {"busy": True, "reason": "slayarr_casting", "title": "Mine"})], {}))

    def test_two_urls_being_put_on_at_once_each_count_until_theirs_is_done(self):
        class Slow:  # its state is the last its helper told
            status = staticmethod(lambda: {"state": "idle"})

            def play(self, url, *a):
                n = url[-1]
                entered[n].set()
                go[n].wait(5)
                return {"state": "playing"}
        for first, other in (("1", "2"), ("2", "1")):  # whichever is done first
            with self.subTest(first=first):
                entered, go = ({n: threading.Event() for n in "12"} for _ in range(2))
                server.SESSIONS["tv1"] = Slow()
                ts = {}
                for n in "12":
                    ts[n] = threading.Thread(target=self.ask, args=(f"play?device=tv1&url=http://x/{n}&title=url{n}",))
                    ts[n].start()
                    self.assertTrue(entered[n].wait(5))
                go[first].set()
                ts[first].join()
                self.assertEqual(self.play("&if_idle=1&source=auto"), (409, {"busy": True, "reason": "slayarr_casting", "title": f"url{other}"}))
                go[other].set()
                ts[other].join()
                self.assertEqual((server.STARTING, server.casting(server.DEVICES["tv1"])), ({}, None))

    def test_a_bad_start_time_changes_nothing(self):
        def bad(t):
            return self.ask("play?device=tv1", {"items": [{"src": "https://tv.example/idx/play/movie/two"}], "t": t})
        self.assertEqual((bad("bad")[0], server.CASTS), (400, {}))  # and a free TV isn't left taken
        self.play("&source=auto&cast_id=c_1", "one")
        c, asked = server.CASTS["tv1"], list(self.conv.calls)
        for t in ("bad", [1], {"a": 1}, float("inf"), 10 ** 400):
            self.assertEqual(bad(t), (400, {"error": "t must be a number"}))
        self.assertIs(server.CASTS["tv1"], c)
        self.assertEqual((c.status()["state"], self.end(), self.conv.calls, self.tv.got.count("LOAD")), ("playing", None, asked, 1))
        self.assertEqual(bad("12.5")[0], 200)  # a number all the same

    def test_one_that_breaks_while_starting_gives_up_only_its_own_place(self):
        def breaks(*a):
            raise RuntimeError("no idea")
        self.swap(server.Cast, _start=breaks)
        code, st = self.play("&source=auto&game_id=g1")
        self.assertEqual((code, st, server.CASTS, self.end()), (200, {"state": "error", "error": "no idea"}, {}, ("error", "auto", "g1", "one")))
        server.LAST_END.clear()
        server.Cast._start = lambda *a: self.mine() or breaks()  # someone else has it by then
        self.assertEqual(self.play("&source=auto")[1]["state"], "error")
        self.assertEqual((server.CASTS["tv1"].items, self.end()), ([{"title": "mine"}], None))

    def test_one_whose_channel_stopped_is_replaced_unless_the_tv_has_moved_on(self):
        self.play("&source=auto&game_id=g1", live=True)
        server.CASTS["tv1"].gave = time.time()  # its player is still up on the TV
        self.assertEqual(self.play("&if_idle=1&replace_autocast=1&source=auto&game_id=g2", live=True)[0], 200)
        server.CASTS["tv1"].gave = time.time()
        self.tv.apps = [NETFLIX]
        self.assertEqual(self.play("&if_idle=1&replace_autocast=1&source=auto&game_id=g3")[1]["reason"], "external_app")

    def test_a_url_a_page_plays_itself_counts_too(self):
        self.play("&source=auto&game_id=g1")
        self.assertEqual(self.ask("play?device=tv1&url=http://x/a.mp4&title=Mine")[0], 200)
        self.assertEqual(self.end(), ("replaced", "auto", "g1", "one"))
        for more in ("", "&replace_autocast=1"):
            self.assertEqual(self.play("&if_idle=1&source=auto" + more), (409, {"busy": True, "reason": "slayarr_casting", "title": "Mine"}))

    def test_a_tv_that_wakes_into_an_app_is_not_interrupted(self):
        port, up = closed_port(), []
        server.DEVICES["tv1"].update(port=port, mac=MAC, asleep=True)
        self.swap(server, wake_on_lan=lambda *a: up or up.append(FakeCast((NETFLIX,), port=port)))
        netflix = (409, {"busy": True, "reason": "external_app", "app": "Netflix"})
        self.assertEqual(self.play("&if_idle=1&wake=1&source=auto"), netflix)
        self.assertEqual((set(up[0].got), self.conv.calls, server.CASTS), ({"GET_STATUS"}, [], {}))

        tv = self.add(FakeRoku(), "roku")  # one that takes a moment to come on
        tv.power, tv.active = "Ready", '<app id="12">Netflix</app>'
        self.swap(roku, power_on=lambda *a: threading.Timer(0.3, setattr, (tv, "power", "PowerOn")).start())
        self.assertEqual(self.play("&if_idle=1&wake=1&source=auto"), netflix)
        self.assertEqual((tv.calls, self.conv.calls), ([], []))

    def test_a_cast_on_the_tvs_other_line_counts(self):
        air = self.add(FakeAirPlayTV(), "airplay", "tv2")
        self.play("&source=auto", "mine")
        on_air = lambda more: self.ask("play?device=tv2&source=auto&if_idle=1" + more, {"items": [{"src": "https://tv.example/idx/play/movie/x"}]})  # noqa: E731
        for more in ("", "&replace_autocast=1", "&wake=1"):  # replacing is only for the line that's asked for
            self.assertEqual(on_air(more), (409, {"busy": True, "reason": "slayarr_casting", "title": "mine"}))
        self.assertIsNone(air.playing)
        self.assertEqual(self.play("&source=auto&if_idle=1&replace_autocast=1", "next")[0], 200)
        server.DEVICES["tv2"]["asleep"] = True  # not found by the last look: its address may be another TV's
        self.assertIsNone(server.casting(server.DEVICES["tv2"]))
        for d in ("tv1", "tv2"):
            server.DEVICES[d]["mac"] = MAC
        self.assertEqual(server.casting(server.DEVICES["tv2"])["title"], "next")
        away = {"id": "h1", "helper": "b1", "host": "", "port": 0, "name": "", "kind": "airplay"}
        self.assertFalse(server.same_tv(away, dict(away, id="h2")))

    def test_someone_who_casts_while_the_tv_wakes_keeps_it(self):
        self.swap(server, wake=lambda dev: server.CASTS.update(tv1=server.Cast(dev, [{"title": "mine"}])))
        self.assertEqual(self.play("&if_idle=1&wake=1&source=auto"), (409, {"busy": True, "reason": "slayarr_casting", "title": "mine"}))

    def test_muted_before_anything_starts(self):
        self.assertEqual(self.play("&muted=1")[0], 200)
        self.assertLess(self.tv.got.index("SET_VOLUME"), self.tv.got.index("LAUNCH"))
        self.assertEqual((self.tv.volume["muted"], self.tv.volume["level"]), (True, 0.0))
        del self.tv.got[:]
        self.play()
        self.assertNotIn("SET_VOLUME", self.tv.got)

    def test_a_tv_that_doesnt_say_its_muted_is_not_played_to(self):
        for self.tv.mute in ("refused", "ignored"):
            code, st = self.play("&muted=1")
            self.assertEqual((code, st["state"], "muted" in st["error"]), (200, "error", True), st)
            self.assertEqual(set(self.tv.got), {"GET_STATUS", "SET_VOLUME"})
        self.play()  # nor when its player is up already
        self.assertEqual(self.play("&muted=1", "two")[1]["state"], "error")
        self.assertEqual(self.tv.got.count("LOAD"), 1)

    def test_a_volume_is_set_best_effort_before_anything_starts(self):
        for more, level, muted in (("&volume=35", 0.35, False), ("&volume=0", 0.0, True)):
            with self.subTest(volume=more):
                del self.tv.got[:]
                server.SESSIONS.clear()
                server.CASTS.clear()
                self.tv.apps = [BACKDROP]
                self.tv.volume = {"level": 0.4, "muted": False, "controlType": "master"}
                code, st = self.play(more)
                self.assertEqual((code, st["state"]), (200, "playing"))
                self.assertLess(self.tv.got.index("SET_VOLUME"), self.tv.got.index("LAUNCH"))
                self.assertEqual((self.tv.volume["level"], self.tv.volume["muted"]), (level, muted))
        # A fixed-volume TV plays anyway, with no SET_VOLUME sent and nothing raised.
        del self.tv.got[:]
        server.SESSIONS.clear()
        server.CASTS.clear()
        self.tv.apps = [BACKDROP]
        self.tv.volume = {"level": 0.4, "muted": False, "controlType": "fixed"}
        code, st = self.play("&volume=50")
        self.assertEqual((code, st["state"]), (200, "playing"))
        self.assertNotIn("SET_VOLUME", self.tv.got)
        self.assertIn("LOAD", self.tv.got)
        # A malformed volume in the TV's answer never stops the play.
        del self.tv.got[:]
        server.SESSIONS.clear()
        server.CASTS.clear()
        self.tv.apps = [BACKDROP]
        self.tv.volume = "loud"
        self.assertEqual(chromecast.in_use({"volume": "loud"})["volume"], {"level": None, "muted": None, "fixed": None})
        code, st = self.play("&volume=50")
        self.assertEqual((code, st["state"]), (200, "playing"))
        self.assertIn("LOAD", self.tv.got)

    def test_a_bad_volume_is_refused_without_touching_the_cast(self):
        self.play("&source=auto&cast_id=c_1", "one")
        c, asked = server.CASTS["tv1"], list(self.conv.calls)
        for bad in ("150", "-1", "abc", "1.5", "", "%20"):
            with self.subTest(volume=bad):
                self.assertEqual(self.play(f"&volume={bad}"), (400, {"error": "volume must be 0-100"}))
        self.assertIs(server.CASTS["tv1"], c)
        self.assertEqual((c.status()["state"], self.end(), self.conv.calls, self.tv.got.count("LOAD")), ("playing", None, asked, 1))
        self.assertEqual(self.play("&volume=100")[0], 200)  # the edge is valid

    def test_a_tv_that_cant_be_muted_is_not_played_to(self):
        self.tv.volume["controlType"] = "fixed"
        self.assertEqual(self.play("&muted=1"), (409, {"error": "fixed volume"}))
        st = chromecast.Session("127.0.0.1", self.tv.port).play("http://x/a.mp4", muted=True)  # and by itself
        self.assertEqual((st["state"], "fixed volume" in st["error"]), ("error", True))
        self.assertEqual(set(self.tv.got), {"GET_STATUS"})
        air = self.add(FakeAirPlayTV(), "airplay")
        self.assertEqual(self.play("&muted=1")[0], 409)
        self.assertIsNone(air.playing)

    def test_how_it_ended(self):
        self.play("&source=auto&game_id=g1")
        self.ask("control?device=tv1&op=stop")
        self.assertEqual(self.end(), ("user_stopped", "auto", "g1", "one"))
        self.assertAlmostEqual(server.LAST_END["tv1"]["at"], time.time(), delta=5)
        self.play("&source=auto&game_id=g2")
        self.assertIsNone(self.end())  # a new one started: the last one's end is over
        self.told("IDLE", idleReason="CANCELLED")  # stopped at the TV
        self.assertEqual(self.end(), ("user_stopped", "auto", "g2", "one"))
        self.play()
        self.told("IDLE", idleReason="FINISHED")
        self.assertEqual(self.end(), ("ended", "manual", None, "one"))
        import urllib.parse
        loads = []
        real_play = chromecast.Session.play

        def spy(session, url, *a, **kw):
            loads.append(url)
            return real_play(session, url, *a, **kw)
        self.swap(chromecast.Session, play=spy)
        code, st = self.ask("play?device=tv1", {"t": 30, "items": [
            {"src": "https://tv.example/idx/play/movie/one?p=x", "title": "one", "live": False, "ref": {"id": "one"}}]})
        self.assertEqual((code, st.get("state")), (200, "playing"))
        c = server.CASTS["tv1"]
        loads.clear()
        self.tv.media("PLAYING", currentTime=40)  # 40 s into the stream: 1:10 of the movie
        time.sleep(0.1)
        c.tick()
        saved = c.seen["time"] + c.offset
        self.assertGreater(saved, 60.0)
        loads_before, tvs_before = len(loads), self.tv.got.count("LOAD")
        self.tv.media("IDLE", idleReason="ERROR")
        time.sleep(0.1)
        c.tick()  # first error mid-playback: one new MP4 load of the same item at the saved spot
        self.assertEqual((len(loads), self.tv.got.count("LOAD")), (loads_before + 1, tvs_before + 1))
        q = urllib.parse.parse_qs(urllib.parse.urlsplit(loads[0]).query)
        self.assertTrue(q["src"][0].endswith("/idx/play/movie/one?p=x"))
        self.assertAlmostEqual(float(q["t"][0]), saved, delta=1.0)
        self.assertIsNone(self.end())  # not ended: the same item is playing again
        self.assertTrue(c.retried)
        self.told("IDLE", idleReason="ERROR")  # the retry errors too: no second retry
        self.assertEqual(self.end(), ("error", "manual", None, "one"))
        self.play("&source=auto&game_id=g3", live=True)
        self.told("IDLE", idleReason="FINISHED")  # a channel doesn't finish: it broke
        self.assertEqual(self.end(), ("error", "auto", "g3", "one"))
        self.play()
        server.CASTS["tv1"].asleep = time.time() - server.ASLEEP_FOR - 1
        server.CASTS["tv1"].tick()
        self.assertEqual(self.end(), ("asleep", "manual", None, "one"))

    def test_stopped_at_the_tv_while_paused(self):
        def quit_app():
            self.tv.apps = [BACKDROP]
            self.tv.status()
        ways = {"cancelled": lambda: self.tv.media("IDLE", idleReason="CANCELLED"), "interrupted": lambda: self.tv.media("IDLE", idleReason="INTERRUPTED"),
                "close": lambda: self.tv.close(), "the app gone": quit_app}
        for source in ("auto", "manual"):
            for how, stop in ways.items():
                with self.subTest(source=source, how=how):
                    self.play(f"&source={source}&game_id=g1", live=True)
                    self.told("PAUSED")
                    stop()
                    time.sleep(0.1)
                    c = server.CASTS["tv1"]
                    c.tick()
                    if source == "auto":
                        self.assertEqual((self.end(), server.CASTS), (("user_stopped", "auto", "g1", "one"), {}))
                    else:  # a person's waits for Play, as it did: a TV left paused quits with the same words
                        self.assertTrue(c.asleep)
                        self.assertIsNone(self.end())

    def test_stopped_at_the_tv_when_the_provider_has_gone_too(self):
        for last in ("PAUSED", "PLAYING"):
            for how in ("CANCELLED", "INTERRUPTED", "CLOSE"):
                with self.subTest(last=last, how=how):
                    self.conv.over = ""
                    self.play("&source=auto&game_id=g1", live=True)
                    self.told(last)
                    self.conv.over = "provider"
                    self.tv.close() if how == "CLOSE" else self.tv.media("IDLE", idleReason=how)
                    time.sleep(0.1)
                    server.CASTS["tv1"].tick()
                    self.assertEqual((self.end(), server.CASTS), (("user_stopped", "auto", "g1", "one"), {}))
        self.conv.over = ""
        self.play("&source=auto&game_id=g1", live=True)
        server.CASTS["tv1"].tick()
        self.conv.over = "provider"
        self.told("IDLE", idleReason="FINISHED")  # nobody stopped it: it waits for Play, as before
        self.assertTrue(server.CASTS["tv1"].gave)
        self.assertIsNone(self.end())

    def test_one_that_never_started(self):
        self.play("&source=auto&game_id=g1", live=True)
        server.CASTS["tv1"].gave = time.time() - server.GAVE_FOR - 1
        server.CASTS["tv1"].tick()
        self.assertEqual(self.end(), ("error", "auto", "g1", "one"))
        code, st = self.play("&source=auto&game_id=g2", "broken", live=True)
        self.assertEqual((code, st["state"], server.CASTS), (200, "error", {}))
        self.assertEqual(self.end(), ("error", "auto", "g2", "broken"))

    def test_one_that_was_replaced_says_nothing_of_the_new_ones_end(self):
        self.play("&source=auto&game_id=g1")
        old = server.CASTS["tv1"]
        self.play()
        old.end(reason="user_stopped")  # its watcher was a moment late
        self.assertEqual((self.end(), server.CASTS["tv1"].source, self.tv.apps[0]["appId"]), (None, "manual", chromecast.APP))

    def test_a_mac_given_by_hand(self):
        self.assertEqual(self.ask("device_mac?device=tv1", {"mac": MAC.lower()}), (200, {"id": "tv1", "mac": MAC}))
        self.finds(dict(server.DEVICES["tv1"], mac="A4:5E:60:09:09:09"))
        self.assertEqual(server.DEVICES["tv1"]["mac"], MAC)  # over what a look finds
        for body in ({"mac": "nope"}, {}, {"mac": None}):
            self.assertEqual(self.ask("device_mac?device=tv1", body)[0], 400)
        self.assertEqual(self.ask("device_mac?device=nosuch", {"mac": MAC})[0], 404)
        self.assertEqual(self.ask("device_mac?device=tv1", {"mac": ""}), (200, {"id": "tv1", "mac": None}))
        self.finds(dict(server.DEVICES["tv1"], mac="A4:5E:60:09:09:09"))
        self.assertEqual(server.DEVICES["tv1"]["mac"], "A4:5E:60:09:09:09")


class TestTickerCast(Case):
    """The scoreboard's live HLS (/remux/ticker/<rule>/<token>/index.m3u8): the TV plays it straight
    from us, with no converter session and no provider connection."""

    SRC = "https://tv.example/remux/ticker/r_abcd1234/tok_ABC-12/index.m3u8"

    def setUp(self):
        super().setUp()
        self.conv = FakeConverter()
        self.swap(server, AUTH="none", LOOKED=[time.time()], base_for=lambda dev: self.conv.base)
        self.swap(airplay, POLL=0.05)
        self.tv = self.add(FakeCast())
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)
        threading.Thread(target=self.srv.serve_forever, args=(0.05,), daemon=True).start()

    def add(self, tv, kind="chromecast", id="tv1"):
        server.DEVICES[id] = {"id": id, "kind": kind, "name": "TV", "model": "", "host": "127.0.0.1", "port": tv.port, "mac": None, "asleep": False,
                              **({"features": tv.features} if kind == "airplay" else {})}
        return tv

    def ask(self, path, body=None):
        req = urllib.request.Request(f"http://127.0.0.1:{self.srv.server_address[1]}/cast/{path}", data=None if body is None else json.dumps(body).encode())
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                return r.status, json.load(r)
        except urllib.error.HTTPError as e:
            return e.code, json.load(e)

    def play_on(self, dev_id="tv1", more="", src=None, title="Scoreboard", **extra):
        item = {"src": src or self.SRC, "title": title, "live": True, "ref": {"id": "scoreboard"}, **extra}
        return self.ask(f"play?device={dev_id}" + more, {"items": [item]})

    def test_only_safe_ticker_paths_are_taken(self):
        for src in ("https://tv.example/remux/ticker/r_1/abc/index.m3u8",
                    "http://tv.example/remux/ticker/r_abcd1234/tok_ABC-12/index.m3u8"):
            self.assertEqual(server.cast_items({"items": [{"src": src}]})[0]["src"], src)
        for bad in (
            "https://tv.example/remux/ticker/r_1/abc/index.m3u8?x=1",
            "https://tv.example/remux/ticker/r_1/abc/index.m3u8#x",
            "https://tv.example/remux/ticker/r_1/abc/index.m3u8/",
            "https://tv.example/remux/ticker/r_1/abc/segment.ts",
            "https://tv.example/remux/ticker/r_1/abc/sub/index.m3u8",
            "https://tv.example/remux/ticker/r_1//index.m3u8",
            "https://tv.example/remux/ticker//abc/index.m3u8",
            "https://tv.example/remux/ticker/r_1/../index.m3u8",
            "https://tv.example/remux/ticker/r_1/%2e%2e/index.m3u8",
            "https://tv.example/remux/ticker/r_1/a%2Fb/index.m3u8",
            "https://tv.example/remux/ticker/r_1/a.b/index.m3u8",
            "file:///remux/ticker/r_1/abc/index.m3u8",
            "https://tv.example/remux/ticker/r_1/abc/index.m3u8/../x",
        ):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    server.cast_items({"items": [{"src": bad}]})

    def test_chromecast_plays_the_ticker_playlist_directly_with_no_converter_session(self):
        self.swap(server, ask=lambda *a, **k: self.fail("the converter must not be asked"))
        code, st = self.play_on(more="&if_idle=1&source=auto&game_id=ticker:r_abcd1234&cast_id=t_1")
        self.assertEqual((code, st["state"], st["title"], st["live"]), (200, "playing", "Scoreboard", True))
        self.assertEqual(self.tv.loads, [{
            "contentId": self.conv.base + "/remux/ticker/r_abcd1234/tok_ABC-12/index.m3u8",
            "contentType": "application/x-mpegurl", "streamType": "LIVE",
            "metadata": {"metadataType": 0, "title": "Scoreboard"}}])
        c = server.CASTS["tv1"]
        self.assertEqual((c.sid, c.conn), ("", {}))
        self.assertEqual(server.takes_link(self.SRC), {})
        self.assertEqual(server.filled(), [])
        st = self.ask("status?device=tv1")[1]
        self.assertEqual((st["source"], st["game_id"], st["cast_id"]), ("auto", "ticker:r_abcd1234", "t_1"))
        self.ask("control?device=tv1&op=stop")
        self.assertEqual(self.conv.calls, [])

    def test_airplay_and_roku_get_the_ticker_playlist_directly(self):
        air = self.add(FakeAirPlayTV(), "airplay", "tv2")
        code, st = self.play_on("tv2", "&source=auto&game_id=ticker:r_1")
        self.assertNotEqual(st["state"], "error", st)
        self.assertEqual(air.playing, self.conv.base + "/remux/ticker/r_abcd1234/tok_ABC-12/index.m3u8")
        self.assertEqual((server.CASTS["tv2"].sid, self.conv.calls), ("", []))
        roku_tv = self.add(FakeRoku(), "roku", "tv3")
        self.swap(roku, PORT=roku_tv.port)
        code, st = self.play_on("tv3", "&source=auto&game_id=ticker:r_2")
        self.assertEqual((code, st["state"]), (200, "playing"))
        self.assertEqual(roku_tv.url, self.conv.base + "/remux/ticker/r_abcd1234/tok_ABC-12/index.m3u8")
        self.assertEqual((server.CASTS["tv3"].sid, self.conv.calls), ("", []))

    def test_a_ticker_can_be_replaced_only_when_asked_for_an_automatic_one(self):
        busy = (409, {"busy": True, "reason": "slayarr_casting", "title": "Scoreboard"})
        self.assertEqual(self.play_on(more="&source=auto&game_id=ticker:r_1&cast_id=t_1")[0], 200)
        self.assertEqual(self.play_on(more="&if_idle=1&source=auto&game_id=ticker:r_2&cast_id=t_2"), busy)
        code, st = self.play_on(more="&if_idle=1&replace_autocast=1&source=auto&game_id=ticker:r_2&cast_id=t_2")
        self.assertEqual((code, server.CASTS["tv1"].game_id, server.CASTS["tv1"].cast_id), (200, "ticker:r_2", "t_2"))
        self.assertEqual((self.conv.calls, len(self.tv.loads)), ([], 2))
        self.assertIsNone(self.ask("status?device=tv1")[1]["last_end"])
        self.play_on(title="Mine")
        self.assertEqual(self.play_on(more="&if_idle=1&replace_autocast=1&source=auto"), (409, {"busy": True, "reason": "slayarr_casting", "title": "Mine"}))

    def test_overlapping_ticker_requests_only_one_gets_the_tv(self):
        ready, got = threading.Barrier(6), []
        self.swap(server, in_use=lambda *a: ready.wait(5) and None)
        def go(n):
            got.append(self.play_on(more=f"&if_idle=1&source=auto&cast_id=t_{n}&game_id=ticker:r_{n}"))
        ts = [threading.Thread(target=go, args=(n,)) for n in range(6)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        self.assertEqual(sorted(code for code, _ in got), [200] + [409] * 5)
        self.assertEqual(len(self.tv.loads), 1)
        self.assertEqual(self.conv.calls, [])

    def test_a_stop_for_one_cast_never_stops_another(self):
        self.play_on(more="&source=auto&game_id=ticker:r_1&cast_id=t_1")
        no = (409, {"error": "that cast isn't on it"})
        for wrong in ("t_2", ""):
            self.assertEqual(self.ask("control?device=tv1&op=stop&cast_id=" + wrong), no)
        self.play_on(title="Mine")  # someone's own, put on since: it has no cast_id
        self.assertEqual(self.ask("control?device=tv1&op=stop&cast_id=t_1"), no)
        self.assertEqual((server.CASTS["tv1"].status()["title"], "STOP" in self.tv.got), ("Mine", False))
        self.assertEqual(self.ask("control?device=tv1&op=stop")[0], 200, "a remote's stop is as it was")
        self.assertEqual(server.CASTS, {})
        self.assertEqual(self.ask("control?device=tv1&op=stop&cast_id=t_1"), no, "nothing on: the TV isn't touched")
        self.play_on(more="&source=auto&game_id=ticker:r_1&cast_id=t_3")
        self.assertEqual((self.ask("control?device=tv1&op=stop&cast_id=t_3")[0], server.CASTS), (200, {}))

    def test_a_stop_overtaken_by_another_cast_leaves_it_alone(self):
        self.play_on(more="&source=auto&game_id=ticker:r_1&cast_id=t_1")
        old, got = server.CASTS["tv1"], []
        with old.lock:  # the stop is in, for the right cast, and has to wait its turn
            t = threading.Thread(target=lambda: got.append(self.ask("control?device=tv1&op=stop&cast_id=t_1")))
            t.start()
            time.sleep(0.2)
            self.play_on(title="Mine")
        t.join()
        self.assertEqual((server.CASTS["tv1"].status()["title"], "STOP" in self.tv.got, len(got)), ("Mine", False, 1))

    def test_stopping_it_at_the_tv_is_user_stopped(self):
        self.assertEqual(self.play_on(more="&source=auto&game_id=ticker:r_1&cast_id=t_1")[0], 200)
        c = server.CASTS["tv1"]
        c.tick()
        self.tv.media("IDLE", idleReason="CANCELLED")
        time.sleep(0.1)
        c.tick()
        self.assertEqual((server.CASTS, self.conv.calls), ({}, []))
        e = self.ask("status?device=tv1")[1]["last_end"]
        self.assertEqual((e["reason"], e["source"], e["game_id"]), ("user_stopped", "auto", "ticker:r_1"))

    def test_a_tv_that_times_out_taking_the_ticker_leaves_no_cast_and_no_converter_session(self):
        class Slow:
            status = staticmethod(lambda: {"state": "idle"})
            control = staticmethod(lambda *a, **k: None)
            def play(self, *a, **kw):
                raise OSError("timed out")
        server.SESSIONS["tv1"] = Slow()
        code, st = self.play_on(more="&source=auto&game_id=ticker:r_1")
        self.assertEqual((code, st["state"], "timed out" in st["error"]), (200, "error", True))
        self.assertEqual((server.CASTS, self.conv.calls), ({}, []))
        e = self.ask("status?device=tv1")[1]["last_end"]
        self.assertEqual((e["reason"], e["source"], e["game_id"]), ("error", "auto", "ticker:r_1"))


if __name__ == "__main__":
    unittest.main()
