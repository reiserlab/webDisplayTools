/**
 * g6-studio-core.js: the pure logic of G6 Studio (g6_studio.html). The page holds the
 * DOM and the session calls; every decision that can be tested without a browser or a
 * controller is here.
 *
 * Specification: docs/development/g6-studio-feature-table.md (row numbers in comments).
 *
 * Classic dual-export (window.G6StudioCore + CommonJS). No DOM, no I/O.
 */
(function (root) {
    'use strict';

    const GW =
        (root && root.G6StudioWire) ||
        (typeof require === 'function' ? require('./g6-studio-wire.js') : null);

    const PANEL_PX = 20;

    // ───────────────────────── feature gates ─────────────────────────

    /**
     * What this controller can do, from its 0xC2 reply (`info`) and its 0xCB reply (`fw`).
     * The page sends a command only when its gate is true.
     */
    function gates(info, fw) {
        const F = GW.FEATURE;
        const has = (bit) => GW.hasFeature(info, bit);
        const cap = (name) =>
            !!info && Array.isArray(info.capabilities) && info.capabilities.indexOf(name) >= 0;
        return {
            health: cap('health'),
            ioExt: cap('io_ext'),
            inventory: has(F.PANEL_INVENTORY),
            qwiic: has(F.QWIIC),
            replyCheck: has(F.PANEL_REPLY_CHECK),
            tail: has(F.PANEL_TAIL),
            pwm: has(F.DIO34_PWM),
            windows: has(F.PANEL_WINDOWS),
            identity: has(F.PANEL_IDENTITY),
            range: has(F.RANGE),
            modes: has(F.MODES),
            power: has(F.POWER_INPUT),
            largerPattern: has(F.LARGER_PATTERN),
            // GET_LINK_COUNTERS 0x9C: part of the wire format this page speaks (version 2).
            linkCounters: has(F.FRAMED_LINK),
            // GET_PATTERN_BLOCK 0x8C: the only way this page reads a pattern file.
            blockRead: has(F.PATTERN_BLOCK_READ),
            // Named only: the page has no control for either (contract section 11).
            ledScan: has(F.LED_SCAN),
            panelRaw: has(F.PANEL_RAW),
            dio34: !!(fw && fw.dio34),
            // GET_ANALOG_CAL 0xA7 (the calibration record): capability `ai_cal`.
            aiCal: cap('ai_cal'),
            // GET_ACTIVE_ROWS 0xD2: the version record says whether the firmware has it.
            rows: !!(fw && fw.rowsSetting)
        };
    }

    // Why a control is disabled, in the words the page shows. '' = not disabled.
    const GATE_REASONS = {
        range: 'This controller firmware has no brightness range (feature 14).',
        modes: 'This controller firmware has no operating modes (feature 15).',
        modeSelect: 'This controller firmware has no operating modes (feature 15).',
        power: 'This board or firmware does not report its supply (feature 16).',
        qwiic: 'This board has no Qwiic jack, or its firmware does not report one.',
        pwm: 'This controller firmware has no PWM on Digital IO 3 and 4.',
        dio34: 'This controller firmware does not drive Digital IO 3 and 4.',
        windows: 'This controller firmware cannot read or set panel window tables (feature 10).',
        identity: 'This controller firmware cannot read panel identity (feature 11).',
        tail: 'This controller firmware does not report panel temperature.',
        replyCheck: 'This controller firmware does not check panel replies.',
        health: 'This controller firmware does not report its load.',
        ioExt: 'This controller firmware has no input and output commands.',
        inventory: 'This controller firmware has no panel inventory.'
    };

    function gateReason(g, name) {
        if (!g) return 'Not connected.';
        if (g[name]) return '';
        // `why`: a reason the page found on this connection (a record it cannot use).
        return (g.why && g.why[name]) || GATE_REASONS[name] || 'Not available on this controller.';
    }

    // ───────────────────────── status line (rows 2 to 5, 25) ─────────────────────────

    // Row 2. The board id is byte 15 of the 0x1E record (firmware with feature 15): the
    // board the firmware was built for. 0, or firmware without the record: "not reported".
    // The rows and columns the controller drives. `rowsState` is the reply of
    // GET_ACTIVE_ROWS 0xD2 (Wire.decodeActiveRows) or null: firmware without the setting
    // drives every row of its build, and its version record gives that count.
    function displayGeom(fw, rowsState) {
        if (rowsState) {
            return { rows: rowsState.rows, cols: rowsState.cols, buildRows: rowsState.buildRows };
        }
        if (fw && fw.rows > 0 && fw.cols > 0) {
            return { rows: fw.rows, cols: fw.cols, buildRows: fw.rows };
        }
        return null;
    }

    function boardText(fw, boardId, rowsState) {
        const name = GW.boardName(boardId);
        const g = displayGeom(fw, rowsState);
        let shape = '';
        if (g) {
            shape = g.cols + ' columns x ' + g.buildRows + ' rows';
            if (g.rows < g.buildRows) shape += ', ' + g.rows + ' driven';
        }
        if (name) return shape ? name + ', ' + shape : name;
        return shape ? shape + ', board not reported' : 'board not reported';
    }

    // The build line of the log and of the board's tooltip. '' when the reply does not say.
    function buildText(boardId, info) {
        const name = GW.buildName(boardId, info);
        if (!name) return '';
        const scan = GW.hasFeature(info, GW.FEATURE.LED_SCAN);
        return (
            'Firmware build ' +
            name +
            ' (named from the board and its features). It has ' +
            (scan ? 'the LED scan and the raw panel message' : 'the raw panel message') +
            ': this page uses neither.'
        );
    }

    // '' or what is wrong with the controller's stored row setting.
    function rowsProblem(rowsState) {
        if (rowsState && rowsState.source === 2) {
            return 'The stored panel-rows setting is damaged: the controller drives all its rows.';
        }
        return '';
    }

    const listText = (a) =>
        a.length < 2 ? String(a[0]) : a.slice(0, -1).join(', ') + ' and ' + a[a.length - 1];

    // Rows (1-based) in which no panel answered while another row has one that did.
    function emptyRows(inv, geom) {
        if (!inv || !Array.isArray(inv.entries) || !geom) return [];
        if (inv.entries.length !== geom.rows * geom.cols) return [];
        const byPanel = inv.entries.slice().sort((a, b) => a.panel - b.panel);
        const out = [];
        for (let r = 0; r < geom.rows; r++) {
            const row = byPanel.slice(r * geom.cols, (r + 1) * geom.cols);
            if (!row.some((e) => e.status >= 2)) out.push(r + 1);
        }
        return out.length < geom.rows ? out : [];
    }

    // '' when every driven row has a panel that answers.
    function emptyRowsText(inv, geom) {
        const empty = emptyRows(inv, geom);
        if (!empty.length) return '';
        const top = empty.every((r, i) => r === geom.rows - empty.length + 1 + i);
        return (
            'No panel answers in row ' +
            listText(empty) +
            ', and the controller drives ' +
            geom.rows +
            ' rows.' +
            (top
                ? ' If the row' +
                  (empty.length > 1 ? 's are' : ' is') +
                  ' not fitted, the controller can be set to drive ' +
                  (geom.rows - empty.length) +
                  ' (active panel rows, in Arena Studio).'
                : '')
        );
    }

    // How a pattern on the card fits the rows and columns the controller drives.
    // 'larger' = the same columns and more rows. `by` says who leaves out the other rows:
    // the controller when its firmware plays such a pattern (feature bit 17, contract
    // section 10), else the page, which sends the driven rows itself as streamed frames.
    function patternFit(info, geom, controllerPlays) {
        if (!info || !geom || !(info.rows > 0) || !(info.cols > 0))
            return { fit: 'unknown', text: '' };
        if (info.rows === geom.rows && info.cols === geom.cols) return { fit: 'exact', text: '' };
        const sizes =
            'This pattern is ' +
            info.rows +
            ' x ' +
            info.cols +
            ' panels and the controller drives ' +
            geom.rows +
            ' x ' +
            geom.cols +
            '.';
        if (info.cols === geom.cols && info.rows > geom.rows) {
            const shown =
                ' Only panel row' +
                (geom.rows > 1 ? 's 1 to ' + geom.rows : ' 1') +
                ' of ' +
                info.rows +
                ' reach the arena.';
            return {
                fit: 'larger',
                by: controllerPlays ? 'controller' : 'browser',
                text:
                    sizes +
                    shown +
                    (controllerPlays
                        ? ' The controller leaves out the other rows.'
                        : " The page sends them from the browser, frame by frame: the frame timing is the browser's, not the controller's.")
            };
        }
        return { fit: 'other', text: sizes + ' The controller refuses a pattern of another size.' };
    }

    // Where the frames are in a G6 pattern file. Version 2 files have an 18-byte header
    // and a 2-byte check after each frame, version 1 files a 17-byte header and none.
    const PAT_FRAME_PREFIX = 4;
    // Gray levels of a pattern. The info reply carries the byte of the file header:
    // 1 = 2 levels, 2 = 16 levels.
    function patternLevels(info) {
        return info && info.gsVal === 1 ? 2 : 16;
    }
    function patternLayout(bytes, info) {
        const block = patternLevels(info) === 2 ? 53 : 203;
        const panels = info.rows * info.cols;
        for (const [headerSize, trailer] of [
            [18, 2],
            [17, 0]
        ]) {
            const frameSize = PAT_FRAME_PREFIX + panels * block + trailer;
            if (bytes.length !== headerSize + info.frameCount * frameSize) continue;
            if (bytes[headerSize] !== 0x46 || bytes[headerSize + 1] !== 0x52) continue;
            return { headerSize, frameSize, block, panels, frameCount: info.frameCount };
        }
        throw new Error(
            'the file size (' +
                bytes.length +
                ' bytes) does not fit its frame count and panel count'
        );
    }

    // The streamed frame for frame `f`: the blocks of the first `panels` panels (the file
    // is row by row, so these are the first rows). `range` null = the byte in the file.
    function streamPayload(bytes, layout, f, panels, range) {
        if (!(f >= 0 && f < layout.frameCount))
            throw new RangeError('frame ' + f + ' is not in the file');
        if (!(panels >= 1 && panels <= layout.panels))
            throw new RangeError('the file has ' + layout.panels + ' panels');
        const at = layout.headerSize + f * layout.frameSize + PAT_FRAME_PREFIX;
        const out = new Uint8Array(PAT_FRAME_PREFIX + panels * layout.block);
        out[0] = 0x46; // "FR" and frame index 0, as every streamed frame
        out[1] = 0x52;
        out.set(bytes.subarray(at, at + panels * layout.block), PAT_FRAME_PREFIX);
        if (range !== null && range !== undefined) {
            for (let i = 1; i <= panels; i++) out[PAT_FRAME_PREFIX + i * layout.block - 1] = range;
        }
        return out;
    }

    // The frame a pattern is at after `elapsedMs` at `rate` frames per second (negative =
    // backward), from frame `start` of `n`.
    function streamFrameAt(elapsedMs, rate, start, n) {
        const steps = Math.floor((Math.max(0, elapsedMs) * Math.abs(rate)) / 1000);
        const f = (start + (rate < 0 ? -steps : steps)) % n;
        return f < 0 ? f + n : f;
    }

    function firmwareText(fw) {
        if (!fw) return 'firmware not reported';
        return (
            (fw.sha || 'unknown') +
            (fw.dirty ? '+' : '') +
            ' ' +
            (fw.date || '') +
            (fw.branch ? ' ' + fw.branch : '')
        ).trim();
    }

    // Panels that answered the presence check (status 2 to 6), of the positions asked.
    function panelCount(inv) {
        if (!inv || !Array.isArray(inv.entries)) return null;
        let present = 0;
        const missing = [];
        for (const e of inv.entries) {
            if (e.status >= 2) present++;
            else missing.push(e.panel);
        }
        return { present, total: inv.entries.length, missing };
    }

    // False when the controller has a panel list and has not checked which panels answer
    // (its "presence valid" flag is clear: after a change of the number of panel rows, or
    // when a display started before the check at power-on). Every entry then reads
    // "unknown", which is not "no answer".
    function panelsScanned(inv) {
        if (!inv || !Array.isArray(inv.entries) || typeof inv.flags !== 'number') return true;
        return !!(inv.flags & 0x01);
    }

    const NOT_SCANNED_TEXT =
        'The controller has not checked which panels answer (it clears its list when the ' +
        'number of panel rows changes). "Read panels" makes it check.';

    // One page of the panel list against the first page of the same read: '' when it fits.
    // `at` = the number of positions read so far (the page must start there).
    // -> { why, changed }: `changed` = the list itself changed under the read (another
    // read may give one list), not a page that is missing.
    function panelPageProblem(first, at, page) {
        const from = 'the page from panel ' + (at + 1) + ' on';
        if (!page) return { why: from + ' was refused or not understood', changed: false };
        if (!page.n || !page.entries || !page.entries.length) {
            return { why: from + ' was empty', changed: false };
        }
        if (page.first !== at) {
            return {
                why: from + ' starts at panel ' + (page.first + 1),
                changed: false
            };
        }
        if (page.panelCount !== first.panelCount) {
            return { why: 'the number of panels changed during the read', changed: true };
        }
        if (page.scanId !== first.scanId) {
            return {
                why: 'the controller checked its panels again during the read',
                changed: true
            };
        }
        if (page.flags !== first.flags) {
            return { why: 'the state of the list changed during the read', changed: true };
        }
        if (at + page.entries.length > first.panelCount) {
            return { why: from + ' has more panels than the list', changed: false };
        }
        return null;
    }
    /**
     * Read the WHOLE panel list, page by page. `readPage(first)` resolves with the decoded
     * page that starts at position `first` (null: refused or not understood).
     * A list is one list only when every page was read and all pages are of one check of
     * the panels (same scan number, same count, same state): half a list would be shown as
     * "N panels" and compared as "every panel". A list that changed under the read is read
     * again (`tries`, 3); a page that is missing is not.
     * -> { inv, why }: `inv` null with `why` '' = the first page was not read (no list);
     *    `inv` null with `why` = the list was not read in full, and why.
     */
    async function readPanelList(readPage, tries) {
        const max = tries || 3;
        let why = '';
        for (let attempt = 0; attempt < max; attempt++) {
            const first = await readPage(0);
            if (!first) return { inv: null, why };
            const entries = [];
            let bad = panelPageProblem(first, 0, first);
            if (!bad) entries.push(...first.entries);
            while (!bad && entries.length < first.panelCount) {
                const page = await readPage(entries.length);
                bad = panelPageProblem(first, entries.length, page);
                if (!bad) entries.push(...page.entries);
            }
            if (!bad) return { inv: Object.assign({}, first, { entries }), why: '' };
            why = bad.why;
            if (!bad.changed) break;
        }
        return { inv: null, why };
    }

    function panelCountText(inv) {
        const c = panelCount(inv);
        if (!c) return 'panels not read';
        if (!panelsScanned(inv)) return 'panels not scanned';
        return c.present === c.total
            ? c.present + ' panels'
            : c.present + ' of ' + c.total + ' panels';
    }

    // How much of each panel's firmware the check sums of the panel list cover. With a panel
    // firmware image on the card: the whole image (-> null). Without one the controller
    // takes the sum over the start of the firmware only (list flag 0x10, "prefix"), and
    // equal sums then do not show that two panels run the same firmware: the bench gave one
    // sum for two images. -> the number of bytes of that start (0 = the list does not say).
    function firmwareStartBytes(inv) {
        if (!inv || typeof inv.flags !== 'number' || !(inv.flags & 0x10)) return null;
        return typeof inv.fpLen === 'number' && inv.fpLen > 0 ? inv.fpLen : 0;
    }

    // "the first 64 KB" for firmwareStartBytes().
    function startText(bytes) {
        if (bytes >= 1024) return 'the first ' + Math.round(bytes / 1024) + ' KB';
        if (bytes > 0) return 'the first ' + bytes + ' bytes';
        return 'the start';
    }

    // The controller's link counters (GW.decodeLinkCounters) since `base`, the first read
    // of this connection. A count below its base means that the controller's counts started
    // again (it restarted): then EVERY count is taken from 0, not only the one that fell.
    // (Count by count, a fault count that came back up to its old base read as 0 again:
    // base 2 dropped replies, then 0, 1, 2, 3 gave 0, 1, 0, 1. Review of 2027-01-01.)
    // The page keeps the new base with linkRebase(), so a later sample is not held against
    // the old one.
    const LINK_FAULTS = [
        ['badFrames', 'bad frame', 'bad frames'],
        ['unfinished', 'unfinished frame', 'unfinished frames'],
        ['refused', 'refused command', 'refused commands'],
        ['bytesDropped', 'byte dropped', 'bytes dropped'],
        ['repliesDropped', 'reply dropped', 'replies dropped']
    ];
    const LINK_KEYS = ['run', 'replies'].concat(LINK_FAULTS.map((f) => f[0]));
    function linkFell(ref, now) {
        return !!(ref && now && LINK_KEYS.some((k) => now[k] < ref[k]));
    }
    function linkSince(base, now) {
        if (!now) return null;
        const from = base && !linkFell(base, now) ? base : null;
        const d = {};
        for (const k of LINK_KEYS) d[k] = now[k] - (from ? from[k] : 0);
        d.faults = LINK_FAULTS.reduce((n, f) => n + d[f[0]], 0);
        return d;
    }
    /**
     * The base for the samples after `now`. `prev` = the sample before it (null: none).
     * A count that is below the base or below the sample before it: the controller's counts
     * went back, and the base is 0 for every count from here on. Why they went back is not
     * known from the counts (a controller that restarts drops its USB connection, so within
     * one connection it is more likely that the counts were cleared or ran over): the page
     * says "went back", not "restarted".
     * -> { base, restarted } (`restarted` = the counts went back). No sample (`now` null):
     * the base stays.
     */
    function linkRebase(base, prev, now) {
        if (!now) return { base: base || null, restarted: false };
        if (!linkFell(base, now) && !linkFell(prev, now)) {
            return { base: base || now, restarted: false };
        }
        const zero = {};
        for (const k of LINK_KEYS) zero[k] = 0;
        return { base: zero, restarted: true };
    }
    // What the counts are counted from, as words: `from` = 'connect' (the first read of the
    // connection), 'click' (the user started them on the page), 'restart' (the counts went
    // back: linkRebase).
    const LINK_FROM = {
        connect: 'since Connect',
        click: 'since the counts were started here',
        restart: 'since the counts went back'
    };
    function linkFromText(from) {
        return LINK_FROM[from] || LINK_FROM.connect;
    }
    // The counts that must stay 0, as words: '' when all are 0.
    function linkFaultsText(d) {
        if (!d) return '';
        return LINK_FAULTS.filter((f) => d[f[0]] > 0)
            .map((f) => d[f[0]] + ' ' + (d[f[0]] === 1 ? f[1] : f[2]))
            .join(', ');
    }
    function linkText(d) {
        if (!d) return 'not read';
        const faults = linkFaultsText(d);
        return faults || 'clean · ' + d.run + ' commands';
    }
    // Every count, since Connect (or what `from` says, linkFromText) and as the controller
    // counts it (from its start, or from where its counts were cleared), one per line.
    function linkDetail(d, now, from) {
        if (!d || !now) return '';
        const line = (k, what) =>
            what +
            ': ' +
            d[k] +
            ' ' +
            linkFromText(from) +
            ', ' +
            now[k] +
            " in the controller's count";
        return [
            line('run', 'commands run'),
            line('replies', 'replies sent whole'),
            line('badFrames', 'bad frames'),
            line('unfinished', 'unfinished frames'),
            line('refused', 'commands refused before they ran'),
            line('bytesDropped', 'bytes dropped'),
            line('repliesDropped', 'replies dropped')
        ].join('\n');
    }

    // Row 4. The current is the eFuse monitor's nominal conversion: not calibrated.
    // `meanMa` = the mean of the 1 ms samples (createSupplyMean), when the page has one;
    // without it the single value of the status record is shown.
    function powerText(p, meanMa) {
        if (!p) return 'supply not read';
        if (!p.powerGood) return 'supply: power-good is low';
        const volts = p.contract && p.contractMv ? p.contractMv / 1000 : 5;
        const amps = (typeof meanMa === 'number' ? meanMa : p.supplyMa) / 1000;
        return amps.toFixed(2) + ' A, about ' + (volts * amps).toFixed(1) + ' W';
    }

    function powerDetail(p) {
        if (!p) return '';
        const parts = [];
        parts.push(p.powerGood ? 'power-good' : 'power-good LOW');
        if (p.contract) {
            parts.push(
                'USB-C contract ' +
                    (p.contractMv / 1000).toFixed(2) +
                    ' V, ' +
                    (p.contractMa / 1000).toFixed(2) +
                    ' A'
            );
        } else {
            parts.push(p.pdStateName);
        }
        if (!p.currentFresh) parts.push('current reading is old');
        return parts.join(' · ');
    }

    // Row 25. Counters are since boot or the last clear; the page shows differences
    // from the moment the display started (`base`). A counter that went down was
    // cleared or the controller restarted: the difference starts again from 0.
    function metronomeSince(base, now) {
        if (!now) return null;
        const d = (k) => {
            const b = base ? base[k] : 0;
            return now[k] >= b ? now[k] - b : now[k];
        };
        const late = d('lateSlots');
        const skippedSlots = d('skippedSlots');
        const skippedFrames = d('skippedFrames');
        return {
            frames: d('frames'),
            late,
            skippedSlots,
            skippedFrames,
            frameSendUs: now.frameSendUs,
            // Not a difference: the controller holds it at 255, so it cannot be subtracted.
            lostTicks: now.lostTicks || 0,
            clean: late === 0 && skippedSlots === 0 && skippedFrames === 0 && !now.lostTicks
        };
    }

    function metronomeText(m, refreshHz) {
        if (!m) return 'frame timing not read';
        const period = refreshHz > 0 ? Math.round(1e6 / refreshHz) : null;
        return (
            m.late +
            ' late, ' +
            (m.skippedSlots + m.skippedFrames) +
            ' skipped · frame sent in ' +
            (m.frameSendUs / 1000).toFixed(2) +
            ' ms' +
            (period ? ' of ' + (period / 1000).toFixed(1) + ' ms' : '') +
            (m.lostTicks
                ? ' · ' + (m.lostTicks >= 255 ? '255 or more' : m.lostTicks) + ' lost ticks'
                : '')
        );
    }

    // ───────────────────────── mode and range (rows 3, 7, 8, 23) ─────────────────────────

    // The text and level of the mode in the status line.
    function modeStatus(rec) {
        if (!rec) return { text: 'mode not reported', level: 'none' };
        if (rec.versionKnown === false) {
            return {
                text: 'mode record version ' + rec.version + ': not known to this page',
                level: 'warn'
            };
        }
        if (rec.custom) {
            return {
                text:
                    'custom (' +
                    rec.panelDisplayName +
                    ', ' +
                    rec.refreshHz +
                    ' per second; last selected: ' +
                    rec.selectedLabel +
                    ')',
                level: 'warn'
            };
        }
        return { text: rec.label + ' (' + rec.refreshHz + ' per second)', level: 'ok' };
    }

    // Row 8. With the panels in Triggered display (2P imaging) and the default Triggered
    // table, ranges above 4 are dimmer but not 1/32 and 1/64 (measured on the 10-10 on
    // 2026-12-21: range 6 is about 1/24 to 1/35 of range 0). A documented limit, by
    // decision: the ranges stay valid, the page does not name them as exact halvings.
    function rangeInexact(rec, range) {
        if (!rec || rec.versionKnown === false) return false;
        const twoP = GW.MODES.find((m) => m.key === '2p_imaging');
        return rec.panelDisplay === twoP.panelDisplay && range > GW.RANGE_MAX_EXACT_2P;
    }

    // The light of a range in words, for the picker and the note beside it. With
    // triggered panels ranges 5 and 6 keep their names and get an asterisk.
    function rangeText(rec, range) {
        return GW.rangeLabel(range) + (rangeInexact(rec, range) ? '*' : '');
    }

    // The legend of the asterisk. '' = nothing to say.
    function rangeLimitNote(rec, range) {
        if (!rangeInexact(rec, range)) return '';
        return (
            '* With triggered panels (2P imaging) ranges 5 and 6 are not exact halvings: use ranges 0 to ' +
            GW.RANGE_MAX_EXACT_2P +
            ' when the light level matters.'
        );
    }

    // Row 23. null = no problem or nothing to compare with.
    // A pattern rate that does not divide the refresh rate: the frames come at intervals
    // of two lengths, by design (133 frames/s at 400: 7.5 ms, and 10 ms now and then).
    // '' = nothing to say. Not a fault and not a warning. `frameCount`, when known: a
    // pattern of one frame is not stepped.
    function rateNote(frameRate, refreshHz, frameCount) {
        const fr = Math.abs(Number(frameRate));
        const rf = Number(refreshHz);
        if (!(fr > 0) || !(rf > 0) || fr > rf) return '';
        if (typeof frameCount === 'number' && frameCount < 2) return ''; // nothing to step
        const k = Math.floor(rf / fr + 1e-9);
        if (Math.abs(rf / fr - k) < 1e-9) return '';
        const ms = (n) => String(Math.round((n * 10000) / rf) / 10);
        return (
            'Pattern rate ' +
            fr +
            ' per second does not divide the refresh rate ' +
            rf +
            ' per second: the frames are expected at intervals of ' +
            ms(k) +
            ' ms and ' +
            ms(k + 1) +
            ' ms, by design.'
        );
    }

    function rateProblem(frameRate, refreshHz) {
        const fr = Math.abs(Number(frameRate));
        const rf = Number(refreshHz);
        if (!(fr > 0) || !(rf > 0)) return null;
        if (fr <= rf) return null;
        return (
            'Pattern rate ' +
            fr +
            ' per second is above the refresh rate ' +
            rf +
            ' per second: the controller skips frames.'
        );
    }

    // ───────────────────────── test frames (row 10) ─────────────────────────

    // 3 x 5 pixel font, rows top to bottom, bit 2 = left column.
    const FONT = {
        0: [7, 5, 5, 5, 7],
        1: [2, 6, 2, 2, 7],
        2: [7, 1, 7, 4, 7],
        3: [7, 1, 7, 1, 7],
        4: [5, 5, 7, 1, 1],
        5: [7, 4, 7, 1, 7],
        6: [7, 4, 7, 5, 7],
        7: [7, 1, 2, 2, 2],
        8: [7, 5, 7, 5, 7],
        9: [7, 5, 7, 1, 7]
    };

    const TEST_FRAMES = [
        { key: 'numbers', label: 'Panel numbers' },
        { key: 'checker', label: 'Checkerboard' },
        { key: 'gray', label: 'Gray steps (16 levels)' },
        { key: 'banks', label: 'Color banks (one pixel in four)' },
        { key: 'one', label: 'One panel' }
    ];

    /**
     * One test frame on a rows x cols panel grid, 16 gray levels (0 to 15), row-major,
     * row 0 = bottom, panel n = row * cols + col + 1 (the firmware's numbering).
     * @param {string} key   one of TEST_FRAMES
     * @param {{rows:number, cols:number}} geom  the controller's geometry (0xCB)
     * @param {{panel?:number, bank?:number}} [opts]  'one': which panel (1-based);
     *        'banks': which of the four positions in each 2 x 2 cell (0 to 3)
     * @returns {Uint8Array} length rows*20 * cols*20
     */
    function testFrame(key, geom, opts) {
        const rows = geom.rows;
        const cols = geom.cols;
        const R = rows * PANEL_PX;
        const C = cols * PANEL_PX;
        const grid = new Uint8Array(R * C);
        const o = opts || {};
        const set = (r, c, v) => {
            if (r >= 0 && r < R && c >= 0 && c < C) grid[r * C + c] = v;
        };
        if (key === 'checker') {
            for (let r = 0; r < R; r++)
                for (let c = 0; c < C; c++) if (((r >> 2) + (c >> 2)) & 1) grid[r * C + c] = 15;
        } else if (key === 'gray') {
            // 16 vertical bars across each panel pair, so every level is on every panel row.
            for (let r = 0; r < R; r++)
                for (let c = 0; c < C; c++) grid[r * C + c] = Math.floor((c % 40) / 2.5);
        } else if (key === 'banks') {
            const bank = Number.isInteger(o.bank) ? o.bank & 3 : 0;
            for (let r = 0; r < R; r++)
                for (let c = 0; c < C; c++)
                    if (2 * (r % 2) + (c % 2) === bank) grid[r * C + c] = 15;
        } else if (key === 'one') {
            const panel = Number.isInteger(o.panel) ? o.panel : 1;
            if (panel >= 1 && panel <= rows * cols) {
                const pr = Math.floor((panel - 1) / cols);
                const pc = (panel - 1) % cols;
                for (let r = 0; r < PANEL_PX; r++)
                    for (let c = 0; c < PANEL_PX; c++)
                        grid[(pr * PANEL_PX + r) * C + pc * PANEL_PX + c] = 15;
            }
        } else {
            // 'numbers': the panel number in each panel, a dim frame around each panel.
            const scale = 2;
            for (let pr = 0; pr < rows; pr++)
                for (let pc = 0; pc < cols; pc++) {
                    const r0 = pr * PANEL_PX;
                    const c0 = pc * PANEL_PX;
                    for (let i = 0; i < PANEL_PX; i++) {
                        set(r0, c0 + i, 2);
                        set(r0 + PANEL_PX - 1, c0 + i, 2);
                        set(r0 + i, c0, 2);
                        set(r0 + i, c0 + PANEL_PX - 1, 2);
                    }
                    const s = String(pr * cols + pc + 1);
                    const width = s.length * 3 * scale + (s.length - 1) * scale;
                    let left = c0 + Math.floor((PANEL_PX - width) / 2);
                    const bottom = r0 + Math.floor((PANEL_PX - 5 * scale) / 2);
                    for (const ch of s) {
                        const g = FONT[ch];
                        for (let fr = 0; fr < 5; fr++)
                            for (let fc = 0; fc < 3; fc++)
                                if ((g[fr] >> (2 - fc)) & 1)
                                    for (let dy = 0; dy < scale; dy++)
                                        for (let dx = 0; dx < scale; dx++)
                                            set(
                                                bottom + (4 - fr) * scale + dy,
                                                left + fc * scale + dx,
                                                15
                                            );
                        left += 4 * scale;
                    }
                }
        }
        return grid;
    }

    // ───────────────────────── live traces (rows 4, 17, 18) ─────────────────────────

    // The supply current is shown as a mean, not as one 1 ms value: a single value depends
    // on where in the frame it was taken, and the controller's conversions repeat every
    // 7 ms. 35 ms is whole cycles of both at a refresh rate of 400 per second.
    const SUPPLY_MEAN_MS = 35;
    // At least this many measured milliseconds in the window before a mean is shown.
    const SUPPLY_MEAN_MIN_MS = 7;
    // No sample for this long: the mean is of the past and is not shown.
    const SUPPLY_STALE_MS = 500;

    /**
     * The supply current the page shows: the mean of the measured values among the last
     * SUPPLY_MEAN_MS samples of GET_ANALOG_SAMPLES. The window is of time, not of values:
     * every sample takes one millisecond of it. A held sample repeats the value before it
     * and is no measurement, so a long hold empties the window and the mean ends.
     * add(sample, nowMs): one call per 1 ms sample, in order. value(nowMs): mA, or null
     * with fewer than SUPPLY_MEAN_MIN_MS measurements in the window, or when the last
     * sample came more than SUPPLY_STALE_MS before nowMs. clear() after a gap in the samples.
     */
    function createSupplyMean() {
        const buf = new Float64Array(SUPPLY_MEAN_MS).fill(NaN);
        let head = 0;
        let valid = 0;
        let sum = 0;
        let lastMs = null;
        const value = (nowMs) => {
            if (valid < SUPPLY_MEAN_MIN_MS) return null;
            if (typeof nowMs === 'number' && lastMs !== null && nowMs - lastMs > SUPPLY_STALE_MS)
                return null;
            return sum / valid;
        };
        return {
            add(sample, nowMs) {
                const old = buf[head];
                if (!Number.isNaN(old)) {
                    sum -= old;
                    valid--;
                }
                const measured =
                    sample && !sample.supplyHeld && typeof sample.supplyMa === 'number';
                buf[head] = measured ? sample.supplyMa : NaN;
                if (measured) {
                    sum += sample.supplyMa;
                    valid++;
                }
                head = (head + 1) % SUPPLY_MEAN_MS;
                if (typeof nowMs === 'number') lastMs = nowMs;
                return value(nowMs);
            },
            value,
            clear() {
                buf.fill(NaN);
                head = 0;
                valid = 0;
                sum = 0;
                lastMs = null;
            },
            get size() {
                return valid;
            }
        };
    }

    // What is said next to the supply current: which value it is. Without samples the
    // page has the status record's value: one reading every 100 ms through a filter.
    function supplyValueNote(fromSamples) {
        return fromSamples
            ? 'mean over ' + SUPPLY_MEAN_MS + ' ms'
            : "the controller's filtered reading (one reading every 100 ms)";
    }

    // What the page says about the calibration of the two Analog In inputs. `flags` =
    // { cal1, cal2 } as the samples or 0xA4 report them. `record` = what the calibration
    // record (0xA7) says about Analog In 2: 'repeat' (GW.ai2CalRepeat), 'unread' (the
    // controller has the record and the page could not read it), else nothing.
    // '' = both calibrated, nothing to repeat.
    function calNote(flags, record) {
        if (!flags) return '';
        let out = '';
        if (!flags.cal1) out += 'Analog In 1 is not calibrated. ';
        if (!flags.cal2) out += 'Analog In 2 is not calibrated. ';
        else if (record === 'repeat') out += 'Analog In 2: calibrated, repeat the calibration. ';
        else if (record === 'unread')
            out += 'Analog In 2: calibrated; its calibration record could not be read. ';
        return out;
    }

    /**
     * A fixed-size ring of numbers for a strip chart. NaN marks a gap.
     * → { push(v), size, capacity, columns(width) }
     * columns(width) gives one {min, max} per pixel column (null = no data there),
     * newest sample in the last column.
     */

    function createTrace(capacity) {
        const cap = Math.max(1, capacity | 0);
        const buf = new Float64Array(cap);
        let head = 0;
        let size = 0;
        return {
            capacity: cap,
            get size() {
                return size;
            },
            push(v) {
                buf[head] = typeof v === 'number' ? v : NaN;
                head = (head + 1) % cap;
                if (size < cap) size++;
            },
            clear() {
                head = 0;
                size = 0;
            },
            last() {
                if (!size) return null;
                const v = buf[(head - 1 + cap) % cap];
                return Number.isNaN(v) ? null : v;
            },
            columns(width) {
                const w = Math.max(1, width | 0);
                const out = new Array(w).fill(null);
                // Column x covers samples [x*cap/w, (x+1)*cap/w) of the full window, so the
                // time axis does not stretch while the ring fills.
                for (let i = 0; i < size; i++) {
                    const v = buf[(head - size + i + 2 * cap) % cap];
                    if (Number.isNaN(v)) continue;
                    const pos = cap - size + i;
                    const x = Math.min(w - 1, Math.floor((pos * w) / cap));
                    const col = out[x];
                    if (!col) out[x] = { min: v, max: v };
                    else {
                        if (v < col.min) col.min = v;
                        if (v > col.max) col.max = v;
                    }
                }
                return out;
            },
            range() {
                let min = Infinity;
                let max = -Infinity;
                for (let i = 0; i < size; i++) {
                    const v = buf[(head - size + i + 2 * cap) % cap];
                    if (Number.isNaN(v)) continue;
                    if (v < min) min = v;
                    if (v > max) max = v;
                }
                return size && min <= max ? { min, max } : null;
            }
        };
    }

    /**
     * Which sample to ask for next, and what a reply means (contract section 7).
     * The first request asks for the latest samples; each later one asks for the
     * sample after the last one received. A reply that starts later than asked means
     * the samples between were overwritten: they are counted as lost.
     * → { first(), accept(decoded) → {samples, lost, restarted, gapBefore}, reset(), lost, received }
     */
    function createSampleCursor() {
        let next = null;
        let lost = 0;
        let received = 0;
        let pendingGap = false;
        return {
            first() {
                return next === null ? GW.SAMPLES_LATEST : next;
            },
            accept(d) {
                if (!d) return { samples: [], lost: 0 };
                let gap = 0;
                if (next !== null && d.count > 0 && d.first > next) gap = d.first - next;
                // The controller restarted: its sample numbers start again.
                let restarted = false;
                if (next !== null && d.next < next) {
                    next = null;
                    gap = 0;
                    restarted = true;
                    pendingGap = true; // the reply after a restart is often empty
                }
                if (d.count > 0) next = (d.first + d.count) >>> 0;
                else if (next === null) next = d.next;
                lost += gap;
                received += d.count;
                // The samples of this reply do not follow the ones before them.
                const gapBefore = d.count > 0 && (gap > 0 || pendingGap);
                if (d.count > 0) pendingGap = false;
                return { samples: d.samples, lost: gap, restarted, gapBefore };
            },
            reset() {
                next = null;
                lost = 0;
                received = 0;
                pendingGap = false;
            },
            get lost() {
                return lost;
            },
            get received() {
                return received;
            }
        };
    }

    /**
     * Read every sample the controller has that the page has not (contract section 7).
     * One reply holds at most 26 samples and the controller makes 1000 a second, so a
     * reader that asks once per tick falls behind as soon as a tick is late. This asks
     * again at once while a reply comes back full, so one call catches up with any
     * backlog (the controller's whole store is 158 replies).
     * @param {object} cursor  createSampleCursor()
     * @param {function(number):Promise<object|null>} readOne  first → decodeAnalogSamples() result
     * @param {number} [maxReplies=160]
     * @returns {Promise<{samples, lost, gaps, restarted, behind, error, replies, last}>}
     *   `last` = the last reply decoded; `gaps` = the indexes in `samples` before which
     *   samples are missing (lost, or the controller restarted): values on the two sides do
     *   not follow each other. `restarted` = the controller's sample numbers started again
     *   (also when no sample came yet). `behind` = how many samples (ms) the controller
     *   had beyond the last one returned: the age of the newest sample here. `error` = why
     *   a later read of this pass failed ('' = none): the samples before it are returned.
     */
    async function drainSamples(cursor, readOne, maxReplies) {
        const out = {
            samples: [],
            lost: 0,
            gaps: [],
            restarted: false,
            behind: 0,
            error: '',
            replies: 0,
            last: null
        };
        const limit = maxReplies || 160;
        for (let i = 0; i < limit; i++) {
            let d;
            try {
                d = await readOne(cursor.first());
            } catch (e) {
                // The samples already taken stay (the cursor has moved past them), and
                // the failure is reported with them.
                if (i === 0) throw e;
                out.error = (e && e.message) || String(e);
                break;
            }
            if (!d) {
                if (i === 0) throw new Error('the samples reply could not be read');
                break;
            }
            const r = cursor.accept(d);
            out.replies++;
            out.lost += r.lost;
            if (r.restarted) out.restarted = true;
            if (r.gapBefore) out.gaps.push(out.samples.length);
            for (const s of r.samples) out.samples.push(s);
            out.last = d;
            if (d.count < GW.SAMPLES_MAX) break;
        }
        if (out.last) {
            const read = out.last.count > 0 ? out.last.first + out.last.count : out.last.next;
            out.behind = Math.max(0, out.last.next - read);
        }
        return out;
    }

    // ───────────────────────── panels (rows 19 to 21) ─────────────────────────

    // "1-5, 8" → [1,2,3,4,5,8]. Returns {panels} or {error}.
    function parsePanelList(text, maxPanel) {
        const s = String(text === null || text === undefined ? '' : text).trim();
        if (!s || /^all$/i.test(s)) {
            const all = [];
            for (let p = 1; p <= maxPanel; p++) all.push(p);
            return { panels: all };
        }
        const set = new Set();
        for (const part of s.split(',')) {
            const m = /^\s*(\d+)\s*(?:-\s*(\d+)\s*)?$/.exec(part);
            if (!m) return { error: 'Write panels as numbers and ranges, for example 1-5, 8.' };
            const a = Number(m[1]);
            const b = m[2] === undefined ? a : Number(m[2]);
            if (a < 1 || b < a || b > maxPanel) {
                return { error: 'Panel numbers are 1 to ' + maxPanel + '.' };
            }
            for (let p = a; p <= b; p++) set.add(p);
        }
        return { panels: Array.from(set).sort((x, y) => x - y) };
    }

    // [1,2,3,7,8] → [{first:1,last:3},{first:7,last:8}]
    function toRanges(panels) {
        const out = [];
        const sorted = Array.from(new Set(panels)).sort((a, b) => a - b);
        for (const p of sorted) {
            const last = out[out.length - 1];
            if (last && p === last.last + 1) last.last = p;
            else out.push({ first: p, last: p });
        }
        return out;
    }

    function rangesText(panels) {
        return toRanges(panels)
            .map((r) => (r.first === r.last ? String(r.first) : r.first + '-' + r.last))
            .join(', ');
    }

    /**
     * Row 20. Are the things that must agree across an arena the same on every panel?
     * @param {Array} panels  [{panel, present, fwCrc?, fwStartBytes?, identity?}] with
     *        identity = G6StudioWire.decodePanelIdentity() or null when it was not read, and
     *        fwStartBytes = firmwareStartBytes() of the panel list the sums came from
     * @returns {{allSame, noDifference, checked,
     *            lines:[{key,label,same,read,startOnly,startBytes,groups:[{value,panels}]}]}}
     *   A line with read === 0 was not checked. `noDifference` is true when every line was
     *   read on every present panel and has one group. `allSame` is that, and no line is
     *   `startOnly`: a firmware sum over the start of the firmware (no image on the card)
     *   that is equal on every panel does not show that the firmware is the same.
     */
    function comparePanels(panels) {
        const present = (panels || []).filter((p) => p.present);
        const win = (w) => (w ? w.join(', ') + ' ns' : 'none');
        const items = [
            {
                key: 'firmware',
                label: 'Panel firmware',
                value: (p) =>
                    typeof p.fwCrc === 'number' && p.fwCrc !== 0
                        ? p.fwCrc.toString(16).padStart(8, '0').toUpperCase()
                        : undefined,
                startBytes: (p) => (typeof p.fwStartBytes === 'number' ? p.fwStartBytes : null)
            },
            {
                key: 'standard',
                label: 'Standard window table',
                value: (p) =>
                    p.identity && p.identity.scan
                        ? (p.identity.scan.activeMode === 1 ? 'bank windows' : 'legacy scan') +
                          ': ' +
                          win(p.identity.scan.activeWindows)
                        : undefined
            },
            {
                key: 'triggered',
                label: 'Triggered table',
                value: (p) =>
                    p.identity && p.identity.trig
                        ? (p.identity.trig.tableSet ? '' : 'derived: ') +
                          win(p.identity.trig.windows)
                        : undefined
            },
            {
                key: 'edge',
                label: 'Trigger edge',
                value: (p) =>
                    p.identity && p.identity.trig
                        ? p.identity.trig.risingEdge
                            ? 'rising'
                            : 'falling'
                        : undefined
            },
            {
                key: 'checksum',
                label: 'Configuration checksum',
                value: (p) => (p.identity && p.identity.id ? p.identity.id.checksumHex : undefined)
            }
        ];
        const lines = items.map((it) => {
            const groups = new Map();
            let read = 0;
            let startBytes = null;
            for (const p of present) {
                const v = it.value(p);
                if (v === undefined) continue;
                read++;
                if (it.startBytes && startBytes === null) startBytes = it.startBytes(p);
                if (!groups.has(v)) groups.set(v, []);
                groups.get(v).push(p.panel);
            }
            const list = Array.from(groups.entries())
                .map(([value, ps]) => ({ value, panels: ps }))
                .sort((a, b) => b.panels.length - a.panels.length);
            return {
                key: it.key,
                label: it.label,
                read,
                complete: read === present.length && present.length > 0,
                same: list.length === 1,
                startOnly: startBytes !== null,
                startBytes,
                groups: list
            };
        });
        const noDifference = present.length > 0 && lines.every((l) => l.complete && l.same);
        return {
            checked: present.length,
            allSame: noDifference && !lines.some((l) => l.startOnly),
            noDifference,
            lines
        };
    }

    /**
     * The one sentence over the lines of comparePanels(). Three outcomes:
     *   'ok'   every line was read on every present panel, in full, and is the same;
     *   'warn' a line that was read has more than one value: a difference was found;
     *   ''     nothing differs, and the comparison is not complete: a line was not read on
     *          every panel (for example a panel list with no check sums: the controller
     *          takes them after a start and on its own scan command only), or the firmware
     *          was compared on its start only. Neither "the same" nor a warning.
     * -> { text, level: 'ok' | 'warn' | '' }
     */
    function compareVerdict(cmp) {
        if (cmp.allSame) return { text: 'The same on every panel.', level: 'ok' };
        const notRead = cmp.lines.filter((l) => !l.complete).map((l) => l.label);
        if (cmp.lines.some((l) => l.read > 0 && !l.same)) {
            return { text: 'Not the same on every panel.', level: 'warn' };
        }
        if (!cmp.checked) return { text: 'No panel to compare.', level: '' };
        const part = cmp.lines
            .filter((l) => l.startOnly && l.read > 0)
            .map((l) => l.label + ' was compared on ' + startText(l.startBytes) + ' only.');
        const text = notRead.length
            ? 'No difference found in what was read. Not read on every panel: ' +
              notRead.map((t, i) => (i ? t.charAt(0).toLowerCase() + t.slice(1) : t)).join(', ') +
              '.'
            : 'No difference found.';
        return { text: [text].concat(part).join(' '), level: '' };
    }

    /**
     * The panel reply counts of Read panels (`bad` of each record: empty, missing and wrong
     * replies since the controller started or the counts were cleared; 65535 = at its limit).
     * The controller does not count a position its panel list knows as empty, so a count
     * there is from before it knew, or from a panel that has stopped answering: it is named
     * apart and is not a warning (the missing panel already is one).
     * `summary` = { checkOn, checked } of the same read: with the check switched off, or
     * with no reply checked yet, "no bad reply" would say nothing, so the line says that.
     * → { text, level: '' | 'warn' }, text '' when no count was read.
     */
    function replyLine(panels, summary) {
        const recs = (panels || []).filter((p) => typeof p.bad === 'number');
        if (!recs.length) return { text: '', level: '' };
        if (summary && summary.checkOn === false) {
            return {
                text: 'Panel replies: the reply check of this controller is switched off, so nothing is counted.',
                level: ''
            };
        }
        if (summary && summary.checked === 0 && !recs.some((p) => p.bad > 0)) {
            return {
                text: 'Panel replies: no reply has been counted yet (no display has run since the controller started or the counts were cleared).',
                level: ''
            };
        }
        const bad = recs.filter((p) => p.present && p.bad > 0);
        const empty = recs.filter((p) => !p.present && p.bad > 0);
        const count = (p) => (p.bad >= 65535 ? '65535 or more' : String(p.bad));
        let text;
        if (bad.length) {
            text =
                'Panel replies: bad replies from panel' +
                (bad.length > 1 ? 's ' : ' ') +
                rangesText(bad.map((p) => p.panel)) +
                ' (' +
                bad.map(count).join(', ') +
                ').';
        } else text = 'Panel replies: no bad reply from a panel that is present.';
        if (empty.length) {
            text +=
                ' Position' +
                (empty.length > 1 ? 's ' : ' ') +
                rangesText(empty.map((p) => p.panel)) +
                ', where no panel answers: ' +
                empty.reduce((a, p) => a + p.bad, 0) +
                ' bad replies counted.';
        }
        return { text, level: bad.length ? 'warn' : '' };
    }

    // "the 3 panels read", "the 1 panel read".
    function readText(n) {
        return 'the ' + n + (n === 1 ? ' panel read' : ' panels read');
    }

    /**
     * Why the firmware line of comparePanels() has nothing to compare: the panel list
     * (Wire.decodePanelInventory) knows which panels answer and has no check sums. The
     * controller takes the sums in its scan after a start and on a scan with check sums
     * (0xD0 action 1); the check of which panels answer and the identity read (actions 0
     * and 2) take none, so a list that was not scanned before them has none.
     * -> '' when the list has sums, or was not read.
     */
    function sumsMissingText(inv) {
        if (!inv || typeof inv.flags !== 'number') return '';
        if (!(inv.flags & 0x01) || inv.flags & 0x06) return '';
        return (
            'The controller has no check sums of the panel firmware: it takes them when it ' +
            'starts, not when it checks which panels answer. Restart the controller to compare ' +
            'the panel firmware.'
        );
    }

    // One sentence per line of comparePanels().
    function compareText(line) {
        if (line.read === 0) return line.label + ': not read.';
        // Sums over the start of the firmware (no image on the card): say what was compared.
        // Equal sums are not "the same"; different sums do show different firmware.
        const startNote = line.startOnly
            ? ' The card has no panel firmware image, so the controller compared only ' +
              startText(line.startBytes) +
              " of each panel's firmware."
            : '';
        if (line.same && line.startOnly) {
            return (
                line.label +
                ': no difference found in ' +
                startText(line.startBytes) +
                (line.complete ? '' : ' of ' + readText(line.read)) +
                ' (' +
                line.groups[0].value +
                ').' +
                startNote
            );
        }
        if (line.same) {
            return (
                line.label +
                ': the same on ' +
                (line.complete ? 'every panel' : readText(line.read)) +
                ' (' +
                line.groups[0].value +
                ').'
            );
        }
        return (
            line.label +
            ': ' +
            line.groups.length +
            ' different. ' +
            line.groups
                .map(
                    (g) =>
                        (g.panels.length === 1 ? 'Panel ' : 'Panels ') +
                        rangesText(g.panels) +
                        ': ' +
                        g.value
                )
                .join('; ') +
            '.' +
            startNote
        );
    }

    /**
     * Row 21. The commands that put each panel's window table back to what it ran before
     * the test. `before` = [{panel, mode, windows}] read before Apply. Panels next to
     * each other with the same table share one command.
     * → [{first, last, mode, windows}]
     */
    function revertPlan(before) {
        const out = [];
        const sorted = (before || []).slice().sort((a, b) => a.panel - b.panel);
        for (const b of sorted) {
            const last = out[out.length - 1];
            if (
                last &&
                b.panel === last.last + 1 &&
                b.mode === last.mode &&
                b.windows.join() === last.windows.join()
            ) {
                last.last = b.panel;
            } else {
                out.push({
                    first: b.panel,
                    last: b.panel,
                    mode: b.mode,
                    windows: b.windows.slice()
                });
            }
        }
        return out;
    }

    /**
     * Row 21. Which of the asked panels get the test table. Revert can put a table back
     * only when it was read before the first Apply, so a panel whose table could not be
     * read is left as it is. `kept` = the panels with a table kept for Revert (a Map or a
     * Set of panel numbers).
     * → {apply: [panel], left: [panel]}
     */
    function windowTargets(panels, kept) {
        const apply = [];
        const left = [];
        for (const p of panels || []) (kept && kept.has(p) ? apply : left).push(p);
        return { apply, left };
    }

    // ───────────────────────── patterns and protocol (rows 11, 12, 22, 23) ─────────────────────────

    // The name a protocol uses for a file on the card: no folder, no ".pat", no index
    // prefix ("003_name.pat"), no re-upload prefix ("X001_name.pat").
    function sdLogicalName(fn) {
        return String(fn === null || fn === undefined ? '' : fn)
            .replace(/^.*[\\/]/, '')
            .replace(/\.pat$/i, '')
            .replace(/^X\d{3}_/, '')
            .replace(/^\d+[_-]/, '');
    }

    /**
     * Index the card's listing. `names[i]` is the file at 1-based index i + 1.
     * → { byName: Map(logical → index), ambiguous: Set(logical), count }
     */
    function patternLookup(names) {
        const byName = new Map();
        const ambiguous = new Set();
        (names || []).forEach((fn, i) => {
            const key = sdLogicalName(fn);
            if (!key) return;
            if (byName.has(key)) ambiguous.add(key);
            else byName.set(key, i + 1);
        });
        return { byName, ambiguous, count: (names || []).length };
    }

    // The 1-based card index for a trialParams command: by name, else by `pattern_ID`.
    // → {index, by: 'name' | 'id'} or {index: null, why}
    function resolvePattern(cmd, lookup) {
        const name = cmd && cmd.pattern !== undefined && cmd.pattern !== null ? cmd.pattern : '';
        const key = sdLogicalName(name);
        if (key && lookup) {
            if (lookup.ambiguous.has(key)) {
                return { index: null, why: 'more than one file on the card is named ' + key };
            }
            if (lookup.byName.has(key)) return { index: lookup.byName.get(key), by: 'name' };
        }
        const id = cmd ? cmd.pattern_ID : undefined;
        if (Number.isInteger(id) && id >= 1 && (!lookup || id <= lookup.count)) {
            return { index: id, by: 'id' };
        }
        return { index: null, why: key ? key + ' is not on the card' : 'no pattern named' };
    }

    function isTrialParams(cmd) {
        return !!cmd && cmd.type === 'controller' && cmd.command_name === 'trialParams';
    }

    // The `range` key of a trialParams command. The v3 parser keeps keys it does not
    // know in `_unknownKeys`.
    function commandRange(cmd) {
        if (cmd.range !== undefined) return cmd.range;
        if (cmd._unknownKeys && cmd._unknownKeys.range !== undefined) return cmd._unknownKeys.range;
        return undefined;
    }

    // Digital IO 1 and 2: the ports on which the trials set a level (`setDigitalOut`, 0xAA),
    // in the conditions that the trial order uses.
    function digitalOutPorts(exp, steps) {
        const used = new Set((steps || []).map((s) => s && s.conditionName).filter(Boolean));
        const ports = new Set();
        for (const cond of (exp && exp.conditions) || []) {
            if (!used.has(cond.name)) continue;
            for (const cmd of cond.commands || []) {
                if (!cmd || cmd.type !== 'controller' || cmd.command_name !== 'setDigitalOut')
                    continue;
                const port = Number(cmd.channel);
                if (port === 1 || port === 2) ports.add(port);
            }
        }
        return Array.from(ports).sort();
    }

    // A level for Digital IO 1 or 2 needs the port to be an output. The controller refuses
    // a level for a port that is a trigger input or the frame-start output (a port that is
    // off becomes an output with its first level). The runner sets no role and does not
    // look at the reply, so such a run goes on without the level and reports no error.
    // The page says so before the run; it does not change the role by itself (the port
    // may be cabled to a signal source).
    // `dio`: the role record of the controller (Wire.decodeDioRole), null = not read.
    const DIO_ROLE_NOW = { in_trigger: 'an input', out_debug_framescan: 'the frame-start output' };
    function digitalOutWarnings(ports, dio) {
        const out = [];
        for (const port of ports || []) {
            const d = dio && dio[port - 1];
            const now = d && DIO_ROLE_NOW[d.role];
            if (!now) continue;
            out.push(
                'The protocol sets a level on Digital IO ' +
                    port +
                    ', and Digital IO ' +
                    port +
                    ' is ' +
                    now +
                    ' now: the controller refuses the level, and the run goes on without it. Set Digital IO ' +
                    port +
                    ' to Output before the run.'
            );
        }
        return out;
    }

    /**
     * Row 22 and 23. Check a parsed protocol against the card and the controller, and
     * build what the runner needs.
     * @param {object} exp   parseV3Protocol() result
     * @param {object} o
     * @param {Array}  o.steps        ArenaRunnerG6.flattenStructure(exp).steps
     * @param {object} o.lookup       patternLookup() of the card
     * @param {boolean} o.rangeFirmware  the controller has the brightness range (bit 14)
     * @param {number|null} o.refreshHz  refresh rate in force, null = not known
     * @param {function(number):(number|undefined)} [o.frameCount]  frames of the pattern
     *        with this card index, when the page has read them (a pattern of one frame is
     *        not stepped and gets no note about its rate)
     * @returns {{blockers:string[], warnings:string[], notes:string[], conditionsByName:Map, patterns:[{name,index,by}],
     *            trials:number, seconds:number, resolvePatternId:function}}
     *   A run starts only with no blockers. `conditionsByName` holds copies of the
     *   conditions with each trial's range written where the runner sends it (`duty`,
     *   the 12th trial parameter: 0 = the byte stored in the pattern, range + 1 otherwise).
     */
    function protocolPlan(exp, o) {
        const opt = o || {};
        const blockers = [];
        const warnings = [];
        const notes = []; // by design: not a warning. One per rate, with its conditions.
        const unevenRates = new Map();
        const steps = opt.steps || [];
        const used = new Set(steps.map((s) => s.conditionName).filter(Boolean));
        const conditionsByName = new Map();
        const patterns = new Map();
        const indexByCmd = new Map();
        let seconds = 0;
        for (const s of steps) seconds += Number(s.dur) > 0 ? Number(s.dur) : 0;

        for (const cond of (exp && exp.conditions) || []) {
            const copy = Object.assign({}, cond, {
                commands: (cond.commands || []).map((c) => Object.assign({}, c))
            });
            conditionsByName.set(cond.name, copy);
            if (!used.has(cond.name)) continue;
            for (const cmd of copy.commands) {
                if (!isTrialParams(cmd)) continue;
                const where = 'Condition ' + cond.name;
                // Pattern.
                const res = resolvePattern(cmd, opt.lookup);
                const label = cmd.pattern ? sdLogicalName(cmd.pattern) : '#' + cmd.pattern_ID;
                if (res.index === null) {
                    blockers.push(where + ': ' + res.why + '.');
                } else {
                    indexByCmd.set(cmd, res.index);
                    patterns.set(label, { name: label, index: res.index, by: res.by });
                    if (res.by === 'id' && cmd.pattern) {
                        warnings.push(
                            where +
                                ': ' +
                                label +
                                ' is not on the card by name; file ' +
                                res.index +
                                ' is used.'
                        );
                    }
                }
                // Range (duty is retired).
                const range = commandRange(cmd);
                const duty = cmd.duty === undefined || cmd.duty === '' ? 0 : Number(cmd.duty);
                if (opt.rangeFirmware) {
                    if (duty) {
                        blockers.push(
                            where +
                                ': `duty` is retired. Write `range` (0 to ' +
                                GW.RANGE_MAX +
                                ') in its place.'
                        );
                    }
                    if (range !== undefined) {
                        if (!GW.isRange(range)) {
                            blockers.push(
                                where +
                                    ': `range` must be a whole number 0 to ' +
                                    GW.RANGE_MAX +
                                    '.'
                            );
                        } else {
                            cmd.duty = GW.trialRangeParam(range);
                        }
                    }
                } else if (range !== undefined) {
                    blockers.push(
                        where + ': `range` needs controller firmware with the brightness range.'
                    );
                }
                // Rate.
                const mode = cmd.mode === undefined ? 2 : Number(cmd.mode);
                if (mode === 2) {
                    const why = rateProblem(cmd.frame_rate, opt.refreshHz);
                    if (why) warnings.push(where + ': ' + why);
                    const uneven = rateNote(
                        cmd.frame_rate,
                        opt.refreshHz,
                        opt.frameCount ? opt.frameCount(res.index) : undefined
                    );
                    if (uneven) {
                        if (!unevenRates.has(uneven)) unevenRates.set(uneven, new Set());
                        unevenRates.get(uneven).add(cond.name);
                    }
                }
            }
        }
        for (const name of used) {
            if (!conditionsByName.has(name))
                blockers.push('Condition ' + name + ' is not defined.');
        }
        if (!steps.length) blockers.push('The protocol has no trials.');
        for (const [text, names] of unevenRates) {
            const list = Array.from(names);
            notes.push(
                (list.length === 1 ? 'Condition ' : 'Conditions ') + list.join(', ') + ': ' + text
            );
        }
        return {
            blockers,
            warnings,
            notes,
            conditionsByName,
            patterns: Array.from(patterns.values()),
            trials: steps.filter((s) => s.kind !== 'iti').length,
            steps: steps.length,
            seconds,
            // The runner passes the command objects of `conditionsByName`; a copy of one is
            // resolved again by name.
            resolvePatternId: (cmd) =>
                indexByCmd.has(cmd) ? indexByCmd.get(cmd) : resolvePattern(cmd, opt.lookup).index
        };
    }

    function formatSeconds(s) {
        const t = Math.max(0, Math.round(s));
        const m = Math.floor(t / 60);
        const r = t % 60;
        return m ? m + ' min ' + (r < 10 ? '0' : '') + r + ' s' : r + ' s';
    }

    // ───────────────────────── log (row 24) ─────────────────────────

    /**
     * The page's log: lines with a time and a level, capped, saved as text.
     * → { add(level, text), lines, text(), clear() }   level: 'info' | 'warn' | 'error' | 'cmd'
     */
    function createLog(opts) {
        const max = (opts && opts.max) || 2000;
        const now = (opts && opts.now) || (() => new Date());
        const lines = [];
        let dropped = 0;
        let total = 0; // lines ever added: a mark that stays valid when lines are dropped or cleared
        return {
            lines,
            add(level, text) {
                const d = now();
                const line = { t: d.toISOString(), level, text: String(text) };
                lines.push(line);
                total++;
                if (lines.length > max) {
                    lines.shift();
                    dropped++;
                }
                return line;
            },
            get dropped() {
                return dropped;
            },
            get total() {
                return total;
            },
            /** The lines added after the mark `total` had then (those that are still kept). */
            since(mark) {
                return lines.slice(Math.max(0, mark - (total - lines.length)));
            },
            text() {
                const head = dropped ? ['(' + dropped + ' earlier lines were dropped)'] : [];
                return head
                    .concat(
                        lines.map(
                            (l) =>
                                l.t +
                                ' ' +
                                (l.level === 'info' ? '' : '[' + l.level + '] ') +
                                l.text
                        )
                    )
                    .join('\n');
            },
            clear() {
                lines.length = 0;
                dropped = 0;
            }
        };
    }

    function hexBytes(bytes, max) {
        const n = Math.min(bytes.length, max || 12);
        let s = '';
        for (let i = 0; i < n; i++) s += (i ? ' ' : '') + bytes[i].toString(16).padStart(2, '0');
        return s.toUpperCase() + (bytes.length > n ? ' ...' : '');
    }

    const api = {
        PANEL_PX,
        gates,
        gateReason,
        GATE_REASONS,
        boardText,
        buildText,
        displayGeom,
        rowsProblem,
        emptyRows,
        emptyRowsText,
        patternFit,
        patternLevels,
        patternLayout,
        streamPayload,
        streamFrameAt,
        firmwareText,
        panelCount,
        panelCountText,
        panelPageProblem,
        readPanelList,
        panelsScanned,
        NOT_SCANNED_TEXT,
        firmwareStartBytes,
        startText,
        linkSince,
        linkRebase,
        linkFromText,
        linkFaultsText,
        linkText,
        linkDetail,
        powerText,
        powerDetail,
        metronomeSince,
        metronomeText,
        modeStatus,
        rangeInexact,
        rangeText,
        rangeLimitNote,
        rateProblem,
        rateNote,
        SUPPLY_MEAN_MS,
        SUPPLY_MEAN_MIN_MS,
        SUPPLY_STALE_MS,
        createSupplyMean,
        supplyValueNote,
        calNote,
        TEST_FRAMES,
        testFrame,
        createTrace,
        createSampleCursor,
        drainSamples,
        parsePanelList,
        toRanges,
        rangesText,
        comparePanels,
        compareVerdict,
        sumsMissingText,
        compareText,
        replyLine,
        revertPlan,
        windowTargets,
        sdLogicalName,
        patternLookup,
        resolvePattern,
        isTrialParams,
        commandRange,
        protocolPlan,
        digitalOutPorts,
        digitalOutWarnings,
        formatSeconds,
        createLog,
        hexBytes
    };

    if (typeof module !== 'undefined' && module.exports) module.exports = api;
    if (root) root.G6StudioCore = api;
})(typeof window !== 'undefined' ? window : typeof globalThis !== 'undefined' ? globalThis : null);
