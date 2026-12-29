// Downloads, written off the page's thread so a 3 GB file never slows typing. The page says what
// to fetch; this writes it into the browser's own storage (OPFS, downloads/<key>) and says how far
// it got. A sync access handle (workers only) is the one way to write there in every browser.
let ctl = null;

onmessage = ({ data: m }) => {
    if (m.op === 'cancel') ctl?.abort();
    if (m.op === 'start') run(m);
};

// resume: carry on from what's on disk (the server's /file honours Range); otherwise start over.
async function run({ key, url, resume }) {
    ctl = new AbortController();
    let h = null, at = 0, size = 0;
    try {
        const dir = await (await navigator.storage.getDirectory()).getDirectoryHandle('downloads', { create: true });
        h = await (await dir.getFileHandle(key, { create: true })).createSyncAccessHandle();
        at = resume ? h.getSize() : 0;
        const res = await fetch(url, { headers: at ? { Range: `bytes=${at}-` } : {}, cache: 'no-store', signal: ctl.signal });
        if (!res.ok) {
            const j = await res.json().catch(() => ({}));
            throw new Error(j.error || `the server answered HTTP ${res.status}`);
        }
        if (res.status !== 206) at = 0; // the whole file again
        h.truncate(at);
        // A relayed file says its size; a converted one doesn't (the page shows its own guess).
        size = Number((res.headers.get('Content-Range') || '').split('/')[1]) || (Number(res.headers.get('Content-Length')) || 0) + at;
        const reader = res.body.getReader();
        let told = 0;
        for (;;) {
            const { done, value } = await reader.read();
            if (done) break;
            h.write(value, { at });
            at += value.length;
            if (Date.now() - told > 500) { told = Date.now(); postMessage({ key, got: at, size }); }
        }
        h.flush();
        // All there? A relayed file: every byte. A converted one ends with its fragment index
        // (ffmpeg's mfra, whose last box is mfro): a server that stopped halfway never wrote it.
        const tail = new Uint8Array(16);
        if (at >= 16) h.read(tail, { at: at - 16 });
        const whole = size ? at === size : String.fromCharCode(...tail.subarray(4, 8)) === 'mfro';
        h.close();
        h = null;
        postMessage(whole ? { key, done: true, got: at, size: at } : { key, error: 'the download stopped before the end', got: at });
    } catch (err) {
        try { h?.flush(); h?.close(); } catch { }
        // No network (a TypeError from fetch or the read): '' says wait and carry on. Safari's
        // private browsing has no storage for files (UnknownError, SecurityError).
        const nowhere = ['UnknownError', 'SecurityError', 'NotAllowedError'].includes(err.name) && !h;
        postMessage({ key, got: at, size, error: err.name === 'AbortError' || err instanceof TypeError ? ''
            : nowhere ? "this browser won't keep files (a private window?)" : err.message || String(err) });
    }
    ctl = null;
}
