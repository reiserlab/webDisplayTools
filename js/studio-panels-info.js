/**
 * studio-panels-info.js — pure helpers behind the Arena Studio Console's "Panels info"
 * tool: one cell per panel, laid out like the arena, showing temperature, health, the
 * error code a panel shows and whether its firmware differs. DOM-free, Node-tested
 * (tests/test-studio-panels-info.js). The stopped-display read loop and the layout stay
 * in js/studio-panel-temps.js.
 *
 * Where a cell's values come from (each source is optional):
 *   - reading   GET_PANEL_DIAG 0xD6, display stopped (StudioPanelTemps.sweep)
 *   - tail      GET_PANEL_TAIL 0xD8 table row: the panel's latest temperature and status
 *               flags, readable while the display runs (0xC2 feature `panel_tail`)
 *   - tailOne   GET_PANEL_TAIL 0xD8 one-panel record: last error code, ages, counts
 *   - replyBad  GET_PANEL_REPLY_STATS 0xD4: bad replies since this view started counting
 *               (0xC2 feature `panel_reply_check`)
 *   - inventory GET_PANEL_INVENTORY 0xD1 (StudioPanelInventory.summarize)
 *   - isp       the state of a panel in a programming pass
 *
 * Health is a summary for the eye, not an alarm: 'bad' = the panel reports a fault now
 * or does not answer, 'warn' = something to look at, 'ok', 'none' = no data yet.
 *
 * LOADING: classic <script src> (window-global `StudioPanelsInfo` + CommonJS), no ES
 * `export` (CLAUDE.md).
 */
(function (global) {
    'use strict';

    const isNum = (v) => typeof v === 'number' && Number.isFinite(v);

    /** A tail temperature older than this is not "live" (a panel reports about 10 times a second). */
    const LIVE_STALE_S = 3;
    // The controller's age byte stops at 25.4 s: "25.4 s or more". Such a value has no known
    // age, so it never counts as newer than anything.
    const TAIL_AGE_SATURATED_S = 25.4;
    // A row straight from the decoder carries the controller's age; a row from
    // createLive().row(panel, now) carries the elapsed age and says itself whether the
    // controller's age was at its limit (tempAgeUnknown). → the age to compare with, or Infinity.
    const ageUnknown = (row) =>
        typeof row.tempAgeUnknown === 'boolean'
            ? row.tempAgeUnknown
            : row.tempAgeS >= TAIL_AGE_SATURATED_S;
    const comparableAge = (row) => (ageUnknown(row) ? Infinity : row.tempAgeS);
    // During a run the live read is one table and one count summary this often, with a
    // short reply timeout; nothing while the closed loop steps the display.
    const LIVE_RUN_INTERVAL_MS = 5000;
    const LIVE_TIMEOUT_MS = 1500;
    const LIVE_RUN_TIMEOUT_MS = 400;
    const LIVE_RETRY_MS = 10000;

    /**
     * What the live pass may do now.
     * @param {object} s { running, closedLoop, lastAt (ms of the last pass that read), now (ms) }
     * → { read, extras, timeoutMs, reason }
     *   read    send the table / count requests on this pass
     *   extras  also the one-panel requests (error code, the clicked panel)
     */
    function livePlan(s) {
        if (s.closedLoop)
            return {
                read: false,
                extras: false,
                timeoutMs: 0,
                reason: 'the closed loop is on'
            };
        if (s.running) {
            const due = !isNum(s.lastAt) || s.now - s.lastAt >= LIVE_RUN_INTERVAL_MS;
            return { read: due, extras: false, timeoutMs: LIVE_RUN_TIMEOUT_MS, reason: '' };
        }
        return { read: true, extras: true, timeoutMs: LIVE_TIMEOUT_MS, reason: '' };
    }

    // Status flag → [level, words]. Order = bit order.
    const FLAGS = [
        [0x01, 'restarted', 'warn', 'restarted'],
        [0x02, 'error_showing', 'bad', 'shows an error code'],
        [0x04, 'error_event', 'warn', 'had an error'],
        [0x08, 'queue_drop', 'warn', 'dropped a message'],
        [0x10, 'scan_fault', 'bad', 'LED scan fault'],
        [0x20, 'psram_missing', 'bad', 'frame memory missing']
    ];

    const liveSupported = (features) => Array.isArray(features) && features.includes('panel_tail');
    const replySupported = (features) =>
        Array.isArray(features) && features.includes('panel_reply_check');

    function flagWords(flags) {
        if (!isNum(flags)) return [];
        return FLAGS.filter((f) => flags & f[0]).map((f) => f[3]);
    }
    function flagLevel(flags) {
        if (!isNum(flags)) return 'ok';
        let level = 'ok';
        for (const f of FLAGS) {
            if (!(flags & f[0])) continue;
            if (f[2] === 'bad') return 'bad';
            level = 'warn';
        }
        return level;
    }

    /** "31.2" on arenas up to 10 columns, "31" on wider ones (the cells are narrower). */
    function formatTemp(t, cols) {
        if (!isNum(t)) return '';
        return cols > 10 ? String(Math.round(t)) : t.toFixed(1);
    }

    /** "0.3 s", "25 s or more", "2 min" */
    function formatAge(s) {
        if (!isNum(s)) return 'unknown';
        if (s < 10) return s.toFixed(1) + ' s';
        if (s < 120) return Math.round(s) + ' s';
        return Math.round(s / 60) + ' min';
    }

    /**
     * Bad replies per panel since `base` (both = decodePanelReplySummary().badPerPanel).
     * A counter that went down was cleared on the controller: count from zero again.
     * A counter at its limit (65,535) cannot count further: it is shown as it is, never as
     * "no new bad replies".
     * → array (index = panel − 1) or null without data.
     */
    const REPLY_COUNT_MAX = 0xffff;
    function replyDelta(base, now) {
        if (!Array.isArray(now)) return null;
        return now.map((v, i) => {
            if (v >= REPLY_COUNT_MAX) return v;
            const b = Array.isArray(base) && isNum(base[i]) ? base[i] : 0;
            return v >= b ? v - b : v;
        });
    }

    const ISP_VIEW = {
        pending: { badge: '…', level: 'none', text: 'waiting to be programmed' },
        flashing: { badge: '⚡', level: 'none', text: 'programming now' },
        verifying: { badge: '≟', level: 'none', text: 'checking now' },
        verified: { badge: '✓', level: 'ok', text: 'programmed and checked' },
        flashed: { badge: '✓', level: 'ok', text: 'programmed (not checked)' },
        match: { badge: '✓', level: 'ok', text: 'matches the image' },
        mismatch: { badge: '≠', level: 'bad', text: 'does not match the image' },
        failed: { badge: '✗', level: 'bad', text: 'programming failed' },
        skipped: { badge: '✗', level: 'bad', text: 'programming failed' }
    };

    /**
     * Everything a grid cell shows.
     * @param {object} o
     * @param {{panel:number,row:number,col:number,skip:string|null}} o.cell
     * @param {number} o.cols                 columns of the grid (text width)
     * @param {object|null} [o.reading]       stopped read: {ok, tempAvgC, …} | {ok:false, error}
     * @param {number|null} [o.readAgeS]      age of that read
     * @param {object|null} [o.tail]          decodePanelTailTable().rows[i]
     * @param {object|null} [o.tailOne]       decodePanelTailOne()
     * @param {number|null} [o.replyBad]      bad replies since counting started
     * @param {object|null} [o.inventory]     StudioPanelInventory.summarize()
     * @param {string|null} [o.isp]           programming state of this panel
     * → { level, main, tempC, live, stale, badge, mark, reasons[] }
     */
    function cellInfo(o) {
        const cell = o.cell;
        const out = {
            level: 'none',
            main: '·',
            tempC: null,
            live: false,
            stale: false, // the temperature is an old live value (the display has stopped since)
            badge: '',
            mark: false,
            reasons: []
        };
        if (cell.skip) {
            out.level = 'skip';
            out.main = '';
            return out;
        }
        const r = o.reading || null;
        const tail = o.tail || null;
        const inv = o.inventory || null;
        let level = 'none';
        let ispOk = false;
        const raise = (to, why) => {
            if (to === 'bad' || (to === 'warn' && level !== 'bad') || level === 'none') level = to;
            if (why) out.reasons.push(why);
        };

        // Temperature: the newest of the live value and the stopped read. A live value whose
        // age is not known (the age byte is at its limit) never outranks a stopped read.
        const liveT =
            tail && isNum(tail.tempC) && isNum(tail.tempAgeS)
                ? Object.assign({}, tail, { tempAgeS: comparableAge(tail) })
                : null;
        const readT =
            r && r.ok
                ? isNum(r.tempAvgC)
                    ? r.tempAvgC
                    : isNum(r.tempLastC)
                      ? r.tempLastC
                      : null
                : null;
        const readAge = isNum(o.readAgeS) ? o.readAgeS : Infinity;
        if (liveT && (readT === null || liveT.tempAgeS <= readAge)) {
            out.tempC = liveT.tempC;
            out.live = liveT.tempAgeS <= LIVE_STALE_S;
            out.stale = !out.live;
        } else if (readT !== null) {
            out.tempC = readT;
        }
        const answered = !!(liveT && out.live) || !!(r && r.ok);
        if (out.tempC !== null) {
            out.main = formatTemp(out.tempC, o.cols);
            raise('ok');
        } else if (r && r.ok) {
            out.main = '…'; // answered, no temperature sample yet
            raise('ok');
        }
        if (r && !r.ok && !(liveT && out.live)) {
            out.main = '✕';
            out.tempC = null; // an older live value says nothing about a panel that does not answer now
            out.stale = false;
            raise('bad', 'no reply to the last read');
        }

        // Status flags the panel reports (only meaningful while they are fresh or nothing newer exists).
        // They have no age of their own: they are as old as the panel's temperature. A newer
        // stopped read that the panel answered outranks them (detailLines still shows them).
        const flagsOld = !!(r && r.ok && !(liveT && liveT.tempAgeS <= readAge));
        if (tail && isNum(tail.flags) && tail.flags && !flagsOld) {
            const words = flagWords(tail.flags);
            raise(flagLevel(tail.flags), words.join(', '));
            if (tail.flags & 0x02) out.badge = (o.tailOne && o.tailOne.lastErrorName) || 'ERR';
        }
        // Counters of the stopped read (since the panel's power-up).
        if (r && r.ok) {
            if (r.scanFaults > 0) raise('warn', r.scanFaults + ' LED scan faults since power-up');
            if (r.errorsShown > 0)
                raise('warn', r.errorsShown + ' error codes shown since power-up');
            if (r.queueDrops > 0) raise('warn', r.queueDrops + ' dropped messages since power-up');
        }
        if (isNum(o.replyBad) && o.replyBad > 0)
            raise(
                'warn',
                o.replyBad + ' bad repl' + (o.replyBad === 1 ? 'y' : 'ies') + ' to frames'
            );
        if (inv) {
            if (inv.mismatched && inv.mismatched.includes(cell.panel)) {
                out.mark = true;
                const noIsp = inv.noIsp && inv.noIsp.includes(cell.panel);
                raise(
                    'warn',
                    noIsp
                        ? 'does not answer the programming interface'
                        : inv.refPresent
                          ? 'firmware differs from the image on the card'
                          : 'firmware differs from most panels'
                );
            }
        }
        if (o.isp && ISP_VIEW[o.isp]) {
            const v = ISP_VIEW[o.isp];
            out.badge = v.badge;
            if (v.level === 'bad') raise('bad', v.text);
            else if (v.level === 'ok') {
                ispOk = true;
                if (level === 'none') level = 'ok';
            }
        }
        if (!answered && !ispOk && level === 'ok' && out.tempC === null) level = 'none';
        out.level = level;
        return out;
    }

    /** The firmware fingerprint a panel runs, as text, or null. */
    function fingerprintOf(inventory, panel) {
        if (!inventory || !Array.isArray(inventory.firmware)) return null;
        const f = inventory.firmware.find((x) => x.panels.includes(panel));
        return f ? f.hex : null;
    }

    /** Lines for the detail box (and the hover text) of one cell. Same inputs as cellInfo. */
    function detailLines(o) {
        const cell = o.cell;
        const lines = [
            'Panel ' + cell.panel + ' · row ' + (cell.row + 1) + ', column ' + (cell.col + 1)
        ];
        if (cell.skip === 'not installed') {
            lines.push('This rig has no panel in this column.');
            return lines;
        }
        if (cell.skip === 'no panel') {
            lines.push('The panel inventory found no panel here.');
            return lines;
        }
        const info = cellInfo(o);
        const r = o.reading || null;
        const tail = o.tail || null;
        const one = o.tailOne || null;
        if (info.tempC !== null) {
            let s = 'Temperature ' + info.tempC.toFixed(1) + ' °C';
            if (tail && isNum(tail.tempAgeS) && info.tempC === tail.tempC)
                s +=
                    tail.tempAgeS >= 25.4
                        ? ' (reported more than 25 s ago)'
                        : ' (reported ' + formatAge(tail.tempAgeS) + ' ago)';
            else if (r && r.ok)
                s +=
                    ' (read with the display stopped' +
                    (isNum(o.readAgeS) ? ', ' + formatAge(o.readAgeS) + ' ago' : '') +
                    ')';
            lines.push(s);
        } else if (r && !r.ok) {
            lines.push(
                'No reply to the last read: an empty position, or a panel without the query (' +
                    r.error +
                    ').'
            );
        } else {
            lines.push('No temperature yet.');
        }
        if (tail && isNum(tail.flags))
            lines.push(
                (info.live ? 'Status: ' : 'Status when it last reported: ') +
                    (tail.flags ? flagWords(tail.flags).join(', ') : 'no flag raised')
            );
        if (one) {
            if (one.lastErrorName)
                lines.push(
                    'Last error code ' +
                        one.lastErrorName +
                        (isNum(one.errorAgeMs)
                            ? ', ' + formatAge(one.errorAgeMs / 1000) + ' ago'
                            : '') +
                        ' · ' +
                        one.errorEvents +
                        ' error event' +
                        (one.errorEvents === 1 ? '' : 's')
                );
            lines.push(
                'Status messages: ' +
                    one.accepted +
                    ' accepted, ' +
                    one.rejected +
                    ' rejected, ' +
                    one.stale +
                    ' after a pause, ' +
                    one.unknown +
                    ' unknown'
            );
            if (one.match > 1000 && one.accepted === 0)
                lines.push(
                    'This panel confirms frames and sends no status: its firmware is probably older.'
                );
        }
        if (r && r.ok)
            lines.push(
                'Since power-up: ' +
                    r.msgCount +
                    ' messages, ' +
                    r.errorsShown +
                    ' error codes shown, ' +
                    r.queueDrops +
                    ' dropped, ' +
                    r.framesSkipped +
                    ' frames skipped, ' +
                    r.scanFaults +
                    ' scan faults'
            );
        const rep = o.replyOne || null;
        if (rep)
            lines.push(
                'Replies to frames: ' +
                    rep.match +
                    ' good, ' +
                    rep.empty +
                    ' empty, ' +
                    rep.none +
                    ' none, ' +
                    rep.mismatch +
                    ' wrong' +
                    (rep.lastClassName ? ' (last bad: ' + rep.lastClassName + ')' : '')
            );
        else if (isNum(o.replyBad))
            lines.push('Bad replies to frames since this view opened: ' + o.replyBad);
        const fp = fingerprintOf(o.inventory, cell.panel);
        if (fp)
            lines.push(
                'Firmware ' +
                    fp +
                    (info.mark
                        ? ' (differs)'
                        : o.inventory.refPresent
                          ? ' (matches the image on the card)'
                          : '')
            );
        if (o.isp && ISP_VIEW[o.isp]) lines.push('Programming: ' + ISP_VIEW[o.isp].text);
        if (info.reasons.length && info.level !== 'ok')
            lines.push((info.level === 'bad' ? 'Fault: ' : 'Look at: ') + info.reasons.join('; '));
        return lines;
    }

    /** Counts over the cell infos of a grid. → { panels, ok, warn, bad, none, min, max, maxPanel, live } */
    function summarize(items) {
        const s = {
            panels: 0,
            ok: 0,
            warn: 0,
            bad: 0,
            none: 0,
            min: null,
            max: null,
            maxPanel: null,
            live: 0
        };
        for (const it of items || []) {
            const info = it.info;
            if (info.level === 'skip') continue;
            s.panels++;
            s[info.level]++;
            if (info.live) s.live++;
            if (info.tempC === null) continue;
            if (s.min === null || info.tempC < s.min) s.min = info.tempC;
            if (s.max === null || info.tempC > s.max) {
                s.max = info.tempC;
                s.maxPanel = it.cell.panel;
            }
        }
        return s;
    }

    /** "20 panels · 18 ok · 1 to look at · 1 fault · 31.2 to 36.8 °C (panel 14 warmest)" */
    function describe(s) {
        if (!s || !s.panels) return '';
        if (s.none === s.panels) return s.panels + ' panels · no values yet';
        const parts = [s.panels + ' panel' + (s.panels === 1 ? '' : 's')];
        if (s.ok) parts.push(s.ok + ' ok');
        if (s.warn) parts.push(s.warn + ' to look at');
        if (s.bad) parts.push(s.bad + ' fault' + (s.bad === 1 ? '' : 's'));
        if (s.none) parts.push(s.none + ' no values');
        if (s.min !== null)
            parts.push(
                s.min.toFixed(1) +
                    ' to ' +
                    s.max.toFixed(1) +
                    ' °C (panel ' +
                    s.maxPanel +
                    ' warmest)'
            );
        return parts.join(' · ');
    }

    /** The rail's short text: "2 faults", "1 to look at", "31–37 °C", "–". */
    function railText(s) {
        if (!s || !s.panels) return '–';
        if (s.bad) return s.bad + ' fault' + (s.bad === 1 ? '' : 's');
        if (s.warn) return s.warn + ' to look at';
        if (s.min !== null) return s.min.toFixed(0) + '–' + s.max.toFixed(0) + ' °C';
        return '–';
    }

    /**
     * One line that says how current the grid is.
     * @param {object} o { supported, table, liveCount, readAt (ms)|null, now (ms),
     *                     paused (why the live read is paused, or ''),
     *                     problem (why the live read fails, or '') }
     */
    function statusLine(o) {
        const read =
            o.readAt && isNum(o.now)
                ? 'Last read with the display stopped ' +
                  formatAge((o.now - o.readAt) / 1000) +
                  ' ago.'
                : '';
        if (!o.supported)
            return (
                read ||
                'This controller firmware reports panel values only on a Read, with the display stopped.'
            );
        if (o.problem)
            return (
                'Not updating: ' +
                o.problem +
                '. The values shown are the last ones read.' +
                (read ? ' ' + read : '')
            );
        if (o.paused) return 'Live values paused: ' + o.paused + '.' + (read ? ' ' + read : '');
        if (!o.table) return read || 'Waiting for the controller.';
        if (!o.table.checkOn)
            return (
                'The reply check is off on the controller, so the panels are not heard while they display.' +
                (read ? ' ' + read : '')
            );
        if (o.liveCount > 0)
            return (
                'Live: ' +
                o.liveCount +
                ' panel' +
                (o.liveCount === 1 ? '' : 's') +
                ' reporting while the display runs.'
            );
        return (
            'Not live: panels report while a pattern runs at 10 frames a second or more.' +
            (read ? ' ' + read : '')
        );
    }

    /**
     * The live side: the latest snapshot table, the reply-check baseline and the
     * one-panel records worth fetching. No I/O.
     */
    function createLive() {
        const st = { table: null, at: 0, replyBase: null, reply: null, one: {}, oneFlags: {} };
        return {
            get table() {
                return st.table;
            },
            get at() {
                return st.at;
            },
            /** A new 0xD8 table. A panel whose flags changed loses its cached one-panel record. */
            acceptTable(table, now) {
                st.table = table;
                st.at = now;
                for (const row of table.rows) {
                    if (
                        st.oneFlags[row.panel] !== undefined &&
                        st.oneFlags[row.panel] !== row.flags
                    ) {
                        delete st.one[row.panel];
                        delete st.oneFlags[row.panel];
                    }
                }
            },
            /** A new 0xD4 summary. The first one is the baseline. */
            acceptReply(summary) {
                if (!st.replyBase) st.replyBase = summary.badPerPanel.slice();
                st.reply = summary;
            },
            /** Count bad replies from now. */
            rebase() {
                st.replyBase = st.reply ? st.reply.badPerPanel.slice() : null;
            },
            replyBad() {
                return st.reply ? replyDelta(st.replyBase, st.reply.badPerPanel) : null;
            },
            /**
             * The panel's row. With `now` (ms) the temperature age includes the time since
             * the table arrived, so a table that stops arriving goes stale by itself.
             */
            row(panel, now) {
                const row = st.table && st.table.rows[panel - 1] ? st.table.rows[panel - 1] : null;
                if (!row || !isNum(now) || !isNum(row.tempAgeS)) return row;
                const waited = Math.max(0, (now - st.at) / 1000);
                return Object.assign({}, row, {
                    tempAgeS: row.tempAgeS + waited,
                    tempAgeUnknown: row.tempAgeS >= TAIL_AGE_SATURATED_S
                });
            },
            one(panel) {
                return st.one[panel] || null;
            },
            acceptOne(rec) {
                st.one[rec.panel] = rec;
                const row = st.table && st.table.rows[rec.panel - 1];
                st.oneFlags[rec.panel] = row ? row.flags : rec.flags;
            },
            /** The next panel that shows an error code this view does not know yet, or null. */
            needOne(panels) {
                if (!st.table) return null;
                for (const row of st.table.rows) {
                    if (panels && !panels.includes(row.panel)) continue;
                    if (isNum(row.flags) && row.flags & 0x02 && !st.one[row.panel])
                        return row.panel;
                }
                return null;
            },
            liveCount(panels, now) {
                if (!st.table) return 0;
                const waited = isNum(now) ? Math.max(0, (now - st.at) / 1000) : 0;
                return st.table.rows.filter(
                    (r) =>
                        (!panels || panels.includes(r.panel)) &&
                        isNum(r.tempAgeS) &&
                        r.tempAgeS + waited <= LIVE_STALE_S
                ).length;
            },
            clear() {
                st.table = null;
                st.at = 0;
                st.replyBase = null;
                st.reply = null;
                st.one = {};
                st.oneFlags = {};
            }
        };
    }

    // ── The verify result of the whole arena ───────────────────────────────────
    /**
     * Fold the result of a check or a program pass over SOME panels into the result for the
     * whole arena (Studio.panelVerify: the run gate and the run header read it). A pass over
     * a few panels is never a verdict for all of them.
     *   prev  the result so far on THIS connection, or null
     *   r     { at, footer, image, controller, fleet: [panel…], ok: [panel…], bad: [panel…],
     *           unknown: [panel…] }
     *         image = the identity of the image on the card (version, CRC and size), null
     *         when it could not be read; ok = matches the image, bad = does not (or could
     *         not be programmed), unknown = programmed without a check (what was known
     *         about it is void)
     * An earlier result counts only for the same image, controller and arena size. Without
     * an image identity the pass can only make an earlier result worse (bad, unknown): it
     * never clears a failure and never adds a good panel. A pass that touched no panel
     * changes nothing.
     * → { at, footer, image, controller, ok: true | false | null, verified, total,
     *     mismatched, unchecked }; ok is null while no panel is known bad and some are not
     *   checked.
     */
    function mergeVerify(prev, r) {
        const fleet = (r && Array.isArray(r.fleet) ? r.fleet : []).filter(isNum);
        const inFleet = new Set(fleet);
        const list = (a) => (Array.isArray(a) ? a.filter((p) => inFleet.has(p)) : []);
        const ok = list(r.ok);
        const bad = list(r.bad);
        const unknown = list(r.unknown);
        const prevOk = !!prev && Array.isArray(prev.mismatched) && prev.total === fleet.length;
        if (prev && !ok.length && !bad.length && !unknown.length) return prev;
        const image = r.image || null;
        const controller = r.controller || null;
        const same = prevOk && (prev.controller || null) === controller;
        // The image could not be read: keep the earlier result, let it only get worse.
        const blind = !image && same;
        const usable = blind || (same && !!image && prev.image === image);
        const mism = new Set(usable ? prev.mismatched.filter((p) => inFleet.has(p)) : []);
        const unch = new Set(
            usable
                ? (Array.isArray(prev.unchecked) ? prev.unchecked : []).filter((p) =>
                      inFleet.has(p)
                  )
                : fleet
        );
        if (!blind) {
            for (const p of ok) {
                mism.delete(p);
                unch.delete(p);
            }
        }
        for (const p of bad) {
            mism.add(p);
            unch.delete(p);
        }
        for (const p of unknown) {
            if (!mism.has(p) || !blind) {
                mism.delete(p);
                unch.add(p);
            }
        }
        const asc = (set) => Array.from(set).sort((a, b) => a - b);
        return {
            at: r.at,
            footer: blind ? prev.footer || null : r.footer || null,
            image: blind ? prev.image || null : image,
            controller,
            ok: mism.size ? false : unch.size ? null : true,
            verified: fleet.length - mism.size - unch.size,
            total: fleet.length,
            mismatched: asc(mism),
            unchecked: asc(unch)
        };
    }

    // ── Selection for programming ──────────────────────────────────────────────
    const selectable = (lay) => lay.cells.filter((c) => !c.skip).map((c) => c.panel);

    /** Panels whose firmware differs from the image on the card (or from most panels). */
    function selectDiffer(lay, inventory) {
        if (!inventory || !Array.isArray(inventory.mismatched)) return [];
        const can = new Set(selectable(lay));
        return inventory.mismatched.filter((p) => can.has(p));
    }

    /**
     * Every panel the inventory found, among the positions of the grid. Without a usable
     * inventory nothing is selected (presentProblem says why): the rig's positions are not
     * evidence that a panel is fitted.
     */
    function selectPresent(lay, inventory) {
        if (!inventory || !inventory.presenceValid) return [];
        const present = new Set(inventory.present);
        return selectable(lay).filter((p) => present.has(p));
    }

    /**
     * Why "All present" has nothing to go on, or '' when the inventory can be used.
     * supported = the controller firmware has the panel inventory (0xC2 feature).
     */
    function presentProblem(inventory, supported) {
        if (!supported) return 'this controller firmware has no panel inventory';
        if (!inventory) return 'no panel inventory has been read on this connection yet';
        if (!inventory.presenceValid) return 'the panel scan has not finished';
        if (!inventory.present || !inventory.present.length) return 'the panel scan found no panel';
        return '';
    }

    /** [1,2,3,5] → "1-3,5" (the batch programmer's range text). */
    function rangeText(panels) {
        const p = Array.from(new Set(panels)).sort((a, b) => a - b);
        const parts = [];
        let i = 0;
        while (i < p.length) {
            let j = i;
            while (j + 1 < p.length && p[j + 1] === p[j] + 1) j++;
            parts.push(i === j ? String(p[i]) : p[i] + '-' + p[j]);
            i = j + 1;
        }
        return parts.join(',');
    }

    /** "3 panels selected: 1-2,7" / "No panel selected" */
    function selectionText(panels) {
        if (!panels || !panels.length) return 'No panel selected';
        return (
            panels.length +
            ' panel' +
            (panels.length === 1 ? '' : 's') +
            ' selected: ' +
            rangeText(panels)
        );
    }

    /** Programming states by panel from the batch programmer's report rows. */
    function ispByPanel(states) {
        const out = {};
        for (const s of states || []) out[s.panel] = s.state;
        return out;
    }

    const StudioPanelsInfo = {
        LIVE_STALE_S,
        TAIL_AGE_SATURATED_S,
        LIVE_RUN_INTERVAL_MS,
        LIVE_RETRY_MS,
        livePlan,
        FLAGS,
        ISP_VIEW,
        liveSupported,
        replySupported,
        flagWords,
        flagLevel,
        formatTemp,
        formatAge,
        replyDelta,
        cellInfo,
        fingerprintOf,
        detailLines,
        summarize,
        describe,
        railText,
        statusLine,
        createLive,
        selectable,
        mergeVerify,
        selectDiffer,
        selectPresent,
        presentProblem,
        rangeText,
        selectionText,
        ispByPanel
    };

    if (typeof module !== 'undefined' && module.exports) module.exports = StudioPanelsInfo;
    global.StudioPanelsInfo = StudioPanelsInfo;
})(typeof window !== 'undefined' ? window : globalThis);
