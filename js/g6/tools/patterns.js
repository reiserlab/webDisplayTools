/**
 * patterns.js: the Patterns tool of the Console. The patterns on the SD card: the list, what
 * the selected one holds and how it looks, adding, downloading and (unlocked) deleting.
 *
 * The listing and the records are those of studio-bench.js (Studio.bench.state); the sources
 * of Add are those of the page (Studio.addPatterns). The functions at the top need no page.
 */
(function (root) {
    'use strict';

    const node = typeof module !== 'undefined' && module.exports;
    const Core = node ? require('../checks.js') : root.G6Checks;
    const PREVIEW_MAX_BYTES = 1048576; // a larger file is not read for a preview

    const size = (bytes) =>
        bytes < 1024 * 1024
            ? Math.max(1, Math.round(bytes / 1024)) + ' kB'
            : (bytes / 1048576).toFixed(1) + ' MB';

    /** One row of the list per file. `infos`: file number → its 0x88 record, when it was read. */
    function rows(names, infos) {
        return names.map((file, i) => {
            const info = infos.get(i + 1);
            return {
                index: i + 1,
                file,
                label: file || '(no name)',
                frames: info ? String(info.frameCount) : '',
                levels: info ? 'GS' + Core.patternLevels(info) : '',
                old: !!(info && info.oldFile)
            };
        });
    }
    /** What the record says, in two lines. */
    function facts(info, mode) {
        return [
            info.frameCount +
                (info.frameCount === 1 ? ' frame' : ' frames') +
                ' · GS' +
                Core.patternLevels(info) +
                ' · ' +
                info.rows +
                ' × ' +
                info.cols +
                ' panels',
            (info.oldFile
                ? 'an old file: it stores a duty (' + info.storedByte + ') and no range'
                : 'stored range ' +
                  info.storedByte +
                  ' (' +
                  Core.rangeText(mode, info.storedByte) +
                  ')') +
                ' · ' +
                size(info.fileSize)
        ];
    }
    /** '' or why the file is not read for a preview now. `busy`: what has the controller. */
    function noPreview(info, displayOn, busy) {
        if (busy) return 'No preview now. ' + busy + ' Then click the pattern again.';
        if (info.fileSize > PREVIEW_MAX_BYTES) return 'No preview: the file is larger than 1 MB.';
        return displayOn
            ? 'No preview while the display is on. Press All off, then click the pattern again.'
            : '';
    }
    /** The number of the file that was selected by name, in a new listing. null = gone. */
    function again(file, names) {
        const at = file ? names.indexOf(file) : -1;
        return at < 0 ? null : at + 1;
    }
    function deleteQuestion(row, count) {
        return (
            'Delete pattern ' +
            row.index +
            ', ' +
            row.file +
            ', from the SD card? This cannot be undone.' +
            '\n\nA protocol that names it can then show another pattern: the one with its number.' +
            (row.index < count ? '\n\nEvery pattern after it moves up by one number.' : '')
        );
    }
    /**
     * One frame as RGBA, top row first (row 0 of a pattern is the bottom of the arena). Rows
     * from `driven` up do not reach the arena: they are dimmed.
     */
    function picture(pat, f, rgb, driven) {
        const w = pat.pixelCols;
        const h = pat.pixelRows;
        const out = new Uint8ClampedArray(w * h * 4);
        for (let r = 0; r < h; r++)
            for (let c = 0; c < w; c++) {
                const v = (pat.frames[f][r * w + c] / pat.maxValue) * (r < driven ? 1 : 0.25);
                const at = ((h - 1 - r) * w + c) * 4;
                for (let k = 0; k < 3; k++) out[at + k] = rgb[k] * v;
                out[at + 3] = 255;
            }
        return out;
    }

    const api = { rows, facts, noPreview, again, deleteQuestion, picture, PREVIEW_MAX_BYTES };
    if (node) module.exports = api;
    if (!root.document || !root.Studio.bench) return;

    // ───────────────────────── the tool ─────────────────────────

    const Studio = root.Studio;
    const $ = Studio.$;
    const Wire = root.G6Wire;
    const session = Studio.session;
    const bench = Studio.bench;
    const B = bench.state;

    const tool = Studio.tools.add({
        key: 'patterns',
        title: 'Patterns',
        side: 'left',
        html: `
<div class="con-th"><h3>Patterns</h3><span class="dim" id="patCount"></span><span class="spacer"></span>
  <button class="pill" id="patRefresh" title="Read the list of the SD card again">Refresh</button>
  <details class="con-menu" id="patAdd"><summary class="pill" title="Write patterns to the SD card. The display goes dark first.">Add ▾</summary>
    <div class="con-pop">
      <h4>One pattern</h4>
      <button class="pill" data-from="local" data-what="file" title="One or more .pat files of this computer">Local file…</button>
      <button class="pill" data-from="library" data-what="file" title="One pattern of a published protocol">Library…</button>
      <button class="pill" data-from="repo" data-what="file" title="One pattern of a course protocol, or a shared one">Course repo…</button>
      <h4>A folder</h4>
      <button class="pill" data-from="local" data-what="folder" title="Every .pat file of a folder of this computer">Local folder…</button>
      <button class="pill" data-from="library" data-what="folder" title="The patterns of a published protocol">Library…</button>
      <button class="pill" data-from="repo" data-what="folder" title="The patterns of a course protocol, or the shared ones">Course repo…</button>
    </div></details>
  <button class="pill" id="patZip" title="Save the whole card as one ZIP file. The display goes dark first.">Download ZIP</button></div>
<div class="pat-grid">
  <div class="con-list" id="patList"><table><tbody></tbody></table></div>
  <div><canvas class="pat-view" id="patView" width="200" height="40" role="img" aria-label="Preview of the selected pattern"></canvas>
    <p class="con-note"><b id="patName">No pattern selected.</b><span id="patFacts"></span></p>
    <p class="con-note warn" id="patWarn" role="status"></p></div>
</div>`
    });
    const body = tool.root.querySelector('tbody');
    const view = $('patView');

    let trs = []; // the rows of the table, in the order of the files
    let listing = null; // B.infos of the listing that is shown: a new one with every listing
    let names = [];
    let relook = false; // a new listing came: the selection is looked up when nothing is busy
    let sel = null; // { index, file }
    let token = 0; // the newest selection
    let reading = false; // its file is being read
    let pat = null; // its parsed file
    let frame = 0;
    let why = ''; // why it has no preview

    const button = (act, text, title) => {
        const b = document.createElement('button');
        b.type = 'button';
        b.dataset.act = act;
        b.textContent = text;
        b.title = title;
        return b;
    };
    function build() {
        trs = names.map((file, i) => {
            const tr = body.ownerDocument.createElement('tr');
            tr.dataset.index = String(i + 1);
            const cells = ['num', 'pat-file', 'num', '', 'pat-acts'].map((cls) => {
                const td = document.createElement('td');
                td.className = cls;
                tr.append(td);
                return td;
            });
            const label = file || '(no name)';
            cells[0].textContent = String(i + 1);
            const old = document.createElement('span');
            old.className = 'warn';
            old.title = 'An old file: it stores a duty and no range';
            cells[1].append(button('pick', label, label), old);
            const del = button('delete', '×', 'Delete this pattern (asks first)');
            del.className = 'adv-only warn';
            del.setAttribute('aria-label', 'Delete ' + label);
            const down = button('save', '↓', 'Download this pattern. The display goes dark first.');
            down.setAttribute('aria-label', 'Download ' + label);
            cells[4].append(down, del);
            return tr;
        });
        body.replaceChildren(...trs);
    }

    function render() {
        const on = session.connected;
        if (B.infos !== listing) {
            listing = B.infos;
            names = B.names;
            build();
            token++; // a preview of the old listing ends
            pat = null;
            reading = false;
            why = '';
            sel = sel &&
                again(sel.file, names) && { index: again(sel.file, names), file: sel.file };
            draw();
            relook = true;
        }
        if (relook && !busy()) {
            relook = false;
            select(sel && sel.index);
        }
        const list = rows(names, B.infos);
        list.forEach((r, i) => {
            const [, file, frames, levels] = trs[i].cells;
            if (frames.textContent !== r.frames) frames.textContent = r.frames;
            if (levels.textContent !== r.levels) levels.textContent = r.levels;
            file.lastChild.textContent = r.old ? ' old' : '';
            const picked = !!sel && sel.index === r.index;
            trs[i].classList.toggle('sel', picked);
            file.firstChild.setAttribute('aria-pressed', String(picked));
        });
        // While files are written the listing is not valid, but it is still what is shown.
        const count =
            B.listed || list.length ? list.length + (list.length === 1 ? ' file' : ' files') : '';
        $('patCount').textContent = count;
        tool.sub(
            count ? 'card · ' + count : on && B.ready ? 'card not read' : '—',
            on && B.ready && !count
        );
        const off = !!bench.blocked();
        for (const b of [$('patRefresh'), $('patZip')]) b.disabled = off;
        $('patAdd').inert = off;
        for (const b of body.querySelectorAll('[data-act=save],[data-act=delete]'))
            b.disabled = off;
        describe();
    }
    function describe() {
        const info = sel && B.infos.get(sel.index);
        const fit = Core.patternFit(info, bench.geom());
        $('patName').textContent = sel ? sel.file || '(no name)' : 'No pattern selected.';
        $('patFacts').textContent = info
            ? '\n' + facts(info, B.modeBad ? null : B.mode).join('\n')
            : '';
        $('patWarn').textContent = [fit.text, why].filter(Boolean).join(' ');
    }

    const rgb = () =>
        getComputedStyle(document.documentElement)
            .getPropertyValue('--accent')
            .match(/[0-9a-f]{2}/gi)
            .map((x) => parseInt(x, 16));
    function draw() {
        const w = pat ? pat.pixelCols : 200;
        const h = pat ? pat.pixelRows : 40;
        if (view.width !== w) view.width = w;
        if (view.height !== h) view.height = h;
        const ctx = view.getContext('2d');
        if (!pat) return ctx.clearRect(0, 0, w, h);
        const g = bench.geom();
        const driven = g ? g.rows * Core.PANEL_PX : h;
        ctx.putImageData(new ImageData(picture(pat, frame, rgb(), driven), w, h), 0, 0);
    }
    const still = root.matchMedia('(prefers-reduced-motion: reduce)');
    setInterval(() => {
        if (!pat || pat.frames.length < 2 || still.matches || !view.offsetWidth) return;
        frame = (frame + 1) % pat.frames.length;
        draw();
    }, 150);

    // Between two trials of a run the display is dark too: its card is not read there, nor while
    // the card is written, or read for a download.
    const busy = () =>
        session.running
            ? 'A run is active: wait for its end.'
            : bench.held && 'Wait: ' + bench.held;
    // The controller reads a file only with the display stopped. The page does not stop it for
    // a preview, and it does not read the file by itself when the display stops.
    async function select(index) {
        const mine = ++token;
        const infos = B.infos;
        const current = () => mine === token && infos === B.infos && session.connected;
        sel = index ? { index, file: names[index - 1] } : null;
        pat = null;
        frame = 0;
        why = '';
        reading = !!sel;
        draw();
        if (!sel) return;
        const lit = () => !!(B.allOn || (B.mode && B.mode.running));
        const wasLit = lit();
        try {
            why = busy() ? noPreview(null, false, busy()) : '';
            if (why) return;
            const info = await bench.patternInfo(index, true);
            if (!current()) return;
            if (!info) throw new Error('the controller could not read the file.');
            why = noPreview(info, wasLit || lit(), busy());
            if (why) return;
            why = 'Reading the preview …';
            render();
            await checkName(index, sel.file, true);
            if (!current()) return;
            const bytes = await session.readPatternFile(index, {
                background: true,
                maxBytes: PREVIEW_MAX_BYTES,
                timeoutMs: 60000,
                cancelled: () => !current() || !!busy()
            });
            if (!current()) return;
            pat = Studio.parsePat(bytes.slice().buffer);
            why = '';
            draw();
        } catch (e) {
            if (!current()) return;
            // Status 10: a display that began meanwhile.
            if (e.code === Wire.READ_CANCELLED)
                why = noPreview(null, false, busy() || 'The card was needed.');
            else
                why =
                    e.status === 10 ? noPreview({ fileSize: 0 }, true) : 'No preview: ' + e.message;
        } finally {
            if (mine === token) {
                reading = false;
                render();
            }
        }
    }

    // A read of the card, which needs the display stopped and takes a while.
    const readCard = (what, text, read) =>
        bench.guarded(what, async () => {
            const h = bench.hold(text + '.');
            let shown = '';
            try {
                await Studio.quiesceDisplay();
                const saved = await read((got, total) => {
                    const t = text + ': ' + (total ? Math.floor((100 * got) / total) : 100) + ' %';
                    if (t !== shown) h.say((shown = t));
                });
                bench.say('Read ' + saved + '. The browser saves it.', '', 6000);
            } finally {
                h.release();
            }
        });
    // The card is read and deleted by number: it must still be the file of the list.
    async function checkName(index, file, background) {
        if (!file) throw new Error('the name of this file was not read. Press Refresh.');
        const there = Wire.decodePatternFilename(
            await session.send(Wire.encodeGetPatternFilename(index), {
                silent: true,
                quiet: true,
                background: !!background
            })
        );
        if (there !== file) {
            B.listed = false; // a run lists the card again before it uses a number
            throw new Error(
                'number ' +
                    index +
                    ' on the card is now ' +
                    (there || 'another file') +
                    '. Press Refresh.'
            );
        }
    }
    const LIMITS = { timeoutMs: 60000, timeoutPerMiBMs: 60000 };
    const save = (index) =>
        readCard(
            'Download',
            'Reading ' + names[index - 1] + ' from the card',
            async (onProgress) => {
                await checkName(index, names[index - 1]);
                const bytes = await session.readPatternFile(index, { ...LIMITS, onProgress });
                const name = names[index - 1] || 'pattern_' + index + '.pat';
                Studio.saveFile(bytes, name);
                return name;
            }
        );
    const saveAll = () =>
        readCard('Download ZIP', 'Reading the card', async (onProgress) => {
            const zip = await session.readSdArchive({ ...LIMITS, timeoutMs: 300000, onProgress });
            Studio.saveFile(zip, 'sd_card.zip', 'application/zip');
            return 'sd_card.zip (' + size(zip.length) + ')';
        });

    async function remove(index) {
        if (!Studio.advanced)
            return bench.say('Delete: unlock Advanced mode in the top bar first.', 'warn', 8000);
        const row = rows(names, B.infos)[index - 1];
        if (!row.file)
            return bench.say(
                'Delete: the name of this file was not read. Press Refresh.',
                'warn',
                8000
            );
        const conn = session.connectionCount;
        if (!root.confirm(deleteQuestion(row, names.length))) return;
        await bench.guarded('Delete', async () => {
            if (session.connectionCount !== conn)
                throw new Error('Not deleted: the controller was connected again.');
            const h = bench.hold('A pattern is being deleted.');
            try {
                await Studio.quiesceDisplay();
                await checkName(index, row.file).catch((e) => {
                    throw new Error('Not deleted: ' + e.message);
                });
                await bench.command(
                    'Delete pattern ' + index + ', ' + row.file,
                    Wire.encodeDeletePatternFile(index)
                );
                bench.say('Deleted ' + row.file + '.', '', 6000);
            } finally {
                // Also after a refusal: the file can be gone although the controller reports an error.
                try {
                    await Studio.sdRefresh();
                } finally {
                    h.release();
                }
            }
        });
    }

    body.addEventListener('click', (e) => {
        const tr = e.target.closest('tr');
        const index = Number(tr.dataset.index);
        const b = e.target.closest('button');
        const act = b ? b.dataset.act : 'pick';
        if (act === 'save') return save(index);
        if (act === 'delete') return remove(index);
        // A click on the selected pattern reads it again when it has no preview.
        if (sel && sel.index === index && (pat || reading)) return;
        select(index);
        render();
    });
    $('patRefresh').addEventListener('click', () => bench.guarded('Refresh', Studio.sdRefresh));
    $('patZip').addEventListener('click', saveAll);
    $('patAdd').addEventListener('click', (e) => {
        const b = e.target.closest('[data-from]');
        if (b) Studio.addPatterns(b.dataset.from, b.dataset.what);
    });
    document.addEventListener('studio-ui-theme', draw); // its color
    bench.onChange(render);
    render();
})(typeof window !== 'undefined' ? window : globalThis);
