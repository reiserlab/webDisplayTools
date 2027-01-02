/**
 * status-row.js: the status row of the G6 Studio (plan, sections 2.2 and 2.14). One row at
 * the bottom of every tab: mode, board, panels, power, load, link. Each item has a card;
 * power, load and link keep the last 10 minutes in page memory, mode and power list their
 * changes.
 *
 *   createHistory(o)   the values of the last 10 minutes, and the changes, since Connect
 *   items(state)       what the row says: pure, one object per item
 *   powerItem(state)   the displays of the power section
 *   mount(host)        draws the row; update(items) changes only what changed
 *
 * A reading that is missing or old never looks like a good one: it has the level 'old' or
 * 'warn' and says so in words.
 *
 * LOADING: classic <script src> after wire.js and checks.js (window.G6StatusRow) and
 * CommonJS. No ES `export`.
 */
(function (root) {
    'use strict';

    const req = (path, name) =>
        typeof module !== 'undefined' && module.exports ? require(path) : root[name];
    const Wire = req('./wire.js', 'G6Wire');
    const Checks = req('./checks.js', 'G6Checks');

    const KEEP_MS = 10 * 60 * 1000;
    const CHANGES_MAX = 20;
    // How old the last good reading may be. Load is read every second; power every 5 s,
    // every 10 s in a run.
    const POWER_OLD_MS = 25000;
    const LOAD_OLD_MS = 5000;
    // Mode and link are read less often during a run.
    const LINK_OLD_MS = 12000;
    const MODE_OLD_MS = 25000;
    const LOAD_HIGH = 900; // permille

    /**
     * @param {object}   [o]
     * @param {Function} [o.now]     clock in ms (Date.now)
     * @param {number}   [o.keepMs]  how long values are kept
     */
    function createHistory(o) {
        const now = (o && o.now) || Date.now;
        const keepMs = (o && o.keepMs) || KEEP_MS;
        const series = new Map();
        const changes = new Map();
        let since = null;
        return {
            /** A new connection: everything starts again. */
            start() {
                series.clear();
                changes.clear();
                since = now();
            },
            get since() {
                return since;
            },
            now,
            keepMs,
            /** value null = the reading failed: a gap in the graph, not a zero. */
            add(name, value) {
                const t = now();
                let list = series.get(name);
                if (!list) series.set(name, (list = []));
                list.push({ t, v: typeof value === 'number' && isFinite(value) ? value : null });
                while (list.length && t - list[0].t > keepMs) list.shift();
            },
            values(name) {
                return series.get(name) || [];
            },
            /** Notes `text` when it differs from the last one. → true when it is a change. */
            change(name, text) {
                let list = changes.get(name);
                if (!list) changes.set(name, (list = []));
                if (list.length && list[list.length - 1].text === text) return false;
                list.push({ t: now(), text });
                if (list.length > CHANGES_MAX) list.shift();
                return list.length > 1;
            },
            changes(name) {
                return changes.get(name) || [];
            }
        };
    }

    const clock = (t) => {
        const d = new Date(t);
        const two = (n) => String(n).padStart(2, '0');
        return two(d.getHours()) + ':' + two(d.getMinutes()) + ':' + two(d.getSeconds());
    };
    const percent = (permille) => (permille / 10).toFixed(permille < 100 ? 1 : 0) + ' %';
    const ago = (ms) =>
        ms < 90000 ? Math.round(ms / 1000) + ' s' : Math.round(ms / 60000) + ' min';
    const volts = (mv) => String(Math.round(mv / 100) / 10) + ' V';
    const amps = (ma) => String(Math.round(ma / 100) / 10) + ' A';
    const upTime = (s) =>
        s < 3600
            ? Math.floor(s / 60) + ' min'
            : Math.floor(s / 3600) + ' h ' + (Math.floor(s / 60) % 60) + ' min';

    const isOld = (state, at, limit) => !at || state.now - at > limit;
    const oldText = (state, at) =>
        at ? 'The last good reading is ' + ago(state.now - at) + ' old.' : 'Not read yet.';

    const MODE_TEXT = {
        standard: 'The panels show each frame by themselves. No trigger is needed.',
        '2p_imaging': 'The panels wait for the microscope’s trigger on Digital IO 2.'
    };

    function modeItem(state, h) {
        const rec = state.mode;
        const st = Checks.modeStatus(rec);
        const m = rec && Wire.MODES.find((x) => x.value === rec.mode);
        const old = isOld(state, state.modeAt, MODE_OLD_MS);
        // The name of a mode is shown only with the settings of that mode behind it.
        const bad = rec ? Wire.modeProblem(rec) : '';
        const good = rec && st.level !== 'warn' && m && !bad;
        const lines = [
            rec && rec.custom
                ? 'A private setting was changed. Choose Standard or 2P imaging in the Console. Recorded runs are refused until then.'
                : m
                  ? MODE_TEXT[m.key]
                  : ''
        ];
        if (bad)
            lines.unshift(
                'Not as it should be: ' + bad + '. Choose the mode again in the Console.'
            );
        if (old) lines.push(oldText(state, state.modeAt));
        return {
            key: 'mode',
            label: 'Mode',
            text: good
                ? rec.label
                : rec && rec.custom
                  ? 'custom'
                  : m
                    ? 'check ' + rec.label
                    : rec
                      ? 'not known'
                      : 'not read',
            hint: '',
            level: good ? (old ? 'old' : '') : rec ? 'warn' : 'old',
            card: {
                title: 'Mode',
                facts: [['now', st.text]],
                lines,
                changes: h.changes('mode')
            }
        };
    }

    function boardItem(state) {
        const fw = state.fw;
        const info = state.info;
        const geom = fw ? Checks.displayGeom(fw, state.rows) : null;
        const name = Wire.boardName(state.boardId);
        const problem = Checks.rowsProblem(state.rows);
        const facts = [
            ['board', Checks.boardText(fw, state.boardId, state.rows)],
            [
                'rows driven',
                geom && state.rows
                    ? geom.rows + (geom.buildRows > geom.rows ? ' of ' + geom.buildRows : '')
                    : 'not read'
            ],
            ['firmware', Checks.firmwareText(fw)]
        ];
        const build = Wire.buildName(state.boardId, info);
        if (build) facts.push(['build', build]);
        facts.push(['MAC address', (info && info.mac) || 'not read']);
        facts.push([
            'running for',
            state.uptimeS === null || state.uptimeS === undefined
                ? 'not read'
                : upTime(state.uptimeS)
        ]);
        return {
            key: 'board',
            label: 'Board',
            text: name || (fw ? 'not reported' : 'not read'),
            hint: fw ? 'fw ' + String(fw.sha || 'unknown').slice(0, 7) + (fw.dirty ? '+' : '') : '',
            level: problem || state.boardNote ? 'warn' : fw && state.rows ? '' : 'old',
            card: { title: 'Board', facts, lines: [problem, state.boardNote].filter(Boolean) }
        };
    }

    function panelsItem(state) {
        const inv = state.inv;
        const c = Checks.panelCount(inv);
        const scanned = Checks.panelsScanned(inv);
        const facts = [];
        const lines = [];
        let text = 'not read';
        let level = 'old';
        if (c && !scanned) {
            text = 'not scanned';
            level = 'warn';
            lines.push(
                'The controller has not checked which panels answer. It does so at its start; the controller was told to drive another number of rows since.'
            );
        } else if (c) {
            text = c.present + ' of ' + c.total;
            level = c.missing.length ? 'warn' : '';
            facts.push(['found', text]);
            if (c.missing.length)
                facts.push(['no answer', 'panel ' + Checks.rangesText(c.missing)]);
            const empty = Checks.emptyRowsText(
                inv,
                state.fw ? Checks.displayGeom(state.fw, state.rows) : null
            );
            if (empty) lines.push(empty);
        } else
            lines.push(
                'The panel list was not read' + (state.invWhy ? ': ' + state.invWhy : '') + '.'
            );
        if (state.panelFirmware) facts.push(['firmware', state.panelFirmware]);
        if (state.invAt) facts.push(['read at', clock(state.invAt)]);
        return {
            key: 'panels',
            label: 'Panels',
            text,
            hint: '',
            level,
            card: { title: 'Panels', facts, lines }
        };
    }

    const UNPLUG = 'Unplug the supply and plug it in again.';

    // What the power section says for one record of 0x9B: the short text, its level and the
    // sentence of the card.
    function powerText(p) {
        if (!p) return { text: 'not read', level: 'old', line: '' };
        if (!p.chip || p.pdState === 7)
            return {
                text: 'USB-C: no answer',
                level: 'warn',
                line: 'The USB-C power chip does not answer.'
            };
        if (p.contract)
            return {
                text: 'USB-C ' + volts(p.contractMv) + ' ' + amps(p.contractMa),
                level: '',
                line: 'The supply and the board have agreed on this contract.'
            };
        if (!p.pdOn)
            return { text: 'USB-C 5 V, PD off', level: '', line: 'USB-C PD is switched off.' };
        if (p.vbusOk)
            return {
                text: 'USB-C: no contract',
                level: 'warn',
                hint: UNPLUG,
                line:
                    'USB-C has no contract (' +
                    p.pdStateName +
                    '). ' +
                    UNPLUG +
                    (p.ccLine === 0 ? ' No source is seen on either CC line.' : '')
            };
        return {
            text: 'USB-C: no supply',
            level: 'warn',
            line: 'No supply voltage is seen on the USB-C power jack.'
        };
    }

    // null: the board has no USB-C PD input, and the section is not shown.
    function powerItem(state, h) {
        if (!state.hasPower) return null;
        const p = state.power;
        const t = powerText(p);
        const old = isOld(state, state.powerAt, POWER_OLD_MS);
        const facts = [];
        const lines = [t.line];
        if (p) {
            facts.push([
                'current now',
                old || !p.currentFresh ? 'no fresh reading' : (p.supplyMa / 1000).toFixed(2) + ' A'
            ]);
            facts.push(['CC line', p.ccLine ? String(p.ccLine) : 'none']);
            facts.push(['PD state', p.pdStateName]);
            if (!p.powerGood)
                lines.push('The input protection reports that the supply is not good.');
        }
        if (old) lines.push(oldText(state, state.powerAt));
        return {
            key: 'power',
            label: 'Power',
            text: t.text + (old && p ? ' (old)' : ''),
            hint: t.hint || '',
            level: t.level || (p && !p.powerGood ? 'warn' : old ? 'old' : ''),
            card: {
                title: 'USB-C power',
                facts,
                lines,
                graph: { title: 'Supply current', unit: 'A', max: 3, values: h.values('power') },
                changes: h.changes('power')
            }
        };
    }

    function loadItem(state, h) {
        const s = state.load;
        const old = isOld(state, state.loadAt, LOAD_OLD_MS);
        const facts = [];
        if (s) {
            facts.push(['now', old ? 'no fresh reading' : percent(s.busy) + ' of each second']);
            facts.push(['peak', percent(s.busyMax) + ' since its start']);
            if (state.loadDetail) facts.push(['parts', state.loadDetail]);
        }
        return {
            key: 'load',
            label: 'Load',
            text: !s ? 'not read' : old ? 'not updating' : percent(s.busy),
            hint: '',
            level: !s || old ? 'old' : s.busy >= LOAD_HIGH ? 'warn' : '',
            card: {
                title: 'Controller load',
                facts,
                lines: old
                    ? [oldText(state, state.loadAt)]
                    : ['How busy the controller is: an estimate.'],
                graph: { title: 'Load', unit: '%', max: 100, values: h.values('load') }
            }
        };
    }

    function linkItem(state, h) {
        const now = state.link;
        const d = now ? Checks.linkSince(state.linkBase, now) : null;
        const old = isOld(state, state.linkAt, LINK_OLD_MS);
        const faults = d ? Checks.linkFaultsText(d) : '';
        const facts = [];
        if (d) {
            facts.push(['commands', d.run.toLocaleString('en-US')]);
            facts.push(['replies', d.replies.toLocaleString('en-US')]);
            facts.push(['bad frames', String(d.badFrames + d.unfinished)]);
            facts.push(['refused', String(d.refused)]);
            facts.push(['bytes dropped', String(d.bytesDropped)]);
            facts.push(['replies dropped', String(d.repliesDropped)]);
        }
        return {
            key: 'link',
            label: 'Link',
            text: !d ? 'not read' : faults || (old ? 'not updating' : 'clean'),
            hint: d && !faults ? d.run.toLocaleString('en-US') + ' commands' : '',
            level: faults ? 'warn' : !d || old ? 'old' : '',
            stays: !!faults, // a link with faults stays in the row at every width
            card: {
                title: 'USB link ' + Checks.linkFromText(state.linkFrom),
                facts,
                lines: old ? [oldText(state, state.linkAt)] : [],
                graph: { title: 'Commands per second', unit: '', max: 20, values: h.values('link') }
            }
        };
    }

    /**
     * What the row says.
     * @param {object} state  the readings of the page, each with the time of its last good
     *   read (…At, ms): mode, boardId, fw, info, rows, inv, invWhy, invAt, hasPower, power,
     *   powerAt, load, loadAt, link, linkBase, linkFrom, linkAt, uptimeS; `connected`, `now`
     * @param {object} history  createHistory()
     * @returns {Array} [] while there is no connection
     */
    function items(state, history) {
        if (!state || !state.connected) return [];
        return [
            modeItem(state, history),
            boardItem(state),
            panelsItem(state),
            powerItem(state, history),
            loadItem(state, history),
            linkItem(state, history)
        ].filter(Boolean);
    }

    // ───────────────────────── drawing ─────────────────────────

    const GRAPH_W = 240;
    const GRAPH_H = 36;

    /** The polyline parts of a graph: one list of points per stretch without a gap. */
    function graphParts(values, max, now, keepMs) {
        const top = Math.max(max, ...values.map((p) => (p.v === null ? 0 : p.v)));
        const parts = [];
        let part = null;
        let last = null;
        for (const p of values) {
            const gap = last !== null && p.t - last > 30000; // no reads for a while
            if (p.v === null || gap) part = null;
            last = p.t;
            if (p.v === null) continue;
            if (!part) parts.push((part = []));
            const x = GRAPH_W * (1 - (now - p.t) / keepMs);
            const y = GRAPH_H - 1 - (GRAPH_H - 2) * (p.v / top);
            part.push([Math.round(x * 10) / 10, Math.round(y * 10) / 10]);
        }
        return { top, parts };
    }

    function mount(host, o) {
        const doc = host.ownerDocument;
        const keepMs = (o && o.keepMs) || KEEP_MS;
        const now = (o && o.now) || Date.now;
        const el = (tag, cls, text) => {
            const n = doc.createElement(tag);
            if (cls) n.className = cls;
            if (text !== undefined) n.textContent = text;
            return n;
        };
        const SVG = 'http://www.w3.org/2000/svg';

        function graph(g) {
            const box = el('div', 'sr-graph');
            const { top, parts } = graphParts(g.values, g.max, now(), keepMs);
            const unit = g.unit ? ' ' + g.unit : '';
            box.append(el('h3', '', g.title + ', 0 to ' + Math.round(top * 10) / 10 + unit));
            const svg = doc.createElementNS(SVG, 'svg');
            svg.setAttribute('viewBox', '0 0 ' + GRAPH_W + ' ' + GRAPH_H);
            svg.setAttribute('preserveAspectRatio', 'none');
            svg.setAttribute('aria-hidden', 'true');
            for (const pts of parts) {
                const line = doc.createElementNS(SVG, 'polyline');
                const all = pts.length > 1 ? pts : [pts[0], [pts[0][0] + 1, pts[0][1]]];
                line.setAttribute('points', all.map((p) => p.join(',')).join(' '));
                svg.append(line);
            }
            const ends = el('div', 'sr-ends');
            ends.append(el('span', '', '10 min ago'), el('span', '', 'now'));
            box.append(svg, ends);
            return box;
        }
        function fillCard(box, card) {
            const list = el('dl');
            for (const [k, v] of card.facts) list.append(el('dt', '', k), el('dd', '', v));
            const parts = [el('h3', '', card.title), list];
            for (const line of card.lines) if (line) parts.push(el('p', '', line));
            if (card.graph) parts.push(graph(card.graph));
            if (card.changes && card.changes.length) {
                parts.push(el('h3', '', 'Changes'));
                const ol = el('dl', 'sr-changes');
                for (const c of card.changes.slice(-6))
                    ol.append(el('dt', '', clock(c.t)), el('dd', '', c.text));
                parts.push(ol);
            }
            box.replaceChildren(...parts);
        }

        host.classList.add('sr-wrap');
        const row = el('div', 'sr-row');
        row.setAttribute('role', 'group');
        row.setAttribute('aria-label', 'Controller status');
        const empty = el('span', 'sr-empty', 'Not connected');
        const more = el('details', 'sr-more');
        const summary = el('summary', '', 'all');
        summary.title = 'Every item in full';
        const all = el('div', 'sr-all');
        more.append(summary, all);
        row.append(empty, more);
        host.replaceChildren(row);

        const nodes = new Map();
        let last = [];
        function node(key) {
            let n = nodes.get(key);
            if (n) return n;
            n = { el: el('div', 'sr-item sr-' + key), card: el('div', 'sr-card') };
            n.el.tabIndex = 0;
            n.label = el('span', 'sr-label');
            n.text = el('span', 'sr-text');
            n.hint = el('span', 'sr-hint');
            n.el.append(n.label, n.text, n.hint, n.card);
            const open = () => fillCurrent(key);
            n.el.addEventListener('pointerenter', open);
            n.el.addEventListener('focus', open);
            nodes.set(key, n);
            return n;
        }
        function fillCurrent(key) {
            const item = last.find((i) => i.key === key);
            if (item) fillCard(nodes.get(key).card, item.card);
        }
        const set = (n, text) => {
            if (n.textContent !== text) n.textContent = text;
        };
        function fillAll() {
            const boxes = last.map((i) => {
                const box = el('div', 'sr-full' + (i.level ? ' sr-is-' + i.level : ''));
                fillCard(box, i.card);
                box.prepend(el('b', '', i.label + ': ' + i.text + (i.hint ? ' · ' + i.hint : '')));
                return box;
            });
            all.replaceChildren(...boxes);
        }
        more.addEventListener('toggle', () => {
            if (more.open) fillAll();
        });
        return {
            update(list) {
                last = list;
                empty.hidden = list.length > 0;
                more.hidden = list.length === 0;
                const keep = new Set(list.map((i) => i.key));
                for (const [key, n] of nodes) if (!keep.has(key)) n.el.remove();
                // In the order of the list, also when an item comes later than the others.
                let next = more;
                for (const i of list.slice().reverse()) {
                    const n = node(i.key).el;
                    if (n.nextSibling !== next) row.insertBefore(n, next);
                    next = n;
                }
                for (const i of list) {
                    const n = node(i.key);
                    set(n.label, i.label);
                    set(n.text, i.text);
                    set(n.hint, i.hint);
                    n.el.classList.toggle('sr-is-warn', i.level === 'warn');
                    n.el.classList.toggle('sr-is-old', i.level === 'old');
                    n.el.classList.toggle('sr-stays', !!i.stays);
                    if (n.el.matches(':hover, :focus-within')) fillCard(n.card, i.card);
                }
                if (more.open) fillAll();
            },
            close() {
                more.open = false;
            }
        };
    }

    const api = {
        KEEP_MS,
        MODE_OLD_MS,
        MODE_TEXT,
        createHistory,
        items,
        powerText,
        powerItem,
        graphParts,
        mount
    };
    if (typeof module !== 'undefined' && module.exports) module.exports = api;
    if (root) root.G6StatusRow = api;
})(typeof window !== 'undefined' ? window : typeof globalThis !== 'undefined' ? globalThis : null);
