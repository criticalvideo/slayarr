"""The crypto behind AirPlay 2's transient pairing, against the RFCs' own examples."""

import hashlib
import os
import socket
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import hap  # noqa: E402


class TestHap(unittest.TestCase):
    def test_prime_is_rfc5054s(self):
        # RFC 3526 group 15: 2^3072 - 2^3008 - 1 + 2^64 * (floor(2^2942 pi) + 1690314)
        bits = 3200

        def arctan_inv(x):
            one = 1 << bits
            total = term = one // x
            n, sign = 3, -1
            while term:
                term //= x * x
                total += sign * (term // n)
                n, sign = n + 2, -sign
            return total
        pi = 16 * arctan_inv(5) - 4 * arctan_inv(239)
        n = 2 ** 3072 - 2 ** 3008 - 1 + 2 ** 64 * ((pi >> (bits - 2942)) + 1690314)
        self.assertEqual(hap.N, n)

    def test_chacha20_block(self):  # RFC 8439 2.3.2
        out = hap._block(bytes(range(32)), 1, bytes.fromhex("000000090000004a00000000"))
        self.assertEqual(out[:16].hex(), "10f1e7e4d13b5915500fdd1fa32071c4")

    def test_poly1305(self):  # RFC 8439 2.5.2
        key = bytes.fromhex("85d6be7857556d337f4452fe42d506a80103808afb0db2fd4abff6af4149f51b")
        self.assertEqual(hap.poly1305(key, b"Cryptographic Forum Research Group").hex(), "a8061dc1305136c6c22b8baf0c0127a9")

    def test_aead(self):  # RFC 8439 2.8.2
        key = bytes(range(0x80, 0xA0))
        nonce = bytes.fromhex("070000004041424344454647")
        aad = bytes.fromhex("50515253c0c1c2c3c4c5c6c7")
        text = b"Ladies and Gentlemen of the class of '99: If I could offer you only one tip for the future, sunscreen would be it."
        out = hap.seal(key, nonce, text, aad)
        self.assertEqual(out[:16].hex(), "d31a8d34648e60db7b86afbc53ef7ec2")
        self.assertEqual(out[-16:].hex(), "1ae10b594f09e26a7e902ecbd0600691")
        self.assertEqual(hap.open_sealed(key, nonce, out, aad), text)
        with self.assertRaises(ValueError):
            hap.open_sealed(key, nonce, out[:-1] + bytes([out[-1] ^ 1]), aad)

    def test_hkdf(self):  # RFC 5869 A.1 (SHA-256; AirPlay's is the same with SHA-512)
        okm = hap.hkdf(b"\x0b" * 22, bytes(range(13)), bytes(range(0xF0, 0xFA)), 42, hashlib.sha256)
        self.assertEqual(okm.hex(), "3cb25f25faacd57a90434f64d0362f2a2d2d0a90cf1a5a4c5db02d56ecc4c5bf34007208d5b887185865")

    def test_srp_both_halves_agree(self):
        c, s = hap.SrpClient(), hap.SrpServer()
        m1 = c.process(s.salt, s.public())
        m2 = s.process(c.public(), m1)
        self.assertIsNotNone(m2)
        self.assertTrue(c.verify(m2))
        self.assertEqual(c.key, s.key)
        wrong = hap.SrpClient(password=b"1234")
        self.assertIsNone(hap.SrpServer().process(wrong.public(), wrong.process(s.salt, s.public())))

    def test_tlv_long_values_come_back_whole(self):
        msg = hap.tlv((hap.STATE, b"\x03"), (hap.PUBLIC_KEY, os.urandom(384)), (hap.PROOF, b"p" * 64))
        back = hap.untlv(msg)
        self.assertEqual(len(back[hap.PUBLIC_KEY]), 384)
        self.assertEqual(back[hap.STATE], b"\x03")

    def test_sealed_socket(self):
        a, b = socket.socketpair()
        k1, k2 = os.urandom(32), os.urandom(32)
        x, y = hap.Sealed(a, k1, k2), hap.Sealed(b, k2, k1)
        big = os.urandom(5000)
        x.sendall(big)
        x.sendall(b"second")
        got = b""
        while len(got) < 5006:
            got += y.recv(65536)
        self.assertEqual(got, big + b"second")


if __name__ == "__main__":
    unittest.main()
