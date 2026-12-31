// Cast from server: the server plays a title on a TV on its own network (cast/), and keeps
// playing what's after it, with this phone locked, closed or gone. This file is the page's side,
// written once for the browser and both apps: which TVs there are, handing a title and what
// follows it to the server, and the remote, which lives on the main page so that any page or
// phone signed in to the server picks it up: a line under the tabs for every TV the server is
// casting to, and a sheet with a bar to seek on, pause, skips, volume, Next, Play here and Stop casting,
// under a small picture of what's on that TV when the server can give one.
// Everything it knows comes from /cast/devices and /cast/status; nothing is kept here.
//
// index.html calls Casts.init with the few things of its own this needs (see `page` below).
window.Casts = (() => {
    const LINE = 'Cast from the slayarr server instead of your phone to reduce interruptions.';
    let page = null;   // {base(), key(), el, toast, sheet(), close(), keep(ref, t, d, done), play(ref, t, d)}
    let list = [];     // the server's TVs, as /cast/devices gave them last
    let full = [];     // the playlists whose every stream the casts are using (see `room`)
    let open = null;   // the remote sheet: {id, st, at, drag, top: its first child (the picture)}
    let timer = 0, sent = '';

    const url = (path, q = {}) => `${page.base()}/${path}?${new URLSearchParams({ ...q, key: page.key() || '' })}`;
    async function ask(path, q, body) {
        // The body goes as text (no Content-Type of ours): an app's page asks from another origin,
        // and anything else would cost a preflight first.
        const res = await fetch(url(path, q), { cache: 'no-store', ...(body ? { method: 'POST', body: JSON.stringify(body) } : {}) });
        const j = await res.json().catch(() => ({}));
        if (!res.ok) throw new Error(j.error || `the server answered HTTP ${res.status}`);
        return j;
    }
    const clock = (s) => {
        s = Math.max(0, Math.floor(s || 0));
        const h = Math.floor(s / 3600), m = Math.floor(s / 60) % 60, ss = String(s % 60).padStart(2, '0');
        return h ? `${h}:${String(m).padStart(2, '0')}:${ss}` : `${m}:${ss}`;
    };
    const kindOf = (d) => ({ airplay: 'AirPlay', roku: 'Roku' })[d.kind] || 'Chromecast';
    const WORD = { loading: 'starting on', buffering: 'buffering on', paused: 'paused on', playing: 'playing on', error: "couldn't play on", ended: 'stopped on' };
    const casting = () => list.filter((d) => d.cast);
    // Where a cast is now: the server's word, plus the seconds since it gave it while it plays.
    const nowOf = (st, at) => (st.time || 0) + (st.state === 'playing' ? (Date.now() - at) / 1000 : 0);

    // The TVs for a picker (the web player's list, the apps' own): what each is casting already.
    const tvs = () => list.map((d) => ({ id: d.id, name: d.name, kind: kindOf(d), on: d.cast ? d.cast.title : ['playing', 'paused', 'buffering'].includes(d.state) ? d.title || 'something' : '' }));
    // The apps draw their own button and list: they're told the TVs whenever they change.
    function tell(again) {
        const app = window.slayarrApp;
        if (!app || !app.post) return;
        const now = JSON.stringify(tvs());
        if (!again && now === sent) return;
        sent = now;
        app.post({ op: 'tvs', list: tvs(), line: LINE });
    }

    async function refresh() {
        if (!page || !page.base()) return;
        try { const j = await ask('devices'); list = j.devices || []; full = j.full || []; } catch { list = []; full = []; }
        const at = Date.now();
        for (const d of casting()) { d.at = at; mark(d.cast); }
        tell();
        bar();
        if (open) { const d = list.find((x) => x.id === open.id); if (d && d.cast) { open.st = d.cast; open.source = d.source; open.at = at; draw(); } else shut(); }
        pace();
    }
    // Where you are, kept on this device as its own player keeps it, so the title resumes there
    // and the ones that played through are marked watched.
    function mark(st) {
        if (!st.live && st.ref) page.keep(st.ref, st.time || 0, st.duration || 0, false);
        for (const ref of st.done || []) if (ref) page.keep(ref, 0, 0, true);
    }
    // The sheet asks every second, the line every 5 s while something's casting; nothing otherwise.
    function pace() {
        clearInterval(timer);
        if (document.hidden || (!open && !casting().length)) return;
        timer = setInterval(open ? one : refresh, open ? 1000 : 5000);
    }
    async function one() {
        const o = open;
        if (!o || o.busy) return;
        let st;
        try { st = await ask('status', { device: o.id }); } catch { return; }
        if (open !== o || o.busy) return;
        if (!st.cast) { shut(); return refresh(); } // over: stopped at the TV, or the list ran out
        if (Date.now() - (o.looked || 0) >= (o.top.src || (o.missed || 0) < 3 ? LOOK_EVERY : LOOK_IDLE)) look();
        if (st.i !== o.st.i) mark(st);
        o.st = st; o.source = st.source || o.source; o.at = Date.now();
        draw();
    }

    // ---------------------------------------------------------------- the line under the tabs

    function bar() {
        const box = document.getElementById('casts');
        if (!box) return;
        box.replaceChildren(...casting().map((d) => {
            const st = d.cast, b = page.el('button', 'update');
            // A scoreboard cast (Auto Cast's between-games card) has no ref: it's not a live game,
            // so the pill says only what it is, without a "live" after it.
            b.textContent = [(d.source || st.source) === 'auto' ? 'auto-casting' : 'casting from server', d.name, st.title,
                st.live ? (st.ref ? 'live' : '') : clock(nowOf(st, d.at)) + (st.duration ? ' / ' + clock(st.duration) : ''),
                st.state === 'paused' ? 'paused' : st.state === 'ended' ? 'your provider stopped sending it' : '',
                st.n - st.i > 1 ? `${st.n - st.i - 1} after it` : ''].filter(Boolean).join(' · ') + ' ›';
            b.onclick = () => remote(d.id);
            return b;
        }));
    }

    // ---------------------------------------------------------------- the remote

    function remote(id) {
        const d = list.find((x) => x.id === id);
        if (!d || !d.cast) return;
        open = { id, st: d.cast, at: d.at || Date.now(), name: d.name, kind: kindOf(d), source: d.source };
        draw(true);
        pace();
        look();
    }
    function shut() {
        if (!open) return;
        open = null;
        page.close();
        pace();
    }
    // A press on the remote: shown at once, then the server's word. op: play, pause, seek, next, stop.
    async function press(op, v) {
        const o = open;
        if (!o) return;
        const t = nowOf(o.st, o.at);
        if (op === 'pause' || op === 'play') o.st = { ...o.st, state: op === 'play' ? 'playing' : 'paused', time: t };
        if (op === 'seek') o.st = { ...o.st, time: v };
        if (op === 'volume') o.st = { ...o.st, volume: v, muted: v === 0 };
        if (op === 'next') o.st = { ...o.st, state: 'loading', title: o.st.next, time: 0, duration: 0 };
        o.at = Date.now();
        o.busy = true;
        draw();
        try {
            const st = await ask('control', { device: o.id, op, ...(v !== undefined ? { v: v.toFixed(3) } : {}) });
            if (open === o && st.cast) { o.st = st; o.at = Date.now(); }
        } catch (err) { page.toast(err.message, 5000); }
        o.busy = false;
        if (op === 'stop') { shut(); return refresh(); }
        if (op === 'seek' || op === 'next') o.looked = Date.now() - LOOK_EVERY + 1500;  // a new picture soon after
        if (open === o) draw();
    }

    // A picture of what's on that TV, from the server (/cast/frame, a small JPEG of what it's
    // sending the TV): asked for every 5 s while the sheet is open, soon after a seek, and not at
    // all while it's paused on one we have. Loaded off the page and only then put in, so with none
    // to show (an older server, anything failing on the way) the sheet is as
    // it was without one: no gap, no broken picture, nothing said. Three misses in a row and the old
    // one goes too rather than show what isn't on, and one that never came is asked for less often.
    const LOOK_EVERY = 5000, LOOK_IDLE = 30000;
    function look() {
        const o = open;
        if (!o || o.looking || document.hidden || !['playing', 'paused', 'buffering'].includes(o.st.state)) return;
        const i = o.st.i, t = nowOf(o.st, o.at), at = `${i}:${Math.round(t)}`;
        if (o.st.state === 'paused' && o.shown === at) return;
        o.looking = true;
        o.looked = Date.now();
        const img = new Image();
        const end = (ok) => {
            img.onload = img.onerror = null;
            o.looking = false;
            if (open !== o || o.st.i !== i) return;  // put down, or on to the next one meanwhile
            const sheet = page.sheet();
            if (ok && img.naturalWidth && sheet.firstChild === o.top) {
                img.className = 'cast-pic';
                img.alt = '';
                o.top.replaceWith(img);
                o.top = img;
                o.shown = at;
                o.missed = 0;
            } else if ((o.missed = (o.missed || 0) + 1) >= 3) blank(o);
        };
        img.onload = () => end(true);
        img.onerror = () => end(false);
        img.src = url('frame', { device: o.id, t: t.toFixed(1) });
    }
    // The picture taken away: what it showed is no longer on (the next one began), or no longer known.
    function blank(o) {
        if (!o.top.src) return;
        const none = page.el('img', 'cast-pic');
        none.hidden = true;
        if (page.sheet().firstChild === o.top) o.top.replaceWith(none);
        o.top = none;
        o.shown = '';
    }

    function draw(fresh) {
        const o = open, sheet = page.sheet();
        if (!o) return;
        const st = o.st, el = page.el;
        if (!fresh) {
            // Closed by a tap outside it, or another sheet took its place: the remote is put down.
            if (sheet.parentNode.hidden || sheet.firstChild !== o.top) { open = null; return pace(); }
            return fill();
        }
        o.top = el('img', 'cast-pic');  // the picture of what's on, once there is one (look)
        o.top.hidden = true;
        sheet.replaceChildren(o.top, el('div', 'st'), el('div', 'sm on'), el('div', 'sm err'));
        const seek = el('div', 'cast-seek'), range = document.createElement('input'), a = el('span'), b = el('span');
        range.type = 'range'; range.min = 0; range.step = 1; range.setAttribute('aria-label', 'Seek');
        // Dragging shows the time under the thumb; letting go seeks there.
        range.oninput = () => { o.drag = true; a.textContent = clock(+range.value); };
        range.onchange = () => { o.drag = false; press('seek', +range.value); };
        seek.append(a, range, b);
        const row = el('div', 'pair');
        const btn = (text, fn) => { const x = el('button', '', text); x.onclick = fn; return x; };
        row.append(btn('−10 s', () => press('seek', Math.max(0, nowOf(o.st, o.at) - 10))), btn('Pause', () => press(o.st.state === 'paused' || o.st.state === 'ended' ? 'play' : 'pause')),
            btn('+10 s', () => press('seek', nowOf(o.st, o.at) + 10)));
        // The TV's volume, where the server can set it (a Chromecast; an AirPlay TV that says its volume; a Roku TV).
        const vol = el('div', 'cast-seek'), loud = document.createElement('input'), pct = el('span');
        loud.type = 'range'; loud.min = 0; loud.max = 100; loud.step = 1; loud.setAttribute('aria-label', 'Volume');
        loud.oninput = () => { o.vdrag = true; pct.textContent = loud.value + '%'; };
        loud.onchange = () => { o.vdrag = false; press('volume', +loud.value / 100); };
        vol.onclick = () => { if (o.st.volume_fixed && typeof o.st.volume !== 'number') { o.volHelp = !o.volHelp; fill(); } };
        vol.append(el('span', '', 'volume'), loud, pct);
        const volHelp = el('div', 'sm');
        volHelp.textContent = 'Volume is fixed on this Chromecast. On it, open Settings › Remotes & Accessories › Set up remote buttons › Volume control and choose Chromecast.';
        volHelp.hidden = true;
        const here = el('div', 'pair');
        here.append(
            btn('Watch here too', () => { const s = o.st, t = nowOf(s, o.at); shut(); page.play(s.ref, s.live ? 0 : t, s.duration || 0, !!s.live); }),
            btn('Play here instead', async () => { const s = o.st, t = nowOf(s, o.at); await press('stop'); page.play(s.ref, s.live ? 0 : t, s.duration || 0); }),
        );
        here.hidden = !o.st.ref;  // a scoreboard can't play on this device: the TV is the only screen it has
        sheet.append(seek, row, vol, volHelp, btn('', () => press('next')),
            here,
            btn('Stop casting', () => press('stop')), btn('Close', shut));
        sheet.parentNode.hidden = false;
        fill();
    }
    // The sheet's words and numbers, set in place (a redraw would take the bar out from under a thumb).
    function fill() {
        const o = open, sheet = page.sheet(), st = o.st, k = [...sheet.children].slice(1), t = nowOf(st, o.at);  // after the picture
        if (o.shown && !o.shown.startsWith(st.i + ':')) blank(o);  // the next one is on: not its picture
        k[0].textContent = st.title || 'Casting';
        k[1].textContent = `${WORD[st.state] || 'casting to'} ${o.name} · ${o.kind}${(o.source || st.source) === 'auto' ? ' · Auto' : ''}`;
        k[2].textContent = st.state === 'error' ? st.error || '' : st.note || '';
        k[2].hidden = !k[2].textContent;
        const [a, range, b] = k[3].children, [back, pause, fwd] = k[4].children;
        k[3].hidden = back.hidden = fwd.hidden = !!st.live;
        if (!st.live && !o.drag) {
            range.max = Math.max(1, Math.round(st.duration || t));
            range.disabled = !st.duration;
            range.value = Math.min(+range.max, Math.round(t));
            a.textContent = clock(t);
            b.textContent = st.duration ? clock(st.duration) : '';
        }
        pause.textContent = st.state === 'paused' || st.state === 'ended' ? 'Play' : 'Pause';
        const hasVol = typeof st.volume === 'number', fixedVol = !hasVol && !!st.volume_fixed;
        k[5].hidden = !hasVol && !fixedVol;
        k[5].style.cursor = fixedVol ? 'pointer' : '';
        k[5].children[1].hidden = fixedVol;
        if (hasVol && !o.vdrag) {
            const v = Math.round((st.muted ? 0 : st.volume) * 100);
            k[5].children[1].value = v;
            k[5].children[2].textContent = v ? v + '%' : 'muted';
        } else if (fixedVol) {
            k[5].children[2].textContent = o.volHelp ? 'hide help' : 'fixed on TV · tap to enable';
        }
        k[6].hidden = !fixedVol || !o.volHelp;
        k[7].hidden = !st.next;
        k[7].textContent = st.next ? `Next: ${st.next}` + (st.n - st.i > 2 ? ` (${st.n - st.i - 2} more after it)` : '') : '';
        k[8].hidden = !st.ref;  // the cast changed while the sheet was up (a game took the scoreboard's place)
    }

    // ---------------------------------------------------------------- room for one more stream

    // A provider allows so many streams at once, and the server's casts can be using all of them
    // (/cast/devices says so: `full`). One more from this device would cut a TV off, or not start:
    // which, the provider decides. So before this device plays, the server is asked whether this
    // title needs one of those streams (one from Plex doesn't), and if it does the choice is put
    // here: stop a TV and play, play anyway, or leave it. go() plays it. Only asked while the casts
    // fill a playlist and nothing plays here yet: everyone else's play is untouched.
    const crowded = () => full.length > 0;
    async function room({ kind, id, variant }, title, go) {
        let r = {};
        try { r = await ask('room', { kind, id, ...(variant ? { v: variant } : {}) }); } catch { }
        const tvs = r.full ? r.tvs || [] : [];
        if (!tvs.length) return go();
        const el = page.el, sheet = page.sheet(), one = r.max === 1;
        const btn = (text, fn) => { const x = el('button', '', text); x.onclick = fn; return x; };
        sheet.replaceChildren(
            el('div', 'st', `Your provider allows ${one ? '1 stream' : r.max + ' streams'} at a time`),
            el('div', 'sm', `The server is casting ${tvs.map((d) => `${d.title || 'something'} to ${d.name}`).join(' and ')}, which uses ${one ? 'it' : 'them all'}. `
                + `Playing ${title || 'this'} here would cut ${tvs.length > 1 ? 'one of them' : 'that'} off, or not start.`),
            ...tvs.map((d) => btn(`Stop ${d.name} and play`, async () => {
                page.close();
                try { await ask('control', { device: d.id, op: 'stop' }); } catch (err) { return page.toast(err.message, 5000); }
                await refresh();
                go();
            })),
            btn('Play anyway', () => { page.close(); go(); }),
            btn('Cancel', page.close));
        sheet.parentNode.hidden = false;
    }

    // ---------------------------------------------------------------- handing a title over

    // items: [{src, title, live, ref}], the first from t seconds. Resolves once the TV has it.
    async function cast(id, items, t) {
        // The player's boost, leveler, EQ and clear voice, as the server takes them (audioServer there).
        let fx = {};
        try { fx = JSON.parse(localStorage.getItem('audioServer') || '{}'); } catch { }
        items = items.map((it) => ({ ...it, ...fx }));
        const st = await ask('play', { device: id }, { items, t: Math.max(0, t || 0) });
        if (st.state === 'error') throw new Error(st.error || "the TV didn't take it");
        refresh();
        return st;
    }

    function init(p) {
        page = p;
        document.addEventListener('visibilitychange', () => { if (document.hidden) pace(); else refresh(); });
    }

    return { init, refresh, tvs, tell, cast, crowded, room, LINE, name: (id) => (list.find((d) => d.id === id) || {}).name || '' };
})();
