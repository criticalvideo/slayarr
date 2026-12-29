// node search/engine.test.js — ranking checks plus a 150k-row speed test.
const assert = require('assert');
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const { fold, squeezed, hasWords, closeTexts, rank } = require('./engine.js');

const ctx = {};
vm.runInNewContext(fs.readFileSync(path.join(__dirname, 'ufuzzy.min.js'), 'utf8') + ';this.uFuzzy=uFuzzy;', ctx);
const uf = new ctx.uFuzzy({ intraMode: 1 });

function prep(rows) {
    for (const r of rows) {
        r.tf = fold(r.t);
        r.af = r.tf + ' ' + (r.k || '') + ' ' + fold(r.c || '');
        r.x = r.x ? 1 : 0;
    }
    return { rows, hay: rows.map((r) => r.tf), squeezed: rows.map(squeezed) };
}
const titles = (hits) => hits.map((r) => r.t);

const movies = prep([
    { id: 'a', t: 'The Residence' },
    { id: 'b', t: 'Resident Evil: Afterlife' },
    { id: 'c', t: 'Resident Evil' },
    { id: 'd', t: 'Evil Resident Returns' },
    { id: 'e', t: 'Resident Evil: El Huésped Maldito', x: 1 },
    { id: 'f', t: 'Presidents Day' },
]);

// "Resident": titles that start with it first, shortest first; word matches next.
assert.deepStrictEqual(titles(rank(movies, 'Resident')),
    ['Resident Evil', 'Resident Evil: Afterlife', 'Evil Resident Returns', 'Presidents Day']);
assert.ok(!titles(rank(movies, 'Resident')).includes('Resident Evil: El Huésped Maldito'), 'other-language rows are hidden when there are plenty of results');
assert.deepStrictEqual(titles(rank(movies, 'resident evil afterlife')), ['Resident Evil: Afterlife']);
assert.deepStrictEqual(titles(rank(movies, 'evil resident')).slice(0, 1), ['Evil Resident Returns']);
// Typo goes through uFuzzy.
assert.ok(titles(rank(movies, 'resdent evil', { fuzzy: uf })).includes('Resident Evil'), 'typo match');
// Accents and punctuation don't matter.
assert.ok(titles(rank(movies, 'huesped', { showAll: true })).includes('Resident Evil: El Huésped Maldito'));

// Spacing, hyphens and apostrophes don't matter: however the title is written, it's found.
const sloppy = prep([
    { id: 'sm', t: 'Spider-Man' },
    { id: 'sh', t: 'Spider-Man: Homecoming' },
    { id: 's2', t: 'Spider-Man 2' },
    { id: 'sv', t: 'Spiderman: Into the Spider Verse' },
    { id: 'bb', t: 'Breaking Bad' },
    { id: 'ba', t: 'Breaking Away' },
    { id: 'td', t: 'The Departed' },
    { id: 'oe', t: "Ocean's Eleven" },
    { id: 'xm', t: 'X-Men' },
    { id: 'we', t: 'WALL·E' },
    { id: 'r2', t: 'Rocky II' },
    { id: 'ds', t: 'Doctor Strange' },
    { id: 'fx', t: 'Fast & Furious' },
    { id: 'bm', t: 'Batman Begins' },
]);
const first = (q, opts) => titles(rank(sloppy, q, Object.assign({ fuzzy: uf }, opts)))[0];
for (const q of ['spiderman', 'Spider Man', 'spider-man', 'SPIDERMAN', 'spider  man'])
    assert.strictEqual(first(q), 'Spider-Man', `"${q}"`);
assert.strictEqual(first('spiderman homecoming'), 'Spider-Man: Homecoming');
assert.strictEqual(first('homecoming spiderman'), 'Spider-Man: Homecoming');
assert.strictEqual(first('spider man into the spiderverse'), 'Spiderman: Into the Spider Verse');
assert.strictEqual(first('spiderman 2'), 'Spider-Man 2');
for (const q of ['BreakingBad', 'breaking bad', 'breaking', 'breakingb', 'braking bad', 'breking bad'])
    assert.strictEqual(first(q), 'Breaking Bad', `"${q}"`);
for (const q of ['The Departed', 'departed', 'parted', 'thedeparted', 'the departd'])
    assert.strictEqual(first(q), 'The Departed', `"${q}"`);
for (const q of ['oceans eleven', 'oceans 11', "ocean's", 'oceanseleven']) assert.strictEqual(first(q), "Ocean's Eleven", `"${q}"`);
for (const q of ['xmen', 'x men', 'x-men']) assert.strictEqual(first(q), 'X-Men', `"${q}"`);
for (const q of ['walle', 'wall e', 'wall-e']) assert.strictEqual(first(q), 'WALL·E', `"${q}"`);
for (const q of ['rocky 2', 'rocky two', 'rocky ii']) assert.strictEqual(first(q), 'Rocky II', `"${q}"`);
for (const q of ['dr strange', 'doctor strange']) assert.strictEqual(first(q), 'Doctor Strange', `"${q}"`);
for (const q of ['new mexico state', 'new mexico st', 'newmexico st']) assert.ok(hasWords(fold('Jax State JXST New Mexico St NMSU ncaaf'), fold(q)), `"${q}"`);
for (const q of ['st louis', 'saint louis']) assert.ok(hasWords(fold('St. Louis Blues STL'), fold(q)), `"${q}"`);
assert.ok(!hasWords(fold('Kent State KENT Sacramento St SAC'), fold('utsa')));
for (const q of ['fast and furious', 'fast furious', 'fast & furious']) assert.strictEqual(first(q), 'Fast & Furious', `"${q}"`);
for (const q of ['spidrman', 'spiderma', 'batmn begins', 'batman begin']) assert.ok(first(q), `"${q}" finds something`);
assert.strictEqual(first('spidrman'), 'Spider-Man');
assert.strictEqual(first('batmn begins'), 'Batman Begins');
// Typing one letter at a time still works ("v" isn't mistaken for 5).
assert.ok(!titles(rank(sloppy, 'r')).includes('Spider-Man 2'));
// Squeezed matches start at a word: "anbegins" is no title's word.
assert.ok(!titles(rank(sloppy, 'anbegins')).includes('Batman Begins'));

// Typos, a word at a time. Every "it should have found that" goes here.
const typos = prep([
    { id: 'ds9', t: 'Star Trek: Deep Space Nine' }, { id: 'tng', t: 'Star Trek: The Next Generation' },
    { id: 'ds', t: 'Deep Impact' }, { id: 'sp', t: 'Space Jam' }, { id: 'kp', t: 'Keep the Change' }, { id: 'sl', t: 'Sleep Tight' },
    { id: 'bb', t: 'Breaking Bad' }, { id: 'got', t: 'Game of Thrones' }, { id: 'nm', t: 'Name of the Rose' },
    { id: 'jp', t: 'Jurassic Park' }, { id: 'pf', t: 'Pulp Fiction' }, { id: 'tb', t: 'The Bear' }, { id: 'tt', t: 'The Beat' },
    { id: 'in', t: 'Inception' }, { id: 'fg', t: 'Family Guy' }, { id: 'ss', t: 'Secret Santa' },
]);
const topTypo = (q) => titles(rank(typos, q, { fuzzy: uf }))[0];
for (const q of ['seep space nine', 'deep spce nine', 'deep spave 9', 'seep space 9', 'star trek seep space nine',
    'deepspace nien', 'nine seep space', 'seep spac']) assert.strictEqual(topTypo(q), 'Star Trek: Deep Space Nine', `"${q}"`);
assert.strictEqual(topTypo('breakng bsd'), 'Breaking Bad');
assert.strictEqual(topTypo('hame of thrones'), 'Game of Thrones');
assert.strictEqual(topTypo('jurrasic park'), 'Jurassic Park');
assert.strictEqual(topTypo('oulp fiction'), 'Pulp Fiction');
assert.strictEqual(topTypo('family gut'), 'Family Guy');
assert.strictEqual(topTypo('imception'), 'Inception');
// A guess needs another word behind it: one short word could be anything.
assert.ok(!titles(rank(typos, 'seep', { fuzzy: uf })).includes('Star Trek: Deep Space Nine'), '"seep" alone is not deep');
assert.deepStrictEqual(titles(rank(typos, 'hame', { fuzzy: uf })), []);
assert.deepStrictEqual(titles(rank(typos, 'hame of', { fuzzy: uf })), []);
// What's spelled right wins outright: The Bear doesn't tag along with The Beat.
assert.deepStrictEqual(titles(rank(typos, 'the beat', { fuzzy: uf })), ['The Beat']);
// A "the", "a" or "an" the title doesn't have: "The Hoppers" typed for Hoppers.
const articles = prep([
    { id: 'h', t: 'Hoppers' }, { id: 'g', t: 'The Grasshopper' }, { id: 'th', t: 'The Hopeful' }, { id: 'q', t: 'Quiet Place' },
    { id: 'at', t: 'The A-Team' }, { id: 'ta', t: 'Team America' }, { id: 'tb', t: 'The Bear' }, { id: 'tt', t: 'The Beat' },
    { id: 'd', t: 'The Departed' }, { id: 'ao', t: 'An Officer and a Gentleman' }, { id: 'o', t: 'Officer Down' },
]);
const art = (q) => titles(rank(articles, q, { fuzzy: uf }));
// (The Grasshopper is what it found before, as a near miss: it stays, underneath.)
assert.deepStrictEqual(art('the hoppers'), ['Hoppers', 'The Grasshopper']);
assert.deepStrictEqual(art('The Hoppers!'), ['Hoppers', 'The Grasshopper']);
assert.deepStrictEqual(art('thehoppers'), [], 'run together, "the" is part of the word');
assert.strictEqual(art('the hopers')[0], 'Hoppers', 'and a typo');
assert.deepStrictEqual(art('a quiet place'), ['Quiet Place']);
assert.deepStrictEqual(art('the quiet place'), ['Quiet Place']);
assert.deepStrictEqual(art('an officer'), ['An Officer and a Gentleman', 'Officer Down']);
// Titles that do have it stay first, the rest right under.
assert.deepStrictEqual(art('the hop'), ['The Hopeful', 'Hoppers', 'The Grasshopper']);
assert.deepStrictEqual(art('a team'), ['The A-Team', 'Team America']);
assert.deepStrictEqual(art('the beat'), ['The Beat']);
assert.deepStrictEqual(art('the departed'), ['The Departed']);
assert.deepStrictEqual(art('the'), ['The Bear', 'The Beat', 'The A-Team', 'The Hopeful', 'The Departed', 'The Grasshopper']);
// A title's own "the" doesn't count against it: "departed" is The Departed before the newer
// Yearly Departed (the page puts newer films first among equals), "office" is The Office.
const lead = prep([
    { id: 'y', t: 'Yearly Departed', y: 2021 }, { id: 'n', t: 'Nearly Departed', y: 2019 }, { id: 'd', t: 'The Departed', y: 2006 },
    { id: 'dd', t: 'Departed', y: 1990 }, { id: 'os', t: 'Office Space', y: 1999 }, { id: 'to', t: 'The Office', y: 2005 },
    { id: 'oc', t: 'Office Christmas Party', y: 2016 }, { id: 'sm', t: 'The Spider-Man Story', y: 2001 }, { id: 'as', t: 'Along Came a Spider', y: 2020 },
]);
const newer = (q) => titles(rank(lead, q, { fuzzy: uf, cmp: (a, b) => (b.y || 0) - (a.y || 0) }));
assert.deepStrictEqual(newer('departed'), ['Departed', 'The Departed', 'Yearly Departed', 'Nearly Departed']);
assert.deepStrictEqual(newer('depar'), ['Departed', 'The Departed', 'Yearly Departed', 'Nearly Departed']);
assert.deepStrictEqual(newer('office'), ['The Office', 'Office Christmas Party', 'Office Space']);
assert.deepStrictEqual(newer('offi'), ['Office Christmas Party', 'Office Space', 'The Office']);
assert.deepStrictEqual(newer('spiderman'), ['The Spider-Man Story'], 'squeezed too');
assert.strictEqual(newer('spider')[0], 'The Spider-Man Story');
assert.strictEqual(newer('a departed')[0], 'The Departed', 'the wrong one typed: still found');
// Nonsense finds nothing.
assert.deepStrictEqual(titles(rank(typos, 'xqzt vbnm', { fuzzy: uf })), []);
// The sports tab's short lists.
const games = ['alabama crimson tide bama auburn tigers aub ncaaf', 'utsa roadrunners utsa north texas mean green unt ncaaf'].map(fold);
assert.deepStrictEqual([...closeTexts(games, fold('alabma'))], [games[0]]);
assert.deepStrictEqual([...closeTexts(games, fold('roadrunnrs'))], [games[1]]);
assert.strictEqual(closeTexts(games, fold('xqzt')).size, 0);

const live = prep([
    { id: 'k', t: 'Kraken vs Oilers', k: 'edm edmonton hockey nhl sea seattle', c: 'NHL GAMES', ev: [0, 'NHL', 5] },
    { id: 's', t: 'RACEDAY LIVE: Seattle SMX', k: 'motocross supercross smx supermotocross', c: 'PEACOCK EVENTS' },
    { id: 'n', t: 'NHL Network', k: 'hockey nhl' },
    { id: 'e', t: 'ESPN' },
]);
assert.deepStrictEqual(titles(rank(live, 'nhl')), ['NHL Network', 'Kraken vs Oilers']);
assert.deepStrictEqual(titles(rank(live, 'kraken')), ['Kraken vs Oilers']);
assert.deepStrictEqual(titles(rank(live, 'supercross')), ['RACEDAY LIVE: Seattle SMX']);
assert.deepStrictEqual(titles(rank(live, 'seattle')).slice(0, 2), ['RACEDAY LIVE: Seattle SMX', 'Kraken vs Oilers']);

// Speed: 150k movie titles, a few queries, per keystroke.
const words = 'the of night dark star man love blood house last dead black war world city king game time life girl boy return rise fall red evil'.split(' ');
const big = [];
let seed = 7;
const rnd = (n) => { seed ^= seed << 13; seed ^= seed >>> 17; seed ^= seed << 5; return (seed >>> 0) % n; };
for (let i = 0; i < 150000; i++) {
    const n = 1 + rnd(4);
    big.push({ id: 'm' + i, t: Array.from({ length: n }, () => words[rnd(words.length)]).join(' ') + ' ' + (1950 + rnd(75)) });
}
big.push(...movies.rows, ...sloppy.rows.map(({ id, t }) => ({ id, t })));
const bigPrep = prep(big);
const typing = require('./engine.js').searcher();
require('./engine.js').wordIndex(bigPrep); // the page makes it when idle, not on a keystroke
for (const q of ['r', 're', 'res', 'resi', 'resident', 'resident evil', 'resdent evl', 'seep space nine', 'dark night', 'the', 'the r', 'the resident', 'the resident evil', 'the resdent evl']) {
    const t0 = process.hrtime.bigint();
    const hits = typing(bigPrep, q, { fuzzy: uf, limit: 400 });
    const ms = Number(process.hrtime.bigint() - t0) / 1e6;
    console.log(`${q.padEnd(14)} ${String(hits.total).padStart(6)} hits  ${ms.toFixed(1)} ms`);
}
// The shortcut must give the same answer as a full scan.
for (const q of ['res', 'resid', 'resident e', 'resident evil', 'spid', 'spider m', 'spiderman h', 'doc', 'docto',
    'doctor', 'doctor s', 'rocky', 'rocky i', 'rocky ii', 'b', 'breakingb', 'oceans', 'oceans 1', 'oceans 11',
    'th', 'the', 'the r', 'the resi', 'the resident e', 'a', 'a d', 'a dark n', 'p', 'pr', 'pre', 'presi', 'e', 'ev', 'evi', 'evil r', 'evil re', 'evil res']) {
    const a = titles(typing(bigPrep, q, { limit: 400 })), b = titles(rank(bigPrep, q, { limit: 400 }));
    assert.deepStrictEqual(a, b, `incremental search differs for "${q}"`);
}
// The words for typo fixing, made a little at a time (as the page does when it's idle), are the
// same as made in one go; and a typo typed before they're all made finishes them there and then.
{
    const E = require('./engine.js'), whole = prep(big), parts = prep(big), early = prep(big);
    E.wordIndex(whole);
    let turns = 0;
    while (!E.wordIndex(parts, 1)) turns++;
    assert.ok(turns > 0, 'the word index was never given back unfinished');
    assert.deepStrictEqual([...parts.words.rows], [...whole.words.rows]);
    assert.deepStrictEqual(parts.words.byLen, whole.words.byLen);
    assert.strictEqual(E.wordIndex(early, 1), null);
    assert.deepStrictEqual(titles(rank(early, 'seep space nine', { fuzzy: uf })), titles(rank(whole, 'seep space nine', { fuzzy: uf })));
    assert.ok(early.words && !early.wording);
}
// Folding leaves early for plain titles: the short way and the long way agree.
{
    const long = (s) => (s || '').normalize('NFKD').replace(/[\u0300-\u036f]/g, '').toLowerCase().replace(/&/g, ' and ').replace(/\+/g, ' plus ').replace(/[^a-z0-9]+/g, ' ').trim();
    for (const s of ['', null, undefined, 'already folded 2', 'The Departed', 'Amélie', 'İstanbul', 'ESPN+', 'Law & Order', "Ocean's 11", '  two  spaces ', 'ＦＵＬＬ ｗｉｄｔｈ', 'Ⅻ kings', 'ß', '日本語', 'x&y+z', 'tab\tsep', 'K\u212Alvin', 'trail ', ' lead', 'UPPER']) {
        assert.strictEqual(fold(s), long(s), `fold differs for ${JSON.stringify(s)}`);
    }
}
// What's lit up in a title shown in the list: why it's there. [brackets] are the marks.
{
    const { marks } = require('./engine.js');
    const lit = (text, q) => {
        let s = text;
        for (const [a, b] of marks(text, q).reverse()) s = s.slice(0, a) + '[' + s.slice(a, b) + ']' + s.slice(b);
        return s;
    };
    for (const [text, q, want] of [
        ['The Departed (2006)', 'parted', 'The De[parted] (2006)'],
        ['The Departed (2006)', 'departed', 'The [Departed] (2006)'],
        ['The Departed (2006)', 'the departed', '[The Departed] (2006)'],
        ['Departures', 'part', 'De[part]ures'],
        ['Breaking Bad', 'breaking bad', '[Breaking Bad]'],
        ['Breaking Bad: Original Minisodes', 'Breaking', '[Breaking] Bad: Original Minisodes'],
        ['Breaking Bad', 'breakingbad', '[Breaking Bad]'],
        ['Spider-Man: Homecoming', 'spiderman', '[Spider-Man]: Homecoming'],
        ['Spiderman 2', 'spider man', '[Spiderman] 2'],
        ["Ocean's Eleven", 'oceans eleven', "[Ocean's Eleven]"],
        ['Rocky II', 'rocky 2', '[Rocky II]'],
        ['Hoppers', 'the hoppers', '[Hoppers]'],
        ['Brother', 'the hoppers', 'Brother'],
        ['Fast & Furious', 'fast and furious', '[Fast & Furious]'],
        ['Amélie', 'amel', '[Amél]ie'],
        ['Deep Space Nine', 'seep space nine', '[Deep Space Nine]'],
        ['Resident Evil', 'resdent', '[Resident] Evil'],
        ['UTSA vs North Texas', 'utsa', '[UTSA] vs North Texas'],
        ['ESPN2', 'espn', '[ESPN]2'],
        ['Evil Resident Returns', 'resident evil', '[Evil Resident] Returns'],
        ['NHL 24/7', 'nhl', '[NHL] 24/7'],
        ['Monster Energy Supercross', 'smx', 'Monster Energy Supercross'],
        ['🎬 Movie Night', 'night', '🎬 Movie [Night]'],
        ['', 'x', ''],
        ['Anything', '', 'Anything'],
    ]) assert.strictEqual(lit(text, q), want, `marks for "${q}" in "${text}"`);
    // Only the rows drawn are marked (150 at most): that many, every keystroke, is nothing.
    const shown = big.slice(0, 150).map((r) => r.t);
    for (const q of ['r', 'resident evil', 'resdent evl', 'dark night']) {
        const t0 = process.hrtime.bigint();
        for (const t of shown) marks(t, q);
        console.log(`marks ${q.padEnd(14)} 150 rows  ${(Number(process.hrtime.bigint() - t0) / 1e6).toFixed(2)} ms`);
    }
}
// Whip-around channels: found by their own words, and tagged with their league so the league's name finds them.
// The tags come from parser.js, which the public repo doesn't have: skipped there.
if (!fs.existsSync(path.join(__dirname, 'parser.js'))) console.log('no parser.js here: skipping the whip-around channels');
else {
    const P = require('./parser.js').makeParser(JSON.parse(fs.readFileSync(path.join(__dirname, '..', 'indexer', 'rules.json'), 'utf8')));
    const tagger = new P.Tagger(JSON.parse(fs.readFileSync(path.join(__dirname, '..', 'indexer', 'aliases.json'), 'utf8')));
    const names = ['NFL Red Zone', 'MLB Big Inning', 'EPL Goal Rush: Multi View', 'Golazo Show', 'NHL Frozen Frenzy', 'MLS 360', 'NBA Crunch Time', 'Golazo Matchday'];
    const whip = prep(names.map((t, i) => ({ id: 'w' + i, t, k: tagger.tag(t)[1] })));
    const found = (q) => titles(rank(whip, q, { fuzzy: uf }));
    assert.strictEqual(found('redzone')[0], 'NFL Red Zone');
    assert.strictEqual(found('big inning')[0], 'MLB Big Inning');
    assert.strictEqual(found('goal rush')[0], 'EPL Goal Rush: Multi View');
    assert.ok(found('premier league').includes('EPL Goal Rush: Multi View'), 'goal rush is tagged premier league');
    assert.ok(found('champions league').includes('Golazo Show'), 'golazo show is tagged champions league');
    assert.ok(!found('champions league').includes('Golazo Matchday'), 'bare golazo is not champions league');
    assert.ok(found('baseball').includes('MLB Big Inning'));
    const t0 = process.hrtime.bigint();
    for (const q of ['redzone', 'big inning', 'goal rush']) rank(whip, q, { fuzzy: uf });
    console.log(`whip-around queries  ${(Number(process.hrtime.bigint() - t0) / 1e6).toFixed(2)} ms`);
}
console.log('all ranking checks passed');
