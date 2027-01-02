/**
 * run-record.js: what the G6 Studio checks before a run, and what its run log keeps of
 * the controller (plan, section 3). Pure: no page, no connection. The page reads the
 * controller and passes the records in.
 *
 *   protocolMode(exp)        the operating mode that a protocol asks for
 *   runPlan(o)               G6Checks.protocolPlan plus the checks of one run
 *   patternRows(...)         file rows and driven rows of the patterns of a run
 *   trialRanges(plan)        the range of each trial: as written, and as the byte sent
 *   startRecord / endRecord  the controller part of the run log
 *   createRefusals()         the refused commands of a run, with the controller's words
 *
 * LOADING: classic <script src> after wire.js, runner.js and checks.js (window.G6RunRecord)
 * and CommonJS. No ES `export`.
 */
(function (root) {
    'use strict';

    const req = (path, name) =>
        typeof module !== 'undefined' && module.exports ? require(path) : root[name];
    const Wire = req('./wire.js', 'G6Wire');
    const Runner = req('./runner.js', 'G6Runner');
    const Checks = req('./checks.js', 'G6Checks');

    // ───────────────────────── the mode of a protocol ─────────────────────────

    const MODE_KEYS = Wire.MODES.map((m) => m.key);

    // The keys of the old `controller:` block, with what to do now. A run that ignored them
    // would play in another mode than the file asks for, so it is refused.
    const RETIRED_CONTROLLER_KEYS = {
        panel_mode: 'Write `controller.mode`: `standard` or `2p_imaging`.',
        refresh_hz: 'The mode sets the refresh rate. Remove the key.',
        refresh_policy: 'The mode sets the refresh rate. Remove the key.',
        panel_firmware: 'One panel firmware does every mode. Remove the key.'
    };

    // The `controller:` block as it is written. The shared v3 parser keeps the old keys
    // only, so the new one is read from the document.
    function controllerBlock(exp) {
        const doc = exp && exp._doc;
        let raw = null;
        if (doc && typeof doc.toJS === 'function') {
            const all = doc.toJS();
            raw = all && all.controller;
        } else if (exp && exp.controller && exp.controller.declared !== false) {
            raw = exp.controller;
        }
        if (raw === undefined || raw === null) return {};
        return typeof raw === 'object' && !Array.isArray(raw) ? raw : null; // null: not a block
    }
    // `rigUnread` when the list of rigs itself was not read.
    const NO_RIG_LIST = '?';

    /**
     * → { mode, label, key, named, blockers } : the wire value of the mode, its name on the
     * page, its name in a protocol, whether the protocol names it (else Standard), and why
     * the protocol cannot run.
     * @param {object} [o]
     * @param {string} [o.rig2p]  the name of a 2P rig this protocol would run on: it must
     *                            name its mode then, because Standard lights the LEDs
     *                            during imaging
     * @param {string} [o.rigUnread]  the name of a rig whose file was not read: it may be a
     *                            2P rig, so the same rule holds (NO_RIG_LIST: the list of
     *                            rigs was not read)
     */
    function protocolMode(exp, o) {
        const written = controllerBlock(exp);
        const block = written || {};
        const blockers = [];
        // What cannot be read is not taken for Standard: the LEDs would light.
        if (!written)
            blockers.push(
                '`controller` must be a block with the key `mode`, for example `controller:` ' +
                    'and, indented below it, `mode: standard`.'
            );
        for (const k of Object.keys(RETIRED_CONTROLLER_KEYS)) {
            if (block[k] !== undefined)
                blockers.push('`controller.' + k + '` is retired. ' + RETIRED_CONTROLLER_KEYS[k]);
        }
        const named = block.mode !== undefined;
        const key = !named
            ? 'standard'
            : typeof block.mode === 'string'
              ? block.mode
              : JSON.stringify(block.mode);
        const m = written && Wire.MODES.find((x) => x.key === key);
        if (!written) {
            /* said above */
        } else if (!m) {
            blockers.push(
                '`controller.mode` is ' + key + '. It must be `' + MODE_KEYS.join('` or `') + '`.'
            );
        } else if (!named && o && o.rig2p) {
            blockers.push(
                o.rig2p +
                    ' is a 2P rig, and this protocol names no mode. Without one it would run in ' +
                    'Standard mode, with the LEDs lit during imaging. Write `controller.mode`: ' +
                    '`2p_imaging` or `standard`.'
            );
        } else if (!named && o && o.rigUnread) {
            const list = o.rigUnread === NO_RIG_LIST;
            blockers.push(
                (list ? 'The list of rigs' : 'The file of the rig ' + o.rigUnread) +
                    ' was not read, so it is not known whether this is a 2P rig, and this ' +
                    'protocol names no mode. Write `controller.mode`: `standard` or ' +
                    '`2p_imaging`, or ' +
                    (list ? 'load the page again.' : 'select the rig again.')
            );
        }
        return {
            mode: m ? m.value : null,
            label: m ? m.label : key,
            key: m ? m.key : null,
            named,
            blockers
        };
    }

    // ───────────────────────── checks before a run ─────────────────────────

    const plural = (n, one, many) => n + ' ' + (n === 1 ? one : many || one + 's');

    /**
     * Everything that can be said before a run is sent, from what the page has read.
     * @param {object}  o
     * @param {object}  o.exp        the parsed protocol
     * @param {string}  [o.only]     the one condition of a single-trial test
     * @param {Function} [o.shuffle] shuffles a block (left out: the written order)
     * @param {object}  o.lookup     Checks.patternLookup() of the card
     * @param {boolean} o.connected  false: nothing is known of the card and the controller
     * @param {boolean} o.listed     the card was listed
     * @param {boolean} [o.start]    a run starts now (else the plan is for the buttons: a card
     *                            that was not listed is listed again when the run starts)
     * @param {number}  [o.unnamed]  files of the card whose name was not read
     * @param {object}  o.opMode     the 0x1E record, or null
     * @param {Array}   o.roles      the 0xAD port roles, or null
     * @param {boolean} o.recorded   a recorded run (custom settings refuse it), else a test
     * @param {string}  [o.rig2p]    see protocolMode()
     * @param {Array}   [o.runtimeBindings]  where the protocol uses its runtime variables
     *                            (RuntimeControls.validateRuntimeControls().bindings)
     * @param {Function} [o.frameCount] file number → frames, when the page knows it
     * @returns {object} the plan of Checks.protocolPlan() with `stepList` and `mode`
     */
    function runPlan(o) {
        const exp = o.exp;
        const head = [];
        let steps = [];
        if (o.only) {
            const cond = ((exp && exp.conditions) || []).find((c) => c && c.name === o.only);
            steps = [
                {
                    kind: 'ref',
                    label: o.only,
                    conditionName: o.only,
                    seqIdx: 0,
                    dur: cond ? Runner.conditionDuration(cond) : 0
                }
            ];
        } else {
            try {
                const opts = o.shuffle ? { shuffle: o.shuffle } : undefined;
                steps = Runner.flattenStructure(exp, opts).steps;
            } catch (e) {
                head.push('The trial order could not be built: ' + ((e && e.message) || e));
            }
        }
        const mode = protocolMode(exp, o);
        const rates = Wire.MODES.find((m) => m.value === mode.mode);
        const plan = Checks.protocolPlan(exp, {
            steps,
            lookup: o.lookup || Checks.patternLookup([]),
            refreshHz: rates ? rates.refreshHz : undefined,
            frameCount: o.frameCount
        });
        plan.stepList = steps;
        plan.mode = mode;
        if (!o.connected || !o.listed) {
            // Nothing is known of the card: a missing pattern is not a finding yet.
            plan.blockers = plan.blockers.filter((b) => !/on the card/.test(b));
        }
        const trials = runCommands(plan).filter((c) => Checks.isTrialParams(c.cmd));
        // The plan has one entry for each name. Two trials that give a missing name two
        // different numbers use two files, and each of them is checked and recorded.
        for (const { cmd } of trials) {
            const index = plan.resolvePatternId(cmd);
            if (!(index > 0) || plan.patterns.some((p) => p.index === index)) continue;
            const name = cmd.pattern ? Checks.sdLogicalName(cmd.pattern) : '#' + index;
            plan.patterns.push({ name, index, by: 'id' });
        }
        // The role of a port is checked before the run, so its number may not change in it.
        const used = new Set(steps.map((s) => s.conditionName));
        for (const b of o.runtimeBindings || []) {
            if (b.parameter_path[0] !== 'channel' || !used.has(b.condition_name)) continue;
            head.push(
                'Condition ' +
                    b.condition_name +
                    ': the runtime variable ' +
                    b.variable +
                    ' sets the `channel` of a Digital IO. Write the number there.'
            );
        }
        if (o.connected && !o.listed && trials.length) {
            if (o.start)
                head.push(
                    'The SD card was not listed, so the patterns of this protocol cannot be ' +
                        'checked. Disconnect and connect again.'
                );
            else
                plan.warnings.unshift(
                    'The SD card was not listed. It is listed again when a run starts.'
                );
        } else if (o.connected && o.unnamed) {
            // A name that is missing may be one of the files without a name: its number says
            // nothing then.
            const lost = plan.patterns.filter((p) => p.by === 'id' && !/^#/.test(p.name));
            if (lost.length)
                head.push(
                    'The card did not give the name of ' +
                        plural(o.unnamed, 'file') +
                        ', and ' +
                        lost.map((p) => p.name).join(', ') +
                        ' was not found by name. Disconnect and connect again.'
                );
        }
        const custom = !!(o.opMode && o.opMode.custom);
        if (custom && o.recorded) {
            head.push(
                'The controller is in custom settings. Choose Standard or 2P imaging in the ' +
                    'Console, then run.'
            );
        } else if (custom) {
            plan.warnings.unshift(
                'The controller is in custom settings. This test runs with them, not in ' +
                    mode.label +
                    '.'
            );
        }
        const blocked = Runner.digitalOutBlocked(
            Runner.sequenceDigitalOutPorts(steps, plan.conditionsByName),
            o.connected ? o.roles : null
        );
        plan.blockers = head.concat(
            mode.blockers,
            plan.blockers,
            Checks.digitalOutBlockers(blocked)
        );
        plan.setsMode = !custom && mode.mode !== null;
        // What the panels will do in this run, for the light of ranges 5 and 6.
        plan.panels =
            plan.setsMode && rates ? { panelDisplay: rates.panelDisplay } : o.opMode || null;
        return plan;
    }

    // The commands of the conditions that run. → [{ condition, cmd }]
    function runCommands(plan) {
        const used = new Set(plan.stepList.map((s) => s.conditionName));
        const out = [];
        for (const [name, cond] of plan.conditionsByName)
            if (used.has(name))
                for (const cmd of cond.commands || []) out.push({ condition: name, cmd });
        return out;
    }

    // The short form for a button's hover: the first reason, and how many more.
    function blockersText(blockers) {
        if (!blockers || !blockers.length) return '';
        const more = blockers.length - 1;
        return blockers[0] + (more ? ' (and ' + more + ' more)' : '');
    }

    /**
     * The patterns of a run beside what the controller drives.
     * @param {object} plan   runPlan()
     * @param {Map}    infos  file number → the 0x88 record (Wire.decodePatternInfo), or null
     * @param {object} geom   Checks.displayGeom(), or null
     * @returns {{patterns: Array, blockers: string[], warnings: string[]}}
     */
    function patternRows(plan, infos, geom) {
        const patterns = [];
        const blockers = [];
        const warnings = [];
        for (const p of plan.patterns) {
            const info = (infos && infos.get(p.index)) || null;
            const row = {
                name: p.name,
                index: p.index,
                file_rows: info ? info.rows : null,
                file_cols: info ? info.cols : null,
                driven_rows: geom ? geom.rows : null,
                driven_cols: geom ? geom.cols : null,
                old_file: info ? !!info.oldFile : null
            };
            patterns.push(row);
            if (!info) {
                blockers.push(
                    p.name + ': the card did not give its size, so it cannot be checked.'
                );
                continue;
            }
            const fit = Checks.patternFit(info, geom);
            const text = p.name + ': ' + fit.text;
            if (fit.fit === 'larger') warnings.push(text);
            else if (fit.fit === 'other') blockers.push(text);
        }
        // An old file stores a duty. Without a range in the trial it stays dark.
        const old = new Set(patterns.filter((p) => p.old_file).map((p) => p.index));
        if (old.size) {
            for (const t of trialRanges(plan)) {
                if (!old.has(t.pattern_id) || t.range !== null) continue;
                blockers.push(
                    'Condition ' +
                        t.condition +
                        ': the pattern ' +
                        t.pattern +
                        ' is an old file that stores a duty, not a range. Write a `range` in ' +
                        'this trial, or save the pattern again.'
                );
            }
        }
        // Ranges 5 and 6 are not exact halvings with triggered panels.
        const inexact = new Map();
        for (const { condition, cmd } of runCommands(plan)) {
            let r = Checks.commandRange(cmd);
            if (Checks.isTrialParams(cmd)) {
                const info = infos && infos.get(plan.resolvePatternId(cmd));
                if (!Wire.isRange(r) && info && !info.oldFile) r = info.storedByte;
            } else if (cmd.type !== 'controller' || cmd.command_name !== 'allOn') continue;
            if (Wire.isRange(r) && Checks.rangeInexact(plan.panels, r)) inexact.set(condition, r);
        }
        if (inexact.size)
            warnings.push(
                (inexact.size === 1 ? 'Condition ' : 'Conditions ') +
                    [...inexact].map(([name, r]) => name + ' (range ' + r + ')').join(', ') +
                    ': in 2P imaging ranges 5 and 6 are not exact halvings. Use ranges 0 to ' +
                    Wire.RANGE_MAX_EXACT_2P +
                    ' when the light level matters.'
            );
        return { patterns, blockers, warnings };
    }

    // The byte of a range on the wire: 0 = the pattern's own, 1 to 7 = range 0 to 6.
    const RANGE_BYTE_AT = 11; // body of trial-params: behind mode, pattern, rate, start, gain, duration
    const rangeByte = (range) => Wire.encodeTrialParams({ range }).body[RANGE_BYTE_AT];

    /** The range of each trial of the conditions that run: as written and as sent. */
    function trialRanges(plan) {
        return runCommands(plan)
            .filter((c) => Checks.isTrialParams(c.cmd))
            .map(({ condition, cmd }) => {
                const r = Checks.commandRange(cmd);
                const range = Wire.isRange(r) ? r : null;
                const index = plan.resolvePatternId(cmd);
                return {
                    condition,
                    pattern: cmd.pattern ? Checks.sdLogicalName(cmd.pattern) : '#' + index,
                    pattern_id: index,
                    range,
                    range_byte: rangeByte(range)
                };
            });
    }

    // ───────────────────────── the run log ─────────────────────────

    const modeRecord = (rec) =>
        rec
            ? {
                  label: rec.label,
                  mode: rec.mode,
                  selected: rec.selected,
                  custom: rec.custom,
                  record_version: rec.version,
                  panel_display: rec.panelDisplayName,
                  refresh_hz: rec.refreshHz,
                  metronome_hz: rec.metronomeHz,
                  all_on_range: rec.allOnRange,
                  dark_on_error: rec.darkOnError
              }
            : null;

    // A supply current is a reading only while the converter is fresh.
    const powerRecord = (p) =>
        p
            ? {
                  contract: p.contract,
                  contract_mv: p.contract ? p.contractMv : null,
                  contract_ma: p.contract ? p.contractMa : null,
                  vbus_ok: p.vbusOk,
                  pd_on: p.pdOn,
                  pd_state: p.pdStateName,
                  supply_ma: p.currentFresh ? p.supplyMa : null
              }
            : null;

    const LINK_FIELDS = {
        run: 'run',
        replies: 'replies',
        badFrames: 'bad_frames',
        unfinished: 'unfinished',
        refused: 'refused_by_link',
        bytesDropped: 'bytes_dropped',
        repliesDropped: 'replies_dropped'
    };
    function linkRecord(c) {
        if (!c) return null;
        const out = {};
        for (const k of Object.keys(LINK_FIELDS)) out[LINK_FIELDS[k]] = c[k];
        return out;
    }
    const metronomeRecord = (m) =>
        m
            ? {
                  frames: m.frames,
                  late_slots: m.lateSlots,
                  skipped_slots: m.skippedSlots,
                  skipped_frames: m.skippedFrames,
                  lost_ticks: m.lostTicks
              }
            : null;

    const rolesRecord = (s) => {
        const out = {};
        (s.roles || []).forEach((r, i) => {
            out['digital_io_' + (i + 1)] = r ? r.role : null;
        });
        if (s.dio34) out.digital_io_3_4 = s.dio34.mode;
        if (s.aoMv !== undefined) out.analog_out_mv = s.aoMv;
        return out;
    };

    /**
     * The controller part of the run log, at the start of the run.
     * @param {object} s  what the page read just before: { plan, opMode, board, boardId,
     *                    firmware, geom, roles, dio34, aoMv, power, link, metronome }
     * @param {Array} patterns  patternRows().patterns
     */
    function startRecord(s, patterns) {
        return {
            protocol_mode: s.plan.mode.key,
            protocol_mode_named: s.plan.mode.named,
            operating_mode: modeRecord(s.opMode),
            board_id: s.boardId === undefined ? null : s.boardId,
            board: s.board || null,
            firmware: s.firmware || null,
            driven_rows: s.geom ? s.geom.rows : null,
            driven_cols: s.geom ? s.geom.cols : null,
            port_roles: rolesRecord(s),
            patterns: patterns || [],
            ranges: trialRanges(s.plan),
            warnings: s.plan.warnings.slice(),
            power_start: powerRecord(s.power),
            link_start: linkRecord(s.link),
            metronome_start: metronomeRecord(s.metronome)
        };
    }

    /**
     * The same at its end.
     * @param {object} start   startRecord()
     * @param {object} e       { summary, refusals, opMode, power, powerChanges, link, metronome }
     */
    function endRecord(start, e) {
        const sm = e.summary || null;
        const delta = (a, b) => {
            if (!a || !b) return null;
            const out = {};
            for (const k of Object.keys(b)) {
                if (b[k] < a[k]) return null; // the counts went back: no difference to give
                out[k] = b[k] - a[k];
            }
            return out;
        };
        const linkEnd = linkRecord(e.link);
        const metEnd = metronomeRecord(e.metronome);
        const refused = (e.refusals || []).map((r) => Object.assign({}, r));
        const count = (list) => list.reduce((n, r) => n + (r.count || 1), 0);
        return {
            result: sm ? Runner.runResult(sm) : 'ended without a result',
            errors: sm ? sm.errors : null,
            refused_count: count(refused.filter((r) => r.status !== null)),
            unanswered_count: count(refused.filter((r) => r.status === null)),
            refused,
            stop_confirmed: sm ? !!sm.stopAcked : null,
            operating_mode_end: modeRecord(e.opMode),
            power_end: powerRecord(e.power),
            power_changes: e.powerChanges || [],
            link_end: linkEnd,
            link_during_run: delta(start && start.link_start, linkEnd),
            metronome_end: metEnd,
            metronome_during_run: delta(start && start.metronome_start, metEnd)
        };
    }

    /** The refused commands of a run: the runner's `error` events, and the frames of a
     * closed loop. Equal failures of frames are one entry with a `count`; a frame without a
     * reply has the `status` null. */
    function createRefusals() {
        const list = [];
        const loop = new Map();
        let frames = 0;
        return {
            list,
            get frames() {
                return frames;
            },
            /** `err`: what applying the frame threw; its `reply` is the controller's. → the entry */
            noteFrame(err) {
                const reply = (err && err.reply) || null;
                const text = reply
                    ? Wire.refusalText(reply) || ''
                    : (err && err.message) || 'no reply';
                // Without a reply the text can name the one request: its numbers are no part of
                // the key. A time limit and a closed port stay two entries.
                const key = reply
                    ? reply.status + ' ' + text
                    : ((err && err.code) || '') +
                      ' ' +
                      text.replace(/(0x)?[0-9a-f]*\d[0-9a-f]*/gi, '#');
                let entry = loop.get(key);
                if (!entry) {
                    entry = {
                        command: 'setFramePosition (closed loop)',
                        condition: null,
                        step: null,
                        status: reply ? reply.status : null,
                        controller_text: reply ? text : null,
                        count: 0
                    };
                    if (!reply) entry.reason = text;
                    loop.set(key, entry);
                    list.push(entry);
                }
                frames++;
                entry.count++;
                return entry;
            },
            /** → the entry, or null when the event is no refusal. */
            note(s) {
                if (!s || s.phase !== 'error' || !s.response || s.response.ok) return null;
                const entry = {
                    command: s.op || null,
                    condition: (s.step && s.step.conditionName) || null,
                    step: Number.isInteger(s.index) ? s.index + 1 : null,
                    status: s.response.status,
                    controller_text: s.controllerText || Wire.refusalText(s.response) || ''
                };
                list.push(entry);
                return entry;
            }
        };
    }

    /** One line for the page when a run has ended. → { text, clean } */
    function endText(summary, seconds) {
        if (!summary) return { text: 'Run ended without a result.', clean: false };
        if (summary.refused && summary.refused.reason)
            return { text: summary.refused.reason, clean: false };
        const result = Runner.runResult(summary);
        const clean = result === 'completed';
        const time = seconds === undefined ? '' : ' after ' + Checks.formatSeconds(seconds);
        return {
            clean,
            text:
                (clean ? 'Run finished' : 'Run ' + result) +
                time +
                (summary.stopAcked || summary.refused ? '.' : '. The last Stop was not confirmed.')
        };
    }

    /** What the supply gives, without the measured current: a difference is a change. */
    const powerKey = (p) =>
        JSON.stringify(
            Object.assign(powerRecord(p), {
                supply_ma: null,
                pd_state: null,
                cc_line: p.ccLine
            })
        );

    const api = {
        NO_RIG_LIST,
        RETIRED_CONTROLLER_KEYS,
        protocolMode,
        runPlan,
        blockersText,
        patternRows,
        trialRanges,
        rangeByte,
        modeRecord,
        powerRecord,
        powerKey,
        linkRecord,
        metronomeRecord,
        startRecord,
        endRecord,
        createRefusals,
        endText,
        plural
    };
    if (typeof module !== 'undefined' && module.exports) module.exports = api;
    if (root) root.G6RunRecord = api;
})(typeof window !== 'undefined' ? window : typeof globalThis !== 'undefined' ? globalThis : null);
