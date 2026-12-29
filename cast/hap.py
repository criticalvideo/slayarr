"""The little cryptography AirPlay 2 asks for before it takes a video, in plain Python (stdlib only).

AirPlay 2 TVs (Vizio, Samsung, LG, Roku's) and current Apple TVs won't take a /play until the
connection is paired. With "transient" pairing (feature bit 48, what an iPhone does with a TV that
asks for no code) that is HomeKit's pair-setup with the fixed code 3939 and no keys kept: SRP-6a
(3072-bit group, SHA-512) proves both sides know it, and the shared SRP key, through HKDF, becomes
two ChaCha20-Poly1305 keys that every byte after it is sealed with, in frames of up to 1024 bytes.
Only the control messages go through here (the TV fetches the video itself), so pure Python is
fast enough: a pairing takes ~50 ms, a request ~1 ms.

Checked against RFC 8439 (ChaCha20-Poly1305), RFC 5869's shape (HKDF) and our own SRP server
(tests/test_hap.py); SRP follows RFC 5054 the way srptools (pyatv's) does it.
"""

import hashlib
import hmac
import os
import struct

# ---------------------------------------------------------------- SRP-6a, RFC 5054's 3072-bit group

N = int(
    "FFFFFFFFFFFFFFFFC90FDAA22168C234C4C6628B80DC1CD129024E088A67CC74020BBEA63B139B22514A08798E3404DD"
    "EF9519B3CD3A431B302B0A6DF25F14374FE1356D6D51C245E485B576625E7EC6F44C42E9A637ED6B0BFF5CB6F406B7ED"
    "EE386BFB5A899FA5AE9F24117C4B1FE649286651ECE45B3DC2007CB8A163BF0598DA48361C55D39A69163FA8FD24CF5F"
    "83655D23DCA3AD961C62F356208552BB9ED529077096966D670C354E4ABC9804F1746C08CA18217C32905E462E36CE3B"
    "E39E772C180E86039B2783A2EC07A28FB5C55DF06F4C52C9DE2BCBF6955817183995497CEA956AE515D2261898FA0510"
    "15728E5A8AAAC42DAD33170D04507A33A85521ABDF1CBA64ECFB850458DBEF0A8AEA71575D060C7DB3970F85A6E1E4C7"
    "ABF5AE8CDB0933D71E8C94E04A25619DCEE3D2261AD2EE6BF12FFA06D98A0864D87602733EC86A64521F2B18177B200C"
    "BBE117577A615D6C770988C0BAD946E208E24FA074E5AB3143DB5BFCE0FD108E4B82D120A93AD2CAFFFFFFFFFFFFFFFF", 16)
G = 5
N_LEN = 384
USER = b"Pair-Setup"
TRANSIENT_PIN = b"3939"


def _b(n):
    """An integer as its shortest big-endian bytes (srptools' int_to_bytes)."""
    return n.to_bytes(max(1, (n.bit_length() + 7) // 8), "big")


def _pad(n):
    return n.to_bytes(N_LEN, "big")


def _h(*parts):
    return hashlib.sha512(b"".join(parts)).digest()


def _hi(*parts):
    return int.from_bytes(_h(*parts), "big")


K_MULT = _hi(_b(N), _pad(G))


def _x(salt, user, password):
    return _hi(salt, _h(user + b":" + password))


def _proof(user, salt, A, B, key):
    """M1 = H(H(N) xor H(g), H(I), s, A, B, K)."""
    return _h(_b(_hi(_b(N)) ^ _hi(_b(G))), _h(user), salt, _b(A), _b(B), key)


class SrpClient:
    def __init__(self, password=TRANSIENT_PIN, user=USER, a=None):
        self.user, self.password = user, password
        self.a = a if a is not None else int.from_bytes(os.urandom(32), "big")
        self.A = pow(G, self.a, N)
        self.key = self.m1 = None

    def public(self):
        return _pad(self.A)

    def process(self, salt, server_public):
        """The server's salt and B in, our proof (M1) out."""
        B = int.from_bytes(server_public, "big")
        if B % N == 0:
            raise ValueError("bad server key")
        u = _hi(_pad(self.A), _pad(B))
        x = _x(salt, self.user, self.password)
        S = pow((B - K_MULT * pow(G, x, N)) % N, self.a + u * x, N)
        self.key = _h(_b(S))
        self.m1 = _proof(self.user, salt, self.A, B, self.key)
        return self.m1

    def verify(self, m2):
        return hmac.compare_digest(m2, _h(_b(self.A), self.m1, self.key))


class SrpServer:
    """The receiver's half, for the tests' fake AirPlay TV."""

    def __init__(self, password=TRANSIENT_PIN, user=USER, salt=None, b=None):
        self.user = user
        self.salt = salt or os.urandom(16)
        self.v = pow(G, _x(self.salt, user, password), N)
        self.b = b if b is not None else int.from_bytes(os.urandom(32), "big")
        self.B = (K_MULT * self.v + pow(G, self.b, N)) % N
        self.key = None

    def public(self):
        return _pad(self.B)

    def process(self, client_public, m1):
        """The client's A and M1 in, M2 out (None when the code was wrong)."""
        A = int.from_bytes(client_public, "big")
        u = _hi(_pad(A), _pad(self.B))
        S = pow(A * pow(self.v, u, N) % N, self.b, N)
        key = _h(_b(S))
        if not hmac.compare_digest(m1, _proof(self.user, self.salt, A, self.B, key)):
            return None
        self.key = key
        return _h(_b(A), m1, key)


# ---------------------------------------------------------------- HKDF-SHA512

def hkdf(ikm, salt, info, length=32, digest=hashlib.sha512):
    prk = hmac.new(salt, ikm, digest).digest()
    out, t, i = b"", b"", 1
    while len(out) < length:
        t = hmac.new(prk, t + info + bytes([i]), digest).digest()
        out, i = out + t, i + 1
    return out[:length]


# ---------------------------------------------------------------- ChaCha20-Poly1305 (RFC 8439)

_M = 0xFFFFFFFF


def _block(key, counter, nonce):
    s = [0x61707865, 0x3320646E, 0x79622D32, 0x6B206574, *struct.unpack("<8I", key), counter, *struct.unpack("<3I", nonce)]
    x = s[:]

    def qr(a, b, c, d):
        x[a] = (x[a] + x[b]) & _M; v = x[d] ^ x[a]; x[d] = ((v << 16) & _M) | (v >> 16)
        x[c] = (x[c] + x[d]) & _M; v = x[b] ^ x[c]; x[b] = ((v << 12) & _M) | (v >> 20)
        x[a] = (x[a] + x[b]) & _M; v = x[d] ^ x[a]; x[d] = ((v << 8) & _M) | (v >> 24)
        x[c] = (x[c] + x[d]) & _M; v = x[b] ^ x[c]; x[b] = ((v << 7) & _M) | (v >> 25)
    for _ in range(10):
        qr(0, 4, 8, 12); qr(1, 5, 9, 13); qr(2, 6, 10, 14); qr(3, 7, 11, 15)
        qr(0, 5, 10, 15); qr(1, 6, 11, 12); qr(2, 7, 8, 13); qr(3, 4, 9, 14)
    return struct.pack("<16I", *((x[i] + s[i]) & _M for i in range(16)))


def chacha20(key, counter, nonce, data):
    out = bytearray()
    for i in range(0, len(data), 64):
        chunk = data[i:i + 64]
        ks = _block(key, counter + i // 64, nonce)[:len(chunk)]
        out += (int.from_bytes(chunk, "little") ^ int.from_bytes(ks, "little")).to_bytes(len(chunk), "little")
    return bytes(out)


def poly1305(key, msg):
    r = int.from_bytes(key[:16], "little") & 0x0FFFFFFC0FFFFFFC0FFFFFFC0FFFFFFF
    s = int.from_bytes(key[16:32], "little")
    p, acc = (1 << 130) - 5, 0
    for i in range(0, len(msg), 16):
        acc = (acc + int.from_bytes(msg[i:i + 16] + b"\x01", "little")) * r % p
    return ((acc + s) & ((1 << 128) - 1)).to_bytes(16, "little")


def _mac_data(aad, ct):
    pad = lambda b: b"\x00" * (-len(b) % 16)
    return aad + pad(aad) + ct + pad(ct) + struct.pack("<QQ", len(aad), len(ct))


def seal(key, nonce, plaintext, aad=b""):
    ct = chacha20(key, 1, nonce, plaintext)
    return ct + poly1305(_block(key, 0, nonce)[:32], _mac_data(aad, ct))


def open_sealed(key, nonce, data, aad=b""):
    ct, tag = data[:-16], data[-16:]
    if not hmac.compare_digest(tag, poly1305(_block(key, 0, nonce)[:32], _mac_data(aad, ct))):
        raise ValueError("bad tag")
    return chacha20(key, 1, nonce, ct)


# ---------------------------------------------------------------- TLV8 (HomeKit's message format)

METHOD, IDENTIFIER, SALT, PUBLIC_KEY, PROOF, ENCRYPTED, STATE, ERROR, FLAGS = 0, 1, 2, 3, 4, 5, 6, 7, 19


def tlv(*items):
    """tlv((STATE, b"\\x01"), ...): values over 255 bytes go in pieces of the same type."""
    out = b""
    for t, v in items:
        if not v:
            out += bytes([t, 0])
        for i in range(0, len(v), 255):
            out += bytes([t, len(v[i:i + 255])]) + v[i:i + 255]
    return out


def untlv(data):
    out, i, last = {}, 0, None
    while i + 2 <= len(data):
        t, n = data[i], data[i + 1]
        v = data[i + 2:i + 2 + n]
        out[t] = out[t] + v if t == last and t in out else v
        last, i = t, i + 2 + n
    return out


# ---------------------------------------------------------------- a sealed connection

class Sealed:
    """A socket whose bytes go both ways as HAP frames: a 2-byte little-endian length (the
    additional data), up to 1024 sealed bytes, a 16-byte tag; nonces count frames per direction."""

    def __init__(self, sock, write_key, read_key):
        self.sock, self.wkey, self.rkey = sock, write_key, read_key
        self.wn = self.rn = 0
        self.buf = b""   # read and not yet opened
        self.plain = b""  # opened and not yet taken

    def sendall(self, data):
        out = b""
        for i in range(0, len(data), 1024):
            frame = data[i:i + 1024]
            n = struct.pack("<H", len(frame))
            out += n + seal(self.wkey, b"\x00\x00\x00\x00" + struct.pack("<Q", self.wn), frame, n)
            self.wn += 1
        self.sock.sendall(out)

    def recv(self, size):
        while not self.plain:
            while len(self.buf) < 2 or len(self.buf) < 2 + struct.unpack("<H", self.buf[:2])[0] + 16:
                got = self.sock.recv(65536)
                if not got:
                    return b""
                self.buf += got
            n = struct.unpack("<H", self.buf[:2])[0]
            frame, self.buf = self.buf[2:2 + n + 16], self.buf[2 + n + 16:]
            self.plain = open_sealed(self.rkey, b"\x00\x00\x00\x00" + struct.pack("<Q", self.rn), frame, struct.pack("<H", n))
            self.rn += 1
        out, self.plain = self.plain[:size], self.plain[size:]
        return out

    def settimeout(self, t):
        self.sock.settimeout(t)

    def close(self):
        self.sock.close()
