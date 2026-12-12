/**
 * studio-active-rows.js — pure helpers for the controller's "active panel rows"
 * setting (firmware src/ArenaRows.h; GET_ACTIVE_ROWS / SET_ACTIVE_ROWS in
 * js/arena-wire-g6.js). DOM-free, Node-tested (tests/test-studio-active-rows.js).
 *
 * One firmware build drives 1..N of its panel rows; the count is stored in the
 * controller's EEPROM. Everything the controller accepts follows it: a streamed
 * frame and an SD pattern must be exactly active rows x cols, and rows above the
 * setting are never addressed. `state` below is Wire.decodeActiveRows():
 * { rows, buildRows, cols, source, sourceName, stored } or null (firmware without
 * the setting, or not read on this connection).
 *
 * LOADING: classic <script src> (window-global `StudioActiveRows` + CommonJS),
 * no ES `export` (CLAUDE.md).
 */
(function (global) {
    'use strict';

    /** The ONE gate for GET/SET_ACTIVE_ROWS (0xD2/0xD3): the decoded 0xCB record says ver >= 2. */
    function supported(firmwareVersion) {
        return !!(firmwareVersion && firmwareVersion.rowsSetting);
    }

    const plural = (n) => n + ' row' + (n === 1 ? '' : 's');

    /** One line for the Console: "3 of 4 rows · stored in the controller". */
    function describe(state) {
        if (!state) return 'not available';
        const where =
            state.source === 1
                ? 'stored in the controller'
                : state.source === 2
                  ? 'stored setting is damaged, using all rows'
                  : 'nothing stored, using all rows';
        return state.rows + ' of ' + plural(state.buildRows) + ' · ' + where;
    }

    /** Row counts the control offers: 1..buildRows. */
    function choices(state) {
        return state ? Array.from({ length: state.buildRows }, (_, i) => i + 1) : [];
    }

    /**
     * What a set / erase request would do. rows 0 = erase.
     * → { ok: true, rows, erase, noop, confirm } | { ok: false, reason }
     * `noop` = the controller already holds exactly this (nothing to write).
     */
    function planSet(state, rows) {
        if (!state) return { ok: false, reason: 'this firmware has no active-rows setting' };
        if (!Number.isInteger(rows) || rows < 0 || rows > state.buildRows) {
            return {
                ok: false,
                reason: 'rows must be 1 to ' + state.buildRows + ' on this controller'
            };
        }
        const erase = rows === 0;
        const noop = erase ? state.source === 0 : state.source === 1 && state.rows === rows;
        const after = erase ? state.buildRows : rows;
        const confirm =
            (erase
                ? 'Erase the stored panel-rows setting? The controller goes back to all ' +
                  plural(state.buildRows) +
                  '.'
                : 'Set this controller to ' +
                  plural(rows) +
                  ' of ' +
                  state.buildRows +
                  '? It will drive ' +
                  rows * state.cols +
                  ' panels.') +
            '\n\nThis is stored in the controller: it stays after a power cycle and a firmware' +
            ' update, for every user of this controller.' +
            (after !== state.rows
                ? '\nPatterns on the SD card must then be ' +
                  after +
                  '×' +
                  state.cols +
                  ' panels; others will be refused.' +
                  (after < state.rows ? '\nThe rows above are no longer driven at all.' : '')
                : '') +
            '\nThe display is stopped first.';
        return { ok: true, rows, erase, noop, confirm };
    }

    /**
     * Rig arena vs the controller. rig = { rowCount, colCount } (the session rig's
     * full arena grid). → null when they agree or nothing is known, else
     * { level: 'warn', message, suggestRows } — suggestRows is the row count that
     * would match the rig, or null when this build cannot drive that many.
     */
    function rigCheck(rig, state) {
        if (!rig || !state || !(rig.rowCount > 0)) return null;
        if (rig.rowCount === state.rows) return null;
        const can = rig.rowCount <= state.buildRows;
        return {
            level: 'warn',
            suggestRows: can ? rig.rowCount : null,
            message:
                'the session rig has ' +
                plural(rig.rowCount) +
                ' of panels but the controller is set to ' +
                state.rows +
                ' of ' +
                state.buildRows +
                (can
                    ? ' — set the controller to ' +
                      plural(rig.rowCount) +
                      ' (Controller ▾ → Panel rows) or pick the matching rig'
                    : ' — this firmware build cannot drive ' + plural(rig.rowCount))
        };
    }

    /** { rowCount, colCount } from an arena config name ("G6_3x10of14" → 3, 10), or null. */
    function rigRowsFromConfig(name) {
        const m = /^G[\d.]+_(\d+)x(\d+)/.exec(String(name || ''));
        return m ? { rowCount: Number(m[1]), colCount: Number(m[2]) } : null;
    }

    /**
     * The connect-time offer for a rig check that has a suggestion: one dialog that
     * says why and what will be written (planSet's own text). → string | null
     */
    function offerText(check, state, rigName) {
        if (!check || check.suggestRows == null) return null;
        const plan = planSet(state, check.suggestRows);
        if (!plan.ok || plan.noop) return null;
        return (
            'The rig' +
            (rigName ? ' "' + rigName + '"' : '') +
            ' has ' +
            plural(check.suggestRows) +
            ' of panels, but this controller is set to ' +
            state.rows +
            ' of ' +
            state.buildRows +
            '.\n\n' +
            plan.confirm
        );
    }

    /** Default batch-programming range for a rig: every panel of its arena grid. */
    function batchDefaultRange(rig) {
        const n = rig && rig.rowCount > 0 && rig.colCount > 0 ? rig.rowCount * rig.colCount : 20;
        return '1-' + n;
    }

    /**
     * May this batch of 1-based panel numbers be programmed? The controller never
     * addresses a panel above its active rows, so a batch that reaches past them, or
     * a rig that disagrees with the controller, is refused whole (never a partial
     * set). state null (firmware without the setting) → no check. → null | reason
     */
    function batchCheck(panels, rig, state) {
        if (!state) return null;
        const c = rigCheck(rig, state);
        if (c) return c.message;
        const max = state.rows * state.cols;
        const over = (panels || []).filter((n) => n > max);
        if (over.length) {
            return (
                'panel ' +
                over[0] +
                (over.length > 1 ? ' (and ' + (over.length - 1) + ' more)' : '') +
                " is above the controller's " +
                plural(state.rows) +
                ' (' +
                max +
                ' panels) — it would not be programmed'
            );
        }
        return null;
    }

    /**
     * A pattern's panel geometry vs what the controller accepts.
     * pat = { rows, cols } (GET_PATTERN_INFO or the .pat header); geom = the active
     * geometry { rows, cols } (the decoded 0xCB record or `state`).
     * → null when it fits or either side is unknown, else a message.
     */
    function patternMismatch(pat, geom) {
        if (!pat || !geom) return null;
        if (!(pat.rows > 0 && pat.cols > 0 && geom.rows > 0 && geom.cols > 0)) return null;
        if (pat.rows === geom.rows && pat.cols === geom.cols) return null;
        return (
            'is ' +
            pat.rows +
            '×' +
            pat.cols +
            ' panels but the controller is set to ' +
            geom.rows +
            '×' +
            geom.cols +
            ' — it would refuse the pattern (arena mismatch)'
        );
    }

    /** Panel geometry from a G6 .pat header (bytes 8/9), or null when not a G6 pattern. */
    function patHeaderGeometry(bytes) {
        if (!bytes || bytes.length < 10) return null;
        if (bytes[0] !== 0x47 || bytes[1] !== 0x36 || bytes[2] !== 0x50 || bytes[3] !== 0x54)
            return null; // "G6PT"
        return { rows: bytes[8], cols: bytes[9] };
    }

    /** run_metadata.controller_rows: what was in force when the run started. */
    function toRunMeta(state) {
        if (!state) return null;
        return {
            active: state.rows,
            build: state.buildRows,
            cols: state.cols,
            source: state.sourceName
        };
    }

    const StudioActiveRows = {
        supported,
        describe,
        choices,
        planSet,
        rigCheck,
        rigRowsFromConfig,
        offerText,
        batchDefaultRange,
        batchCheck,
        patternMismatch,
        patHeaderGeometry,
        toRunMeta
    };

    if (typeof module !== 'undefined' && module.exports) module.exports = StudioActiveRows;
    global.StudioActiveRows = StudioActiveRows;
})(typeof window !== 'undefined' ? window : globalThis);
