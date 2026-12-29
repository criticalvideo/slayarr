// Each feature's recording takes its drawing's place when there is one (the story at the top of the
// page is story.js). Plain script, no build step.
(() => {
    const $ = (id) => document.getElementById(id);

    // ---------------------------------------------------------------- recordings
    // <div class="shot" data-media="search"> shows media/search.mp4 (or .webm, or .gif) when the
    // file is there, and its drawing when it isn't. A missing file must answer 404 (404.html is
    // what makes Cloudflare Pages do that instead of sending the home page).
    const probe = async (url) => {
        try {
            const r = await fetch(url, { method: 'HEAD' });
            return r.ok && /^(video|image)\//.test(r.headers.get('content-type') || '');
        } catch { return false; }
    };
    // Publishing writes media/index.txt, the folder's file names, so the page asks once. Without it
    // (looking at the folder on your own machine) each name is tried.
    const listed = fetch('media/index.txt').then((r) => r.ok && /^text\/plain/.test(r.headers.get('content-type') || '') ? r.text() : null)
        .then((t) => t === null ? null : new Set(t.split('\n').map((l) => l.trim()))).catch(() => null);
    const has = async (url) => { const set = await listed; return set ? set.has(url.replace('media/', '')) : probe(url); };
    document.querySelectorAll('.shot[data-media]').forEach(async (shot) => {
        const name = 'media/' + shot.dataset.media;
        for (const ext of ['mp4', 'webm', 'gif']) {
            if (!await has(`${name}.${ext}`)) continue;
            let el;
            if (ext === 'gif') { el = new Image(); el.className = 'rec'; el.alt = ''; el.loading = 'lazy'; }
            else {
                el = document.createElement('video');
                Object.assign(el, { muted: true, loop: true, playsInline: true, preload: 'metadata' });
                el.setAttribute('muted', ''); el.setAttribute('playsinline', '');
                // A still for before it plays, if there is one beside it (media/search.jpg).
                if (await has(`${name}.jpg`)) el.poster = `${name}.jpg`;
                // Plays while it's on screen, rests when it isn't: six videos at once is a hot phone.
                new IntersectionObserver(([e]) => { e.isIntersecting ? el.play().catch(() => {}) : el.pause(); }, { threshold: 0.35 }).observe(el);
            }
            el.src = `${name}.${ext}`;
            shot.replaceChildren(el);
            return;
        }
    });

    // ---------------------------------------------------------------- copy
    const copy = $('copy');
    if (copy) copy.onclick = async () => {
        try { await navigator.clipboard.writeText($('cmd').textContent); copy.textContent = 'COPIED'; }
        catch { copy.textContent = 'SELECT IT'; }
        setTimeout(() => { copy.textContent = 'COPY'; }, 1600);
    };
})();
