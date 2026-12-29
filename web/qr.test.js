// node web/qr.test.js: the QR code a setup screen draws for an invite link.
// These codes were read back with a real decoder (macOS's, from a picture of each) when qr.js was
// written; the fingerprints below are those codes, so a change that alters one has to be read again.
const assert = require('assert');
const crypto = require('crypto');
const { qr, svg } = require('./qr.js');

const print = (text) => crypto.createHash('sha1').update(qr(text).map((r) => r.join('')).join('\n')).digest('hex').slice(0, 12);
const READ = {
    'hi': 'd6a5e94cf7e1',
    'http://192.168.1.20:8080/tv/#key=abcDEF123_-xyz': 'c452c1d115f4',
    'https://tv-staging.example.red/tv/#key=Zm9vYmFyYmF6cXV4MTIzNDU2Nzg5MGFiY2RlZg': 'cf37422120e9',
    'https://tv.example-server-name.com/tv/#key=Zm9vYmFyYmF6cXV4MTIzNDU2Nzg5MGFiY2RlZg-and-a-bit-more-to-fill': '73c7d841dc54',
    'ünïcödé ✓ 12345': '7a2fa9bd449b',
};
if (process.argv[2] === 'prints') { for (const t in READ) console.log(JSON.stringify(t), print(t)); process.exit(); }

// Sizes: 21 modules for a word, growing by 4, up to 37; then nothing.
assert.strictEqual(qr('hi').length, 21);
assert.strictEqual(qr('x'.repeat(17)).length, 21);
assert.strictEqual(qr('x'.repeat(18)).length, 25);
assert.strictEqual(qr('x'.repeat(106)).length, 37);
assert.strictEqual(qr('x'.repeat(107)), null);
assert.strictEqual(svg('x'.repeat(107)), '');
assert.strictEqual(qr('é'.repeat(54)), null); // bytes count, not letters

// What every code has: the three corner squares, the dotted lines, the dark spot.
for (const text of Object.keys(READ)) {
    const m = qr(text), n = m.length;
    assert(m.every((r) => r.length === n && r.every((x) => x === 0 || x === 1)), text);
    for (const [r0, c0] of [[0, 0], [0, n - 7], [n - 7, 0]]) {
        const square = m.slice(r0, r0 + 7).map((r) => r.slice(c0, c0 + 7).join('')).join(' ');
        assert.strictEqual(square, '1111111 1000001 1011101 1011101 1011101 1000001 1111111', text);
    }
    for (let i = 8; i < n - 8; i++) { assert.strictEqual(m[6][i], (i + 1) % 2, text); assert.strictEqual(m[i][6], (i + 1) % 2, text); }
    assert.strictEqual(m[n - 8][8], 1, text);
    assert.strictEqual(print(text), READ[text], `${text}: this code changed, read it again with a phone`);
}
assert.notStrictEqual(print('hi'), print('ho'));

// The picture: white behind, a quiet edge of 4 all round.
const s = svg('hi');
assert(s.startsWith('<svg') && s.includes('viewBox="0 0 29 29"') && s.includes('fill="#fff"'));

console.log('qr: ok');
