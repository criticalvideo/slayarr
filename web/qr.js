// A QR code for a link, as rows of 0 and 1 (1 is dark). Just enough for an invite link: bytes
// only, the lightest error correction (L), sizes 1 to 5 (up to 106 bytes, one block each) and one
// fixed mask (any mask reads; picking the best one only helps a damaged or printed code, and this
// is a clean one on a screen). A longer text gets null, and the page shows the link alone.
// Pure functions, shared by the page and qr.test.js.
(function (root) {
    const SIZES = [[19, 7], [34, 10], [55, 15], [80, 20], [108, 26]]; // size 1..5 -> [data bytes, correction bytes]
    const FORMAT = 0x77c4; // "level L, mask 0", with its own error correction: the same in every code here

    // Reed-Solomon over GF(256), the QR polynomial (x^8 + x^4 + x^3 + x^2 + 1).
    const EXP = new Uint8Array(510), LOG = new Uint8Array(256);
    for (let i = 0, x = 1; i < 255; i++) { EXP[i] = EXP[i + 255] = x; LOG[x] = i; x <<= 1; if (x & 256) x ^= 0x11d; }
    const mul = (a, b) => (a && b ? EXP[LOG[a] + LOG[b]] : 0);
    function correction(data, n) {
        let gen = [1];
        for (let i = 0; i < n; i++) {
            const next = new Array(gen.length + 1).fill(0);
            gen.forEach((g, j) => { next[j] ^= g; next[j + 1] ^= mul(g, EXP[i]); });
            gen = next;
        }
        const rem = new Array(n).fill(0);
        for (const b of data) {
            const f = b ^ rem.shift();
            rem.push(0);
            for (let j = 0; j < n; j++) rem[j] ^= mul(gen[j + 1], f);
        }
        return rem;
    }

    function qr(text) {
        const bytes = Array.from(new TextEncoder().encode(text));
        const v = SIZES.findIndex(([room]) => bytes.length <= room - 2) + 1;
        if (!v) return null;
        const [room, extra] = SIZES[v - 1];
        // The message: "bytes" (0100), how many, the bytes, an end mark, then filler to the size.
        const bits = [];
        const put = (value, n) => { for (let i = n - 1; i >= 0; i--) bits.push((value >> i) & 1); };
        put(4, 4);
        put(bytes.length, 8);
        bytes.forEach((b) => put(b, 8));
        put(0, Math.min(4, room * 8 - bits.length));
        while (bits.length % 8) bits.push(0);
        const data = [];
        for (let i = 0; i < bits.length; i += 8) data.push(parseInt(bits.slice(i, i + 8).join(''), 2));
        for (let pad = 0xec; data.length < room; pad ^= 0xec ^ 0x11) data.push(pad);
        const words = data.concat(correction(data, extra));

        const size = 17 + 4 * v;
        const m = Array.from({ length: size }, () => new Array(size).fill(0));
        const fixed = Array.from({ length: size }, () => new Array(size).fill(false)); // not for the message
        const set = (r, c, dark) => { if (r >= 0 && c >= 0 && r < size && c < size) { m[r][c] = dark ? 1 : 0; fixed[r][c] = true; } };
        // The three corner squares with their white edge, the dotted lines between them, and (from
        // size 2) the small square near the fourth corner.
        for (const [r0, c0] of [[0, 0], [0, size - 7], [size - 7, 0]]) {
            for (let r = -1; r <= 7; r++) for (let c = -1; c <= 7; c++) {
                const d = Math.max(Math.abs(r - 3), Math.abs(c - 3));
                set(r0 + r, c0 + c, d !== 2 && d !== 4);
            }
        }
        for (let i = 8; i < size - 8; i++) { set(6, i, i % 2 === 0); set(i, 6, i % 2 === 0); }
        if (v > 1) for (let r = -2; r <= 2; r++) for (let c = -2; c <= 2; c++) set(size - 7 + r, size - 7 + c, Math.max(Math.abs(r), Math.abs(c)) !== 1);
        // The format, twice: around the first corner, and split between the other two.
        const f = (i) => (FORMAT >> i) & 1;
        for (let i = 0; i <= 5; i++) set(i, 8, f(i));
        set(7, 8, f(6)); set(8, 8, f(7)); set(8, 7, f(8));
        for (let i = 9; i < 15; i++) set(8, 14 - i, f(i));
        for (let i = 0; i < 8; i++) set(8, size - 1 - i, f(i));
        for (let i = 8; i < 15; i++) set(size - 15 + i, 8, f(i));
        set(size - 8, 8, 1);
        // The message, in two-wide columns from the right, snaking up and down, skipping what's
        // fixed; mask 0 flips every other module so it never looks like a corner square.
        let i = 0;
        for (let right = size - 1; right >= 1; right -= 2) {
            if (right === 6) right = 5;
            for (let step = 0; step < size; step++) {
                for (let j = 0; j < 2; j++) {
                    const c = right - j, r = ((right + 1) & 2) === 0 ? size - 1 - step : step;
                    if (fixed[r][c]) continue;
                    const bit = i < words.length * 8 ? (words[i >> 3] >> (7 - (i & 7))) & 1 : 0;
                    i++;
                    m[r][c] = bit ^ ((r + c) % 2 === 0 ? 1 : 0);
                }
            }
        }
        return m;
    }

    // The code as an SVG: dark on white with the quiet edge a camera needs, whatever the page's colors.
    function svg(text, edge = 4) {
        const m = qr(text);
        if (!m) return '';
        const n = m.length + edge * 2;
        let d = '';
        m.forEach((row, r) => row.forEach((on, c) => { if (on) d += `M${c + edge} ${r + edge}h1v1h-1z`; }));
        return `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 ${n} ${n}" shape-rendering="crispEdges"><rect width="${n}" height="${n}" fill="#fff"/><path d="${d}" fill="#000"/></svg>`;
    }

    const api = { qr, svg };
    if (typeof module !== 'undefined') module.exports = api;
    else root.qrcode = api;
})(this);
