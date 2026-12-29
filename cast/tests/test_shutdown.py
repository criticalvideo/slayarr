"""Signals stop a disposable cast HTTP process promptly, without looking for a real TV."""

import http.client
import json
import os
import signal
import socket
import subprocess
import sys
import threading
import time
import unittest
import urllib.request


ROOT = os.path.join(os.path.dirname(__file__), "..")
CHILD = r"""
import os
import sys
import threading
import time
sys.path.insert(0, sys.argv[3])
import server

server.keep_looking = server.keep_watching = server.confthe = lambda: None
server.SHUTDOWN_DRAIN = float(sys.argv[1])
hold = float(sys.argv[2])

class LoadedHandler(server.Handler):
    def do_GET(self):
        if self.path.startswith("/hold"):
            server.CASTS[self.path] = None  # /health says when every request is in flight
            try:
                time.sleep(hold)
                self.json(200, {"held": True})
            finally:
                server.CASTS.pop(self.path, None)
            return
        super().do_GET()

server.Handler = LoadedHandler
server.main()
"""


class TestShutdown(unittest.TestCase):
    def start_server(self, drain=5.0, hold=1.0):
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        sock.close()
        env = dict(os.environ, LISTEN=f"127.0.0.1:{port}", AUTH="none", INDEXER_URL="", CAST_DEVICES="")
        proc = subprocess.Popen([sys.executable, "-c", CHILD, str(drain), str(hold), ROOT],
                                env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        self.addCleanup(self.stop_leftover, proc)
        self.base = f"http://127.0.0.1:{port}"
        return proc

    def stop_leftover(self, proc):
        if proc.poll() is None:
            proc.kill()
        proc.communicate(timeout=5)

    def health(self, proc, casts):
        for _ in range(100):
            if proc.poll() is not None:
                self.fail("cast exited before the load was ready:\n" + proc.stdout.read())
            try:
                with urllib.request.urlopen(self.base + "/health", timeout=1) as r:
                    if json.load(r)["casts"] == casts:
                        return
            except OSError:
                pass
            time.sleep(0.03)
        self.fail(f"only some of the {casts} loaded requests arrived")

    def loaded(self, count, hold=1.0, drain=5.0):
        proc = self.start_server(drain, hold)
        self.health(proc, 0)  # the listener is up before clients try to connect
        answered, failed = [], []

        def get(i):
            try:
                with urllib.request.urlopen(f"{self.base}/hold?request={i}", timeout=hold + 5) as r:
                    answered.append(r.status)
            except OSError as e:
                failed.append(e)

        clients = [threading.Thread(target=get, args=(i,), daemon=True) for i in range(count)]
        for client in clients:
            client.start()
        self.health(proc, count)
        return proc, clients, answered, failed

    def test_sigterm_finishes_loaded_requests_and_exits_zero(self):
        proc, clients, answered, failed = self.loaded(8)
        started = time.monotonic()
        proc.send_signal(signal.SIGTERM)
        self.assertEqual(proc.wait(timeout=5), 0)
        self.assertLess(time.monotonic() - started, 4.0)
        for client in clients:
            client.join(2)
        self.assertEqual(answered, [200] * 8)
        self.assertEqual(failed, [])

    def test_an_idle_keep_alive_connection_does_not_hold_shutdown(self):
        proc = self.start_server()
        self.health(proc, 0)
        connection = http.client.HTTPConnection("127.0.0.1", int(self.base.rsplit(":", 1)[1]), timeout=2)
        self.addCleanup(connection.close)
        connection.request("GET", "/health")
        response = connection.getresponse()
        self.assertEqual(response.status, 200)
        self.assertEqual(json.loads(response.read())["casts"], 0)
        # Leave the HTTP/1.1 socket open with nothing to do, just as Caddy does.
        started = time.monotonic()
        proc.send_signal(signal.SIGTERM)
        self.assertEqual(proc.wait(timeout=2), 0)
        self.assertLess(time.monotonic() - started, 1.0)

    def test_a_keep_alive_connection_cannot_admit_new_work_during_shutdown(self):
        proc = self.start_server(hold=2.0)
        self.health(proc, 0)
        saved = http.client.HTTPConnection("127.0.0.1", int(self.base.rsplit(":", 1)[1]), timeout=3)
        self.addCleanup(saved.close)
        saved.request("GET", "/health")
        first = saved.getresponse()
        self.assertEqual(first.status, 200)
        first.read()

        answered = []
        def slow():
            try:
                with urllib.request.urlopen(self.base + "/hold?request=old", timeout=7) as r:
                    answered.append(r.status)
            except OSError:
                pass
        client = threading.Thread(target=slow, daemon=True)
        client.start()
        self.health(proc, 1)
        proc.send_signal(signal.SIGTERM)
        time.sleep(0.1)  # the old request is draining; the listener is stopping
        saved.request("GET", "/health")
        refused = saved.getresponse()
        self.assertEqual(refused.status, 503)
        self.assertEqual(refused.getheader("Connection"), "close")
        refused.read()
        self.assertIsNone(saved.sock)
        self.assertEqual(proc.wait(timeout=5), 0)
        client.join(2)
        self.assertEqual(answered, [200])  # admitted before shutdown: allowed to finish

    def test_a_stuck_request_cannot_outlast_the_bounded_drain(self):
        proc, _, _, _ = self.loaded(1, hold=30.0, drain=0.25)
        started = time.monotonic()
        proc.send_signal(signal.SIGTERM)
        self.assertEqual(proc.wait(timeout=2), 0)
        self.assertLess(time.monotonic() - started, 1.5)

    def test_a_second_signal_exits_immediately(self):
        proc, _, _, _ = self.loaded(1, hold=30.0)
        proc.send_signal(signal.SIGTERM)
        time.sleep(0.1)
        started = time.monotonic()
        proc.send_signal(signal.SIGTERM)
        self.assertEqual(proc.wait(timeout=2), 0)
        self.assertLess(time.monotonic() - started, 1.0)


if __name__ == "__main__":
    unittest.main()
