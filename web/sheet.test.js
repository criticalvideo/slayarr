// The game sheet's rows (web/sheet.js): node web/sheet.test.js
const assert = require('assert');
const fs = require('fs');
const path = require('path');
const { rows, draw, color, plain, hasScores } = require('./sheet.js');

const labels = (rs) => rs.map((r) => (r.k ? (r.note ? `${r.k} (${r.note})` : r.k) : r.t));
const row = (rs, k) => rs.find((r) => (r.k || r.t) === k);

const game = { st: 'pre', a: 'BAL', h: 'CLE', po: [71, 4], o: 'BAL -3 · O/U 41.5', ml: ['-166', '+140'] };
const sheet = {
    tv: ['CBS', 'Paramount+'], win: [62, 38], open: ['BAL -6.5 · O/U 44.5', ['-298', '+240']], bets: { ml: [97, 3, 86, 14], sp: [40, 60, 55, 45], ou: [56, 44, 64, 36] },
    wx: '46° Showers · gusts 24 mph', at: 'Huntington Bank Field', src: { win: 'espn' },
    a: { start: [{ n: 'T. Huntley', p: 'QB', note: 'for L. Jackson', pic: 'img/huntley.png' }], last: 'WWLWL',
        out: [{ n: 'L. Jackson', p: 'QB', st: 'Out', why: 'Hamstring', back: '2026-11-22', pic: 'img/lamar.png' }, { n: 'K. Hamilton', p: 'S', st: 'Questionable', why: 'Ankle' }] },
    h: { start: [{ n: 'D. Gabriel', p: 'QB' }], last: 'LLLWL', out: [{ n: 'M. Garrett', p: 'DE', st: 'Doubtful' }] },
};

// Legacy raw sheet -> compact grouped rows (Market -> Form -> Starters -> Injuries -> Footer).
let r = rows(game, sheet);
assert.deepStrictEqual(labels(r), ['TO WIN (ESPN’s pick)', 'PLAYOFF (to make it)', 'OPENED', 'PUBLIC BETTING', 'LAST 5', 'QB', 'INJURIES', 'footer']);
assert.strictEqual(row(r, 'TO WIN').t, 'bar');
assert.deepStrictEqual([row(r, 'TO WIN').a, row(r, 'TO WIN').h], [{ v: '62%', pct: 62 }, { v: '38%', pct: 38 }]);
assert.strictEqual(row(r, 'OPENED').parts[1][0], '41.5'); // moved O/U highlighted
assert.strictEqual(row(r, 'PUBLIC BETTING').t, 'table');
assert.deepStrictEqual(row(r, 'PUBLIC BETTING').rows.map((x) => x.lbl), ['BAL to win', 'CLE to cover', 'Over 41.5']);
assert.deepStrictEqual(row(r, 'PUBLIC BETTING').rows[0].vals, [{ v: '97%', pct: 97 }, { v: '86%', pct: 86 }]);
assert.strictEqual(row(r, 'INJURIES').a[0].st, 'Out');
assert.strictEqual(row(r, 'INJURIES').a[1].st, 'Quest');
assert.strictEqual(row(r, 'INJURIES').h[0].st, 'Doubt');
assert.deepStrictEqual(row(r, 'footer').items, ['Huntington Bank Field', 'CBS · Paramount+', '46° Showers · gusts 24 mph']);

// /odds off hides all lines-gated rows; head: true inserts team abbrs above first sided row.
assert.deepStrictEqual(labels(rows(game, sheet, { lines: false })), ['LAST 5', 'QB', 'INJURIES', 'footer']);
r = rows(game, sheet, { head: true });
assert.deepStrictEqual([r[0].t, r[0].a, r[0].h, r[1].k], ['head', 'BAL', 'CLE', 'TO WIN']);
assert.ok(!rows(game, { tv: ['CBS'], src: {} }, { head: true, lines: false }).some((x) => x.t === 'head'));
// Unchanged line emits no OPENED row.
assert.ok(!row(rows({ ...game, o: 'BAL -6.5 · O/U 44.5', ml: ['-298', '+240'] }, sheet), 'OPENED'));
assert.ok(!row(rows({ st: 'pre', a: 'EDM', h: 'PHI', o: 'EDM -155 · O/U 6.5', ml: ['-155', '+130'] }, { open: ['O/U 6.5', ['-155', '+130']] }), 'OPENED'));

// Goalies & soccer lineups.
r = rows({ st: 'pre', a: 'EDM', h: 'PHI' }, { a: { start: [{ n: 'T. Jarry', p: 'G' }] }, h: { start: [{ n: 'D. Vladar', p: 'G', ok: true, pic: 'img/v.png' }] }, win: [58, 42], src: { win: 'line' } });
assert.strictEqual(row(r, 'IN GOAL').h[0].st, 'Confirmed');
assert.strictEqual(row(r, 'TO WIN').note, 'from line');
r = rows({ st: 'pre', a: 'FUL', h: 'MNC' }, { win: [14, 68, 19], h: { xi: ['Trafford', 'Dias'], fm: '4-3-3' } });
assert.strictEqual(row(r, 'TO WIN').note, 'draw 19%');
assert.strictEqual(row(r, 'LINEUP').nofaces, true);

// Before sheet arrives: TV footer if known; nothing otherwise.
assert.deepStrictEqual(rows({ ...game, tv: ['CBS'] }, null), [{ t: 'footer', items: ['CBS'] }]);
assert.deepStrictEqual(rows(game, null), []);

// Server-driven `d.rows`: passes through directly, filters by gate, ignores unknown row types.
const serverSheet = {
    rows: [
        { t: 'bar', g: 'mkt', gate: 'lines', k: 'TO WIN', a: { v: '69%', pct: 69 }, h: { v: '31%', pct: 31 } },
        { t: 'pair', g: 'form', gate: 'lines_live_scores', k: 'PLAYER PROPS', a: { n: 'Brunson', pic: 'img/jb.png', sub: '24 pts', hl: '3 more for 27' } },
        { t: 'text', g: 'form', k: 'SERIES', v: 'NY leads 2–0' },
        { t: 'future_widget', g: 'form', k: 'UNKNOWN' },
        { t: 'footer', items: ['Smoothie King Center'] },
    ],
};
assert.deepStrictEqual(labels(rows({ st: 'in', a: 'NY', h: 'NO' }, serverSheet, { lines: true, scores: true })), ['TO WIN', 'PLAYER PROPS', 'SERIES', 'footer']);
assert.deepStrictEqual(labels(rows({ st: 'in', a: 'NY', h: 'NO' }, serverSheet, { lines: true, scores: false })), ['TO WIN', 'SERIES', 'footer']);
assert.deepStrictEqual(labels(rows({ st: 'in', a: 'NY', h: 'NO' }, serverSheet, { lines: false, scores: true })), ['SERIES', 'footer']);

// The player passes scores for live and finished games: RUN / KEY PLAY (gate "scores") show then, and hide without.
const scoreSheet = { rows: [
    { t: 'text', g: 'form', gate: 'scores', k: 'RUN', v: '12-2 run' },
    { t: 'text', g: 'form', gate: 'scores', k: 'KEY PLAY', v: 'Brunson steal' },
    { t: 'text', g: 'form', k: 'SERIES', v: 'NY leads 2-0' },
] };
assert.deepStrictEqual(labels(rows({ st: 'in', a: 'NY', h: 'NO' }, scoreSheet, { lines: true, scores: true })), ['RUN', 'KEY PLAY', 'SERIES']);
assert.deepStrictEqual(labels(rows({ st: 'pre', a: 'NY', h: 'NO' }, scoreSheet, { lines: true, scores: false })), ['SERIES']);

// Races: grid, session order, odds.
const race = { st: 'pre', race: true };
const vegas = { tv: ['ESPN'], grid: ['L. Norris', 'G. Russell'], odds: [['Max Verstappen', '+167'], ['Lando Norris', '+641']] };
assert.deepStrictEqual(labels(rows(race, vegas)), ['GRID', 'ODDS', 'footer']);
assert.deepStrictEqual(labels(rows(race, vegas, { lines: false })), ['GRID', 'footer']);
assert.deepStrictEqual(labels(rows({ st: 'post', race: true }, { order: ['M. Verstappen', 'L. Norris'], grid: ['L. Norris'] })), ['RESULT']);
const ord = (st, ses) => labels(rows({ st, race: true }, { order: ['M. Verstappen'], ...(ses ? { ses } : {}) }))[0];
assert.deepStrictEqual(['Race', 'Sprint', 'Qualifying', 'Sprint Qualifying', 'Practice 2', ''].map((s) => ord('in', s)),
    ['POSITIONS', 'POSITIONS', 'QUALI ORDER', 'QUALI ORDER', 'FASTEST LAPS', 'ORDER']);
assert.deepStrictEqual(['Race', 'Qualifying', 'Practice 1'].map((s) => ord('post', s)), ['RESULT', 'QUALIFYING', 'FASTEST LAPS']);

// Color scale.
assert.deepStrictEqual([color(0), color(10), color(50), color(90), color(100)], ['#e45858', '#e45858', '#dee458', '#58e464', '#58e464']);

// Trends: margins + split merged in spark, prop gating, rest & series.
const trendSheet = {
    series: 'CLE leads 2–1 · Last: CLE 112–105',
    a: { margins: [8, -4, 0, 12, -1], last: 'WLWWL', split: 'Road 9–3', rest: 'Back-to-back', prop: 'Mitchell · 25+ pts · 3 of last 5' },
    h: { last: 'LLLWL', split: 'Home 14–2', rest: '3d rest', prop: 'Brunson · 25+ pts · 22 at 20:41 UTC' },
};
r = rows({ st: 'pre', a: 'CLE', h: 'NYK' }, trendSheet);
assert.deepStrictEqual(labels(r), ['PLAYER PROPS', 'LAST 5 (Oldest → Latest)', 'REST', 'HEAD TO HEAD']);
assert.deepStrictEqual(row(r, 'LAST 5').a, { m: [8, -4, 0, 12, -1], rec: '2–2–1', split: 'Road 9–3' });
assert.deepStrictEqual(row(r, 'LAST 5').h, { last: 'LLLWL', split: 'Home 14–2' });
assert.deepStrictEqual(row(r, 'REST').a, { n: 'Back-to-back' });
assert.strictEqual(row(r, 'HEAD TO HEAD').v, 'CLE leads 2–1 · Last: CLE 112–105');

// Live PROP fails closed unless scores are visibly shown.
assert.deepStrictEqual(labels(rows({ st: 'in', a: 'CLE', h: 'NYK' }, trendSheet)), ['LAST 5 (Oldest → Latest)', 'REST', 'HEAD TO HEAD']);
assert.deepStrictEqual(labels(rows({ st: 'in', a: 'CLE', h: 'NYK' }, trendSheet, { lines: true, scores: true })), ['PLAYER PROPS', 'LAST 5 (Oldest → Latest)', 'REST', 'HEAD TO HEAD']);
assert.deepStrictEqual(labels(rows({ st: 'in', a: 'CLE', h: 'NYK' }, trendSheet, { lines: false, scores: true })), ['LAST 5 (Oldest → Latest)', 'REST', 'HEAD TO HEAD']);

// Caller score-visibility paths.
const liveWithScores = { st: 'in', a: { abbr: 'CLE', score: 78 }, h: { abbr: 'NYK', score: 76 } };
const liveNoScores = { st: 'in', a: { abbr: 'CLE' }, h: { abbr: 'NYK' } };
assert.strictEqual(hasScores(liveWithScores, true), true);
assert.strictEqual(hasScores(liveWithScores, false), false);
assert.strictEqual(hasScores(liveNoScores, true), false);
for (const [file, re] of [
    ['index.html', /gameSheet\.rows\([^\n]*scores:\s*gameSheet\.hasScores\(/],
    ['player/index.html', /gameSheet\.rows\([^\n]*scores:\s*g\.st === 'in' \|\| g\.st === 'post'/],
    ['app.js', /gameSheet\.rows\([^\n]*scores:\s*g\.st === 'in' \|\| g\.st === 'post'/],
]) {
    if (file === 'app.js' && !fs.existsSync(path.join(__dirname, file))) continue; // the phone apps' own file
    const src = fs.readFileSync(path.join(__dirname, file), 'utf8');
    assert.match(src, re, `${file} must pass explicit score visibility to gameSheet.rows`);
}

// plain() resolves pic URLs (including pair.more) and pre-computes #rrggbb colors for native apps.
const pr = plain(rows({ st: 'in', a: 'NY', h: 'NO' }, serverSheet, { lines: true, scores: true }), (ref) => `https://feed/${ref}`);
assert.strictEqual(row(pr, 'TO WIN').a.color, color(69));
assert.strictEqual(row(pr, 'PLAYER PROPS').a.pic, 'https://feed/img/jb.png');

const moreRow = {
    t: 'pair', g: 'form', k: 'PLAYER PROPS', help: 'Featured player props.',
    a: { n: 'Pastrnak', pic: 'img/pasta.png', sub: 'Anytime goal' },
    h: { n: 'Hughes', pic: 'img/hughes.png', sub: 'Anytime goal' },
    more: {
        a: [{ n: 'Marchand', pic: 'img/marchand.png', sub: 'Anytime goal' }, { n: 'Zacha', sub: 'Anytime goal' }],
        h: [{ n: 'Bratt', pic: 'img/bratt.png', sub: 'Anytime goal' }],
    },
};
const prMore = plain([moreRow], (ref) => `https://feed/${ref}`);
assert.strictEqual(prMore[0].a.pic, 'https://feed/img/pasta.png');
assert.strictEqual(prMore[0].more.a[0].pic, 'https://feed/img/marchand.png');
assert.strictEqual(prMore[0].more.a[1].pic, undefined);
assert.strictEqual(prMore[0].more.h[0].pic, 'https://feed/img/bratt.png');

// draw(): consecutive rows with same `g` share one .grp box; signed bars stay accessible.
function mockEl(tag) {
    const listeners = {};
    const node = {
        tag, className: '', textContent: '', attrs: {}, style: {}, children: [],
        get childNodes() { return this.children; },
        setAttribute(k, v) { this.attrs[k] = String(v); },
        appendChild(c) { this.children.push(c); return c; },
        append(...xs) { this.children.push(...xs); },
        replaceChildren(...xs) { this.children = xs; },
        addEventListener(ev, fn) { (listeners[ev] ||= []).push(fn); },
        fire(ev, e = { stopPropagation() { this.stopped = true; } }) {
            for (const fn of listeners[ev] || []) fn(e);
            return e;
        },
    };
    return node;
}
const root = mockEl('div');
root.ownerDocument = { createElement: mockEl };
draw(root, r);
assert.strictEqual(root.children.length, 1); // all 4 rows share g: 'form' -> 1 compact box!
assert.strictEqual(root.children[0].className, 'grp');
assert.strictEqual(root.children[0].children.length, 4);
const sparkRow = root.children[0].children[1];
const bars = sparkRow.children[1].children[0].children[0]; // .spark-grid -> .spark-col.a -> .bars
assert.strictEqual(bars.className, 'bars');
assert.strictEqual(bars.attrs.role, 'img');
assert.deepStrictEqual(bars.children.map((b) => b.className), ['bar w', 'bar l', 'bar d', 'bar w', 'bar l']);

// draw(): pair.more renders collapsed accordion and toggle stops propagation so parent help does not flip.
const accRoot = mockEl('div');
accRoot.ownerDocument = { createElement: mockEl };
draw(accRoot, [moreRow], (ref) => `https://feed/${ref}`);
const pairNode = accRoot.children[0].children[0];
assert.ok(pairNode.className.includes('has-help'));
const moreBox = pairNode.children.find((c) => c.className === 'pair-more');
const toggleBtn = pairNode.children.find((c) => c.className === 'pair-toggle');
assert.ok(moreBox && toggleBtn);
assert.strictEqual(moreBox.hidden, true);
assert.strictEqual(moreBox.children.length, 2); // zipped max(2, 1) rows
assert.strictEqual(toggleBtn.textContent, 'Show 3 more ▾');
assert.strictEqual(toggleBtn.attrs['aria-expanded'], 'false');
const ev1 = toggleBtn.fire('click');
assert.strictEqual(ev1.stopped, true);
assert.strictEqual(moreBox.hidden, false);
assert.strictEqual(toggleBtn.textContent, 'Show fewer ▴');
assert.strictEqual(toggleBtn.attrs['aria-expanded'], 'true');
assert.ok(pairNode.children.includes(moreBox)); // parent help did not replaceChildren
const ev2 = toggleBtn.fire('click');
assert.strictEqual(ev2.stopped, true);
assert.strictEqual(moreBox.hidden, true);
assert.strictEqual(toggleBtn.textContent, 'Show 3 more ▾');
assert.strictEqual(toggleBtn.attrs['aria-expanded'], 'false');

// list: cols 1 keeps its fields through plain(), wraps in a span, and `more` toggles without firing the parent help.
const scoreRow = {
    t: 'list', g: 'form', gate: 'scores', cols: 1, k: 'SCORING', help: 'Every goal.',
    list: [['P3 2:10', 'BOS · Pastrnak (Marchand) (2–1)'], ['P1 9:59', 'NYR · Zibanejad (1–0)']],
    more: [['P1 3:00', 'BOS · Zacha (0–0)']],
};
const prList = plain([scoreRow], (ref) => ref);
assert.strictEqual(prList[0].cols, 1);
assert.deepStrictEqual(prList[0].more, scoreRow.more);
const listRoot = mockEl('div');
listRoot.ownerDocument = { createElement: mockEl };
draw(listRoot, [scoreRow]);
const listNode = listRoot.children[0].children[0];
const c1 = listNode.children.find((c) => c.className === 'cols c1');
const lm = listNode.children.find((c) => c.className === 'cols c1 list-more');
const lt = listNode.children.find((c) => c.className === 'pair-toggle');
assert.ok(c1 && lm && lt);
assert.ok(!c1.children.includes(lm)); // a sibling of .cols, never inside it
assert.strictEqual(c1.children[0].children[1].tag, 'span');
assert.strictEqual(lm.hidden, true);
assert.strictEqual(lt.textContent, 'Show 1 more ▾');
assert.strictEqual(lt.fire('click').stopped, true);
assert.strictEqual(lm.hidden, false);
assert.strictEqual(lt.textContent, 'Show fewer ▴');
assert.ok(listNode.children.includes(lm));
lt.fire('click');
assert.strictEqual(lm.hidden, true);
// a plain race list (no cols, no more) is unchanged: two columns, bare text, no toggle
const raceRoot = mockEl('div');
raceRoot.ownerDocument = { createElement: mockEl };
draw(raceRoot, [{ t: 'list', g: 'form', k: 'GRID', list: [['1', 'Verstappen']] }]);
const raceNode = raceRoot.children[0].children[0];
assert.ok(raceNode.children.some((c) => c.className === 'cols'));
assert.ok(!raceNode.children.some((c) => /c1|list-more|pair-toggle/.test(c.className)));
assert.strictEqual(raceNode.children.find((c) => c.className === 'cols').children[0].children[1], 'Verstappen');

// Malformed optional fields ignored without throwing.
const weird = rows({ st: 'pre', a: 'CLE', h: 'NYK' }, { a: { margins: 'junk', split: 5, prop: 7, last: 9 }, h: { margins: [1e9, -1e9, Infinity], split: '   ', prop: {} } });
assert.deepStrictEqual(labels(weird), ['LAST 2 (Oldest → Latest)']);
const weirdRoot = mockEl('div');
weirdRoot.ownerDocument = { createElement: mockEl };
draw(weirdRoot, weird);
assert.strictEqual(weirdRoot.children.length, 1);

console.log('the game sheet: all rows as expected');

/*
 * Offline local fixture instructions for Frank (SPORTS cards + More panel + shared player sheet):
 *
 * 1. One new folder per run, so nothing is shared with other runs: feed/ is the fixture feed's web root
 *    (only the files below), data/ the indexer's, and the clip sits beside them. No upstream network needed.
 *      R="$(mktemp -d "${TMPDIR:-/tmp}/slayarr-sheet.XXXXXX")" && [ -n "$R" ] && export R && mkdir -p "$R/feed/sheet" "$R/data" && echo "$R"
 *    Nothing printed means mktemp failed: stop there (R is empty, and nothing was made).
 *    In each other terminal, set R to the path that printed first: export R=/the/printed/path
 *
 *    $R/feed/index.json (set "free": 0 to test non-Premium gating):
 *      {"free":4102444800,"sheets":true,"leagues":{"nba":{"label":"NBA","kind":"team","teams":"teams.json","schedule":"schedule.json","live":"live.json"}}}
 *
 *    $R/feed/teams.json:
 *      {"teams":{"nba:5":{"name":"Cleveland Cavaliers","names":["Cavaliers","Cavs"],"abbr":"CLE"},"nba:18":{"name":"New York Knicks","names":["Knicks"],"abbr":"NYK"}}}
 *
 *    $R/feed/schedule.json (replace <TODAY_EPOCH> with a timestamp today, e.g. `date +%s`):
 *      {"games":[
 *        {"id":"nba:1","t":<TODAY_EPOCH+7200>,"st":"pre","tv":"ESPN","a":{"id":"nba:5","rec":"18–6","streak":"W6"},"h":{"id":"nba:18","rec":"14–10","streak":"L2"}},
 *        {"id":"nba:2","t":<TODAY_EPOCH-1800>,"st":"in","tv":"ESPN","a":{"id":"nba:5"},"h":{"id":"nba:18"}},
 *        {"id":"nba:3","t":<TODAY_EPOCH-1800>,"st":"in","tv":"ESPN","a":{"id":"nba:5"},"h":{"id":"nba:18"}}
 *      ]}
 *
 *    $R/feed/live.json (nba:2 has scores + note; nba:3 has note with NO scores):
 *      {"games":{
 *        "nba:2":{"st":"in","d":"Q3 4:12","note":"CLE trailed by 14 in 2nd, now up 2","a":{"score":78},"h":{"score":76}},
 *        "nba:3":{"st":"in","d":"Q1 9:00","note":"must stay hidden without scores"}
 *      }}
 *
 *    $R/feed/sheet/nba:1.json (mixed margins + LAST 5 fallback + zero draw + split + pregame prop):
 *      {"tv":["ESPN"],"a":{"margins":[8,-4,0,12,-1],"last":"WLWWL","split":"Road 9–3","prop":"Mitchell · 25+ pts · 3 of last 5"},"h":{"last":"LLLWL","split":"Home 14–2"}}
 *
 *    $R/feed/sheet/nba:2.json (live prop — visible on nba:2 card, hidden on player):
 *      {"tv":["ESPN"],"a":{"margins":[8,-4,0,12,-1],"split":"Road 9–3","prop":"Mitchell · 25+ pts · 22 at 20:41 UTC"},"h":{"margins":[-2,6,3,-5,4],"split":"Home 14–2"}}
 *
 *    $R/feed/sheet/nba:3.json (same live prop — must stay hidden on scoreless nba:3 card):
 *      {"tv":["ESPN"],"a":{"margins":[8,-4,0,12,-1],"split":"Road 9–3","prop":"Mitchell · 25+ pts · 22 at 20:41 UTC"},"h":{"last":"LLLWL","split":"Home 14–2"}}
 *
 *    A test clip (ffmpeg's own pattern and tone; nothing downloaded):
 *      ffmpeg -nostdin -v error -f lavfi -i testsrc=size=640x360:rate=30 -f lavfi -i sine -t 120 -c:v libx264 -pix_fmt yuv420p -c:a aac -movflags +faststart "$R/clip.mp4"
 *      ffmpeg -nostdin -v error -i "$R/clip.mp4" -c copy -f mpegts "$R/clip.ts"
 *
 *    Three terminals from the repo root (R set in each), all on 127.0.0.1. The fake provider's login is
 *    tester / secret; its "US: ESPN" channels are what the games match. FAKE_TS: live .m3u8 links (both apps
 *    ask for those) get HLS of the clip; the second argument answers every other /cdn/ link with the MP4 (the
 *    web player below). The empty data/ copies XTREAM_* into sources.json once; localtest is a throwaway admin key.
 *      python3 -m http.server 8765 -b 127.0.0.1 -d "$R/feed"
 *      FAKE_TS="$R/clip.ts" python3 indexer/tests/fake_xtream.py 8010 "$R/clip.mp4"
 *      cd indexer && LISTEN=127.0.0.1:9193 WEB_DIR=../web DATA_DIR="$R/data" \
 *        ADMIN_KEY=localtest SPORTS_FEED=http://127.0.0.1:8765 SPORTS_DEFAULT=nba \
 *        XTREAM_URL=http://127.0.0.1:8010 XTREAM_USER=tester XTREAM_PASS=secret python3 server.py
 *    Check: curl -s 'http://127.0.0.1:9193/idx/sports/nba?key=localtest' lists nba:1-3, each with "s": [a channel].
 *
 * 2. Surface 1 — SPORTS cards & More panel (web/index.html, test at 375px phone width and desktop):
 *    - Server mode: open http://127.0.0.1:9193/tv/#key=localtest (saves the key), then SPORTS -> NBA.
 *    - Apps with no server (alone mode), signed in to the fake provider:
 *        iOS simulator:     xcrun simctl launch booted red.fission.slayarr -connect none \
 *                             -provider 'http://127.0.0.1:8010/get.php?username=tester&password=secret' -feed http://127.0.0.1:8765
 *        Android emulator:  adb reverse tcp:8010 tcp:8010 && adb reverse tcp:8765 tcp:8765
 *                           adb shell am start -n red.fission.slayarr/.MainActivity --ez standalone true \
 *                             --es provider "'http://127.0.0.1:8010/get.php?username=tester&password=secret'" --es feed http://127.0.0.1:8765
 *    - Verify:
 *      * nba:1 shows `18–6 W6` / `14–10 L2`; `more ▾` shows PROP, FORM signed bars (with 0-draw midline tick and aria-label) on away + LAST 5 fallback on home, and SPLIT.
 *      * nba:2 shows live scores, `.lnote` ("CLE trailed by 14..."), and `more ▾` shows live PROP + FORM + SPLIT.
 *      * nba:3 (no scores) hides `.lnote` AND hides live PROP in `more ▾` even with odds on.
 *      * Run `/odds off`: PROP hides on nba:1 and nba:2; FORM and SPLIT remain visible.
 *      * Set `"free": 0` in $R/feed/index.json: live scores, `.lnote`, and gated sheet rows hide.
 *    - Before step 3, undo both: `/odds on`, and `"free": 4102444800` back in $R/feed/index.json. The indexer
 *      reads the feed every 15 s: wait until curl -s 'http://127.0.0.1:9193/idx/config?key=localtest' says
 *      "premium": true, then reload http://127.0.0.1:9193/tv/ once (the player reads the config it saves).
 *
 * 3. Surface 2 — Shared player sheet (web/player/index.html and native app.js):
 *    - Web player (after the key is saved, step 2), the clip played straight from the fake provider:
 *      http://127.0.0.1:9193/tv/player/?url=http%3A%2F%2F127.0.0.1%3A8010%2Fcdn%2Fclip.mp4&mode=direct&game=%7B%22id%22%3A%22nba%3A1%22%2C%22st%22%3A%22pre%22%2C%22a%22%3A%22CLE%22%2C%22h%22%3A%22NYK%22%2C%22sheet%22%3A1%7D
 *      (`#gs` empty everywhere: "free" in $R/feed/index.json has passed, so /idx/config says "premium": false.)
 *      Verify `#gs` renders PROP, FORM signed bars, and SPLIT; press `O` (Show odds off) -> PROP hides, FORM & SPLIT remain.
 *    - Open again with `nba:2` and `"st":"in"` (`game=%7B%22id%22%3A%22nba%3A2%22%2C%22st%22%3A%22in%22%2C%22a%22%3A%22CLE%22%2C%22h%22%3A%22NYK%22%2C%22sheet%22%3A1%7D`):
 *      Verify `#gs` hides live PROP (player never shows live scores) while still rendering FORM and SPLIT.
 *    - Native player (the apps launched as in step 2): SPORTS -> NBA, play a game (its ESPN channel plays the clip's HLS), and confirm
 *      `plain()` renders coloured W/L/D parts + record for FORM, SPLIT, pregame PROP, and hides live PROP.
 */
