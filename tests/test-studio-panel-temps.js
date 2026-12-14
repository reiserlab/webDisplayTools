#!/usr/bin/env node
/**
 * Tests for js/studio-panel-temps.js — the Arena Studio Console's "Panel temps"
 * tool (GET_PANEL_DIAG 0xD6) — and for the page wiring that must not regress: the
 * feature gate, the confirmation before the first read, stop-before-read, and
 * the recovery STOP after a failed query.
 */
'use strict';

const fs = require('fs');
const path = require('path');
const PT = require('../js/studio-panel-temps.js');
const Wire = require('../js/arena-wire-g6.js');

let total = 0;
let failures = 0;
function ok(name, cond) {
    total++;
    if (!cond) failures++;
    console.log((cond ? '  PASS  ' : '  FAIL  ') + name);
}
function eq(name, got, want) {
    ok(
        name + ': got ' + JSON.stringify(got) + ', expected ' + JSON.stringify(want),
        JSON.stringify(got) === JSON.stringify(want)
    );
}

const OP = Wire.OPCODES.GET_PANEL_DIAG;
const reply = (cmd, status, p) => Uint8Array.from([p.length + 2, status, cmd].concat(p));
const ascii = (s) => Array.from(s).map((c) => c.charCodeAt(0));
function record(avg10, last10) {
    const le16 = (v) => [v & 0xff, (v >> 8) & 0xff];
    return [0, 1]
        .concat(le16(avg10 & 0xffff), le16(last10 & 0xffff), [8, 0], [1, 0, 0, 0])
        .concat([0, 0], [0, 0], [0, 0], [40], [0, 0]);
}

console.log('=== gate ===');
ok('panel_diag in the feature list', PT.supported(['panel_inventory', 'panel_diag']));
ok('absent → not supported', !PT.supported(['panel_inventory', 'psram_duty']));
ok('no feature list → not supported', !PT.supported(null));

console.log('=== layout ===');
{
    const lay = PT.layout({
        rig: { rowCount: 3, colCount: 10, installed: null },
        activeRows: { rows: 2, cols: 10 }
    });
    eq('controller rows win over the rig', [lay.rows, lay.cols, lay.cells.length], [2, 10, 20]);
    eq('panel 1 is row 0, column 0', lay.cells[0], { panel: 1, row: 0, col: 0, skip: null });
    eq('panel 11 starts row 1', lay.cells[10], { panel: 11, row: 1, col: 0, skip: null });
    const rows = PT.gridRows(lay);
    eq(
        'drawn top row first',
        rows.map((r) => r[0].panel),
        [11, 1]
    );
    const fw = PT.layout({ rig: null, firmware: { rows: 4, cols: 10 } });
    eq('firmware record when there is no row setting', [fw.rows, fw.cols], [4, 10]);
    const none = PT.layout({});
    eq('nothing known → 2 x 10', [none.rows, none.cols], [2, 10]);
    const part = PT.layout({ rig: { rowCount: 2, colCount: 10, installed: [1, 2, 3] } });
    eq(
        'columns the rig leaves empty are not asked',
        PT.askList(part).map((c) => c.panel),
        [2, 3, 4, 12, 13, 14]
    );
    const other = PT.layout({
        rig: { rowCount: 2, colCount: 8, installed: [0, 1] },
        firmware: { rows: 2, cols: 10 }
    });
    eq('rig columns ignored on another column count', PT.askList(other).length, 20);
    const inv = PT.layout({
        rig: null,
        firmware: { rows: 2, cols: 10 },
        inventory: { presenceValid: true, missing: [8, 18] }
    });
    eq(
        'empty positions are never asked',
        inv.cells.filter((c) => c.skip).map((c) => [c.panel, c.skip]),
        [
            [8, 'no panel'],
            [18, 'no panel']
        ]
    );
    const stale = PT.layout({
        rig: null,
        firmware: { rows: 2, cols: 10 },
        inventory: { presenceValid: false, missing: [8] }
    });
    eq('an inventory without valid presence is ignored', PT.askList(stale).length, 20);
}

console.log('=== confirmation text ===');
{
    const lay = PT.layout({ rig: null, firmware: { rows: 2, cols: 10 } });
    const s = PT.confirmText(lay, null);
    ok('names the panel count', s.includes('20 panels'));
    ok('names PE04 and the stopped display', s.includes('PE04') && s.includes('stopped'));
    ok(
        'mentions mixed panel firmware',
        PT.confirmText(lay, { firmware: [{}, {}] }).includes('2 different panel firmware')
    );
}

console.log('=== read loop ===');
(async () => {
    const cells = PT.askList(PT.layout({ rig: null, firmware: { rows: 1, cols: 4 } }));
    {
        const sent = [];
        const res = await PT.sweep({
            cells,
            Wire,
            send: async (b) => {
                sent.push(Array.from(b));
                return reply(OP, 0, record(300 + b[2], 310));
            }
        });
        eq('one query per panel, in order', sent, [
            [2, OP, 1],
            [2, OP, 2],
            [2, OP, 3],
            [2, OP, 4]
        ]);
        eq('all answered', [res.asked, res.failed, res.aborted], [4, 0, null]);
        eq('temperature decoded', res.readings[3].tempAvgC, 30.3);
        const sum = PT.summarize(res.readings);
        eq('summary', [sum.n, sum.min, sum.max, sum.minPanel, sum.maxPanel], [4, 30.1, 30.4, 1, 4]);
        ok('describe names the warmest panel', PT.describe(sum).includes('panel 4 warmest'));
        eq('heat of the coolest', PT.heat(30.1, sum), 0);
        ok('a 0.3 °C spread is not painted as a hot spot', PT.heat(30.4, sum) < 0.2);
        eq('cell text', PT.cellText(cells[2], res.readings[3]), '30.3');
        ok(
            'cell title has the counters',
            PT.cellTitle(cells[2], res.readings[3]).includes('8 samples')
        );
    }
    {
        const sent = [];
        const res = await PT.sweep({
            cells,
            Wire,
            send: async (b) => {
                sent.push(b[1]);
                if (b[1] !== OP) return reply(0x30, 0, []);
                return b[2] === 2
                    ? reply(OP, 1, ascii('no valid reply: 00'))
                    : reply(OP, 0, record(300, 300));
            }
        });
        eq('STOP is sent after a failed query, before the next one', sent, [OP, OP, 0x30, OP, OP]);
        eq('one failure, the rest read', [res.asked, res.failed, res.aborted], [4, 1, null]);
        eq('failure text kept', res.readings[2], { ok: false, error: 'no valid reply: 00' });
        eq('failed cell text', PT.cellText(cells[1], res.readings[2]), '✕');
        ok('describe counts it', PT.describe(PT.summarize(res.readings)).includes('1 no reply'));
    }
    {
        let n = 0;
        const res = await PT.sweep({
            cells,
            Wire,
            send: async () => {
                n++;
                return reply(OP, 10, ascii('Stop display first'));
            }
        });
        eq(
            'display running → stop at once, nothing else sent',
            [n, res.asked, res.aborted],
            [1, 0, 'the display is running']
        );
    }
    {
        const res = await PT.sweep({
            cells,
            Wire,
            send: async () => reply(OP, 1, ascii('Panel fingerprint sweep in progress'))
        });
        ok('inventory sweep in progress → stop', /inventory/.test(res.aborted) && res.asked === 0);
    }
    {
        let q = 0;
        let stops = 0;
        const res = await PT.sweep({
            cells,
            Wire,
            send: async (b) => {
                if (b[1] === OP) q++;
                else stops++;
                throw new Error('timeout');
            }
        });
        eq(
            'a silent controller → one query, one STOP attempt, then give up',
            [q, stops, res.aborted],
            [1, 1, 'the display could not be reset after a failed read']
        );
    }
    {
        const sent = [];
        const res = await PT.sweep({
            cells,
            Wire,
            send: async (b) => {
                sent.push(b[1]);
                return b[1] === OP ? reply(OP, 1, ascii('no valid reply: 00')) : reply(0x30, 0, []);
            }
        });
        eq(
            'panels that do not answer are marked and the read goes on (20 panels on a 30-panel ring)',
            [sent, res.asked, res.failed, res.aborted],
            [[OP, 0x30, OP, 0x30, OP, 0x30, OP, 0x30], 4, 4, null]
        );
        {
            // 2 answering panels after 4 silent ones (more than the old limit of three).
            const lay6 = PT.layout({ rig: null, firmware: { rows: 1, cols: 6 } });
            const rec = new Array(20).fill(0);
            rec[0] = 1;
            rec[1] = 0x2c;
            rec[2] = 0x01; // 30.0 °C
            const r6 = await PT.sweep({
                cells: PT.askList(lay6),
                Wire,
                send: async (b) =>
                    b[1] !== OP
                        ? reply(0x30, 0, [])
                        : b[2] <= 4
                          ? reply(OP, 1, ascii('no valid reply: 00'))
                          : reply(OP, 0, [0].concat(rec))
            });
            eq(
                'four silent positions in a row, then the panels after them are still read',
                [r6.asked, r6.failed, r6.aborted, r6.readings[5].ok, r6.readings[6].ok],
                [6, 4, null, true, true]
            );
            const skip = PT.unanswered(r6.readings);
            eq('the Read decides which positions Repeat leaves out', Object.keys(skip), [
                '1',
                '2',
                '3',
                '4'
            ]);
            // A Repeat pass: panel 5 fails once, panel 6 answers.
            const pass = { 5: { ok: false, error: 'timeout' }, 6: { ok: true, tempAvgC: 30 } };
            eq(
                'a panel that answered before and fails now is reported',
                PT.newlyLost(r6.readings, pass),
                [5]
            );
            PT.carryMarks(lay6, skip, pass);
            eq('the marks of the left-out positions come back', Object.keys(pass).length, 6);
            eq(
                'that panel is asked again on the next pass (only the Read excludes)',
                PT.askList(lay6, skip).map((c) => c.panel),
                [5, 6]
            );
            const small = { 1: { ok: true, tempAvgC: 30 } };
            PT.carryMarks(PT.layout({ rig: null, firmware: { rows: 1, cols: 2 } }), skip, small);
            eq('marks outside the current layout are dropped', Object.keys(small), ['1', '2']);
        }
        eq(
            'a Repeat pass does not ask them again',
            PT.askList(PT.layout({ rig: null, firmware: { rows: 1, cols: 4 } }), {
                2: { ok: false, error: 'x' },
                3: { ok: true, tempAvgC: 30 }
            }).map((c) => c.panel),
            [1, 3, 4]
        );
    }
    {
        // A run starts while a query is out and that query fails: the recovery STOP
        // must NOT be sent, it would stop the run's display.
        const sent = [];
        let running = false;
        const res = await PT.sweep({
            cells,
            Wire,
            send: async (b) => {
                sent.push(b[1]);
                running = true;
                return reply(OP, 1, ascii('no valid reply: 00'));
            },
            shouldStop: () => (running ? 'a run owns the controller' : null)
        });
        eq(
            'no recovery STOP once a run owns the controller',
            [sent, res.aborted],
            [[OP], 'a run owns the controller']
        );
    }
    {
        // A Console button (ALL_ON) is clicked while this read has a request out. The read's
        // STOP after a failed query would cancel the click. Real ArenaSession + the guard,
        // wired as in the page; the link only records the wire order.
        const ArenaSession = require('../js/arena-session.js');
        const mk = (wireMod) => {
            const order = [];
            const noop = () => {};
            const s = new ArenaSession({
                wire: wireMod,
                LinkClass: function () {
                    this.connected = true;
                    this.send = async (b) => {
                        order.push(b[1]);
                        return b[1] === OP
                            ? reply(OP, 1, ascii('no valid reply: 00'))
                            : reply(b[1], 0, []);
                    };
                    this.setCallbacks = noop;
                },
                RunnerLib: {
                    ArenaRunner: function () {
                        this.active = false;
                        this.abort = noop;
                    }
                }
            });
            return { s, order };
        };
        const read = async (s, hooks) => {
            const guard = PT.displayGuard(s);
            const q = guard.own(() => s.send(Wire.encodeStop())); // the quiesce STOP
            if (hooks.duringQuiesce) hooks.duringQuiesce(); // someone else, while it is out
            await q;
            return PT.sweep({
                cells,
                Wire,
                send: (b) =>
                    guard
                        .own(() => {
                            const p = s.send(b);
                            return p;
                        })
                        .then((r) => {
                            if (b[1] === OP && hooks.duringQuery) hooks.duringQuery();
                            return r;
                        }),
                shouldStop: (at) =>
                    guard.other()
                        ? 'another display command was sent'
                        : at && at.beforeRecovery && !guard.tracked
                          ? 'cannot tell'
                          : null
            });
        };
        {
            const { s, order } = mk(Wire);
            let done = false;
            const res = await read(s, {
                duringQuery: () => {
                    if (!done) s.send(Wire.encodeAllOn());
                    done = true;
                }
            });
            eq(
                'a click while a query is out: no recovery STOP',
                [order, res.aborted],
                [[0x30, OP, 0xff], 'another display command was sent']
            );
        }
        {
            const { s, order } = mk(Wire);
            const res = await read(s, { duringQuiesce: () => s.send(Wire.encodeAllOn()) });
            eq(
                'a click while the first STOP is out: no query, no second STOP',
                [order, res.asked, res.aborted],
                [[0x30, 0xff], 0, 'another display command was sent']
            );
        }
        {
            const { s, order } = mk(Wire);
            const res = await read(s, {});
            eq(
                'its own STOPs do not end the read',
                [order.filter((o) => o === 0x30).length, res.asked, res.aborted],
                [5, 4, null]
            );
        }
        {
            // A cached wire module that cannot classify requests: nothing is counted, so
            // the read must not send a STOP it cannot justify.
            const { s, order } = mk({ mark: 1 });
            const res = await read(s, {});
            eq(
                'no counting: the read ends at the first failed query without a STOP',
                [order, res.aborted, PT.displayGuard(s).tracked],
                [[0x30, OP], 'cannot tell', false]
            );
        }
    }
    {
        const res = await PT.sweep({
            cells,
            Wire,
            send: async (b) =>
                b[1] === OP ? reply(OP, 1, ascii('no valid reply: 00')) : reply(0x30, 10, [])
        });
        eq(
            'a refused STOP ends the read',
            [res.asked, res.aborted],
            [1, 'the display could not be reset after a failed read']
        );
    }
    {
        let n = 0;
        const res = await PT.sweep({
            cells,
            Wire,
            send: async () => reply(OP, 0, record(300, 300)),
            shouldStop: () => (++n > 2 ? 'a run started' : null)
        });
        eq('stops between panels when told', [res.asked, res.aborted], [2, 'a run started']);
    }
    {
        const res = await PT.sweep({
            cells: cells.slice(0, 1),
            Wire,
            send: async () => reply(OP, 0, record(-32768, -32768))
        });
        eq('no sample yet', PT.shownTemp(res.readings[1]), null);
        eq('no sample yet cell', PT.cellText(cells[0], res.readings[1]), '…');
        eq(
            'summary without temperatures',
            PT.describe(PT.summarize(res.readings)),
            '1 answered · no temperature sample yet'
        );
    }
    eq('skipped cell is blank', PT.cellText({ panel: 8, row: 0, col: 7, skip: 'no panel' }), '');
    eq('nothing read', PT.describe(PT.summarize({})), 'not read');

    console.log('=== page wiring ===');
    const studio = fs.readFileSync(path.join(__dirname, '..', 'arena_studio.html'), 'utf8');
    const start = studio.indexOf('async function ptRead(');
    const body = studio.slice(start, studio.indexOf('const ptPoller', start));
    ok(
        'the module is loaded as a classic script',
        studio.includes('<script src="js/studio-panel-temps.js"></script>')
    );
    ok(
        'the gate checks the feature, a run, a replay, a batch program and a post-mortem',
        [
            'PT.supported(Studio.features)',
            'session.running',
            'session.outputInhibited',
            'Studio.ispBatchRunning',
            'Studio._activePostmortem',
            'fpInProgress'
        ].every((s) => studio.slice(studio.indexOf('function ptHardGate()'), start).includes(s))
    );
    ok('a read starts with the gate', body.indexOf('ptGate()') < body.indexOf('confirm('));
    ok(
        'the first read of a connection asks; a repeat tick never asks',
        body.includes('if (pt.confirmedFor !== ptPanelsKey()) {') &&
            body.includes('if (repeat || !confirm(PT.confirmText(lay, Studio.panels)))')
    );
    ok(
        'the display is stopped before the queries, but not by a repeat tick',
        body.includes('if (!repeat) await guard.own(() => quiesceDisplay());') &&
            body.indexOf('quiesceDisplay()') < body.indexOf('PT.sweep(')
    );
    ok(
        'queries bypass the logging send()',
        body.includes('session.send(b,') && !/[^.]send\(Wire\.encodeGetPanelDiag/.test(studio)
    );
    ok('a refused pass turns Repeat off', body.includes('if (res.aborted) ptRepeat(false);'));
    ok(
        'a Repeat tick leaves out the unanswered positions and keeps their marks',
        body.includes('const cells = PT.askList(lay, repeat ? pt.skip : null);') &&
            body.includes('if (repeat) PT.carryMarks(lay, pt.skip, res.readings);') &&
            body.includes('else if (res.asked) pt.skip = PT.unanswered(res.readings);')
    );
    ok(
        'a disconnect starts a new generation and forgets the readings and the confirmation',
        studio.includes(
            'onDisconnect() { pt.gen++; if (ptPoller) ptPoller.stop(); pt.result = null; pt.skip = null; pt.layout = null; pt.confirmedFor = null; ptRender(); }'
        ) && studio.includes('if (Studio.panelTemps) Studio.panelTemps.onDisconnect();')
    );
    ok(
        'a read that outlives its connection drops its result',
        body.includes('if (stale()) return null; // the connection it read from is gone') &&
            body.indexOf('if (stale()) return null; // the connection') <
                body.indexOf('pt.result = res')
    );
    ok(
        'the read loop stops for anything the gate refuses',
        body.includes("shouldStop: (at) => (stale() ? 'disconnected' : repeat &&") &&
            body.includes("? 'another display command was sent' :") &&
            body.includes(': ptGate())')
    );
    ok(
        'the page makes the display guard before its first STOP and never recovers blind',
        body.includes('const guard = PT.displayGuard(session);') &&
            body.indexOf('PT.displayGuard(session)') < body.indexOf('quiesceDisplay()') &&
            body.includes('if (!repeat) await guard.own(() => quiesceDisplay());') &&
            body.includes('send: (b) => guard.own(() => session.send(b,') &&
            body.includes('at && at.beforeRecovery && !guard.tracked') &&
            studio.includes('{ display: true })); // raw bytes may change the display')
    );
    ok(
        'a remembered log level that is not the default is marked in the Console',
        studio.includes("lvl !== LOG_LEVELS[0] ? ' (not the default)' : ''") &&
            studio.includes('disp.textContent = logLevelLabel(lvl);') &&
            studio.includes('disp.textContent = logLevelLabel(info.level || info.requested);')
    );
    ok(
        'the confirmation is tied to the panel firmware the inventory found',
        studio.includes("return 'gen' + pt.gen + ':' + (inv && inv.firmware ?")
    );
    ok(
        'geometry comes from the rig config and the decoded firmware record',
        studio.includes('SG0.rigGeometry(arena)') &&
            studio.includes('firmware: Studio.firmwareVersion, inventory: Studio.panels')
    );
    ok(
        'a run or replay never leaves the buttons disabled',
        studio.includes("$('cPtRead').disabled = !!hard || pt.busy;")
    );
    ok(
        'rail row, panel and help text exist',
        studio.includes('data-panel="ptemp" role="checkbox"') &&
            studio.includes('<section class="panel" data-panel="ptemp">') &&
            studio.includes('\'.rail-btn[data-panel="ptemp"]\'')
    );

    console.log(`\n=== Summary ===\n${total - failures} / ${total} checks passed`);
    process.exit(failures > 0 ? 1 : 0);
})();
