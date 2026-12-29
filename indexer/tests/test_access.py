import json
import os
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import access  # noqa: E402


class Keys(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.a = access.Access(self.dir, admin_key="admin-secret-xyz", app_key="shared-abc",
                               basic={"me:pw"}, environ={})

    def test_roles(self):
        self.assertEqual(self.a.who("admin-secret-xyz")["role"], "admin")
        self.assertEqual(self.a.who("shared-abc")["id"], "app")
        self.assertEqual(self.a.who("shared-abc")["role"], "user")
        self.assertIsNone(self.a.who("nope"))
        self.assertIsNone(self.a.who(""))
        self.assertEqual(self.a.who_basic("me:pw")["name"], "me")
        self.assertIsNone(self.a.who_basic("me:wrong"))

    def test_named_user_lifecycle(self):
        k = self.a.add("Mom")
        self.assertEqual(self.a.who(k)["name"], "mom")
        p = self.a.play_pass(self.a.who(k))
        self.assertTrue(self.a.check_pass(p))
        self.assertEqual(self.a.name_of(self.a.check_pass(p)), "mom")
        k2 = self.a.reset("mom")
        self.assertIsNone(self.a.who(k))
        self.assertIsNone(self.a.check_pass(p), "a reset cuts off the old links")
        self.a.revoke("mom")
        self.assertIsNone(self.a.who(k2))
        with self.assertRaises(ValueError):
            self.a.add("../x")
        with self.assertRaises(KeyError):
            self.a.revoke("nobody")

    def test_store_never_holds_keys(self):
        k = self.a.add("dad")
        with open(os.path.join(self.dir, "users.json")) as f:
            self.assertNotIn(k, f.read())
        self.assertNotIn("hash", json.dumps(self.a.listing()))
        self.assertEqual(os.stat(os.path.join(self.dir, "users.json")).st_mode & 0o777, 0o600)
        self.assertEqual(access.Access(self.dir, environ={}).who(k)["name"], "dad", "survives a restart")

    def test_ttl(self):
        self.assertEqual(access.parse_ttl("12h"), 12 * 3600)
        self.assertEqual(access.parse_ttl("90m"), 5400)
        self.assertEqual(access.parse_ttl("3 days"), 3 * 86400)
        self.assertEqual(access.parse_ttl("2w"), 14 * 86400)
        self.assertEqual(access.parse_ttl("6"), 6 * 3600, "a bare number is hours")
        for bad in ("", "0h", "soon", "-1h", "400d"):
            with self.assertRaises(ValueError):
                access.parse_ttl(bad)

    def test_keys_that_run_out(self):
        k = self.a.add("cousin", ttl=3600)
        w = self.a.who(k)
        self.assertEqual(w["name"], "cousin")
        p = self.a.play_pass(w)
        self.assertEqual(self.a.check_pass(p), w["id"])
        self.a.users["cousin"]["expires"] = int(time.time()) - 1
        self.assertIsNone(self.a.who(k))
        self.assertTrue(self.a.expired(k))
        self.assertFalse(self.a.expired("nope"))
        self.assertEqual(self.a.pass_state(p), (None, "expired"), "its links run out with it")
        name, g = self.a.guest(600)
        self.assertTrue(name.startswith("guest-"))
        self.assertEqual(self.a.who(g)["name"], name)
        self.a.users["cousin"]["expires"] = int(time.time()) - access.KEEP_EXPIRED - 1
        self.a.add("next")
        self.assertNotIn("cousin", self.a.users, "dropped a week after it ran out")

    def test_passes_that_run_out(self):
        w = self.a.who("shared-abc")
        p = self.a.play_pass(w, int(time.time()) + 60)
        self.assertEqual(p.count("."), 2)
        self.assertEqual(self.a.pass_state(p), ("app", "ok"))
        uid, exp, mac = p.split(".")
        self.assertEqual(self.a.pass_state(f"{uid}.{int(exp) + 9999}.{mac}"), (None, "bad"), "a later time is a forgery")
        self.assertEqual(self.a.pass_state(f"{uid}.{mac}"), (None, "bad"), "dropping the time is a forgery")
        old = self.a.play_pass(w, int(time.time()) - 1)
        self.assertEqual(self.a.pass_state(old), (None, "expired"))
        self.assertEqual(self.a.pass_state("a.b.c.d"), (None, "bad"))

    def test_passes(self):
        p = self.a.play_pass(self.a.who("shared-abc"))
        self.assertEqual(self.a.check_pass(p), "app")
        self.assertIsNone(self.a.check_pass(p[:-1] + ("A" if p[-1] != "A" else "B")), "tampered")
        self.assertIsNone(self.a.check_pass("admin." + p.split(".")[1]), "someone else's id")
        self.assertIsNone(self.a.check_pass(""))
        self.assertIsNone(self.a.check_pass("garbage"))
        rotated = access.Access(self.dir, admin_key="admin-secret-xyz", app_key="new-shared", environ={})
        self.assertIsNone(rotated.check_pass(p), "changing APP_KEY cuts off its links")
        basic = self.a.play_pass(self.a.who_basic("me:pw"))
        self.assertEqual(self.a.check_pass(basic), "b-me")
        other_secret = access.Access(tempfile.mkdtemp(), app_key="shared-abc", environ={})
        self.assertIsNone(other_secret.check_pass(p), "a new link_secret cuts off every link")


class Flags(unittest.TestCase):
    def test_env_off_wins(self):
        d = tempfile.mkdtemp()
        a = access.Access(d, environ={"FEATURE_KALSHI": "0"})
        self.assertFalse(a.flags()["kalshi"])
        self.assertTrue(a.flags()["catchup"])
        with self.assertRaises(PermissionError):
            a.set_flag("kalshi", True)
        a.set_flag("kalshi", False)  # turning one off is always allowed
        a.set_flag("catchup", False)
        self.assertFalse(access.Access(d, environ={}).flags()["catchup"], "persisted")
        a.set_flag("catchup", True)
        self.assertTrue(access.Access(d, environ={}).on("catchup"))
        with self.assertRaises(KeyError):
            a.set_flag("nope", True)

    def test_default_off_flags(self):
        d = tempfile.mkdtemp()
        a = access.Access(d, environ={})
        self.assertTrue(a.on("mcp"))
        self.assertFalse(a.on("mcp_users"))
        self.assertTrue(a.flag_detail()["mcp_users"]["env"])
        a.set_flag("mcp_users", True)
        self.assertTrue(a.on("mcp_users"))
        self.assertTrue(access.Access(d, environ={}).on("mcp_users"), "persisted")
        locked = access.Access(d, environ={"FEATURE_MCP_USERS": "0"})
        self.assertFalse(locked.on("mcp_users"))
        with self.assertRaises(PermissionError):
            locked.set_flag("mcp_users", True)


class Debug(unittest.TestCase):
    def test_env_and_override(self):
        d = tempfile.mkdtemp()
        a = access.Access(d, environ={})
        self.assertFalse(a.debug_on(), "off unless .env says so")
        self.assertEqual(a.debug_state(), {"on": False, "until": None, "env": False})
        a.set_debug(True)  # no time given: 12 hours
        self.assertTrue(a.debug_on())
        self.assertAlmostEqual(a.debug_until, time.time() + 12 * 3600, delta=5)
        self.assertEqual(a.debug_state(), {"on": True, "until": a.debug_until, "env": False})
        self.assertFalse(access.Access(d, environ={}).debug_on(), "a restart goes back to .env")
        a.set_debug(False)
        self.assertEqual((a.debug_on(), a.debug_until, a.debug_state()), (False, None, {"on": False, "until": None, "env": False}))

    def test_time_that_runs_out(self):
        d = tempfile.mkdtemp()
        on = access.Access(d, environ={"DEBUG_LOG": "yes"})
        self.assertTrue(on.debug_on(), "DEBUG_LOG=yes is on")
        on.set_debug(False)
        self.assertFalse(on.debug_on(), "off until the next restart")
        self.assertEqual(on.debug_state()["env"], True)
        off = access.Access(d, environ={})
        off.set_debug(True, 30)
        self.assertEqual(off.debug_until, int(time.time()) + 60, "a minute at least")
        off.debug_until = int(time.time()) - 1
        self.assertFalse(off.debug_on(), "ran out: back to .env's")
        self.assertIsNone(off.debug_override)
        a = access.Access(d, environ={"DEBUG_LOG": "1"})
        a.set_debug(True, 99 * 3600)
        self.assertLessEqual(a.debug_until, int(time.time()) + 24 * 3600, "a day at most")
        for flag, want in (("1", True), ("true", True), ("ON", True), ("0", False), ("", False), ("nope", False)):
            self.assertEqual(access.Access(d, environ={"DEBUG_LOG": flag}).debug_on(), want, flag)


class Owner(unittest.TestCase):
    """A new server is claimed once: from home with nothing typed, from elsewhere with the code."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.a = access.Access(self.dir, environ={})

    def test_the_owner_chooses_the_key(self):
        for weak in ("short", "aaaaaaaa", "password"):
            with self.assertRaises(ValueError):
                self.a.claim(home=True, key=weak)
        self.assertTrue(self.a.unowned())
        self.assertEqual(self.a.claim(home=True, key="  the cat sat  "), "the cat sat")
        self.assertEqual(self.a.who("the cat sat")["role"], "admin")
        # Lost, or changed: the new one works at once and after a restart, the old one is gone.
        self.a.set_owner_key("a better one")
        self.assertIsNone(self.a.who("the cat sat"))
        self.assertEqual(self.a.who("a better one")["role"], "admin")
        self.assertEqual(access.Access(self.dir, environ={}).who("a better one")["role"], "admin")
        with self.assertRaises(PermissionError):  # ADMIN_KEY is the key where it's set
            access.Access(tempfile.mkdtemp(), "from the settings", environ={}).set_owner_key("another one")

    def test_guessing_is_slow(self):
        self.a.claim(home=True, key="the cat sat")
        self.assertEqual(self.a.who("the cat sat")["role"], "admin")
        for i in range(access.GUESSES):
            self.assertIsNone(self.a.who(f"guess {i}"))
            self.assertIsNone(self.a.who("an old invite"))  # the same wrong key again is one guess
        self.assertTrue(self.a.guessing())
        self.assertEqual(self.a.who("the cat sat")["role"], "admin")  # a key in use carries on
        self.assertEqual(len(self.a.misses[""]), access.GUESSES)  # "an old invite" counted once, not ten times
        fresh = access.Access(self.dir, environ={})
        fresh.misses = dict(self.a.misses)
        self.assertIsNone(fresh.who("the cat sat"))  # a key it hasn't seen isn't looked at for now
        fresh.misses = {"": [t - access.GUESS_SECS for t in fresh.misses[""]]}
        self.assertEqual(fresh.who("the cat sat")["role"], "admin")

    def test_a_strangers_guesses_are_their_own(self):
        self.a.claim(home=True, key="the cat sat")
        self.assertEqual(self.a.who("the cat sat", "home")["role"], "admin")
        for i in range(access.GUESSES):
            self.a.who(f"guess {i}", "stranger")
        self.assertIsNone(self.a.who("the cat sat", "stranger"))  # right at last, and not told so
        fresh = access.Access(self.dir, environ={})
        fresh.misses = dict(self.a.misses)
        self.assertEqual(fresh.who("the cat sat", "home")["role"], "admin")  # and nobody else is kept out

    def test_invites_that_ran_out_arent_guesses(self):
        # Twenty phones left open on invites that ran out, all asking: nobody else is kept out.
        self.a.claim(home=True, key="the cat sat")
        keys = [self.a.add(f"guest{i}", ttl=60) for i in range(20)]
        for u in self.a.users.values():
            u["expires"] = time.time() - 5
        for k in keys * 3:
            self.assertIsNone(self.a.who(k))
        self.assertFalse(self.a.guessing())
        self.assertEqual(access.Access(self.dir, environ={}).who("the cat sat")["role"], "admin")

    def test_home_claims_once(self):
        self.assertTrue(self.a.unowned())
        key = self.a.claim(home=True)
        self.assertEqual(self.a.who(key)["role"], "admin")
        self.assertFalse(self.a.unowned())
        with self.assertRaises(PermissionError):
            self.a.claim(home=True)
        with open(os.path.join(self.dir, "owner.json")) as f:
            self.assertNotIn(key, f.read())  # the hash only
        again = access.Access(self.dir, environ={})  # a restart keeps the owner
        self.assertEqual(again.who(key)["role"], "admin")
        self.assertFalse(again.unowned())

    def test_outside_needs_the_code(self):
        with self.assertRaises(LookupError):
            self.a.claim()
        with self.assertRaises(LookupError):
            self.a.claim("0000-0000")
        self.assertTrue(self.a.unowned())
        key = self.a.claim(self.a.setup_code.lower().replace("-", " ").replace(" ", ""))  # typed loosely
        self.assertEqual(self.a.who(key)["role"], "admin")

    def test_wrong_codes_change_the_code(self):
        first = self.a.setup_code
        for _ in range(5):
            with self.assertRaises(LookupError):
                self.a.claim("nope")
        self.assertNotEqual(self.a.setup_code, first)
        with self.assertRaises(LookupError):
            self.a.claim(first)

    def test_a_server_with_keys_is_owned(self):
        for kw in ({"admin_key": "admin-secret-xyz"}, {"app_key": "shared-abc"}, {"basic": {"me:pw"}}):
            self.assertFalse(access.Access(tempfile.mkdtemp(), environ={}, **kw).unowned())
        a = access.Access(tempfile.mkdtemp(), environ={})
        a.add("mom")
        self.assertFalse(a.unowned())

    def test_area_is_kept_beside_the_flags(self):
        self.a.set_flag("kalshi", False)
        self.a.set_area(market="TX, San Antonio", langs=["en"])
        again = access.Access(self.dir, environ={})
        self.assertEqual(again.area, {"market": "TX, San Antonio", "langs": ["en"]})
        self.assertFalse(again.on("kalshi"))


if __name__ == "__main__":
    unittest.main()
