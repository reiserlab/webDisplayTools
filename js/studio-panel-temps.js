/**
 * studio-panel-temps.js — pure helpers and the read loop behind the Arena Studio
 * Console's "Panel temps" tool: every panel's die temperature in a grid that
 * matches the arena (GET_PANEL_DIAG 0xD6 in js/arena-wire-g6.js). DOM-free,
 * Node-tested (tests/test-studio-panel-temps.js).
 *
 * Rules the firmware gives the host (controller README, "Panel diagnostics query"):
 *   - Gate on the 0xC2 feature `panel_diag`.
 *   - A panel whose firmware lacks the query shows the PE04 glyph. The controller
 *     cannot tell, so the Studio asks the user before the first read of a
 *     connection and never asks a position the inventory reports as empty.
 *   - The display must be stopped (status 10 otherwise): an idle-time readout.
 *   - After a failed query the panel may still be waiting for its read: send
 *     STOP_DISPLAY before the next query.
 *   - On a quiet bus a panel samples once per query, so its average covers the
 *     last eight queries.
 *
 * Panel numbers are G6 row-major: panel = row * cols + col + 1, row 0 = bottom.
 *
 * LOADING: classic <script src> (window-global `StudioPanelTemps` + CommonJS),
 * no ES `export` (CLAUDE.md).
 */
(function (global) {
    'use strict';

    const isNum = (v) => typeof v === 'number' && Number.isFinite(v);

    /** The ONE gate for GET_PANEL_DIAG: the 0xC2 feature list has `panel_diag`. */
    function supported(features) {
        return Array.isArray(features) && features.includes('panel_diag');
    }

    /**
     * Which panels exist and where they sit.
     * @param {object} o
     * @param {{rowCount:number,colCount:number,installed:number[]}} o.rig  StudioStreamGeometry.rigGeometry()
     * @param {{rows:number,cols:number}|null} [o.activeRows]  Wire.decodeActiveRows()
     * @param {{rows:number,cols:number}|null} [o.firmware]    Wire.decodeFirmwareVersion()
     * @param {{missing:number[],presenceValid:boolean}|null} [o.inventory]  StudioPanelInventory.summarize()
     * → { rows, cols, cells: [{ panel, row, col, skip }] } — skip is null (ask it),
     *   'not installed' (a column the rig leaves empty) or 'no panel' (inventory).
     */
    function layout(o) {
        const rig = (o && o.rig) || { rowCount: 2, colCount: 10, installed: null };
        const ctl = [o && o.activeRows, o && o.firmware].find((c) => c && c.rows > 0 && c.cols > 0);
        const rows = ctl ? ctl.rows : rig.rowCount;
        const cols = ctl ? ctl.cols : rig.colCount;
        // The rig's installed columns only mean something on the rig's own column count.
        const installed =
            Array.isArray(rig.installed) && rig.colCount === cols ? new Set(rig.installed) : null;
        const inv = o && o.inventory && o.inventory.presenceValid ? o.inventory : null;
        const missing = new Set(inv ? inv.missing : []);
        const cells = [];
        for (let row = 0; row < rows; row++) {
            for (let col = 0; col < cols; col++) {
                const panel = row * cols + col + 1;
                let skip = null;
                if (installed && !installed.has(col)) skip = 'not installed';
                else if (missing.has(panel)) skip = 'no panel';
                cells.push({ panel, row, col, skip });
            }
        }
        return { rows, cols, cells };
    }

    /**
     * The cells to query, in panel order. `skipPanels` (optional) = readings of an earlier
     * pass: a position that gave no valid reply then is not asked again, so a Repeat tick
     * costs an empty position nothing (each failed query needs a STOP_DISPLAY after it).
     */
    function askList(lay, skipPanels) {
        return lay.cells.filter(
            (c) => !c.skip && !(skipPanels && skipPanels[c.panel] && !skipPanels[c.panel].ok)
        );
    }

    /**
     * The positions a Repeat pass leaves out: those that gave no reply to the last Read. Only
     * a Read decides this. A panel that answered the Read and fails later is asked again.
     */
    function unanswered(readings) {
        const out = {};
        for (const k of Object.keys(readings || {})) if (!readings[k].ok) out[k] = readings[k];
        return out;
    }

    /** Put the ✕ marks of the left-out positions back into a Repeat pass (current layout only). */
    function carryMarks(lay, skipPanels, readings) {
        for (const c of lay.cells) {
            if (c.skip || readings[c.panel] || !skipPanels || !skipPanels[c.panel]) continue;
            readings[c.panel] = skipPanels[c.panel];
        }
        return readings;
    }

    /** Panels that answered in the pass before and failed in this one, ascending. */
    function newlyLost(prev, readings) {
        return Object.keys(readings || {})
            .filter((k) => !readings[k].ok && prev && prev[k] && prev[k].ok)
            .map(Number)
            .sort((x, y) => x - y);
    }

    /**
     * Tells whether anyone ELSE changed the display since this was made. The session counts
     * display requests from every sender when they are queued (ArenaSession
     * displayCommandCount); requests sent inside own(fn) are this operation's own. Make it
     * BEFORE the operation's first request, the STOP that quiets the display included.
     * tracked = false with a cached session or wire module that cannot count.
     */
    function displayGuard(session) {
        const tracked =
            !!session &&
            typeof session.displayCommandCount === 'number' &&
            session.displayTracking === true;
        const count = () => (tracked ? session.displayCommandCount : 0);
        const base = count();
        let own = 0;
        return {
            tracked,
            /** Run fn; the display requests it queues before returning are counted as own. */
            own(fn) {
                const before = count();
                const r = fn();
                own += count() - before;
                return r;
            },
            other: () => tracked && count() - own !== base
        };
    }

    /** Rows for drawing, TOP row first (row 0 is the bottom of the arena). */
    function gridRows(lay) {
        const out = [];
        for (let row = lay.rows - 1; row >= 0; row--)
            out.push(lay.cells.filter((c) => c.row === row));
        return out;
    }

    /**
     * The question asked before the first read of a connection.
     * `inventory` (optional) adds a line when the panels do not all run one firmware.
     */
    function confirmText(lay, inventory) {
        const n = askList(lay).length;
        let s =
            'Read the temperature of ' +
            n +
            ' panel' +
            (n === 1 ? '' : 's') +
            '?\n\n' +
            'The display is stopped first. A panel whose firmware does not know this request ' +
            'shows the error code PE04 until the next picture is sent. Only continue when every ' +
            'panel in this arena has panel firmware with the temperature query.';
        if (inventory && inventory.firmware && inventory.firmware.length > 1)
            s +=
                '\n\nThe panel inventory found ' +
                inventory.firmware.length +
                ' different panel firmware images in this arena.';
        return s;
    }

    /** The temperature shown for a reading: the average, else the last sample, else null. */
    function shownTemp(r) {
        if (!r || !r.ok) return null;
        if (isNum(r.tempAvgC)) return r.tempAvgC;
        return isNum(r.tempLastC) ? r.tempLastC : null;
    }

    function payloadText(resp) {
        try {
            if (!resp || !resp.payload || !resp.payload.length) return '';
            let s = '';
            for (const b of resp.payload) if (b) s += String.fromCharCode(b);
            return s.trim();
        } catch (_) {
            return '';
        }
    }

    /**
     * Ask every cell once, in order. Never throws.
     * @param {object} o
     * @param {object[]} o.cells       askList(layout)
     * @param {object} o.Wire          js/arena-wire-g6.js
     * @param {function(Uint8Array):Promise<Uint8Array>} o.send  one round trip (rejects on timeout)
     * @param {function():string|null} [o.shouldStop]  a reason to stop before the next panel
     * @param {function(object):void} [o.onReading]    ({panel, reading}) after each panel
     * → { readings: {panel: reading}, asked, failed, aborted: string|null }
     *   reading = { ok: true, …Wire.decodePanelDiag() } | { ok: false, error }
     */
    async function sweep(o) {
        const Wire = o.Wire;
        const shouldStop = o.shouldStop || (() => null);
        const onReading = o.onReading || (() => {});
        const readings = {};
        let asked = 0;
        let failed = 0;
        let aborted = null;
        // After a failed query the panel may still wait for its read (firmware README):
        // STOP_DISPLAY before the next query. → true when the controller confirmed it.
        const recover = async () => {
            try {
                const r = Wire.decodeResponse(await o.send(Wire.encodeStop()));
                return !!(r && r.ok);
            } catch (_) {
                return false;
            }
        };
        for (const cell of o.cells) {
            const why = shouldStop();
            if (why) {
                aborted = why;
                break;
            }
            let reading;
            try {
                const resp = await o.send(Wire.encodeGetPanelDiag(cell.panel));
                const r = Wire.decodeResponse(resp);
                const text = payloadText(r);
                if (r && r.status === 10) {
                    aborted = 'the display is running';
                    break;
                }
                if (r && !r.ok && /sweep in progress/i.test(text)) {
                    aborted = 'the panel inventory is still being read; try again in a moment';
                    break;
                }
                const d = Wire.decodePanelDiag(resp);
                if (d) reading = Object.assign({ ok: true }, d);
                else
                    reading = {
                        ok: false,
                        error: r && !r.ok ? text || 'status ' + r.status : 'unknown record format'
                    };
            } catch (e) {
                reading = { ok: false, error: (e && e.message) || String(e) };
            }
            asked++;
            readings[cell.panel] = reading;
            onReading({ panel: cell.panel, reading });
            if (reading.ok) continue;
            // No valid reply: an empty position, or a panel without the query. The cell is
            // drawn as an X and the read goes on (a bench arena is often not fully populated).
            failed++;
            // The owner of the controller may have changed while the query was out (a run
            // started, the link dropped): the recovery STOP must not reach someone else's display.
            const why2 = shouldStop({ beforeRecovery: true });
            if (why2) {
                aborted = why2;
                break;
            }
            if (!(await recover())) {
                aborted = 'the display could not be reset after a failed read';
                break;
            }
        }
        return { readings, asked, failed, aborted };
    }

    /** → { n, failed, answered, min, max, mean, minPanel, maxPanel } over the panels that answered with a temperature. */
    function summarize(readings) {
        let n = 0;
        let failed = 0;
        let answered = 0;
        let sum = 0;
        let min = null;
        let max = null;
        let minPanel = null;
        let maxPanel = null;
        for (const k of Object.keys(readings || {})) {
            const r = readings[k];
            const t = shownTemp(r);
            if (!r || !r.ok) failed++;
            else answered++;
            if (t === null) continue;
            n++;
            sum += t;
            if (min === null || t < min) {
                min = t;
                minPanel = Number(k);
            }
            if (max === null || t > max) {
                max = t;
                maxPanel = Number(k);
            }
        }
        return { n, failed, answered, min, max, mean: n ? sum / n : null, minPanel, maxPanel };
    }

    const fmt = (t) => (isNum(t) ? t.toFixed(1) : '–');

    /** One line: "20 panels · 31.2 to 36.8 °C (panel 14 warmest) · mean 33.1 °C · 1 no reply". */
    function describe(sum) {
        if (!sum || (!sum.n && !sum.failed && !sum.answered)) return 'not read';
        if (!sum.n && !sum.failed) return sum.answered + ' answered · no temperature sample yet';
        let s = sum.n + ' panel' + (sum.n === 1 ? '' : 's');
        if (sum.n)
            s +=
                ' · ' +
                fmt(sum.min) +
                ' to ' +
                fmt(sum.max) +
                ' °C (panel ' +
                sum.maxPanel +
                ' warmest) · mean ' +
                fmt(sum.mean) +
                ' °C';
        if (sum.failed) s += ' · ' + sum.failed + ' no reply';
        return s;
    }

    /**
     * 0..1 position of a temperature between the coolest and warmest panel, for the
     * cell tint. The span is at least `minSpan` °C so a uniform arena does not look
     * like a hot spot. This is a relative scale; the Studio sets no alarm limit.
     */
    function heat(t, sum, minSpan) {
        if (!isNum(t) || !sum || !isNum(sum.min) || !isNum(sum.max)) return 0;
        const span = Math.max(sum.max - sum.min, isNum(minSpan) ? minSpan : 3);
        const x = (t - sum.min) / span;
        return x < 0 ? 0 : x > 1 ? 1 : x;
    }

    /** The text inside a grid cell. */
    function cellText(cell, reading) {
        if (cell.skip) return '';
        if (!reading) return '·';
        if (!reading.ok) return '✕';
        const t = shownTemp(reading);
        return t === null ? '…' : t.toFixed(1);
    }

    /** The hover text of a grid cell. */
    function cellTitle(cell, reading) {
        const head =
            'Panel ' + cell.panel + ' (row ' + (cell.row + 1) + ', column ' + (cell.col + 1) + ')';
        if (cell.skip === 'not installed') return head + ': this rig has no panel in this column';
        if (cell.skip === 'no panel')
            return head + ': the panel inventory found no panel here; not asked';
        if (!reading) return head + ': not read yet';
        if (!reading.ok)
            return (
                head +
                ': no reply. An empty position, or a panel without the temperature query (' +
                reading.error +
                '). Not asked again until the next Read.'
            );
        return (
            head +
            ': average ' +
            fmt(reading.tempAvgC) +
            ' °C, last sample ' +
            fmt(reading.tempLastC) +
            ' °C (' +
            reading.samples +
            ' samples). Messages ' +
            reading.msgCount +
            ', errors shown ' +
            reading.errorsShown +
            ', frames skipped ' +
            reading.framesSkipped +
            ', queue drops ' +
            reading.queueDrops +
            ', scan faults ' +
            reading.scanFaults
        );
    }

    const StudioPanelTemps = {
        supported,
        layout,
        askList,
        displayGuard,
        unanswered,
        carryMarks,
        newlyLost,
        gridRows,
        confirmText,
        shownTemp,
        sweep,
        summarize,
        describe,
        heat,
        cellText,
        cellTitle
    };

    if (typeof module !== 'undefined' && module.exports) module.exports = StudioPanelTemps;
    global.StudioPanelTemps = StudioPanelTemps;
})(typeof window !== 'undefined' ? window : globalThis);
