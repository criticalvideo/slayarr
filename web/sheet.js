// A game's sheet as compact, server-driven rows: the feed's /sheet/GAME.json emits `rows` using
// a small set of layout primitives (bar, text, table, pair, spark, people, list, footer) with
// optional `g` (group id: consecutive rows share one hairline-divided box) and `gate` (lines /
// scores / lines_live_scores). New stats ship from the feed with no app rebuild.
//
// When talking to an older feed with no `rows` array, rows() builds the same compact rows from
// the raw fields. Shared by the SPORTS list, the web player, and native apps via plain().
// Pure tests: `node web/sheet.test.js`.
(function (root) {
    const START = { QB: 'QB', G: 'IN GOAL', SP: 'PITCHING' };
    const WONT_PLAY = new Set(['Out', 'Injured Reserve', 'Suspension', 'Doubtful']);
    const KNOWN = new Set(['bar', 'text', 'table', 'pair', 'spark', 'people', 'list', 'footer', 'head']);
    const SIDED = new Set(['bar', 'pair', 'spark', 'people']);
    const mlText = (ml) => (!ml ? '' : ml[2] ? `${ml[0]} D${ml[2]} ${ml[1]}` : `${ml[0]} ML ${ml[1]}`);
    const lineText = (o, ml) => (ml ? (o || '').replace(/^\S+ [+-]\d{3,}(?: · |$)/, '') : o || '');
    const both = (o, ml) => [lineText(o, ml), mlText(ml)].filter(Boolean).join(' · ');
    const shortDay = (iso) => new Date(iso + 'T12:00:00').toLocaleDateString([], { month: 'short', day: 'numeric' });

    function allow(r, g, lines, scores) {
        if (!r || typeof r !== 'object' || !KNOWN.has(r.t)) return false;
        if (r.gate === 'lines' && !lines) return false;
        if (r.gate === 'scores' && !scores) return false;
        if (r.gate === 'lines_live_scores' && (!lines || (g && g.st === 'in' && !scores))) return false;
        return true;
    }

    // Build the compact rows from raw legacy fields (used when an older feed omits `d.rows`).
    function fromLegacy(g, d) {
        const out = [];
        const tv = (d && d.tv) || g.tv || [];
        if (g.race) {
            if (d.grid && g.st === 'pre') out.push({ t: 'list', g: 'race', k: 'GRID', list: d.grid.map((n, i) => [`${i + 1}`, n]) });
            const ses = d.ses || '', live = g.st === 'in';
            const k = /Practice/.test(ses) ? 'FASTEST LAPS' : /Qualifying/.test(ses) ? (live ? 'QUALI ORDER' : 'QUALIFYING')
                : live ? (ses ? 'POSITIONS' : 'ORDER') : 'RESULT';
            if (d.order) out.push({ t: 'list', g: 'race', k, list: d.order.map((n, i) => [`${i + 1}`, n]) });
            if (d.odds) out.push({ t: 'list', g: 'race', gate: 'lines', k: 'ODDS', list: d.odds.map(([n, ml]) => [ml, n]) });
            if (tv.length) out.push({ t: 'footer', items: [tv.join(' · ')] });
            return out;
        }
        const A = d.a || {}, H = d.h || {};
        const an = g.a || 'Away', hn = g.h || 'Home';

        // 1. Market: TO WIN, PLAYOFF, OPENED, PUBLIC BETTING
        if (d.win && d.win.length >= 2 && d.win[0] != null && d.win[1] != null) {
            const from = { line: 'from line', espn: 'ESPN’s pick' }[(d.src || {}).win] || '';
            const note = [d.win[2] != null ? `draw ${d.win[2]}%` : '', from].filter(Boolean).join(' · ');
            out.push({
                t: 'bar', g: 'mkt', gate: 'lines', k: 'TO WIN', ...(note ? { note } : {}),
                help: 'Implied win chance from the moneyline with the sportsbook’s cut removed (or ESPN’s projection when available).',
                a: { v: `${d.win[0]}%`, pct: d.win[0] }, h: { v: `${d.win[1]}%`, pct: d.win[1] },
            });
        }
        const po = g.po || [];
        if (po[0] != null || po[1] != null) {
            out.push({
                t: 'bar', g: 'mkt', gate: 'lines', k: 'PLAYOFF', note: 'to make it',
                ...(po[0] != null ? { a: { v: `${po[0]}%`, pct: po[0] } } : {}),
                ...(po[1] != null ? { h: { v: `${po[1]}%`, pct: po[1] } } : {}),
            });
        }
        if (d.open) {
            const op = both(d.open[0], d.open[1]), cur = both(g.o, g.ml);
            if (op && op !== cur) {
                const m1 = op.match(/O\/U\s+(\d+(?:\.\d+)?)/), m2 = cur.match(/O\/U\s+(\d+(?:\.\d+)?)/);
                let parts;
                if (m1 && m2 && m1[1] !== m2[1]) {
                    const end = m1.index + m1[0].length;
                    parts = [[op.slice(0, end) + ' → ', 0], [m2[1], 1]];
                    if (end < op.length) parts.push([op.slice(end), 0]);
                }
                out.push({ t: 'text', g: 'mkt', gate: 'lines', k: 'OPENED', v: op, ...(parts ? { parts } : {}) });
            }
        }
        if (d.bets) {
            const trows = [];
            const addBet = (b, lbl) => {
                if (!b || b.length < 2) return;
                const i = b[0] >= b[1] ? 0 : 1;
                const vals = [{ v: `${b[i]}%`, pct: b[i] }];
                if (b[i + 2] != null) vals.push({ v: `${b[i + 2]}%`, pct: b[i + 2] });
                trows.push({ lbl: lbl(i), vals });
            };
            addBet(d.bets.ml, (i) => `${i ? hn : an} to win`);
            addBet(d.bets.sp, (i) => `${i ? hn : an} to cover`);
            addBet(d.bets.ou, (i) => {
                const m = (g.o || '').match(/O\/U\s+(\d+(?:\.\d+)?)/);
                return m ? `${i ? 'Under' : 'Over'} ${m[1]}` : (i ? 'Under' : 'Over');
            });
            if (trows.length) {
                const hasMoney = trows.some((r) => r.vals.length > 1);
                out.push({
                    t: 'table', g: 'mkt', gate: 'lines', k: 'PUBLIC BETTING',
                    help: '% BETS is the share of all tickets placed (a $5 bet counts the same as a $5,000 bet). % MONEY is the share of total dollars wagered — when % money is much higher than % bets, bigger bettors are on that side.',
                    cols: hasMoney ? ['% BETS', '% MONEY'] : ['% BETS'], rows: trows,
                });
            }
        }

        // 2. Props + Form/Split + Rest + Series
        const parseProp = (s) => {
            if (typeof s.prop !== 'string' || !s.prop.trim()) return null;
            const ps = s.prop.trim().split(' · ');
            return { n: ps[0], ...(ps[1] ? { sub: ps[1] } : {}), ...(ps[2] ? { sub2: ps[2] } : {}) };
        };
        const pa = parseProp(A), ph = parseProp(H);
        if (pa || ph) out.push({ t: 'pair', g: 'form', gate: 'lines_live_scores', k: 'PLAYER PROPS', ...(pa ? { a: pa } : {}), ...(ph ? { h: ph } : {}) });

        const mkSpark = (s) => {
            const m = Array.isArray(s.margins) ? s.margins.filter((v) => typeof v === 'number' && Number.isFinite(v)) : [];
            const split = typeof s.split === 'string' && s.split.trim() ? s.split.trim() : null;
            if (m.length) {
                const w = m.filter((v) => v > 0).length, l = m.filter((v) => v < 0).length, dr = m.length - w - l;
                return { m, rec: dr ? `${w}–${l}–${dr}` : `${w}–${l}`, ...(split ? { split } : {}) };
            }
            if (typeof s.last === 'string' && s.last) return { last: s.last, ...(split ? { split } : {}) };
            return split ? { split } : null;
        };
        const sa = mkSpark(A), sh = mkSpark(H);
        if (sa || sh) {
            const hasBars = !!((sa && sa.m) || (sh && sh.m));
            const hasLast = !!((sa && sa.last) || (sh && sh.last));
            if (hasBars || hasLast) {
                const n = hasBars ? Math.max((sa && sa.m ? sa.m.length : 0), (sh && sh.m ? sh.m.length : 0)) : 5;
                out.push({ t: 'spark', g: 'form', k: `LAST ${n}`, ...(hasBars ? { note: 'Oldest → Latest' } : {}), ...(sa ? { a: sa } : {}), ...(sh ? { h: sh } : {}) });
            } else {
                out.push({ t: 'pair', g: 'form', k: 'SPLIT', ...(sa ? { a: { n: sa.split } } : {}), ...(sh ? { h: { n: sh.split } } : {}) });
            }
        }
        if (A.rest || H.rest) out.push({ t: 'pair', g: 'form', k: 'REST', ...(A.rest ? { a: { n: A.rest } } : {}), ...(H.rest ? { h: { n: H.rest } } : {}) });
        if (d.series) out.push({ t: 'text', g: 'form', k: 'HEAD TO HEAD', v: d.series });

        // 3. Starters & Lineups
        if ((A.start && A.start.length) || (H.start && H.start.length)) {
            const pos = [A, H].map((s) => s.start && s.start[0] && s.start[0].p).find(Boolean);
            const mkS = (items) => (items || []).map((p) => ({
                n: p.n, ...(p.pic ? { pic: p.pic } : {}),
                ...(p.ok ? { st: 'Confirmed', tone: 'ok' } : { x: p.note || (p.p !== 'QB' ? 'Probable' : '') }),
            }));
            out.push({ t: 'people', g: 'start', k: START[pos] || 'STARTING', a: mkS(A.start), h: mkS(H.start) });
        }
        if ((A.xi && A.xi.length) || (H.xi && H.xi.length)) {
            const mkXi = (s) => (s.xi ? [...(s.fm ? [{ n: s.fm, dim: true }] : []), ...s.xi.map((n) => ({ n }))] : []);
            out.push({ t: 'people', g: 'start', k: 'LINEUP', nofaces: true, a: mkXi(A), h: mkXi(H) });
        }

        // 4. Combined Injuries (Out/Doubtful first, then Questionable)
        if ((A.out && A.out.length) || (H.out && H.out.length)) {
            const mkInj = (items) => [...(items || [])].sort((x, y) => (WONT_PLAY.has(x.st) ? 0 : 1) - (WONT_PLAY.has(y.st) ? 0 : 1)).map((h) => {
                const st = h.st === 'Doubtful' ? 'Doubt' : WONT_PLAY.has(h.st) ? 'Out' : 'Quest';
                const tone = WONT_PLAY.has(h.st) ? 'out' : 'q';
                const x = [h.p, (h.why || '').toLowerCase()].filter(Boolean).join(' · ');
                const tip = h.back ? `${h.st} · due back ${shortDay(h.back)}` : h.st;
                return { n: h.n, st, tone, ...(x ? { x } : {}), ...(h.pic ? { pic: h.pic } : {}), ...(tip ? { tip } : {}) };
            });
            out.push({ t: 'people', g: 'inj', k: 'INJURIES', a: mkInj(A.out), h: mkInj(H.out) });
        }

        // 5. Footer: Venue · TV · Weather
        const foot = [d.at, tv.join(' · '), d.wx].filter(Boolean);
        if (foot.length) out.push({ t: 'footer', items: foot });
        return out;
    }

    function rows(g, d, opts) {
        const lines = !opts || opts.lines !== false, scores = !!(opts && opts.scores);
        if (!d) {
            const tv = (g && g.tv) || [];
            return tv.length ? [{ t: 'footer', items: [tv.join(' · ')] }] : [];
        }
        const raw = Array.isArray(d.rows) ? d.rows : fromLegacy(g, d);
        const out = raw.filter((r) => allow(r, g, lines, scores));
        if (opts && opts.head) {
            const first = out.findIndex((r) => SIDED.has(r.t));
            if (first >= 0) out.splice(first, 0, { t: 'head', a: g.a || '', h: g.h || '' });
        }
        return out;
    }

    // A chance or a share as a colour: red at 10% or less, amber in the middle, green at 90%+.
    function color(pct) {
        const h = Math.min(1, Math.max(0, (pct - 10) / 80)) * 125, s = 0.72, l = 0.62, a = s * Math.min(l, 1 - l);
        const part = (n) => { const k = (n + h / 30) % 12; return Math.round(255 * (l - a * Math.max(-1, Math.min(k - 3, 9 - k, 1)))); };
        return '#' + [part(0), part(8), part(4)].map((v) => v.toString(16).padStart(2, '0')).join('');
    }

    // plain(rows, pic) -> rows for native screens (iOS GameSheet.swift, Android GameSheet.kt)
    // with nothing left to compute: every picture a full URL, every pct pre-colored as "#rrggbb".
    function plain(rs, pic) {
        const img = (ref) => (ref && pic ? pic(ref) : ref);
        const formParts = (letters) => letters.split('').map((ch) => [ch, ch === 'W' ? color(100) : ch === 'L' ? color(0) : null]);
        return (rs || []).map((r) => {
            if (r.t === 'bar') {
                const side = (s) => (s ? { ...s, ...(s.pct != null ? { color: color(s.pct) } : {}) } : undefined);
                return { ...r, ...(r.a ? { a: side(r.a) } : {}), ...(r.h ? { h: side(r.h) } : {}) };
            }
            if (r.t === 'table') {
                return {
                    ...r,
                    rows: (r.rows || []).map((tr) => ({
                        ...tr,
                        vals: (tr.vals || []).map((v) => ({ ...v, ...(v.pct != null ? { color: color(v.pct) } : {}) })),
                    })),
                };
            }
            if (r.t === 'pair') {
                const side = (s) => (s ? { ...s, ...(s.pic ? { pic: img(s.pic) } : {}) } : undefined);
                const out = { ...r, ...(r.a ? { a: side(r.a) } : {}), ...(r.h ? { h: side(r.h) } : {}) };
                if (r.more && typeof r.more === 'object') {
                    const ma = Array.isArray(r.more.a) ? r.more.a.map(side).filter(Boolean) : [];
                    const mh = Array.isArray(r.more.h) ? r.more.h.map(side).filter(Boolean) : [];
                    if (ma.length || mh.length) out.more = { a: ma, h: mh };
                    else delete out.more;
                }
                return out;
            }
            if (r.t === 'spark') {
                const side = (s) => {
                    if (!s) return undefined;
                    const letters = Array.isArray(s.m) ? s.m.map((v) => (v > 0 ? 'W' : v < 0 ? 'L' : 'D')).join('') : (s.last || '');
                    return { ...s, ...(letters ? { parts: formParts(letters) } : {}) };
                };
                return { ...r, ...(r.a ? { a: side(r.a) } : {}), ...(r.h ? { h: side(r.h) } : {}) };
            }
            if (r.t === 'people') {
                const fix = (list) => (list || []).map((p) => {
                    const out = { n: p.n };
                    if (p.st) out.st = p.st;
                    if (p.tone) out.tone = p.tone;
                    if (p.x) out.x = p.x;
                    if (p.dim) out.dim = true;
                    if (p.pic) out.pic = img(p.pic);
                    return out;
                });
                return { ...r, a: fix(r.a), h: fix(r.h) };
            }
            return r;
        });
    }

    // draw(into, rows, pic): render the grouped compact sheet into `into` (class gs).
    function draw(into, rs, pic) {
        const doc = into.ownerDocument;
        const el = (tag, cls, text) => { const e = doc.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; return e; };
        const imgEl = (ref, size) => {
            const img = el('img');
            Object.assign(img, { alt: '', width: size, height: size, loading: 'lazy', decoding: 'async', referrerPolicy: 'no-referrer' });
            const src = ref && pic ? pic(ref) : '';
            if (src) { img.src = src; img.onerror = () => { img.removeAttribute('src'); }; }
            return img;
        };

        // Group consecutive rows sharing the same `g` into one bordered container.
        const groups = [];
        for (const r of rs || []) {
            if (!r || !r.t) continue;
            if (!r.g) { groups.push({ bare: true, rows: [r] }); continue; }
            const last = groups[groups.length - 1];
            if (last && !last.bare && last.key === r.g) last.rows.push(r);
            else groups.push({ key: r.g, rows: [r] });
        }

        const renderRow = (r) => {
            if (r.t === 'bar') {
                const wrap = el('div', 'grp-row row-bar');
                const top = el('div', 'bar-top');
                const va = el('div', 'va', r.a ? r.a.v : '');
                if (r.a && r.a.pct != null) va.style.color = color(r.a.pct);
                const k = el('div', 'k', r.k || '');
                if (r.note) k.appendChild(el('small', '', r.note));
                const vh = el('div', 'vh', r.h ? r.h.v : '');
                if (r.h && r.h.pct != null) vh.style.color = color(r.h.pct);
                top.append(va, k, vh);
                wrap.appendChild(top);
                if (r.a && r.h && r.a.pct != null && r.h.pct != null) {
                    const tr = el('div', 'track');
                    const sum = Math.max(1, r.a.pct + r.h.pct);
                    const ia = el('i'), ih = el('i');
                    ia.style.width = `${Math.round((r.a.pct / sum) * 100)}%`;
                    ia.style.background = color(r.a.pct);
                    ih.style.width = `${Math.round((r.h.pct / sum) * 100)}%`;
                    ih.style.background = color(r.h.pct);
                    tr.append(ia, ih);
                    wrap.appendChild(tr);
                }
                return wrap;
            }
            if (r.t === 'text') {
                const wrap = el('div', 'grp-row row-text');
                wrap.appendChild(el('span', 'k', r.k || ''));
                const v = el('span', 'v');
                if (Array.isArray(r.parts)) {
                    for (const [s, hi] of r.parts) v.appendChild(hi ? el('span', 'hi', s) : el('span', '', s));
                } else v.textContent = r.v || '';
                wrap.appendChild(v);
                return wrap;
            }
            if (r.t === 'table') {
                const wrap = el('div', 'grp-row row-table');
                const cols = r.cols || [];
                const head = el('div', 'tbl-head' + (cols.length === 1 ? ' c1' : ''));
                head.appendChild(el('span', '', r.k || ''));
                for (const c of cols) head.appendChild(el('span', '', c));
                wrap.appendChild(head);
                for (const tr of r.rows || []) {
                    const line = el('div', 'tbl-row' + (cols.length === 1 ? ' c1' : ''));
                    line.appendChild(el('span', 'lbl', tr.lbl || ''));
                    for (const v of tr.vals || []) {
                        const cell = el('span', 'num', v.v || '');
                        if (v.pct != null) cell.style.color = color(v.pct);
                        line.appendChild(cell);
                    }
                    wrap.appendChild(line);
                }
                return wrap;
            }
            if (r.t === 'pair') {
                const wrap = el('div', 'grp-row row-pair');
                if (r.k) wrap.appendChild(el('div', 'pair-head', r.k));
                const cols = el('div', 'pair-cols');
                const mkSide = (s, cls) => {
                    const box = el('div', `pair-side ${cls}`);
                    if (!s) return box;
                    if (s.pic) box.appendChild(imgEl(s.pic, 24));
                    const info = el('div', 'pair-info');
                    info.appendChild(el('div', 'pair-name', s.n || ''));
                    if (s.sub) info.appendChild(el('div', 'pair-sub', s.sub));
                    if (s.hl) info.appendChild(el('div', 'pair-hl', s.hl));
                    if (s.sub2) info.appendChild(el('div', 'pair-sub', s.sub2));
                    box.appendChild(info);
                    return box;
                };
                cols.append(mkSide(r.a, 'sa'), mkSide(r.h, 'sh'));
                wrap.appendChild(cols);
                const ma = Array.isArray(r.more && r.more.a) ? r.more.a : [];
                const mh = Array.isArray(r.more && r.more.h) ? r.more.h : [];
                const extra = ma.length + mh.length;
                if (extra) {
                    const moreBox = el('div', 'pair-more');
                    moreBox.hidden = true;
                    const n = Math.max(ma.length, mh.length);
                    for (let i = 0; i < n; i++) {
                        const row = el('div', 'pair-cols');
                        row.append(mkSide(ma[i], 'sa'), mkSide(mh[i], 'sh'));
                        moreBox.appendChild(row);
                    }
                    const btn = el('button', 'pair-toggle', `Show ${extra} more ▾`);
                    btn.type = 'button';
                    btn.setAttribute('aria-expanded', 'false');
                    if (typeof btn.addEventListener === 'function') {
                        btn.addEventListener('click', (e) => {
                            e.stopPropagation();
                            const open = moreBox.hidden;
                            moreBox.hidden = !open;
                            btn.textContent = open ? 'Show fewer ▴' : `Show ${extra} more ▾`;
                            btn.setAttribute('aria-expanded', open ? 'true' : 'false');
                        });
                    }
                    wrap.append(moreBox, btn);
                }
                return wrap;
            }
            if (r.t === 'spark') {
                const wrap = el('div', 'grp-row row-spark');
                const head = el('div', 'spark-head');
                head.appendChild(el('span', '', r.k || 'FORM'));
                if (r.note) head.appendChild(el('small', '', r.note));
                wrap.appendChild(head);
                const grid = el('div', 'spark-grid');
                const allM = [...((r.a && r.a.m) || []), ...((r.h && r.h.m) || [])];
                const scale = Math.max(1, ...allM.map(Math.abs));
                const mkSide = (s, cls) => {
                    const col = el('div', `spark-col ${cls}`);
                    if (!s) return col;
                    if (Array.isArray(s.m) && s.m.length) {
                        const bars = el('div', 'bars');
                        const tip = `${s.rec || ''} · ${s.m.map((v) => (v > 0 ? `+${v}` : String(v))).join(', ')}`;
                        bars.setAttribute('role', 'img');
                        bars.setAttribute('aria-label', tip);
                        bars.title = tip;
                        for (const v of s.m) {
                            const slot = el('span', 'bar ' + (v > 0 ? 'w' : v < 0 ? 'l' : 'd'));
                            slot.setAttribute('aria-hidden', 'true');
                            const fill = el('i');
                            if (v !== 0) fill.style.height = `${Math.max(12, Math.round((Math.abs(v) / scale) * 50))}%`;
                            slot.appendChild(fill);
                            bars.appendChild(slot);
                        }
                        col.appendChild(bars);
                    } else if (s.last) {
                        const letters = el('div', 'letters');
                        for (const ch of s.last.split('')) {
                            const b = el('b', '', ch);
                            if (ch === 'W' || ch === 'L') b.style.color = color(ch === 'W' ? 100 : 0);
                            letters.append(b, ' ');
                        }
                        col.appendChild(letters);
                    }
                    const subParts = cls === 'sh'
                        ? [s.split ? el('span', '', s.split + (s.rec ? ' · ' : '')) : null, s.rec ? el('b', '', s.rec) : null]
                        : [s.rec ? el('b', '', s.rec) : null, s.split ? el('span', '', (s.rec ? ' · ' : '') + s.split) : null];
                    const clean = subParts.filter(Boolean);
                    if (clean.length) {
                        const sub = el('div', 'spark-sub');
                        sub.append(...clean);
                        col.appendChild(sub);
                    }
                    return col;
                };
                grid.append(mkSide(r.a, 'sa'), mkSide(r.h, 'sh'));
                wrap.appendChild(grid);
                return wrap;
            }
            if (r.t === 'people') {
                const wrap = el('div', 'grp-row row-people');
                if (r.k) wrap.appendChild(el('div', 'people-head', r.k));
                const grid = el('div', 'people-grid');
                const mkCol = (list, cls) => {
                    const col = el('div', `people-col ${cls}`);
                    for (const p of list || []) {
                        const row = el('div', 'person' + (p.dim ? ' dim' : ''));
                        if (p.tip) row.title = p.tip;
                        if (!r.nofaces) row.appendChild(imgEl(p.pic, 22));
                        const info = el('div', 'p-info');
                        info.appendChild(el('div', 'p-name', p.n || ''));
                        if (p.st || p.x) {
                            const sub = el('div', 'p-sub');
                            if (p.st) sub.appendChild(el('span', p.tone || '', p.st));
                            if (p.st && p.x) sub.appendChild(el('span', '', ' · '));
                            if (p.x) sub.appendChild(el('span', '', p.x));
                            info.appendChild(sub);
                        }
                        row.appendChild(info);
                        col.appendChild(row);
                    }
                    return col;
                };
                grid.append(mkCol(r.a, 'sa'), mkCol(r.h, 'sh'));
                wrap.appendChild(grid);
                return wrap;
            }
            if (r.t === 'list') {
                const wrap = el('div', 'grp-row row-list');
                if (r.k) wrap.appendChild(el('div', 'k', r.k));
                // cols: 1 is a single wrapping column (scoring, penalties); the default stays two columns (races).
                const single = r.cols === 1;
                const mkLine = ([lead, text]) => {
                    const line = el('div');
                    if (single) line.append(el('small', '', lead), el('span', '', text));
                    else line.append(el('small', '', lead), text);
                    return line;
                };
                const cols = el('div', single ? 'cols c1' : 'cols');
                for (const l of r.list || []) cols.appendChild(mkLine(l));
                wrap.appendChild(cols);
                const more = Array.isArray(r.more) ? r.more : [];
                if (more.length) {
                    const box = el('div', single ? 'cols c1 list-more' : 'cols list-more');
                    box.hidden = true;
                    for (const l of more) box.appendChild(mkLine(l));
                    const btn = el('button', 'pair-toggle', `Show ${more.length} more ▾`);
                    btn.type = 'button';
                    btn.setAttribute('aria-expanded', 'false');
                    if (typeof btn.addEventListener === 'function') {
                        btn.addEventListener('click', (e) => {
                            e.stopPropagation();
                            const open = box.hidden;
                            box.hidden = !open;
                            btn.textContent = open ? 'Show fewer ▴' : `Show ${more.length} more ▾`;
                            btn.setAttribute('aria-expanded', open ? 'true' : 'false');
                        });
                    }
                    wrap.append(box, btn);
                }
                return wrap;
            }
            if (r.t === 'footer') {
                const f = el('div', 'row-footer');
                const items = r.items || [];
                items.forEach((txt, i) => {
                    if (i > 0) f.appendChild(el('span', '', ' · '));
                    f.appendChild(i === 0 ? el('b', '', txt) : el('span', '', txt));
                });
                return f;
            }
            if (r.t === 'head') {
                const h = el('div', 'row-head');
                h.append(el('span', '', r.a || ''), el('span', '', r.h || ''));
                return h;
            }
            return null;
        };

        const kids = [];
        for (const grp of groups) {
            if (grp.bare) {
                const node = renderRow(grp.rows[0]);
                if (node) kids.push(node);
                continue;
            }
            const box = el('div', 'grp');
            for (const r of grp.rows) {
                const node = renderRow(r);
                if (!node) continue;
                if (typeof r.help === 'string' && r.help.trim() && typeof node.addEventListener === 'function') {
                    node.className += ' has-help';
                    let showingHelp = false, saved = null;
                    node.addEventListener('click', (ev) => {
                        ev.stopPropagation();
                        if (!showingHelp) {
                            saved = [...node.childNodes];
                            const box = el('div', 'help-box');
                            const top = el('div', 'help-top');
                            top.append(el('span', 'help-k', r.k || ''), el('span', 'help-back', 'tap to return'));
                            box.append(top, el('div', 'help-txt', r.help));
                            node.replaceChildren(box);
                            showingHelp = true;
                        } else {
                            node.replaceChildren(...saved);
                            showingHelp = false;
                        }
                    });
                }
                box.appendChild(node);
            }
            if (box.children.length) kids.push(box);
        }
        into.replaceChildren(...kids);
    }

    function hasScores(g, premium) {
        return premium !== false && !!(g && !g.r && g.a && g.h && g.a.score != null && g.h.score != null);
    }

    const api = { rows, draw, color, plain, hasScores };
    if (typeof module !== 'undefined') module.exports = api;
    else root.gameSheet = api;
})(this);
