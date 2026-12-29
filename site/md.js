// Markdown to HTML, as much of it as INSTALL.md uses: headings, paragraphs, lists (nested by
// indent, with code blocks inside), fenced code, tables, **bold**, `code` and [links](url).
// Not a general parser on purpose: a page of docs doesn't need a library.
function markdown(src) {
    const esc = (s) => s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
    const inline = (s) => esc(s)
        .replace(/`([^`]+)`/g, (_, c) => `<code>${c}</code>`)
        .replace(/\*\*([^*]+)\*\*/g, '<b>$1</b>')
        .replace(/\*([^*\n]+)\*/g, '<em>$1</em>')
        .replace(/!\[([^\]]*)\]\(([^)\s]+)\)/g, '<img src="$2" alt="$1" loading="lazy" />')
        .replace(/\[([^\]]+)\]\(([^)\s]+)\)/g, '<a href="$2">$1</a>');
    const slug = (s) => s.toLowerCase().replace(/`/g, '').replace(/[^a-z0-9 -]/g, '').trim().replace(/ +/g, '-');
    const lines = src.replace(/\r/g, '').split('\n');
    const out = [];
    const lists = []; // open lists, innermost last: { indent, tag }
    const close = (to) => { while (lists.length && lists[lists.length - 1].indent >= to) out.push(`</li></${lists.pop().tag}>`); };
    let para = [];
    const flush = () => { if (para.length) { out.push(`<p>${inline(para.join(' '))}</p>`); para = []; } };
    for (let i = 0; i < lines.length; i++) {
        const line = lines[i], indent = line.match(/^ */)[0].length, text = line.trim();
        if (text.startsWith('```')) {
            flush();
            const code = [];
            for (i++; i < lines.length && !lines[i].trim().startsWith('```'); i++) code.push(lines[i].slice(Math.min(indent, lines[i].match(/^ */)[0].length)));
            out.push(`<pre><code>${esc(code.join('\n'))}</code></pre>`);
            continue;
        }
        if (!text) { flush(); continue; }
        const h = text.match(/^(#{1,4}) (.*)/);
        if (h && !indent) { flush(); close(0); out.push(`<h${h[1].length} id="${slug(h[2])}">${inline(h[2])}</h${h[1].length}>`); continue; }
        if (text.startsWith('|') && !indent) {
            flush(); close(0);
            const cells = (l) => l.trim().replace(/^\||\|$/g, '').split(/(?<!\\)\|/).map((c) => c.replace(/\\\|/g, '|').trim());
            const head = cells(text); i++; // the |---| line
            const body = [];
            for (; i + 1 < lines.length && lines[i + 1].trim().startsWith('|'); i++) body.push(cells(lines[i + 1]));
            out.push(`<table><tr>${head.map((c) => `<th>${inline(c)}</th>`).join('')}</tr>${body.map((r) => `<tr>${r.map((c) => `<td>${inline(c)}</td>`).join('')}</tr>`).join('')}</table>`);
            continue;
        }
        const li = text.match(/^(-|\d+\.) (.*)/);
        if (li) {
            flush();
            const tag = li[1] === '-' ? 'ul' : 'ol', top = lists[lists.length - 1];
            if (top && top.indent === indent) out.push('</li><li>');
            else { if (top && top.indent > indent) { close(indent + 1); out.push('</li><li>'); } else { lists.push({ indent, tag }); out.push(`<${tag}><li>`); } }
            para = [li[2]];
            continue;
        }
        if (lists.length && indent <= lists[lists.length - 1].indent && !para.length) close(indent);
        para.push(text);
    }
    flush(); close(0);
    return out.join('\n');
}
if (typeof module !== 'undefined') module.exports = { markdown };
