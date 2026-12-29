// The home page's story, acted out: typing with a remote, app after app, the guide, then slayarr.
// Under it, a cast, a TV that puts the game on by itself, and a chat. Drawn, not recorded, so it's
// sharp on every screen and costs nothing to load. Plain script, no build step.
(() => {
    const $ = (id) => document.getElementById(id);
    const still = matchMedia('(prefers-reduced-motion: reduce)').matches;

    // Runs a little play over and over, only while it's on screen. wait() is what it stands still in:
    // it holds while paused or out of sight, and throws when another scene was picked.
    const JUMP = Symbol();
    const show = (el, play) => {
        const me = { paused: false, seen: false, turn: 0, from: 0 };
        new IntersectionObserver(([e]) => { me.seen = e.isIntersecting; }, { threshold: 0.3 }).observe(el);
        me.jump = (to) => { me.from = to; me.turn++; };
        (async () => {
            for (;;) {
                const turn = me.turn, from = me.from; me.from = 0;
                const wait = async (ms) => {
                    if (still) return;
                    for (let left = ms; left > 0 || me.paused || !me.seen;) {
                        const t = performance.now(), idle = me.paused || !me.seen;
                        await new Promise((r) => setTimeout(r, idle ? 120 : Math.min(left, 120)));
                        if (me.turn !== turn) throw JUMP;
                        if (!idle) left -= performance.now() - t;
                    }
                };
                try { await play(wait, from); } catch (e) { if (e !== JUMP) throw e; }
                if (still && me.turn === turn) await new Promise((r) => { const j = me.jump; me.jump = (to) => { me.jump = j; j(to); r(); }; });
            }
        })();
        return me;
    };

    // ---------------------------------------------------------------- what a TV can show
    const man = (x, y, to, b) => `<i class="pl${b ? ' b' : ''}" style="left:${x}%;top:${y}%;--x:${to}cqw"></i>`;
    const GAME = `<div class="game1 in">${man(20, 42, 26)}${man(30, 58, 20)}${man(16, 66, 30)}${man(52, 46, 9, 1)}${man(60, 62, -8, 1)}${man(70, 50, -12, 1)}<div class="bug"><span><img src="teams/tennessee.png" alt="" />TENN 24</span><span><img src="teams/alabama.png" alt="" />ALA 17</span><span>3rd 7:42</span></div></div>`;
    const film = (t, m) => `<div class="film in"><p>${t}<small>${m}</small></p><div class="bar"><i></i></div></div>`;
    const on = (tv, html) => { tv.innerHTML = html; tv.parentNode.classList.toggle('lit', /class="(game1|film)/.test(html)); };

    // ---------------------------------------------------------------- the story
    if ($('st')) {
        const st = $('st'), tv = $('st-tv'), face = st.querySelector('.face'), h = $('st-h'), p = $('st-p');
        const nav = [...$('st-nav').querySelectorAll('[data-s]')], tabs = [...$('st-tabs').children];
        let clicks = 0, taps = 0;
        const click = (k, n = 1) => {
            $('st-r').textContent = clicks += n;
            st.querySelectorAll('.pad .hit').forEach((e) => e.classList.remove('hit'));
            st.querySelector(`.pad [data-k=${k}]`).classList.add('hit');
        };
        const tap = () => { $('st-s').textContent = ++taps; };
        const say = (scene, title, sub) => {
            st.dataset.scene = scene;
            nav.forEach((b) => b.classList.toggle('on', b.dataset.s === scene));
            h.textContent = title; p.textContent = sub;
            for (const e of [h, p]) { e.classList.remove('swap'); void e.offsetWidth; e.classList.add('swap'); }
        };

        // The keyboard every TV app has, six letters to a row. The path to each letter is walked for
        // real, so the count is what the word costs.
        const ABC = 'abcdefghijklmnopqrstuvwxyz1234567890', WORD = 'departed';
        const path = (word) => {
            const out = []; let x = 0, y = 0;
            for (const c of word) {
                const i = ABC.indexOf(c), X = i % 6, Y = Math.floor(i / 6);
                while (y !== Y) { out.push([Y > y ? 'down' : 'up', x, y += Math.sign(Y - y)]); }
                while (x !== X) { out.push([X > x ? 'right' : 'left', x += Math.sign(X - x), y]); }
                out.push(['ok', x, y, c]);
            }
            return out;
        };
        const COST = path(WORD).length;

        const typing = async (wait) => {
            say('typing', 'Remotes are terrible.', 'Who thought typing with one was a good idea?');
            on(tv, `<div class="kb"><div class="f"></div><div class="g">${[...ABC].map((c) => `<i>${c}</i>`).join('')}</div></div>`);
            const f = tv.querySelector('.f'), g = tv.querySelectorAll('.g i');
            g[0].className = 'on';
            await wait(700);
            for (const [k, x, y, c] of path(WORD)) {
                g.forEach((e) => { e.className = ''; });
                g[y * 6 + x].className = c ? 'on ok' : 'on';
                if (c) f.textContent += c;
                click(k);
                await wait(c ? 190 : 100);
            }
            await wait(1200);
        };

        const APPS = [['Plus+', '#1d4ed8', 'Not here.'], ['Max Max', '#6d28d9', 'Not here.'], ['Also+', '#0f766e', 'Not here.'], ['One More+', '#b91c1c', 'Yours to rent! $3.99']];
        const apps = async (wait) => {
            say('apps', 'Search is horrid.', 'Every app has different stuff. Guess.');
            on(tv, `<div class="apps">${APPS.map(([n, c]) => `<div style="background:${c}"><b>${n}</b><span></span></div>`).join('')}</div>`);
            const all = [...tv.querySelector('.apps').children];
            for (const [i, el] of all.entries()) {
                const s = el.lastChild;
                el.className = 'on';
                // The first app is the one just typed into. Every other is opened, then typed into again.
                if (i) {
                    click('right');
                    for (let n = 1; n <= WORD.length; n++) { s.textContent = '> ' + WORD.slice(0, n); click('ok', Math.floor(COST * n / WORD.length) - Math.floor(COST * (n - 1) / WORD.length)); await wait(85); }
                } else { s.textContent = '> ' + WORD; }
                await wait(450);
                el.className = i < 3 ? 'no' : 'on'; s.textContent = APPS[i][2];
                await wait(i < 3 ? 650 : 2600);
            }
        };

        const NAMES = ['US| NEWS 4 HD', 'US| SHOP 24', 'UK| SPORT 1', '[EVENT ONLY]', 'NCAAF 01: TBD', 'NCAAF 02:', 'NCAAF 03: vs', 'US| ESPN+ 047', 'US| ESPN+ 048', 'XX| MOVIES', 'CA| SPORTS 3', 'NCAAF 04: ??'];
        const SHOWS = ['No information', 'To Be Announced', 'Paid Programming', 'College Footb…', 'No information', 'Local News', 'No information', 'Fishing'];
        const guides = async (wait) => {
            say('guides', 'Guides suck.', "Why is it still a table from the 90's?");
            const N = 44;
            on(tv, `<div class="guide"><div class="hd"><b>2:14 PM</b><span>2:00 PM</span><span>2:30 PM</span><span>3:00 PM</span></div><div class="list">${Array.from({ length: N + 6 }, (_, i) => `<div class="ln"><b>${412 + i} ${NAMES[i % NAMES.length]}</b>${[0, 1, 2].map((n) => `<span>${SHOWS[(i * 3 + n * 5) % SHOWS.length]}</span>`).join('')}</div>`).join('')}</div></div>`);
            const list = tv.querySelector('.list'), ln = [...list.children];
            ln[0].classList.add('on');
            await wait(700);
            for (let i = 1; i <= N; i++) {
                ln[i - 1].classList.remove('on'); ln[i].classList.add('on');
                list.style.transform = `translateY(-${Math.max(0, i - 3) * 7}cqw)`;
                click('down');
                await wait(48);
            }
            await wait(700);
        };

        // A game as the app's SPORTS list draws it, and what "more" opens under it: the premium part.
        const last5 = (m) => `<span class="l5">${m.map((v) => `<i class="${v > 0 ? 'w' : 'l'}" style="--h:${Math.abs(v)}%"></i>`).join('')}</span>`;
        const MATCH = `<div class="gm"><div class="gt">
            <div><span><img src="teams/tennessee.png" alt="" /><b>24</b></span><span><mark>Tenn</mark>essee</span></div>
            <div class="m"><em>7:42 - 3rd</em>TENN -3.5<br />O/U 52.5</div>
            <div class="hm"><span><b>17</b><img src="teams/alabama.png" alt="" /></span>Alabama</div></div>
            <div class="go"><span>▶ SEC Network</span><small>more ▾</small></div></div>`;
        const SHEET = `<div class="sheet"><div class="k prem">PREMIUM · free for now</div>
            <div class="grp"><div class="k3"><b class="up">71%</b><span class="k">TO WIN</span><b class="dn">29%</b></div><div class="tr"><i></i><i></i></div></div>
            <div class="grp"><div class="k3">${last5([40, 22, -14, 30, 46])}<span class="k">LAST 5</span>${last5([12, -34, 20, -26, -10])}</div></div></div>`;

        // What the letters are matters: each is something the real search forgives.
        const PLAYS = [
            ['SPORTS', 'tenn', GAME, MATCH],
            ['MOVIES', 'parted', film('The Departed', '2006 · 4K · Dolby'), [['The De<mark>parted</mark>', '2006 · 4K · Plex'], ['Dearly De<mark>parted</mark>', '1998 · HD']]],
        ];
        const slayarr = async (wait) => {
            say('slayarr', 'Click. Type. Watch.', 'One box for everything you can watch.');
            for (const [tab, q, picture, rows] of still ? PLAYS.slice(0, 1) : PLAYS) {
                tabs.forEach((b) => b.classList.remove('on')); face.classList.remove('more'); $('st-q').textContent = ''; $('st-rows').innerHTML = '';
                if (tab === 'SPORTS') on(tv, '<div></div>');
                await wait(650);
                tabs.find((b) => b.textContent === tab).classList.add('on'); tap();
                await wait(420);
                for (let i = 1; i <= q.length; i++) {
                    $('st-q').textContent = q.slice(0, i); tap();
                    if (i === 2) $('st-rows').innerHTML = rows === MATCH ? MATCH : rows.map(([t, m]) => `<div class="hit1"><div class="t">${t}</div><div class="m">${m}</div></div>`).join('');
                    await wait(130);
                }
                await wait(550);
                $('st-rows').firstChild.classList.add('tap'); tap();
                await wait(200);
                on(tv, picture);
                if (rows === MATCH) {
                    // It's playing. The game's numbers open under it.
                    await wait(1000);
                    $('st-rows').querySelector('.go small').textContent = 'less ▴';
                    $('st-rows').insertAdjacentHTML('beforeend', SHEET); face.classList.add('more');
                    await wait(9000);
                } else await wait(3400);
            }
        };

        const SCENES = [typing, apps, guides, slayarr];
        const me = show(st, async (wait, from) => {
            clicks = taps = 0; $('st-r').textContent = $('st-s').textContent = 0;
            // Picked from the middle: the clicks before it still happened.
            if (from > 0) clicks += COST;
            if (from > 1) clicks += 3 * (COST + 1);
            if (from > 2) clicks += 44;
            $('st-r').textContent = clicks;
            for (const [i, s] of SCENES.entries()) if (i >= from) { await s(wait); if (still && me.picked) return; }
        });
        nav.forEach((b, i) => { b.onclick = () => { me.picked = true; me.paused = false; $('st-pause').textContent = 'pause'; me.jump(i); }; });
        $('st-pause').onclick = () => { me.paused = !me.paused; $('st-pause').textContent = me.paused ? 'play' : 'pause'; };
    }

    // ---------------------------------------------------------------- cast it, then leave
    const cast = $('bt-cast');
    if (cast) {
        const tv = cast.querySelector('.scr'), phone = cast.querySelector('.phone'), cap = cast.querySelector('.cap'), pick = cast.querySelector('[data-tv]');
        show(cast, async (wait) => {
            on(tv, '<div></div>'); phone.classList.remove('gone'); pick.classList.remove('tap'); cap.textContent = '';
            await wait(1300);
            pick.classList.add('tap');
            await wait(350);
            on(tv, film('Severance', 'S2 E4')); cap.textContent = 'Playing on Living Room TV.';
            await wait(1500);
            if (!still) phone.classList.add('gone');
            cap.textContent = 'Phone left. Still playing.';
            await wait(3000);
            on(tv, film('Severance', 'S2 E5')); cap.textContent = 'Next episode. Nobody did anything.';
            await wait(3200);
        });
    }

    // ---------------------------------------------------------------- a TV in another house: the phone
    // tells the railgun, and the railgun is what casts. Each step is a class; site.css moves it.
    const gun = $('bt-gun');
    if (gun) {
        const tv = gun.querySelector('.scr'), cap = gun.querySelector('.cap'), pick = gun.querySelector('[data-tv]');
        show(gun, async (wait) => {
            gun.className = ''; on(tv, '<div></div>'); pick.classList.remove('tap'); cap.textContent = "Mom's TV is off.";
            await wait(1500);
            pick.classList.add('tap'); cap.textContent = "You pick Mom's TV.";
            await wait(900);
            gun.classList.add('send'); cap.textContent = 'Your phone tells her railgun.';
            await wait(1500);
            gun.classList.add('got');
            await wait(900);
            gun.classList.add('cast'); cap.textContent = 'The railgun casts it to her TV.';
            await wait(1900);
            on(tv, film('Gilmore Girls', 'S3 E7'));
            await wait(1300);
            cap.textContent = "She didn't touch a thing.";
            await wait(4200);
        });
    }

    // ---------------------------------------------------------------- the TV does it by itself
    const auto = $('bt-auto');
    if (auto) {
        const tv = auto.querySelector('.scr'), cap = auto.querySelector('.cap'), nav = [...$('au-nav').children];
        const steps = [async (wait) => {
            for (const m of ['2:28', '2:29', '2:30']) {
                on(tv, `<div class="clock">${m}<small><img src="teams/tennessee.png" alt="" />Tennessee plays at 2:30</small></div>`); cap.textContent = 'TV is off.';
                await wait(650);
            }
        }, async (wait) => {
            on(tv, GAME.replace('TENN 24', 'TENN 0').replace('ALA 17', 'ALA 0').replace('3rd 7:42', '1st 15:00')); cap.textContent = 'Kickoff. Nobody touched anything.';
            await wait(3300);
        }, async (wait) => {
            // The real scoreboard, as it looks on a TV.
            on(tv, '<div class="board in"><img src="media/scoreboard.jpg" alt="" /></div>'); cap.textContent = 'Game over. Now the scoreboard.';
            await wait(8000);
        }];
        const me = show(auto, async (wait, from) => {
            for (let i = from; i < steps.length; i++) {
                nav.forEach((b, n) => b.classList.toggle('on', n === i));
                await steps[i](wait);
                if (still && me.picked) return;
            }
        });
        nav.forEach((b, i) => { b.onclick = () => { me.picked = true; me.jump(i); }; });
    }

    // ---------------------------------------------------------------- the chat, a line at a time, once
    const ask = $('bt-ask');
    if (ask && !still) {
        ask.classList.add('wait');
        new IntersectionObserver(async ([e], o) => {
            if (!e.isIntersecting) return;
            o.disconnect();
            for (const b of ask.children) { b.classList.add('up'); await new Promise((r) => setTimeout(r, b.classList.contains('me') ? 800 : 1300)); }
        }, { threshold: 0.35 }).observe(ask);
    }
})();
