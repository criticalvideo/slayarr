"""Watch together: rooms that keep everyone's player at the same spot.

A room is a little shared state: playing or paused, and the position (pos) as of a moment
(at). Each viewer plays their own stream and follows the room; play, pause and seek from
anyone change it for everyone. While someone is loading (they said "buffer"), the room
holds: the position stops moving and everyone else waits, then it goes on from there.

The server only keeps this state and passes messages along (to each viewer's queue, read
by their /events stream). Rooms live in memory; when the server restarts, the players make
them again from their own position (any viewer can: the room's id and a play pass are in
the link).

Stdlib only.
"""

import queue
import re
import threading
import time

ID_RE = re.compile(r"^[A-Za-z0-9]{10,32}$")
HOLD_MAX = 30       # seconds one viewer's loading can hold the room before it goes on without them
EMPTY_CLOSE = 900   # a room with nobody in it is forgotten after this
REACTIONS = {"😂", "😮", "🔥", "👏", "😭", "❤️", "💀", "👀"}
REACT_GAP = 0.25    # seconds between one viewer's reactions


def clean_name(name):
    name = re.sub(r"\s+", " ", re.sub(r"[\x00-\x1f<>]", "", name or "")).strip()[:24]
    return name or "Guest"


class Member:
    def __init__(self, name, now):
        self.name = name
        self.queue = queue.Queue()
        self.joined = now
        self.reacted = 0.0


class Room:
    def __init__(self, rid, now, title="", art="", link="", playing=False, pos=0.0):
        self.id = rid
        self.title, self.art, self.link = title, art, link
        self.playing = playing
        self.pos, self.at = max(0.0, pos), now
        self.members = {}   # uid -> Member
        self.hold = {}      # uid -> since: who is loading
        self.seq = 0        # counts play/pause/seek, so players can tell a new one from a repeat
        self.op, self.by = None, None
        self.seen = []      # everyone who came, in order (for the Discord post)
        self.empty_since = now
        self.discord = None  # the webhook message id, once posted
        self.discord_by = None  # who posted it
        self.discord_timer = None

    def position(self, now):
        return self.pos + (now - self.at if self.playing and not self.hold else 0.0)

    def _freeze(self, now):
        """Call before changing playing or hold: pin the position to now."""
        self.pos, self.at = self.position(now), now

    def state(self, now):
        by = self.members.get(self.by)
        return {"type": "state", "playing": self.playing, "pos": round(self.position(now), 3),
                "hold": sorted(self.hold), "seq": self.seq, "op": self.op, "by": self.by,
                "name": by.name if by else None,
                "people": [{"u": u, "n": m.name} for u, m in sorted(self.members.items(), key=lambda x: x[1].joined)]}

    def broadcast(self, msg):
        for m in self.members.values():
            m.queue.put(msg)


class Rooms:
    def __init__(self):
        self.rooms = {}
        self.lock = threading.Lock()

    def get(self, rid):
        return self.rooms.get(rid)

    def join(self, rid, uid, name, now=None, create=None, buffering=False):
        """Add uid to the room (making it from create={title, art, link, playing, pos} if it's
        not there). Returns (room, member), or None when there's no such room and no create."""
        now = time.time() if now is None else now
        with self.lock:
            room = self.rooms.get(rid)
            if not room:
                if create is None:
                    return None
                room = self.rooms[rid] = Room(rid, now, **create)
            m = Member(clean_name(name), now)
            old = room.members.get(uid)
            if old:
                m.joined = old.joined  # a reconnect keeps its place
            room.members[uid] = m
            if m.name not in room.seen:
                room.seen.append(m.name)
            if buffering and room.playing:
                room._freeze(now)
                room.hold[uid] = now
            room.broadcast(room.state(now))
            return room, m

    def leave(self, rid, uid, member, now=None):
        """member: the one this connection added (a reconnect may have replaced it already)."""
        now = time.time() if now is None else now
        with self.lock:
            room = self.rooms.get(rid)
            if not room or room.members.get(uid) is not member:
                return
            del room.members[uid]
            if uid in room.hold:
                room._freeze(now)
                del room.hold[uid]
            if not room.members:
                room.empty_since = now
            room.broadcast(room.state(now))

    def act(self, rid, uid, op, t=None, emoji=None, now=None):
        """play | pause | seek (t: where) | buffer | ready | react (emoji). False when there's no
        such room or viewer, or the op is unknown."""
        now = time.time() if now is None else now
        with self.lock:
            room = self.rooms.get(rid)
            m = room and room.members.get(uid)
            if not m:
                return False
            if op == "react":
                if emoji not in REACTIONS or now - m.reacted < REACT_GAP:
                    return False
                m.reacted = now
                room.broadcast({"type": "react", "u": uid, "n": m.name, "e": emoji})
                return True
            if op in ("buffer", "ready"):
                loading = op == "buffer" and room.playing
                if loading == (uid in room.hold):
                    return True
                room._freeze(now)
                if loading:
                    room.hold[uid] = now
                else:
                    del room.hold[uid]
            elif op in ("play", "pause", "seek"):
                room._freeze(now)
                if t is not None and t >= 0:
                    room.pos = t
                if op != "seek":
                    room.playing = op == "play"
                if op == "pause":
                    room.hold.clear()  # nothing to wait for
                room.seq += 1
                room.op, room.by = op, uid
            else:
                return False
            room.broadcast(room.state(now))
            return True

    def tick(self, now=None):
        """Let go of anyone loading too long, forget rooms empty too long (returned)."""
        now = time.time() if now is None else now
        closed = []
        with self.lock:
            for rid, room in list(self.rooms.items()):
                if not room.members and now - room.empty_since > EMPTY_CLOSE:
                    closed.append(self.rooms.pop(rid))
                    continue
                late = [u for u, since in room.hold.items() if now - since > HOLD_MAX]
                if late:
                    room._freeze(now)
                    for u in late:
                        del room.hold[u]
                    room.broadcast(room.state(now))
        return closed

    def snapshot(self, rid, now=None):
        now = time.time() if now is None else now
        with self.lock:
            room = self.rooms.get(rid)
            return room.state(now) if room else None
