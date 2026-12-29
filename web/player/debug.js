// Stream debugger for the player. Loaded on demand (press D, the Debug button in the
// source panel, or ?debug=1). Reads the player through window.playerDebugApi.
(function () {
    'use strict';
    const api = window.playerDebugApi;
    const { video, ui, LOG } = api;
    const HISTORY = 120; // seconds of graph history

    // ---------------------------------------------------------------- styles + shell

    const css = `
    #dbg { position: fixed; z-index: 100; top: 0; right: 0; bottom: 0; width: min(460px, 100vw); display: flex; flex-direction: column;
      background: rgba(8,9,11,.96); border-left: 1px solid #1d2027; color: #d9dde3; font: 12px/1.45 "Geist Mono", ui-monospace, Menlo, monospace;
      backdrop-filter: blur(6px); -webkit-backdrop-filter: blur(6px); }
    @media (max-width: 700px) { #dbg { top: auto; height: 62vh; width: 100vw; border-left: 0; border-top: 1px solid #1d2027; }
      #dbg header b { display: none; }
      #dbg .tab { padding: 8px 7px; }
      #dbg .foot { padding-bottom: max(6px, env(safe-area-inset-bottom)); } }
    #dbg[hidden] { display: none; }
    #dbg header { display: flex; align-items: center; gap: 4px; padding: 6px 4px 6px 8px; border-bottom: 1px solid #1d2027; flex: none; }
    #dbg header b { color: #7cf5c6; font-weight: 500; margin-right: 6px; flex: none; }
    /* The tabs scroll sideways when they don't fit; the close button always stays in view. */
    #dbg .tabs { flex: 1; min-width: 0; display: flex; gap: 2px; overflow-x: auto; scrollbar-width: none; }
    #dbg .tabs::-webkit-scrollbar { display: none; }
    #dbg .tab { flex: none; border: 0; background: none; color: #8a909c; padding: 6px 8px; border-radius: 6px; cursor: pointer; font: inherit; }
    #dbg .tab[aria-selected="true"] { background: #1a1d23; color: #e8eaee; }
    #dbg .x { flex: none; border: 0; background: none; color: #d9dde3; font: 18px/1 inherit; min-width: 40px; min-height: 36px; cursor: pointer; }
    #dbg .body { flex: 1; overflow: auto; padding: 8px 10px 16px; overscroll-behavior: contain; }
    #dbg .foot { display: flex; gap: 6px; padding: 6px 8px; border-top: 1px solid #1d2027; flex: none; }
    #dbg button.act { border: 1px solid #2a2e37; background: #101216; color: #d9dde3; border-radius: 6px; padding: 6px 10px; cursor: pointer; font: inherit; }
    #dbg button.act:hover { border-color: #7cf5c6; }
    #dbg h4 { margin: 14px 0 6px; font: 500 10px/1 inherit; letter-spacing: .12em; color: #5a606b; text-transform: uppercase; }
    #dbg table { width: 100%; border-collapse: collapse; }
    #dbg td { padding: 2px 0; vertical-align: top; }
    #dbg td:first-child { color: #737a86; width: 38%; padding-right: 8px; }
    #dbg td:last-child { word-break: break-all; }
    #dbg .warn { color: #f5c26b; } #dbg .bad { color: #ff6b6b; } #dbg .ok { color: #7cf5c6; }
    #dbg .graph { margin: 4px 0 10px; }
    #dbg .graph .lbl { display: flex; justify-content: space-between; color: #737a86; font-size: 11px; }
    #dbg .graph .lbl span:last-child { color: #d9dde3; }
    #dbg canvas { width: 100%; height: 54px; display: block; background: #0c0d10; border-radius: 4px; }
    #dbg canvas.tall { height: 150px; }
    #dbg .bufbar { position: relative; height: 10px; background: #15171c; border-radius: 3px; overflow: hidden; margin: 4px 0; }
    #dbg .bufbar i { position: absolute; top: 0; bottom: 0; background: #2f6f5b; }
    #dbg .bufbar b { position: absolute; top: -2px; bottom: -2px; width: 2px; background: #fff; }
    #dbg details { margin: 2px 0 2px 10px; } #dbg summary { cursor: pointer; color: #9aa1ad; }
    #dbg .kv { margin-left: 12px; } #dbg .k { color: #737a86; } #dbg .s { color: #c3e88d; } #dbg .n { color: #f78c6c; }
    #dbg .log div { padding: 1px 0; border-bottom: 1px solid #121418; white-space: pre-wrap; word-break: break-word; }
    #dbg .log .src { color: #7cf5c6; } #dbg .log .tm { color: #5a606b; }
    #dbg .rec { display: flex; align-items: center; gap: 8px; margin: 0 0 8px; padding: 8px; border: 1px solid #2a2e37; border-radius: 6px; cursor: pointer; }
    #dbg .rec input { accent-color: #ff6b62; width: 15px; height: 15px; margin: 0; flex: none; }
    #dbg .rec small { display: block; color: #8b919c; }
    #dbg .rec.on { border-color: #ff6b62; }
    #dbg input.f { width: 100%; box-sizing: border-box; background: #101216; border: 1px solid #2a2e37; color: inherit; border-radius: 6px; padding: 6px 8px; font: inherit; }
    #dbg .row2 { display: flex; gap: 6px; align-items: center; margin: 6px 0; }
    #dbg .row2 input { width: 80px; background: #101216; border: 1px solid #2a2e37; color: inherit; border-radius: 6px; padding: 5px 6px; font: inherit; }
    #dbg pre.man { margin: 4px 0; padding: 8px; max-height: 220px; overflow: auto; background: #0c0d10; border-radius: 4px; white-space: pre-wrap; word-break: break-all; font: inherit; color: #b8bec8; }
    #dbg .verdict { margin: 10px 0 4px; padding: 8px 10px; border-radius: 6px; border: 1px solid #2a2e37; }
    #dbg .pill { display: inline-block; padding: 1px 6px; border-radius: 4px; border: 1px solid #2a2e37; margin: 0 4px 4px 0; }
    `;
    const style = document.createElement('style');
    style.textContent = css;
    document.head.appendChild(style);

    const root = document.createElement('aside');
    root.id = 'dbg';
    root.hidden = true;
    root.innerHTML = `
      <header><b>debug</b><nav class="tabs">
        <button class="tab" data-tab="overview">overview</button>
        <button class="tab" data-tab="graphs">graphs</button>
        <button class="tab" data-tab="probe">probe</button>
        <button class="tab" data-tab="analyze">gop</button>
        <button class="tab" data-tab="link">link</button>
        <button class="tab" data-tab="log">log</button></nav>
        <button class="x" title="Close (D)">✕</button></header>
      <div class="body"></div>
      <div class="foot"><button class="act" data-act="copy">Copy report</button><button class="act" data-act="download">Download report</button></div>`;
    document.body.appendChild(root);
    const body = root.querySelector('.body');
    root.querySelector('.x').onclick = () => toggle(false);
    root.querySelectorAll('.tab').forEach((b) => { b.onclick = () => show(b.dataset.tab); });
    root.querySelector('[data-act=copy]').onclick = () => copyReport();
    root.querySelector('[data-act=download]').onclick = () => downloadReport();

    // ---------------------------------------------------------------- helpers

    const h = (tag, attrs, ...kids) => {
        const e = document.createElement(tag);
        for (const [k, v] of Object.entries(attrs || {})) {
            if (k === 'class') e.className = v; else if (k.startsWith('on')) e[k] = v; else e.setAttribute(k, v);
        }
        for (const k of kids.flat()) if (k != null) e.append(k.nodeType ? k : String(k));
        return e;
    };
    const table = (rows) => h('table', null, rows.filter(Boolean).map(([k, v, cls]) =>
        h('tr', null, h('td', null, k), h('td', cls ? { class: cls } : null, v == null || v === '' ? '—' : v))));
    const kbps = (bits) => (bits >= 1e6 ? `${(bits / 1e6).toFixed(2)} Mbps` : `${Math.round(bits / 1e3)} kbps`);
    // The secret parts of a link, kept out of every report, copy and link test: the play pass (p),
    // the key, tokens, Stalker Macs, the provider login in the path (/movie/USER/PASS/…). A link
    // that won't parse is scrubbed as text rather than shown as it came: it may still carry one.
    const SECRET_PARAM = /([?&;])(p|key|token|password|username|mac|auth|sig|signature|policy)=([^&#\s"']*)/gi;
    const SECRET_PATH = /(\/(?:movie|series|live|timeshift)\/)[^/?#\s"'<>]+(?:\/[^/?#\s"'<>]+)?/gi;
    const scrub = (s) => String(s).replace(SECRET_PARAM, (_m, sep, name) => `${sep}${name}=•••`).replace(SECRET_PATH, '$1•••/•••');
    const redact = (url) => {
        if (!url) return url;
        try {
            const u = new URL(url);
            for (const k of ['token', 'key', 'p', 'password', 'username', 'mac', 'auth', 'sig', 'signature', 'policy']) if (u.searchParams.has(k)) u.searchParams.set(k, '•••');
            u.pathname = u.pathname.replace(/\/(movie|series|live)\/([^/]+)\/([^/]+)\//, '/$1/•••/•••/');
            u.username = ''; u.password = '';
            return u.href;
        } catch {
            return scrub(url); // never the raw link, in case the parse that failed was the only thing keeping it out of the report
        }
    };
    const READY = ['HAVE_NOTHING', 'HAVE_METADATA', 'HAVE_CURRENT_DATA', 'HAVE_FUTURE_DATA', 'HAVE_ENOUGH_DATA'];
    const NETWORK = ['EMPTY', 'IDLE', 'LOADING', 'NO_SOURCE'];
    const engine = () => ui.engine;
    const dbg = () => (engine() && engine().debug) || {};
    const srcParams = () => ({ src: ui.url });

    // ---------------------------------------------------------------- sampling

    const S = { t: [], net: [], decV: [], decA: [], buf: [], fps: [], drop: [], srv: [], speed: [] };
    const push = (k, v) => { S[k].push(v); if (S[k].length > HISTORY) S[k].shift(); };
    let prev = null, frames = 0, frameTimes = [], session = null, sessionAt = 0;
    const frags = [];

    // Presented frames per second and their pacing, from the compositor's point of view.
    if (video.requestVideoFrameCallback) {
        const onFrame = (now) => {
            frames++;
            frameTimes.push(now);
            if (frameTimes.length > 240) frameTimes.shift();
            video.requestVideoFrameCallback(onFrame);
        };
        video.requestVideoFrameCallback(onFrame);
    }

    // Resource Timing: bytes fetched by the page (hls.js/dash.js segments, mpegts.js streams).
    let resBytes = 0;
    try {
        new PerformanceObserver((list) => {
            for (const e of list.getEntries()) {
                if (e.initiatorType === 'fetch' || e.initiatorType === 'xmlhttprequest' || e.initiatorType === 'other') {
                    resBytes += e.transferSize || e.encodedBodySize || 0;
                }
            }
        }).observe({ type: 'resource', buffered: false });
    } catch { }

    function hookHls() {
        const hls = dbg().hls;
        if (!hls || hls.__dbg) return;
        hls.__dbg = true;
        const H = window.Hls;
        hls.on(H.Events.FRAG_LOADED, (_, d) => {
            const st = d.frag.stats || {}, ld = st.loading || {};
            frags.push({ sn: d.frag.sn, level: d.frag.level, bytes: st.loaded || st.total || 0,
                ttfb: ld.first && ld.start ? ld.first - ld.start : null, ms: ld.end && ld.start ? ld.end - ld.start : null, dur: d.frag.duration });
            if (frags.length > 40) frags.shift();
        });
    }

    function bufferAhead() {
        const t = video.currentTime;
        for (let i = 0; i < video.buffered.length; i++) {
            if (video.buffered.start(i) <= t + 0.25 && video.buffered.end(i) >= t) return video.buffered.end(i) - t;
        }
        return 0;
    }

    function engineThroughputKbps() {
        const d = dbg();
        try {
            if (d.mpegts && d.mpegts.statisticsInfo) return (d.mpegts.statisticsInfo.speed || 0) * 8; // KB/s -> kbps
            if (d.hls) return (d.hls.bandwidthEstimate || 0) / 1000;
            if (d.dash && d.dash.getAverageThroughput) return d.dash.getAverageThroughput('video') || 0;
        } catch { }
        return null;
    }

    // ffmpeg's own speed/out_time are meaningless with -copyts; derive them from frame counts.
    let ffPrev = null, ffRate = null;
    function ffSpeed() {
        const p = session && session.progress, fps = api.probe && api.probe() && api.probe().video && api.probe().video.fps;
        if (!p || !p.frame || !fps) return null;
        const now = { frame: +p.frame, at: +p.at };
        if (ffPrev && now.at > ffPrev.at && now.frame >= ffPrev.frame) ffRate = (now.frame - ffPrev.frame) / fps / (now.at - ffPrev.at);
        if (!ffPrev || now.at !== ffPrev.at) ffPrev = now;
        return ffRate;
    }

    async function pollSession() {
        const sid = dbg().sid || (dbg().session && dbg().session.sid);
        if (!sid || Date.now() - sessionAt < 2000) return;
        sessionAt = Date.now();
        try { session = await api.getJSON(api.sidecarUrl('session', { sid }), 4000); } catch { }
    }

    function sample() {
        hookHls();
        pollSession();
        const now = performance.now();
        const q = video.getVideoPlaybackQuality ? video.getVideoPlaybackQuality() : {};
        const cur = {
            at: now, vbytes: video.webkitVideoDecodedByteCount, abytes: video.webkitAudioDecodedByteCount,
            dropped: q.droppedVideoFrames || video.webkitDroppedFrameCount || 0, res: resBytes,
        };
        if (prev) {
            const dt = (now - prev.at) / 1000;
            const eng = engineThroughputKbps();
            push('t', Date.now());
            push('net', eng != null ? eng : ((cur.res - prev.res) * 8 / 1000 / dt));
            push('decV', cur.vbytes != null ? (cur.vbytes - prev.vbytes) * 8 / 1000 / dt : null);
            push('decA', cur.abytes != null ? (cur.abytes - prev.abytes) * 8 / 1000 / dt : null);
            push('buf', bufferAhead());
            push('fps', frames / dt);
            push('drop', Math.max(0, cur.dropped - prev.dropped) / dt);
            const p = session && session.progress;
            push('srv', p && p.bitrate && parseFloat(p.bitrate) ? parseFloat(p.bitrate) : null);
            push('speed', ffSpeed());
        }
        frames = 0;
        prev = cur;
        if (!root.hidden) render();
    }
    setInterval(sample, 1000);

    // ---------------------------------------------------------------- graphs

    function graph(label, series, { unit = '', fixed = 0, tall = false, min0 = true } = {}) {
        const c = h('canvas', { class: tall ? 'tall' : '' });
        const last = series.map((s) => [...s.data].reverse().find((v) => v != null));
        const lbl = h('div', { class: 'lbl' }, h('span', null, label),
            h('span', null, series.map((s, i) => (last[i] == null ? '' : `${s.name ? s.name + ' ' : ''}${last[i].toFixed(fixed)}${unit}`)).filter(Boolean).join(' · ')));
        requestAnimationFrame(() => draw(c, series, min0));
        return h('div', { class: 'graph' }, lbl, c);
    }

    function draw(c, series, min0) {
        const dpr = window.devicePixelRatio || 1, w = c.clientWidth, ht = c.clientHeight;
        if (!w) return;
        c.width = w * dpr; c.height = ht * dpr;
        const g = c.getContext('2d');
        g.scale(dpr, dpr);
        const all = series.flatMap((s) => s.data).filter((v) => v != null && isFinite(v));
        let hi = Math.max(...all, 0), lo = min0 ? 0 : Math.min(...all, hi);
        if (hi === lo) hi = lo + 1;
        g.strokeStyle = '#1b1e24'; g.lineWidth = 1;
        for (const f of [0.25, 0.5, 0.75]) { g.beginPath(); g.moveTo(0, ht * f); g.lineTo(w, ht * f); g.stroke(); }
        g.fillStyle = '#5a606b'; g.font = '10px ui-monospace, monospace';
        g.fillText(hi.toFixed(hi < 10 ? 1 : 0), 3, 10);
        for (const s of series) {
            g.strokeStyle = s.color; g.lineWidth = 1.5; g.beginPath();
            let started = false;
            const pad = HISTORY - s.data.length; // newest sample at the right edge
            s.data.forEach((v, i) => {
                if (v == null || !isFinite(v)) { started = false; return; }
                const x = ((i + pad) / (HISTORY - 1)) * w, y = ht - 3 - ((v - lo) / (hi - lo)) * (ht - 14);
                started ? g.lineTo(x, y) : g.moveTo(x, y);
                started = true;
            });
            g.stroke();
        }
    }

    // ---------------------------------------------------------------- media capabilities

    function codecString(v) {
        if (!v) return null;
        if (v.codec_name === 'h264') {
            const prof = { Baseline: 0x42, 'Constrained Baseline': 0x42, Main: 0x4d, High: 0x64, 'High 10': 0x6e, 'High 4:2:2': 0x7a }[v.profile] || 0x64;
            return `avc1.${prof.toString(16).padStart(2, '0')}00${(v.level || 40).toString(16).padStart(2, '0')}`;
        }
        if (v.codec_name === 'hevc') return `hvc1.${/10/.test(v.profile || '') ? 2 : 1}.6.L${v.level || 120}.B0`;
        if (v.codec_name === 'av1') return 'av01.0.08M.08';
        if (v.codec_name === 'vp9') return 'vp09.00.40.08';
        return null;
    }

    let mcResult = null;
    async function mediaCaps() {
        const full = probeFull, v = full && full.streams.find((s) => s.codec_type === 'video' && !(s.disposition || {}).attached_pic);
        const codec = codecString(v);
        if (!codec || !navigator.mediaCapabilities) return;
        const [n, d] = (v.avg_frame_rate || v.r_frame_rate || '24/1').split('/').map(Number);
        try {
            const r = await navigator.mediaCapabilities.decodingInfo({ type: 'media-source', video: {
                contentType: `video/mp4; codecs="${codec}"`, width: v.width, height: v.height,
                bitrate: Number(v.bit_rate || full.format.bit_rate || 5e6), framerate: d ? n / d : 24 } });
            mcResult = { codec, ...r };
        } catch (err) { mcResult = { codec, error: err.message }; }
    }

    // ---------------------------------------------------------------- tabs

    let tab = 'overview', probeFull = null, probeErr = '', analysis = null, analyzing = false, logFilter = '';

    function show(name) {
        tab = name;
        root.querySelectorAll('.tab').forEach((b) => b.setAttribute('aria-selected', String(b.dataset.tab === tab)));
        root.querySelector(`.tab[data-tab="${tab}"]`)?.scrollIntoView({ block: 'nearest', inline: 'nearest' });
        render(true);
    }

    function render(force) {
        // The probe/gop/log views are static until something changes; only overview and graphs tick.
        if (!force && !['overview', 'graphs', 'log'].includes(tab)) return;
        const scroll = body.scrollTop;
        body.replaceChildren(({ overview, graphs, probe, analyze: analyzeTab, link: linkTab, log: logTab })[tab]());
        body.scrollTop = scroll;
    }

    function overview() {
        const e = engine(), d = dbg(), p = api.probe && api.probe();
        const frag = document.createDocumentFragment();
        const dur = isFinite(video.duration) ? video.duration : null;

        frag.append(h('h4', null, 'source'), table([
            ['url', redact(ui.url)],
            ['engine', e ? e.label : null],
            ['kind', e ? e.kind + (e.live ? ' (live)' : '') : null],
            d.sid ? ['sidecar session', d.sid] : null,
            ['position', e ? `${api.fmt(e.now())} / ${ui.duration ? api.fmt(ui.duration) : '—'}` : null],
        ]));

        frag.append(h('h4', null, 'media element'), table([
            ['readyState', `${video.readyState} ${READY[video.readyState]}`, video.readyState < 3 ? 'warn' : ''],
            ['networkState', `${video.networkState} ${NETWORK[video.networkState]}`],
            ['currentTime / duration', `${video.currentTime.toFixed(3)} / ${dur != null ? dur.toFixed(3) : video.duration}`],
            ['paused · rate · muted · vol', `${video.paused} · ${video.playbackRate} · ${video.muted} · ${video.volume.toFixed(2)}`],
            ['decoded size', video.videoWidth ? `${video.videoWidth}×${video.videoHeight}` : null],
            ['buffer ahead', `${bufferAhead().toFixed(1)} s`, bufferAhead() < 2 && !video.paused ? 'bad' : ''],
            ['buffered', Array.from({ length: video.buffered.length }, (_, i) => `${video.buffered.start(i).toFixed(1)}–${video.buffered.end(i).toFixed(1)}`).join(', ')],
            ['dropped / total frames', video.getVideoPlaybackQuality ? (() => { const q = video.getVideoPlaybackQuality(); return `${q.droppedVideoFrames} / ${q.totalVideoFrames}`; })() : null],
            ['error', video.error ? `${video.error.code} ${video.error.message || ''}` : null, video.error ? 'bad' : ''],
            ['picture in picture', document.pictureInPictureElement === video || video.webkitPresentationMode === 'picture-in-picture' ? 'yes' : 'no'],
            ['airplay', video.webkitCurrentPlaybackTargetIsWireless ? 'playing on a wireless target' : null],
            ['cast', api.Cast && api.Cast.active ? 'casting' : null],
        ]));
        frag.append(bufferBar());

        if (p) {
            const v = p.video, a = p.audio && p.audio[(e && e.audio) || 0];
            frag.append(h('h4', null, 'source streams (probe)'), table([
                ['container', p.container],
                v ? ['video', `${v.codec} ${v.profile || ''} · ${v.pix_fmt || ''} · ${v.width}×${v.height}`] : null,
                a ? ['audio', `${a.codec} · ${a.channels || '?'}ch ${a.layout || ''} · ${a.language || ''}`] : null,
                ['plan', p.plan ? `video ${p.plan.video} · audio ${(p.plan.audio || []).join(', ')} · encoder ${p.plan.encoder}` : null],
                mcResult ? ['decode support', mcResult.error ? mcResult.error : `${mcResult.codec}: ${mcResult.supported ? 'supported' : 'NOT supported'}${mcResult.smooth ? ' · smooth' : ''}${mcResult.powerEfficient ? ' · power efficient (hw)' : ''}`,
                    mcResult.supported ? 'ok' : 'bad'] : null,
            ]));
        }

        const A = api.audio;
        if (A) {
            frag.append(h('h4', null, 'audio processing'), table([
                ['web audio', A.ctx ? `${A.ctx.state} · ${A.ctx.sampleRate} Hz · latency ${((A.ctx.baseLatency || 0) * 1000).toFixed(0)} ms` : 'off (nothing needs it)'],
                ['boost · leveler · eq', `${Math.round(A.conf.boost * 100)}% · ${A.conf.level ? 'on' : 'off'} · ${A.conf.eq}`],
                A.ctx && A.conf.level ? ['leveler reduction', `${A.comp.reduction.toFixed(1)} dB`] : null,
                ['source allows it', e ? (e.webAudio ? 'yes' : 'no') : null, e && !e.webAudio ? 'warn' : ''],
            ]));
        }

        if (session) {
            const pr = session.progress || {}, vod = session.vod;
            const fps = p && p.video && p.video.fps, sp = S.speed[S.speed.length - 1];
            frag.append(h('h4', null, 'sidecar ffmpeg'), table([
                ['alive', String(session.alive), session.alive ? 'ok' : 'warn'],
                ['speed', sp != null ? `${sp.toFixed(2)}× realtime` : null, sp != null && sp < 0.95 && session.alive && !(vod && vod.paused) ? 'bad' : ''],
                ['frames · fps', pr.frame ? `${pr.frame} · ${pr.fps}` : null],
                ['media produced', pr.frame && fps ? `${api.fmt(pr.frame / fps)} (this run)` : null],
                ['dup / drop', pr.dup_frames ? `${pr.dup_frames} / ${pr.drop_frames}` : null],
                vod ? ['vod segments', `${vod.done}/${vod.segments} made · player at ${vod.wanted} · run ${vod.runs} from ${vod.run_start} → ${vod.produced_to}${vod.paused ? ' · paused (far enough ahead)' : ''}`] : null,
                session.error ? ['error', session.error, 'bad'] : null,
            ]));
        }

        if (d.hls) {
            const hls = d.hls;
            frag.append(h('h4', null, 'hls.js'), table([
                ['level', `${hls.currentLevel} (auto ${hls.autoLevelEnabled})`],
                ['bandwidth estimate', kbps(hls.bandwidthEstimate || 0)],
                ['levels', hls.levels.map((l, i) => `${i}: ${l.width}×${l.height} ${kbps(l.bitrate)} ${l.codecSet || l.attrs?.CODECS || ''}`).join('\n')],
                ['latency', hls.latency ? `${hls.latency.toFixed(1)} s` : null],
            ]));
            if (frags.length) {
                frag.append(h('h4', null, 'recent fragments'), h('table', null,
                    h('tr', null, ['sn', 'lvl', 'size', 'ttfb', 'load', 'speed'].map((x) => h('td', null, x))),
                    frags.slice(-12).reverse().map((f) => h('tr', null,
                        h('td', null, f.sn), h('td', null, f.level), h('td', null, `${Math.round(f.bytes / 1024)} KB`),
                        h('td', null, f.ttfb != null ? `${Math.round(f.ttfb)} ms` : '—'), h('td', null, f.ms != null ? `${Math.round(f.ms)} ms` : '—'),
                        h('td', { class: f.ms && f.dur && f.ms / 1000 > f.dur ? 'bad' : '' }, f.ms ? kbps(f.bytes * 8 / (f.ms / 1000)) : '—')))));
            }
        }
        if (d.mpegts) {
            const m = d.mpegts, mi = m.mediaInfo || {}, st = m.statisticsInfo || {};
            frag.append(h('h4', null, 'mpegts.js'), table([
                ['mime', mi.mimeType], ['video', mi.videoCodec ? `${mi.videoCodec} · ${mi.width}×${mi.height} · ${mi.fps ? mi.fps.toFixed(3) : '?'} fps · profile ${mi.profile} level ${mi.level} · ${mi.chromaFormat || ''}` : null],
                ['audio', mi.audioCodec ? `${mi.audioCodec} · ${mi.audioSampleRate} Hz · ${mi.audioChannelCount}ch` : null],
                ['download speed', st.speed != null ? `${(st.speed * 8 / 1000).toFixed(2)} Mbps` : null],
                ['decoded / dropped', st.decodedFrames != null ? `${st.decodedFrames} / ${st.droppedFrames}` : null],
            ]));
        }
        if (d.dash) {
            try {
                const dash = d.dash;
                frag.append(h('h4', null, 'dash.js'), table([
                    ['dynamic (live)', String(dash.isDynamic())],
                    ['throughput', kbps((dash.getAverageThroughput ? dash.getAverageThroughput('video') : 0) * 1000)],
                    ['buffer', `${(dash.getBufferLength ? dash.getBufferLength('video') : 0).toFixed(1)} s`],
                ]));
            } catch { }
        }

        const c = navigator.connection;
        frag.append(h('h4', null, 'device & network'), table([
            ['connection', c ? `${c.effectiveType || ''} · ${c.downlink != null ? c.downlink + ' Mbps' : ''} · rtt ${c.rtt != null ? c.rtt + ' ms' : '?'}${c.saveData ? ' · data saver' : ''}` : 'not exposed by this browser'],
            ['screen', `${screen.width}×${screen.height} @${devicePixelRatio}x · ${matchMedia('(dynamic-range: high)').matches ? 'HDR display' : 'SDR'} · ${matchMedia('(color-gamut: rec2020)').matches ? 'rec2020' : matchMedia('(color-gamut: p3)').matches ? 'P3' : 'sRGB'}`],
            ['MSE', `${!!window.MediaSource}${window.ManagedMediaSource ? ' · ManagedMediaSource' : ''}`],
            ['user agent', navigator.userAgent],
        ]));
        return frag;
    }

    function bufferBar() {
        const dur = ui.duration || (isFinite(video.duration) ? video.duration : 0);
        const bar = h('div', { class: 'bufbar', title: 'buffered ranges (media element timeline)' });
        const total = dur || Math.max(1, ...Array.from({ length: video.buffered.length }, (_, i) => video.buffered.end(i)));
        for (let i = 0; i < video.buffered.length; i++) {
            bar.append(h('i', { style: `left:${(video.buffered.start(i) / total) * 100}%;width:${((video.buffered.end(i) - video.buffered.start(i)) / total) * 100}%` }));
        }
        bar.append(h('b', { style: `left:${(video.currentTime / total) * 100}%` }));
        return bar;
    }

    function graphs() {
        return h('div', null,
            graph('network in', [{ data: S.net, color: '#7cf5c6' }], { unit: ' kbps' }),
            graph('decoded bitrate', [{ name: 'video', data: S.decV, color: '#82aaff' }, { name: 'audio', data: S.decA, color: '#c792ea' }], { unit: ' kbps' }),
            graph('buffer ahead', [{ data: S.buf, color: '#f5c26b' }], { unit: ' s', fixed: 1 }),
            graph('frames presented / dropped per second', [{ name: 'fps', data: S.fps, color: '#7cf5c6' }, { name: 'drop', data: S.drop, color: '#ff6b6b' }], { fixed: 1 }),
            graph('frame pacing (ms between frames)', [{ data: framePacing(), color: '#82aaff' }], { fixed: 1, min0: false }),
            graph('sidecar ffmpeg speed (× realtime; paused near 0 is normal)', [{ data: S.speed, color: '#f5c26b' }], { unit: '×', fixed: 2 }),
            h('div', { class: 'k' }, 'Frame pacing comes from requestVideoFrameCallback: spikes mean judder or dropped frames.'),
        );
    }

    function framePacing() {
        const d = [];
        for (let i = 1; i < frameTimes.length; i++) d.push(frameTimes[i] - frameTimes[i - 1]);
        return d.slice(-HISTORY);
    }

    // ---------------------------------------------------------------- probe tab

    function probe() {
        const wrap = h('div');
        if (!probeFull) {
            wrap.append(h('div', { class: 'row2' },
                h('button', { class: 'act', onclick: loadProbe }, 'Run ffprobe on the source'),
                probeErr ? h('span', { class: 'bad' }, probeErr) : null));
            wrap.append(h('div', { class: 'k' }, 'Runs on the sidecar (full ffprobe -show_format -show_streams -show_chapters -show_programs).'));
            return wrap;
        }
        wrap.append(h('div', { class: 'row2' },
            h('button', { class: 'act', onclick: () => navigator.clipboard.writeText(JSON.stringify(probeFull, null, 2)) }, 'Copy JSON')));
        wrap.append(h('h4', null, 'highlights'), highlights(probeFull));
        wrap.append(h('h4', null, 'raw'), tree(probeFull, 'ffprobe', true));
        return wrap;
    }

    async function loadProbe() {
        probeErr = 'running…';
        render(true);
        try {
            probeFull = await api.getJSON(api.sidecarUrl('probe', { ...srcParams(), full: 1 }), 60000);
            probeErr = '';
            mediaCaps();
        } catch (err) { probeErr = [err.message, err.detail].filter(Boolean).join(': '); }
        render(true);
    }

    function highlights(p) {
        const f = p.format || {};
        const rows = [
            ['format', `${f.format_long_name || f.format_name} · ${f.duration ? api.fmt(+f.duration) : '?'} · ${f.size ? (f.size / 1e9).toFixed(2) + ' GB' : ''} · ${f.bit_rate ? kbps(+f.bit_rate) : ''}`],
            ['start time', f.start_time],
            ['chapters', (p.chapters || []).length || null],
        ];
        const out = h('div', null, table(rows));
        for (const s of p.streams || []) {
            const notes = [];
            if (s.codec_type === 'video') {
                const tr = s.color_transfer;
                if (tr === 'smpte2084') notes.push(['HDR10 / PQ', 'warn']);
                if (tr === 'arib-std-b67') notes.push(['HLG', 'warn']);
                if ((s.side_data_list || []).some((d) => /DOVI|Dolby Vision/i.test(d.side_data_type || ''))) {
                    const dv = s.side_data_list.find((d) => /DOVI|Dolby Vision/i.test(d.side_data_type));
                    notes.push([`Dolby Vision profile ${dv.dv_profile ?? '?'}${dv.dv_bl_signal_compatibility_id != null ? ' compat ' + dv.dv_bl_signal_compatibility_id : ''}`, 'warn']);
                }
                if (s.field_order && !['progressive', 'unknown'].includes(s.field_order)) notes.push([`interlaced (${s.field_order})`, 'bad']);
                if (s.r_frame_rate && s.avg_frame_rate && s.r_frame_rate !== s.avg_frame_rate) notes.push([`VFR? r=${s.r_frame_rate} avg=${s.avg_frame_rate}`, 'warn']);
                if (/10|12/.test(s.pix_fmt || '')) notes.push([`${/12/.test(s.pix_fmt) ? 12 : 10}-bit`, '']);
                if (s.sample_aspect_ratio && !['1:1', '0:1', 'N/A'].includes(s.sample_aspect_ratio)) notes.push([`anamorphic SAR ${s.sample_aspect_ratio}`, 'warn']);
            }
            if ((s.disposition || {}).attached_pic) notes.push(['cover art', '']);
            if ((s.disposition || {}).forced) notes.push(['forced', '']);
            if ((s.disposition || {}).default) notes.push(['default', '']);
            const t = s.tags || {};
            const line = s.codec_type === 'video'
                ? `${s.codec_name} ${s.profile || ''} L${s.level ?? '?'} · ${s.width}×${s.height} · ${s.pix_fmt} · ${s.color_space || '?'}/${s.color_transfer || '?'}/${s.color_primaries || '?'} · ${s.avg_frame_rate}`
                : s.codec_type === 'audio'
                    ? `${s.codec_name} ${s.profile || ''} · ${s.sample_rate} Hz · ${s.channels}ch ${s.channel_layout || ''} · ${s.bit_rate ? kbps(+s.bit_rate) : ''}`
                    : `${s.codec_name}`;
            out.append(h('div', { style: 'margin:6px 0' },
                h('span', { class: 'k' }, `#${s.index} ${s.codec_type}${t.language ? ' · ' + t.language : ''}${t.title ? ' · ' + t.title : ''}  `), line, h('br'),
                notes.map(([n, cls]) => h('span', { class: 'pill ' + cls }, n))));
        }
        return out;
    }

    function tree(v, name, open) {
        if (v && typeof v === 'object') {
            const d = h('details', open ? { open: '' } : null, h('summary', null, `${name} ${Array.isArray(v) ? `[${v.length}]` : '{…}'}`));
            for (const [k, x] of Object.entries(v)) d.append(tree(x, k, false));
            return d;
        }
        return h('div', { class: 'kv' }, h('span', { class: 'k' }, name + ': '), h('span', { class: typeof v === 'number' ? 'n' : 's' }, JSON.stringify(v)));
    }

    // ---------------------------------------------------------------- gop tab

    function analyzeTab() {
        const wrap = h('div');
        const tIn = h('input', { type: 'number', value: Math.floor(engine() ? engine().now() : 0), min: 0, step: 1 });
        const dIn = h('input', { type: 'number', value: 20, min: 1, max: 120, step: 1 });
        wrap.append(h('div', { class: 'row2' }, 'from', tIn, 's for', dIn, 's',
            h('button', { class: 'act', onclick: () => runAnalysis(+tIn.value, +dIn.value) }, analyzing ? 'analyzing…' : 'Analyze')));
        wrap.append(h('div', { class: 'k' }, 'Packet-level ffprobe of the source on the sidecar: every frame\'s size, keyframes (green), GOP length and bitrate.'));
        if (!analysis) return wrap;
        if (analysis.error) { wrap.append(h('div', { class: 'bad' }, analysis.error)); return wrap; }
        const v = analysis.stats.video || {}, a = analysis.stats.audio || {};
        wrap.append(h('h4', null, 'frames'), frameChart(analysis));
        wrap.append(table([
            ['frames · fps', `${v.frames} · ${v.fps}`],
            ['keyframes', v.keyframes],
            ['GOP (s)', v.gop_avg != null ? `avg ${v.gop_avg} · min ${v.gop_min} · max ${v.gop_max}` : 'one GOP or none in range', v.gop_max > 10 ? 'warn' : ''],
            ['video bitrate', v.avg_kbps != null ? `avg ${v.avg_kbps} kbps · peak 1s ${v.peak_kbps} kbps` : null],
            ['largest frame', v.max_frame ? `${Math.round(v.max_frame / 1024)} KB` : null],
            ['B-frames (pts ≠ dts)', String(v.b_frames)],
            ['audio bitrate', a.avg_kbps ? `${a.avg_kbps} kbps` : null],
        ]));
        return wrap;
    }

    async function runAnalysis(t, dur) {
        analyzing = true;
        render(true);
        try {
            analysis = await api.getJSON(api.sidecarUrl('analyze', { ...srcParams(), t, dur }), 130000);
            if (!analysis.stats) analysis = { error: 'The sidecar\'s answer could not be read.' };
        } catch (err) {
            analysis = { error: [err.message, err.detail].filter(Boolean).join(': ') };
        }
        analyzing = false;
        render(true);
    }

    function frameChart(an) {
        const c = h('canvas', { class: 'tall' });
        requestAnimationFrame(() => {
            const dpr = devicePixelRatio || 1, w = c.clientWidth, ht = c.clientHeight;
            c.width = w * dpr; c.height = ht * dpr;
            const g = c.getContext('2d');
            g.scale(dpr, dpr);
            const vids = an.video;
            if (!vids.length) return;
            const t0 = Math.min(...vids.map((x) => x[0])), t1 = Math.max(...vids.map((x) => x[0])) || t0 + 1;
            const maxSize = Math.max(...vids.map((x) => x[2]));
            const bw = Math.max(1, w / vids.length - 0.5);
            for (const [pts, , size, key] of vids) {
                const x = ((pts - t0) / (t1 - t0 || 1)) * (w - bw), bh = (size / maxSize) * (ht - 16);
                g.fillStyle = key ? '#7cf5c6' : '#3d4452';
                g.fillRect(x, ht - bh, bw, bh);
            }
            // Per-second bitrate line.
            const sec = {};
            for (const [pts, , size] of vids) sec[Math.floor(pts)] = (sec[Math.floor(pts)] || 0) + size * 8;
            const vals = Object.entries(sec).map(([s, b]) => [+s, b]);
            const peak = Math.max(...vals.map((v) => v[1]));
            g.strokeStyle = '#f5c26b'; g.lineWidth = 1.5; g.beginPath();
            vals.forEach(([s, b], i) => {
                const x = ((s + 0.5 - t0) / (t1 - t0 || 1)) * w, y = ht - 4 - (b / peak) * (ht - 20);
                i ? g.lineTo(x, y) : g.moveTo(x, y);
            });
            g.stroke();
            g.fillStyle = '#737a86'; g.font = '10px ui-monospace, monospace';
            g.fillText(`max frame ${Math.round(maxSize / 1024)} KB · line: bitrate per second (peak ${Math.round(peak / 1000)} kbps) · ${t0.toFixed(1)}–${t1.toFixed(1)} s`, 4, 11);
        });
        return c;
    }

    // ---------------------------------------------------------------- link tab
    //
    // The parts of chrome://media-internals a page can reach, for any link: the request
    // (status, redirects, type, ranges, CORS), the sidecar's ffprobe, what this browser says it
    // can decode, and a muted trial playback in a hidden element with its event timeline and
    // the browser's own error text (Chrome's carries the pipeline status, e.g.
    // DEMUXER_ERROR_NO_SUPPORTED_STREAMS). Decoder names aren't exposed to pages; "power
    // efficient" is the closest hint of hardware decoding.

    let linkUrl = '', linkRes = null;

    function linkTab() {
        const wrap = h('div');
        const input = h('input', { class: 'f', placeholder: 'any video link', value: linkUrl || (/^https?:/.test(ui.url) ? ui.url : '') });
        input.oninput = () => { linkUrl = input.value; };
        input.onkeydown = (ev) => { if (ev.key === 'Enter') runLinkTest(input.value.trim()); };
        wrap.append(input, h('div', { class: 'row2' },
            h('button', { class: 'act', onclick: () => runLinkTest(input.value.trim()) }, linkRes && linkRes.running ? 'testing…' : 'Test this link'),
            h('span', { class: 'k' }, 'request, CORS, codecs, trial playback')));
        if (linkRes) wrap.append(linkReport(linkRes));
        return wrap;
    }

    const kindOf = (u) => (/\.m3u8(\?|$)/i.test(u.pathname) ? 'hls' : /\.mpd(\?|$)/i.test(u.pathname) ? 'dash' : 'file');

    function codecsFor(p) {
        const out = [], v = p && p.video, a = p && p.audio && p.audio[0];
        if (v) {
            if (v.codec === 'h264') out.push(`avc1.${({ Baseline: '42', 'Constrained Baseline': '42', Main: '4d', High: '64', 'High 10': '6e' })[v.profile] || '64'}0028`);
            else if (v.codec === 'hevc') out.push(/10/.test(v.profile || v.pix_fmt || '') ? 'hvc1.2.4.L120.B0' : 'hvc1.1.6.L120.90');
            else if (v.codec === 'av1') out.push('av01.0.08M.08');
            else if (v.codec === 'vp9') out.push('vp09.00.40.08');
            else out.push(v.codec);
        }
        if (a) out.push({ aac: 'mp4a.40.2', mp3: 'mp4a.6B', ac3: 'ac-3', eac3: 'ec-3', opus: 'opus', flac: 'flac', vorbis: 'vorbis' }[a.codec] || a.codec);
        return out;
    }

    async function runLinkTest(url) {
        if (!url) return;
        linkUrl = url;
        const R = linkRes = { url, running: true };
        const step = () => { if (linkRes === R && tab === 'link') render(true); };
        step();
        let u;
        try { u = new URL(url); } catch { R.verdict = ['bad', 'Not a valid URL.']; R.running = false; return step(); }
        R.kind = kindOf(u);
        R.mixed = location.protocol === 'https:' && u.protocol === 'http:';

        // 1. The request, as this page sees it (CORS mode, first two bytes for files).
        const t0 = performance.now();
        try {
            const res = await fetch(url, { cache: 'no-store', headers: R.kind === 'file' ? { Range: 'bytes=0-1' } : {} });
            const hd = (k) => res.headers.get(k);
            R.http = { status: res.status, ms: Math.round(performance.now() - t0), redirected: res.redirected, final: res.url,
                type: hd('content-type'), length: hd('content-length'), range: hd('content-range'), ranges: hd('accept-ranges') };
            R.cors = true;
            if (R.kind !== 'file') R.manifest = (await res.text()).slice(0, 6000);
            else res.body && res.body.cancel();
        } catch (err) {
            R.cors = false;
            try { await fetch(url, { mode: 'no-cors', cache: 'no-store' }); R.reach = 'reachable, but the server sends no CORS headers'; }
            catch { R.reach = 'not reachable from this browser (network error, DNS, blocked, or http on an https page)'; }
        }
        step();

        // 2. The sidecar's view (server side: no CORS, follows http redirects).
        try { R.probe = await api.getJSON(api.sidecarUrl('probe', { src: url, hevc: 1 }), 45000); }
        catch (err) { R.probeErr = [err.message, err.detail].filter(Boolean).join(': '); }
        step();

        // 3. What this browser says it can decode.
        const codecs = codecsFor(R.probe);
        const mime = R.kind === 'hls' ? 'application/vnd.apple.mpegurl' : R.kind === 'dash' ? 'application/dash+xml'
            : (R.probe && /matroska|webm/.test(R.probe.container) ? 'video/webm' : 'video/mp4');
        const probeEl = document.createElement('video');
        R.canPlay = [[mime, probeEl.canPlayType(mime) || 'no']];
        if (codecs.length && R.kind === 'file') R.canPlay.push([`${mime}; codecs="${codecs.join(', ')}"`, probeEl.canPlayType(`${mime}; codecs="${codecs.join(', ')}"`) || 'no']);
        if (navigator.mediaCapabilities && R.probe && R.probe.video && codecs[0]) {
            const v = R.probe.video;
            try {
                R.caps = await navigator.mediaCapabilities.decodingInfo({ type: 'file', video: {
                    contentType: `video/mp4; codecs="${codecs[0]}"`, width: v.width || 1920, height: v.height || 1080,
                    bitrate: 8e6, framerate: v.fps || 24 } });
            } catch (err) { R.caps = { error: err.message }; }
        }
        step();

        // 4. Trial playback, muted, in a hidden element.
        R.trial = await trial(url, R.kind);
        R.running = false;
        R.verdict = verdict(R);
        step();
    }

    function trial(url, kind) {
        return new Promise((resolve) => {
            const v = h('video', { muted: '', playsinline: '', preload: 'auto', style: 'position:fixed;left:0;top:0;width:2px;height:2px;opacity:0;pointer-events:none' });
            v.muted = true;
            document.body.append(v);
            const t0 = performance.now(), ev = [];
            let frames = 0, first = null, done = false;
            const log = (name, extra) => ev.push([Math.round(performance.now() - t0), name, extra || '']);
            for (const n of ['loadstart', 'durationchange', 'loadedmetadata', 'loadeddata', 'canplay', 'canplaythrough', 'playing', 'waiting', 'stalled', 'error', 'resize']) {
                v.addEventListener(n, () => log(n, n === 'error' && v.error ? `${v.error.code} ${v.error.message || ''}`
                    : n === 'loadedmetadata' ? `${v.videoWidth}×${v.videoHeight} · ${isFinite(v.duration) ? api.fmt(v.duration) : 'live'}` : ''));
            }
            if (v.requestVideoFrameCallback) {
                const f = () => { frames++; if (first == null) { first = Math.round(performance.now() - t0); log('first frame'); } v.requestVideoFrameCallback(f); };
                v.requestVideoFrameCallback(f);
            }
            const end = () => {
                if (done) return;
                done = true;
                const out = { ev, frames, first, size: v.videoWidth ? `${v.videoWidth}×${v.videoHeight}` : null,
                    error: v.error ? `${v.error.code} ${v.error.message || ''}` : null,
                    audioBytes: v.webkitAudioDecodedByteCount, videoBytes: v.webkitVideoDecodedByteCount };
                v.removeAttribute('src'); v.load(); v.remove();
                resolve(out);
            };
            if (kind === 'dash' || (kind === 'hls' && !v.canPlayType('application/vnd.apple.mpegurl'))) {
                log('skipped', `${kind.toUpperCase()} isn't played natively in this browser (the player uses ${kind === 'hls' ? 'hls.js' : 'dash.js'}); see the manifest`);
                return end();
            }
            v.src = url;
            v.play().catch((err) => log('play() refused', err.message));
            v.addEventListener('error', () => setTimeout(end, 50), { once: true });
            setTimeout(end, 8000);
        });
    }

    function verdict(R) {
        const t = R.trial || {}, p = R.probe;
        const viaSidecar = p ? ` The sidecar can read it (${p.plan.video === 'copy' ? 'video copied' : 'video re-encoded'}, audio ${p.plan.audio.every((x) => x === 'copy') ? 'copied' : 'converted to AAC'}), so Auto/Remux plays it.` : '';
        if (R.mixed) return ['bad', 'http link on an https page: the browser blocks it.' + viaSidecar];
        if (t.error) return ['bad', `The browser can't play it directly: ${t.error}.` + viaSidecar];
        if (t.first == null && !t.ev.some((x) => x[1] === 'skipped')) return ['warn', 'No frame within 8 s (slow server, or the browser stalled).' + viaSidecar];
        if (t.audioBytes === 0 && p && p.audio.length) return ['warn', `Video plays, but no audio was decoded (${p.audio[0].codec} isn't supported here).` + viaSidecar];
        if (t.ev.some((x) => x[1] === 'skipped')) return [R.cors ? 'ok' : 'bad', R.cors ? 'Manifest is readable with CORS, so hls.js/dash.js can load it.' : 'No CORS headers: hls.js/dash.js can\'t load it in the browser.' + viaSidecar];
        return ['ok', `Plays directly: first frame after ${t.first} ms.${R.cors ? '' : ' No CORS, so audio boost/EQ won\'t work in Direct mode.'}`];
    }

    function linkReport(R) {
        const frag = document.createDocumentFragment();
        if (R.verdict) frag.append(h('div', { class: 'verdict ' + R.verdict[0] }, R.verdict[1]));
        frag.append(h('h4', null, 'request'), table([
            ['url', redact(R.url)],
            ['kind', R.kind],
            R.mixed ? ['mixed content', 'http on an https page: blocked by the browser', 'bad'] : null,
            R.http ? ['status', `${R.http.status} · ${R.http.ms} ms`, R.http.status >= 400 ? 'bad' : 'ok'] : null,
            R.http && R.http.redirected ? ['redirected to', redact(R.http.final), 'warn'] : null,
            R.http ? ['content-type', R.http.type] : null,
            R.http && R.kind === 'file' ? ['range requests', R.http.status === 206 ? `yes (${R.http.range})` : `no (status ${R.http.status}${R.http.ranges ? ', accept-ranges ' + R.http.ranges : ''})`, R.http.status === 206 ? 'ok' : 'warn'] : null,
            R.cors != null ? ['CORS', R.cors ? 'allowed' : R.reach, R.cors ? 'ok' : 'warn'] : null,
        ]));
        if (R.probe || R.probeErr) {
            const p = R.probe;
            frag.append(h('h4', null, 'sidecar ffprobe'), p ? table([
                ['container', `${p.container}${p.duration ? ' · ' + api.fmt(p.duration) : ' · live'}`],
                p.video ? ['video', `${p.video.codec} ${p.video.profile || ''} · ${p.video.width}×${p.video.height} · ${p.video.pix_fmt || ''} · ${p.video.fps || '?'} fps`] : null,
                ['audio', p.audio.map((a) => `${a.codec} ${a.channels || '?'}ch${a.language ? ' ' + a.language : ''}`).join(', ') || 'none'],
                ['subtitles', p.subtitles.map((x) => `${x.codec || ''}${x.language ? ' ' + x.language : ''}${x.text ? '' : ' (image)'}`).join(', ') || 'none'],
                ['remux plan', `video ${p.plan.video} · audio ${p.plan.audio.join(', ')}`],
                p.insecure_redirect ? ['redirect', 'bounces to plain http (direct playback impossible on https)', 'bad'] : null,
            ]) : h('div', { class: 'bad' }, R.probeErr));
        }
        if (R.canPlay) {
            frag.append(h('h4', null, 'this browser'), table([
                ...R.canPlay.map(([m, r]) => [`canPlayType ${m}`, r, r === 'no' ? 'bad' : r === 'probably' ? 'ok' : '']),
                R.caps ? ['decoding info', R.caps.error || `${R.caps.supported ? 'supported' : 'NOT supported'}${R.caps.smooth ? ' · smooth' : ''}${R.caps.powerEfficient ? ' · power efficient (likely hardware)' : ' · not power efficient (likely software)'}`, R.caps.supported ? 'ok' : 'bad'] : null,
            ]));
        }
        if (R.trial) {
            const t = R.trial;
            frag.append(h('h4', null, 'trial playback (muted, 8 s)'), table([
                ['first frame', t.first != null ? `${t.first} ms` : null, t.first == null ? 'warn' : 'ok'],
                ['decoded size', t.size],
                ['frames shown', t.frames || null],
                t.audioBytes != null ? ['audio decoded', `${Math.round(t.audioBytes / 1024)} KB`, t.audioBytes ? 'ok' : 'warn'] : null,
                ['error', t.error, t.error ? 'bad' : ''],
            ]));
            frag.append(h('div', { class: 'log' }, t.ev.map(([ms, name, extra]) => h('div', null, h('span', { class: 'tm' }, `+${ms} ms `), h('span', { class: 'src' }, name), ' ', extra))));
        }
        if (R.manifest) frag.append(h('h4', null, R.kind === 'hls' ? 'playlist' : 'manifest'), h('pre', { class: 'man' }, R.manifest.split('\n').slice(0, 60).join('\n')));
        if (R.running) frag.append(h('div', { class: 'k' }, 'running…'));
        return frag;
    }

    // ---------------------------------------------------------------- log tab

    // Record (admin only): this device's players send their log to the server (rec in the player).
    let recAdmin = null;
    function recSwitch() {
        const rec = api.rec;
        if (!rec || recAdmin === false) return null;
        if (recAdmin === null) {
            rec.admin().then((a) => { recAdmin = a; if (a && tab === 'log') render(true); }).catch(() => { recAdmin = false; });
            return null;
        }
        const on = rec.on();
        const box = h('input', { type: 'checkbox' });
        box.checked = on;
        box.onchange = () => { rec.set(box.checked); render(true); };
        const until = new Date(rec.until()).toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' });
        return h('label', { class: on ? 'rec on' : 'rec' }, box, h('span', null, on ? `Recording until ${until}` : 'Record to the server',
            h('small', null, on ? 'every player on this device, next episodes too · read it with /logs in the app'
                : `keeps this device's player logs for 12 hours, through episodes and reloads · /logs in the app`)));
    }

    function logTab() {
        const wrap = h('div');
        const rs = recSwitch();
        if (rs) wrap.append(rs);
        const f = h('input', { class: 'f', placeholder: 'filter', value: logFilter });
        f.oninput = () => { logFilter = f.value; render(true); setTimeout(() => { const x = body.querySelector('input.f'); x && (x.focus(), x.setSelectionRange(x.value.length, x.value.length)); }, 0); };
        wrap.append(f);
        const t0 = LOG.length ? LOG[0].t : Date.now();
        const list = h('div', { class: 'log' });
        for (const e of LOG.filter((x) => !logFilter || `${x.source} ${x.msg}`.toLowerCase().includes(logFilter.toLowerCase())).slice(-300)) {
            list.append(h('div', null, h('span', { class: 'tm' }, `+${((e.t - t0) / 1000).toFixed(2)}s `), h('span', { class: 'src' }, e.source), ' ', e.msg));
        }
        wrap.append(list);
        return wrap;
    }
    api.onLog = () => { if (!root.hidden && tab === 'log') render(true); };
    window.playerDebug = window.playerDebug || {};
    window.playerDebug.onLog = api.onLog;

    // ---------------------------------------------------------------- report

    // linkRes as the report says it: its own links and its manifest's redacted (a play pass or a
    // signed segment link is in both), and the trial playback left out (events and byte counts only).
    const linkForReport = (R) => {
        if (!R) return R;
        const { manifest, trial, ...rest } = R;
        return Object.assign(rest, {
            ...(R.url ? { url: redact(R.url) } : {}),
            ...(R.http ? { http: Object.assign({}, R.http, R.http.final ? { final: redact(R.http.final) } : {}) } : {}),
            ...(manifest ? { manifest: scrub(manifest).slice(0, 6000) } : {}),
            ...(trial ? { trial: Object.assign({}, trial, { ev: (trial.ev || []).map(([ms, name, extra]) => [ms, name, scrub(extra)]) }) } : {}),
        });
    };
    function report() {
        const e = engine();
        return {
            at: new Date().toISOString(), url: redact(ui.url), engine: e && { kind: e.kind, label: e.label, live: e.live },
            element: { currentTime: video.currentTime, duration: video.duration, readyState: video.readyState, networkState: video.networkState,
                size: [video.videoWidth, video.videoHeight], buffered: Array.from({ length: video.buffered.length }, (_, i) => [video.buffered.start(i), video.buffered.end(i)]),
                quality: video.getVideoPlaybackQuality ? video.getVideoPlaybackQuality() : null, error: video.error && { code: video.error.code, message: video.error.message } },
            probe: api.probe && api.probe(), ffprobe: probeFull, mediaCapabilities: mcResult, session, analysis, linkTest: linkForReport(linkRes),
            samples: S, fragments: frags, log: LOG, userAgent: navigator.userAgent,
        };
    }
    function reportText() { return scrub(JSON.stringify(report(), null, 2)); }
    function copyReport() { navigator.clipboard.writeText(reportText()).then(() => api.dlog('debug', 'report copied')); }
    function downloadReport() {
        const a = h('a', { href: URL.createObjectURL(new Blob([reportText()], { type: 'application/json' })), download: `player-debug-${Date.now()}.json` });
        a.click();
        setTimeout(() => URL.revokeObjectURL(a.href), 1000);
    }

    // ---------------------------------------------------------------- open/close

    function toggle(force) {
        root.hidden = force === undefined ? !root.hidden : !force;
        if (!root.hidden) show(tab);
    }
    window.playerDebug.toggle = toggle;
    show('overview');
})();
