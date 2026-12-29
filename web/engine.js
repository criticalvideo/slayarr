// Search core: pure functions, shared by the page and its tests (node search/engine.test.js).
(function (root) {
    // A title as it's searched: no accents, case or punctuation. Every row of every catalog goes
    // through this each time the app opens, so the common cases leave early: plain ASCII has no
    // accents to take off, and a tag that's already folded comes back as it is.
    const ASCII = /^[\x00-\x7f]*$/, FOLDED = /^[a-z0-9]+(?: [a-z0-9]+)*$/;
    const fold = (s) => {
        if (!s) return '';
        const t = (ASCII.test(s) ? s : s.normalize('NFKD').replace(/[̀-ͯ]/g, '')).toLowerCase();
        return FOLDED.test(t) ? t : t.replace(/&/g, ' and ').replace(/\+/g, ' plus ').replace(/[^a-z0-9]+/g, ' ').trim();
    };

    // Index of tok where it starts a word in text, or -1.
    function wordAt(text, tok) {
        let i = text.indexOf(tok);
        while (i >= 0) {
            if (i === 0 || text.charCodeAt(i - 1) === 32) return i;
            i = text.indexOf(tok, i + 1);
        }
        return -1;
    }

    // Words written more than one way. Only whole words, so typing "v" still means v.
    const ALT = {};
    for (const set of ['dr doctor', 'st saint', 'st state', 'mt mount', 'ft fort', 'mr mister', 'vs versus', 'pt part', '1 one',
        '2 ii two', '3 iii three', '4 iv four', '5 v five', '6 vi six', '7 vii seven', '8 viii eight',
        '9 ix nine', '10 x ten', '11 xi eleven', '12 xii twelve']) {
        const w = set.split(' ');
        for (const a of w) ALT[a] = (ALT[a] || []).concat(w.filter((b) => b !== a));
    }

    // "The Hoppers" typed for Hoppers: a "the", "a" or "an" typed first may not be in the title.
    // bare() is the typed words without it, or null. A row found only that way goes UNDER: just
    // below every row that has all the words as typed, so "a team" is still The A-Team first.
    const ARTICLE = { the: 1, a: 1, an: 1 };
    const bare = (toks) => (toks.length > 1 && ARTICLE[toks[0]] ? toks.slice(1) : null);
    const UNDER = { 100: 74, 95: 74, 90: 73, 85: 73, 80: 72, 75: 71, 60: 59, 50: 49 };

    // The title squeezed ("spider man" -> "spiderman") as r.sc, made once per row: Spider-Man,
    // Spiderman and "spider man" then line up. Where each word starts in it (r.sw) is only worked
    // out for a row the typed word is found in: most never need it.
    function squeezed(r) {
        if (r.sc === undefined) r.sc = r.tf.includes(' ') ? r.tf.replace(/ /g, '') : r.tf;
        return r.sc;
    }
    function starts(r) {
        if (r.sw === undefined) {
            const ws = [];
            let n = 0;
            for (const w of r.tf.split(' ')) { ws.push(n); n += w.length; }
            r.sw = ws;
        }
        return r.sw;
    }

    // Where tok starts a word in the squeezed title c (it may run on into the next words:
    // "breakingbad"), or is a whole word written another way ("2" for "ii"). -1 if not.
    // Most rows don't contain tok at all: one indexOf turns them away.
    function squeezedAt(c, r, tok, alts) {
        let i = c.indexOf(tok);
        if (i < 0 && !alts) return -1;
        const ws = starts(r);
        for (; i >= 0; i = c.indexOf(tok, i + 1)) if (ws.includes(i)) return i;
        if (alts) for (const a of alts) {
            for (let k = 0; k < ws.length; k++) {
                const end = k + 1 < ws.length ? ws[k + 1] : c.length;
                if (end - ws[k] === a.length && c.startsWith(a, ws[k])) return ws[k];
            }
        }
        return -1;
    }

    // Exact > starts with (each again without the title's own "the", just under) > every word starts a title word (in order, then any order)
    // > substrings in the title > tags/keywords (nhl, smx, category). 0 = no match.
    // Spaces and punctuation don't count: "breakingbad" and "spider man" are exact too.
    function score(r, qf, toks, qc = qf.replace(/ /g, ''), alts = toks.map((tok) => ALT[tok])) {
        const t = r.tf;
        if (t === qf) return 100;
        if (t.startsWith(qf)) return 90;
        const c = squeezed(r);
        if (c === qc) return 100;
        if (c.startsWith(qc)) return 90;
        // The title's own "the", "a" or "an" doesn't count against it: "departed" is The Departed,
        // right under a title that is just Departed, and above the Yearly Departeds.
        const lead = t.startsWith('the ') ? 3 : t.startsWith('an ') ? 2 : t.startsWith('a ') ? 1 : 0;
        if (lead) {
            if (t.startsWith(qf, lead + 1)) return t.length === lead + 1 + qf.length ? 95 : 85;
            if (c.startsWith(qc, lead)) return c.length === lead + qc.length ? 95 : 85;
        }
        let pos = -1, end = -1, ordered = true, all = true;
        for (let n = 0; n < toks.length; n++) {
            const tok = toks[n];
            let i = squeezedAt(c, r, tok, alts[n]);
            // "spider man" typed for Spiderman: this word carries on where the last one ended.
            if (i < 0 && end >= 0 && c.startsWith(tok, end)) i = end;
            if (i < 0) { all = false; break; }
            if (i < pos) ordered = false;
            pos = i;
            end = i + tok.length;
        }
        if (all) return ordered ? 80 : 75;
        if (toks.every((tok) => tok.length > 2 && t.includes(tok))) return 60;
        if (toks.every((tok) => wordAt(r.af, tok) >= 0)) return 50;
        return 0;
    }

    // Typos, word by word (the way Algolia and Meilisearch do it): each typed word is corrected
    // against the words that really are in this catalog, and a row needs every word. uFuzzy
    // can't do this: it locks each word's first letter and won't change a short word at all,
    // so "seep space nine" never reached Deep Space Nine.
    // The catalog's words, made once: {rows of each word, the words by length, a cache}.
    // With `ms` it works that long and comes back, null until it's all made: the page makes it a
    // little at a time when nobody's typing. Without, it's finished there and then.
    function wordIndex(prep, ms) {
        if (prep.words) return prep.words;
        const w = prep.wording || (prep.wording = { rows: new Map(), byLen: [], fixable: new Set(), n: 0 });
        const { rows, byLen, fixable } = w, all = prep.rows, began = ms ? Date.now() : 0;
        for (; w.n < all.length; w.n++) {
            if (ms && !(w.n & 127) && Date.now() - began >= ms) return null;
            const n = w.n, r = all[n];
            // Only the title's words get corrected to. Tags count when they're typed right.
            const title = r.tf.split(' '), inTitle = title.length, words = r.k ? title.concat(fold(r.k).split(' ')) : title;
            for (let at = 0; at < words.length; at++) {
                const word = words[at];
                if (!word) continue;
                let l = rows.get(word);
                if (!l) rows.set(word, (l = []));
                if (l[l.length - 1] !== n) l.push(n);
                if (at < inTitle && !fixable.has(word) && /^[a-z]+$/.test(word)) {
                    fixable.add(word);
                    (byLen[word.length] = byLen[word.length] || []).push(word);
                }
            }
        }
        delete prep.wording;
        return (prep.words = { rows, byLen, cache: new Map() });
    }

    // Edits (a wrong, missing, extra or swapped letter) from a to b, or to the start of b when
    // `prefix` (the word still being typed). More than max comes back as max + 1.
    let d0 = new Int32Array(64), d1 = new Int32Array(64), d2 = new Int32Array(64);
    function edits(a, b, max, prefix) {
        const la = a.length, lb = prefix ? Math.min(b.length, la + max) : b.length;
        if (Math.abs(la - lb) > max || la > 60 || lb > 60) return max + 1;
        for (let j = 0; j <= lb; j++) d1[j] = j;
        for (let i = 1; i <= la; i++) {
            const ca = a.charCodeAt(i - 1);
            d0[0] = i;
            let best = i;
            for (let j = 1; j <= lb; j++) {
                const cb = b.charCodeAt(j - 1);
                let v = Math.min(d1[j - 1] + (ca === cb ? 0 : 1), d1[j] + 1, d0[j - 1] + 1);
                if (i > 1 && j > 1 && ca === b.charCodeAt(j - 2) && a.charCodeAt(i - 2) === cb) v = Math.min(v, d2[j - 2] + 1);
                d0[j] = v;
                if (v < best) best = v;
            }
            if (best > max) return max + 1;
            const t = d2; d2 = d1; d1 = d0; d0 = t;
        }
        if (!prefix) return Math.min(d1[lb], max + 1);
        let best = max + 1;
        for (let j = 0; j <= lb; j++) if (d1[j] < best) best = d1[j];
        return best;
    }

    // What a typed word could be: Map(catalog word -> edits, plus flags). A word under six
    // letters or a two-letter fix is a guess (RISKY): "seep" could be deep, keep, seen or
    // sleep. A changed first letter (FIRST) always counts against a row.
    const RISKY = 16, FIRST = 32, EDITS = 15;
    function spellings(idx, tok, last) {
        const key = (last ? '.' : ' ') + tok;
        let out = idx.cache.get(key);
        if (out) return out;
        if (idx.cache.size > 400) idx.cache.clear();
        idx.cache.set(key, (out = new Map()));
        if (idx.rows.has(tok)) out.set(tok, 0);
        for (const a of ALT[tok] || []) if (idx.rows.has(a)) out.set(a, 0);
        for (const [w] of idx.rows) if (w.length > tok.length && w.startsWith(tok)) out.set(w, 0);
        const len = tok.length;
        if (len < 3 || !/^[a-z]+$/.test(tok)) return out;
        const max = len < 8 ? 1 : 2, prefix = last && len >= 4;
        const top = prefix ? idx.byLen.length - 1 : Math.min(len + max, idx.byLen.length - 1);
        for (let n = Math.max(len - max, 1); n <= top; n++) {
            for (const w of idx.byLen[n] || []) {
                if (out.has(w)) continue;
                const e = edits(tok, w, max, prefix);
                if (e > max) continue;
                // Three letters: only a wrong letter or two swapped, never a longer word.
                if (len === 3 && n !== 3) continue;
                const other = w[0] !== tok[0];
                out.set(w, e + (other ? FIRST : 0) + (len < 6 || (e > 1 && len < 10) ? RISKY : 0));
            }
        }
        return out;
    }

    // "seepspace": two catalog words run together. null if tok isn't.
    function splitWord(idx, tok) {
        if (tok.length < 6 || idx.rows.has(tok)) return null;
        for (let i = tok.length - 3; i >= 3; i--) if (idx.rows.has(tok.slice(0, i)) && idx.rows.has(tok.slice(i))) return [tok.slice(0, i), tok.slice(i)];
        return null;
    }

    // Rows holding every typed word, some of them misspelled. Returns Map(score -> rows).
    function typoRows(prep, typed, skip) {
        const idx = wordIndex(prep);
        const found = rowsFor(prep, idx, typed, skip);
        if (found.size) return found;
        const toks = typed.flatMap((t) => splitWord(idx, t) || [t]);
        return toks.length > typed.length ? rowsFor(prep, idx, toks, skip) : found;
    }

    function rowsFor(prep, idx, toks, skip) {
        const sp = toks.map((t, n) => spellings(idx, t, n === toks.length - 1));
        // Walk the rarest word's rows, and check the other words on each of them.
        let start = -1, fewest = Infinity;
        sp.forEach((m, n) => {
            let c = 0;
            for (const [w] of m) c += idx.rows.get(w).length;
            if (c < fewest) { fewest = c; start = n; }
        });
        const found = new Map();
        if (!fewest) return found;
        const candidates = new Set();
        for (const [w] of sp[start]) for (const n of idx.rows.get(w)) candidates.add(n);
        for (const n of candidates) {
            const r = prep.rows[n];
            if (skip.has(r)) continue;
            const title = r.tf.split(' '), words = r.k ? title.concat(fold(r.k).split(' ')) : title;
            let total = 0, risky = false, anchor = false, ok = true, pos = -1, ordered = true, off = 0;
            const used = new Set(); // two typed words can't both be the same title word
            for (let t = 0; t < toks.length; t++) {
                let best = -1, at = -1;
                for (let w = 0; w < words.length; w++) {
                    const c = sp[t].get(words[w]);
                    if (c !== undefined && !used.has(w) && (best < 0 || (c & EDITS) < (best & EDITS))) { best = c; at = w; }
                }
                if (best < 0) { ok = false; break; }
                used.add(at);
                const e = best & EDITS, len = toks[t].length;
                if (best & RISKY) risky = true;
                else if (len >= (e ? 6 : 4) && at < title.length) anchor = true;
                total += e;
                if (best & FIRST) off++;
                if (at < pos) ordered = false;
                pos = at;
            }
            // A guess needs another word to back it up.
            if (!ok || !total || (risky && !anchor) || total > Math.min(toks.length + 1, 3)) continue;
            const s = 40 - total * 4 - off * 2 - (ordered ? 0 : 1);
            let b = found.get(s);
            if (!b) found.set(s, (b = []));
            b.push(r);
        }
        return found;
    }

    // Would search find `text` (already folded) for these words? For short lists (sports games).
    function hasWords(text, qf) {
        if (!qf) return true;
        const toks = qf.split(' ');
        return score({ tf: text, af: text }, qf, toks) >= 50;
    }

    // Which of these folded texts have the words, some misspelled? For short lists (sports
    // games) when nothing matched as typed.
    function closeTexts(texts, qf) {
        const hits = new Set();
        if (qf.length < 3) return hits;
        const prep = { rows: [...new Set(texts)].map((t) => ({ tf: t })) };
        for (const b of typoRows(prep, qf.split(' '), new Set()).values()) for (const r of b) hits.add(r.tf);
        return hits;
    }

    // prep: {rows: [{tf, af, x, id, ...}], hay: [tf...], squeezed: [squeezed(r)...]} (made
    // when the catalog loads, not on the first keystroke). Returns up to `limit` matching
    // rows, best first, with .total = how many matched in all and .matched = every
    // non-fuzzy match. `pool` restricts the scan: when the query only grew ("res" ->
    // "resi"), its matches are a subset of the previous query's .matched.
    function rank(prep, q, { fuzzy = null, plays = {}, showAll = false, cmp = null, limit = Infinity, pool = null } = {}) {
        const qf = fold(q);
        if (!prep || !qf) return Object.assign([], { total: 0, matched: [] });
        const toks = qf.split(' '), qc = qf.replace(/ /g, ''), alts = toks.map((tok) => ALT[tok]);
        const rest = bare(toks), restQf = rest && rest.join(' '), restQc = rest && rest.join(''), restAlts = rest && rest.map((tok) => ALT[tok]);
        const buckets = new Map();
        let total = 0;
        const matched = [];
        for (const r of pool || prep.rows) {
            let s = score(r, qf, toks, qc, alts);
            if (rest && s < 75) s = Math.max(s, UNDER[score(r, restQf, rest, restQc, restAlts)] || 0);
            if (!s) continue;
            matched.push(r);
            let b = buckets.get(s);
            if (!b) buckets.set(s, (b = []));
            b.push(r);
            total++;
        }
        // Typos go underneath, and only when no row has all the words: "the beat" is a title,
        // so it shouldn't also bring up The Bear.
        const seen = new Set([].concat(...buckets.values()));
        const close = qf.length >= 3 && ![...buckets.keys()].some((s) => s > 70);
        const fixTypos = () => {
            // Without the "the" too ("the hopers"), a little lower.
            for (const [words, less] of rest ? [[toks, 0], [rest, 0.5]] : [[toks, 0]]) {
                for (const [s, b] of typoRows(prep, words, seen)) {
                    buckets.set(s - less, (buckets.get(s - less) || []).concat(b));
                    total += b.length;
                    for (const r of b) seen.add(r);
                }
            }
        };
        // One word has too many neighbors ("davd": dad, dave, david): uFuzzy, stricter about
        // letters, goes first and fixing it word by word only fills in when that found little.
        // With more words, the other words keep it honest, so fixing them goes first.
        if (close && toks.length > 1) fixTypos();
        // Everything else that's close ("resdent", "kraken oiler"): uFuzzy.
        if (fuzzy && total < 40 && qf.length >= 3) {
            prep.squeezed = prep.squeezed || prep.rows.map(squeezed);
            const b = [];
            const add = (hay, q) => {
                const idxs = fuzzy.filter(hay, q) || [];
                for (let i = 0; i < idxs.length && b.length < 200; i++) {
                    const r = prep.rows[idxs[i]];
                    if (!seen.has(r)) { seen.add(r); b.push(r); }
                }
            };
            // One word typed: the squeezed titles find its typos, run-together or not
            // ("spidrman" in "spiderman", "batmn" in "batmanbegins").
            if (qf === qc) add(prep.squeezed, qc);
            else {
                add(prep.hay, qf);
                // Typed apart, written together, and a typo too: only when nothing else turned up.
                if (!total && !b.length) add(prep.squeezed, qc);
            }
            if (b.length) { buckets.set(qf === qc ? 38 : 10, b); total += b.length; }
        }
        if (close && toks.length === 1 && total < 10) fixTypos();
        // pk: the copy an EPGenius list picked (the server's live catalog, with a list added).
        const within = (a, b) => (a.x - b.x) || ((plays[b.id] || 0) - (plays[a.id] || 0)) || ((b.pk || 0) - (a.pk || 0))
            || (cmp ? cmp(a, b) : 0) || (a.tf.length - b.tf.length);
        // Sort only the buckets needed to fill `limit` (typing "r" can match tens of thousands).
        const out = [];
        for (const s of [...buckets.keys()].sort((a, b) => b - a)) {
            if (out.length >= limit) break;
            const b = buckets.get(s).sort(within);
            for (const r of b) {
                if (out.length >= limit) break;
                // Other languages only show up when there's little else.
                if (showAll || !r.x || total < 5) out.push(r);
            }
        }
        out.total = total;
        out.matched = matched;
        return out;
    }

    // rank() with the "query only grew" shortcut, remembered per catalog.
    function searcher() {
        const last = new WeakMap();
        return (prep, q, opts) => {
            if (!prep) return Object.assign([], { total: 0, matched: [] });
            const qf = fold(q), prev = last.get(prep);
            // Not when the last word has another spelling: "doctor" finds "Dr" rows "docto" didn't.
            // Nor when "the" just became "the h": that now finds rows with no "the" in them.
            // Nor when the last word just reached three letters: from there it's also looked for
            // inside words ("par" in Departed), which "pa" wasn't.
            const toks = qf.split(' '), loose = !!bare(toks), n = toks[toks.length - 1].length;
            const pool = prev && prev.qf && qf.startsWith(prev.qf) && !ALT[toks[toks.length - 1]] && prev.loose === loose
                && (prev.n > 2 || n < 3) ? prev.matched : null;
            const res = rank(prep, q, Object.assign({}, opts, { pool }));
            last.set(prep, { qf, matched: res.matched, loose, n });
            return res;
        };
    }

    // Where the typed words are in a title as it's shown, so the page can light them up: why the
    // row is there. [[from, to], ...] over `text` itself (not its folded copy), each word found
    // the ways score() finds it: starting a word, squeezed ("spiderman" over Spider-Man), carried
    // on from the last word, another spelling ("2" for II), inside a word ("parted"), or a typo.
    // Words found only in tags light nothing. Only for the rows drawn (150 at most), never the
    // catalog, so it costs nothing while typing (timed in engine.test.js).
    function marks(text, q) {
        const qf = fold(q);
        if (!text || !qf) return [];
        // The title folded the way fold() does it, keeping where each letter came from.
        let f = '';
        const from = [], to = [];
        const put = (x, a, b) => {
            if (x === ' ' && (!f || f.endsWith(' '))) return;
            f += x; from.push(a); to.push(b);
        };
        for (let j = 0, n; j < text.length; j += n) {
            n = text.codePointAt(j) > 0xffff ? 2 : 1;
            const ch = text.slice(j, j + n), word = ch === '&' || ch === '+'; // " and ", " plus "
            if (word) put(' ', j, j);
            for (const x of fold(ch) || ' ') put(x, j, j + n);
            if (word) put(' ', j + n, j + n);
        }
        if (f.endsWith(' ')) f = f.slice(0, -1);
        // The squeezed copy, and where each of its letters is in f.
        let c = '';
        const cf = [], ws = new Set();
        for (let i = 0; i < f.length; i++) {
            if (f[i] === ' ') continue;
            if (i === 0 || f[i - 1] === ' ') ws.add(c.length);
            cf.push(i);
            c += f[i];
        }
        const toks = qf.split(' '), lead = toks.length > 1 && ARTICLE[toks[0]];
        const found = [];
        let end = -1; // where the last word ended, in c
        const inC = (i, len) => { found.push([cf[i], cf[i + len - 1] + 1]); end = i + len; };
        const inF = (i, len) => { found.push([i, i + len]); end = cf.indexOf(i + len - 1) + 1 || -1; };
        for (let n = 0; n < toks.length; n++) {
            const tok = toks[n], len = tok.length;
            let i = wordAt(f, tok);
            if (i >= 0) { inF(i, len); continue; }
            if (n === 0 && lead) continue; // "the hoppers": the title may have no "the"
            const alt = (ALT[tok] || []).find((a) => wordAt(f + ' ', a + ' ') >= 0);
            if (alt) { inF(wordAt(f + ' ', alt + ' '), alt.length); continue; }
            for (i = c.indexOf(tok); i >= 0 && !ws.has(i); i = c.indexOf(tok, i + 1));
            if (i < 0 && end >= 0 && c.startsWith(tok, end)) i = end;
            if (i >= 0) { inC(i, len); continue; }
            if (len > 2 && (i = f.indexOf(tok)) >= 0) { inF(i, len); continue; }
            // A typo: the title word it's closest to, whole.
            if (len < 3 || !/^[a-z]+$/.test(tok)) continue;
            const max = len < 8 ? 1 : 2, last = n === toks.length - 1 && len >= 4;
            let at = 0, best = null;
            for (const w of f.split(' ')) {
                const e = w.length >= 3 ? edits(tok, w, max, last) : max + 1;
                if (e <= max && (!best || e < best[2])) best = [at, w.length, e];
                at += w.length + 1;
            }
            if (best) inF(best[0], best[1]);
        }
        // Back onto the title as shown; two marks with only spaces or punctuation between are one
        // ("Breaking Bad", "Spider-Man").
        const out = [];
        for (const [a, b] of found.map(([a, b]) => [from[a], to[b - 1]]).sort((x, y) => x[0] - y[0])) {
            const prev = out[out.length - 1];
            if (prev && (a <= prev[1] || !/[\p{L}\p{N}]/u.test(text.slice(prev[1], a)))) prev[1] = Math.max(prev[1], b);
            else out.push([a, b]);
        }
        return out;
    }

    const api = { fold, wordAt, squeezed, starts, wordIndex, score, hasWords, closeTexts, rank, searcher, marks };
    if (typeof module !== 'undefined') module.exports = api;
    else root.engine = api;
})(this);
