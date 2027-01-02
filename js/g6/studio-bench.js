/**
 * studio-bench.js: the controller side of the G6 Studio page (g6_studio.html). One reader
 * at Connect, one poll chain while connected, and the parts of the page that show what was
 * read: the strip of the Console tab, the status row, the Console log. Also what a run
 * needs from the controller: its mode, the record for the run log, the card's listing.
 *
 * It is page code: it runs in the browser only, after the page's shell (window.Studio) and
 * before the page's module. What it decides is in the pure modules checks.js, run-record.js
 * and status-row.js.
 *
 * What the rest of the page uses: Studio.bench (state and functions), Studio.clog,
 * Studio.quiesceDisplay, Studio.load, Studio.qwiic…, Studio.sdUploadFiles, Studio.sdRefresh,
 * Studio.refreshPanelInventory. The tools of the Console are modules of their own, in tools/.
 */
(function () {
    'use strict';

    const Studio = window.Studio;
    const $ = Studio.$;
    const session = Studio.session;
    const Wire = window.G6Wire;
    const Core = window.G6Checks;
    const Runner = window.G6Runner;
    const Rec = window.G6RunRecord;
    const Row = window.G6StatusRow;
    const IO = window.StudioIo;
    const LD = window.StudioLoad;
    const PI = window.StudioPanelInventory;
    const PS = window.PatternSet;
    const SQ = window.StudioQwiic;
    const QD = window.QwiicDrivers;

    const errText = (e) => (e && e.message) || String(e);
    const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
    // A read the page makes on its own: not logged, and behind every command of the user.
    const QUIET = { silent: true, quiet: true, background: true };
    const ask = (cmd, o) => session.send(cmd, Object.assign({ silent: true, quiet: true }, o));
    const poll = (cmd) => session.send(cmd, QUIET);

    const EMPTY = {
        ready: false, // everything below was read on this connection
        why: '', // why it is not
        info: null,
        fw: null,
        g: null,
        rows: null,
        inv: null,
        invWhy: '',
        invAt: 0,
        mode: null,
        modeAt: 0,
        modeBad: false, // the last reading of it failed
        power: null,
        powerAt: 0,
        powerKey: '', // Rec.powerKey() of it
        load: null,
        loadAt: 0,
        link: null,
        linkBase: null,
        linkLast: null,
        linkAt: 0,
        linkFrom: 'connect',
        linkSaid: 0,
        uptimeS: null,
        roles: null,
        d34: null,
        aoMv: null,
        names: [], // the card's files, in the order of their numbers
        lookup: null, // Checks.patternLookup(names)
        listed: false,
        infos: new Map() // file number → the 0x88 record
    };
    const B = Object.assign({ gen: 0, range: null, allOn: false, userStops: 0 }, EMPTY, {
        infos: new Map()
    });
    const live = (gen) => gen === B.gen && !!session && session.connected;
    const geom = () => (B.fw ? Core.displayGeom(B.fw, B.rows) : null);

    // ───────────────────────── Console log ─────────────────────────

    const log = Core.createLog({ max: 3000 });
    const LEVELS = { err: 'error', error: 'error', warn: 'warn', tx: 'cmd', cmd: 'cmd' };
    const DOM_LINES = 800;
    let queued = [];
    let flushing = false;
    // The newest line stays in view until somebody scrolls up. Also for lines that come while
    // the tab is hidden, and when the height changes.
    let follow = true;
    const toEnd = () => {
        if (follow) $('cLog').scrollTop = $('cLog').scrollHeight;
    };
    $('cLog').addEventListener('scroll', () => {
        const box = $('cLog');
        if (box.clientHeight) follow = box.scrollTop + box.clientHeight >= box.scrollHeight - 30;
    });
    new ResizeObserver(toEnd).observe($('cLog'));
    // Lines are drawn in batches: one layout for many commands.
    function flush() {
        flushing = false;
        const box = $('cLog');
        const lines = queued.slice(-DOM_LINES);
        queued = [];
        if (!box || !lines.length) return;
        const first = box.querySelector('.l-empty');
        if (first) first.remove();
        const frag = document.createDocumentFragment();
        for (const line of lines) {
            const div = document.createElement('div');
            const t = document.createElement('span');
            t.className = 'l-time';
            const at = new Date(line.t);
            t.textContent =
                at.toTimeString().slice(0, 8) +
                '.' +
                String(at.getMilliseconds()).padStart(3, '0') +
                ' ';
            const m = document.createElement('span');
            m.className =
                'l-' + { error: 'err', warn: 'warn', cmd: 'tx', info: 'info' }[line.level];
            m.textContent = line.text;
            div.append(t, m);
            frag.append(div);
        }
        box.append(frag);
        while (box.childElementCount > DOM_LINES) box.firstElementChild.remove();
        toEnd();
    }
    function clog(text, cls) {
        queued.push(log.add(LEVELS[cls] || 'info', text));
        if (queued.length > 4 * DOM_LINES) queued = queued.slice(-DOM_LINES);
        if (flushing) return;
        flushing = true;
        setTimeout(flush, 50);
    }
    Studio.clog = clog;
    /** Saves bytes or a text as a file of this computer. */
    Studio.saveFile = function (data, name, type) {
        const a = document.createElement('a');
        a.href = URL.createObjectURL(
            new Blob([data], { type: type || 'application/octet-stream' })
        );
        a.download = name;
        a.click();
        setTimeout(() => URL.revokeObjectURL(a.href), 1000);
    };
    $('cLogCopy').addEventListener('click', async () => {
        try {
            await navigator.clipboard.writeText(log.text());
            clog('The log was copied.');
        } catch (e) {
            Studio.showBanner('Copy failed: ' + errText(e));
        }
    });
    $('cLogSave').addEventListener('click', () => {
        const at = new Date().toISOString().slice(0, 19).replace(/:/g, '-');
        Studio.saveFile(log.text(), 'g6-studio-log-' + at + '.txt', 'text/plain');
    });
    $('cLogClear').addEventListener('click', () => {
        log.clear();
        queued = [];
        $('cLog').textContent = '';
    });
    $('cLogHide').addEventListener('click', () => {
        const hidden = $('consoleView').classList.toggle('log-hidden');
        $('cLogHide').textContent = hidden ? 'Show ▴' : 'Hide ▾';
        $('cLogHide').setAttribute('aria-expanded', String(!hidden));
    });

    if (!session) return; // no Web Serial: the page stays usable for editing

    // A command of the user: logged with its bytes. A refusal is an error with the status
    // and the controller's own words.
    async function command(what, cmd, opts) {
        clog(what + '   [' + Core.commandHex(cmd, 14) + ']', 'tx');
        try {
            const resp = await session.send(cmd, Object.assign({ quiet: true }, opts));
            IO.checkReply(Wire, resp, what);
            return resp;
        } catch (e) {
            clog(errText(e), 'err');
            throw e;
        }
    }

    // The mode, read now. A read that fails leaves no old mode on the page.
    async function readMode() {
        const gen = B.gen;
        let rec = null;
        try {
            rec = Wire.decodeOperatingMode(await ask(Wire.encodeGetOperatingMode()));
        } catch (e) {
            if (live(gen)) modeLost();
            throw e;
        }
        takeMode(rec);
        return rec;
    }
    // For a command that is sent after something was read: → a check that throws when Stop
    // was pressed, or another controller connected, since.
    function sinceNow() {
        const stops = B.userStops;
        const gen = B.gen;
        return () => {
            if (B.userStops !== stops) throw new Error('Stop was pressed meanwhile.');
            if (!live(gen)) throw new Error('the connection ended meanwhile.');
        };
    }

    // ───────────────────────── status row ─────────────────────────

    const history = Row.createHistory();
    const row = Row.mount($('statusRow'));
    const powerShort = (p) => Row.powerText(p).text;
    function renderRow() {
        const on = session.connected;
        row.update(
            Row.items(
                {
                    connected: on,
                    now: Date.now(),
                    mode: B.mode,
                    modeAt: B.modeAt,
                    boardId: B.mode ? B.mode.boardId : 0,
                    boardNote: Studio.boardNote || '',
                    fw: B.fw,
                    info: B.info,
                    rows: B.rows,
                    inv: B.inv,
                    invWhy: B.invWhy,
                    invAt: B.invAt,
                    panelFirmware: panelFirmware(),
                    hasPower: !!(B.g && B.g.power),
                    power: B.power,
                    powerAt: B.powerAt,
                    load: B.load,
                    loadAt: B.loadAt,
                    loadDetail: B.load ? LD.describe(B.load) : '',
                    link: B.link,
                    linkBase: B.linkBase,
                    linkFrom: B.linkFrom,
                    linkAt: B.linkAt,
                    uptimeS: B.uptimeS
                },
                history
            )
        );
    }
    function panelFirmware() {
        const s = Studio.panels;
        if (!s || !s.firmware.length) return '';
        const c = Core.panelCount(B.inv);
        const read = s.firmware.reduce((n, f) => n + f.panels.length, 0);
        if (s.firmware.length === 1)
            return c && read >= c.present
                ? 'the same on every panel (' + s.firmware[0].hex + ')'
                : s.firmware[0].hex +
                      ' on ' +
                      Rec.plural(read, 'panel') +
                      '; not read on the others';
        return (
            s.firmware.length +
            ' different: ' +
            s.firmware.map((f) => f.hex + ' on panel ' + Core.rangesText(f.panels)).join('; ') +
            (c && read < c.present ? '; not read on ' + Rec.plural(c.present - read, 'panel') : '')
        );
    }

    // ───────────────────────── taking a reading ─────────────────────────

    // A reading that failed: the strip shows no mode until one comes in again.
    function modeLost() {
        if (!B.modeBad) {
            B.modeBad = true;
            Studio.updateRunGate();
        }
        renderStrip();
    }
    function takeMode(rec) {
        if (!rec) return modeLost();
        B.modeBad = false;
        // The first record of a connection gives the page its range, in the same step: a
        // display can be started as soon as the mode is known.
        if (B.range === null) B.range = Wire.isRange(rec.allOnRange) ? rec.allOnRange : 2;
        const was = B.mode;
        B.mode = rec;
        B.modeAt = Date.now();
        if (!rec.running) B.allOn = false;
        const text = Core.modeStatus(rec).text;
        if (history.change('mode', text)) clog('Mode: ' + text, rec.custom ? 'warn' : 'info');
        if (!was || was.mode !== rec.mode || was.running !== rec.running) Studio.updateRunGate();
        renderStrip();
    }
    function takePower(p) {
        B.power = p;
        if (!p) return history.add('power', null);
        B.powerAt = Date.now();
        history.add('power', p.currentFresh ? p.supplyMa / 1000 : null);
        const text = powerShort(p);
        const key = Rec.powerKey(p);
        const first = !B.powerKey;
        const same = B.powerKey === key;
        B.powerKey = key;
        if (!history.change('power', text) && (first || same)) return;
        const bad = Row.powerText(p).level === 'warn';
        clog('Power: ' + text, bad ? 'warn' : 'info');
        if (!run) return;
        const change = Object.assign({ t_iso: new Date().toISOString(), text }, Rec.powerRecord(p));
        run.powerChanges.push(change);
        Studio.rawLog('⚠ power changed during the run: ' + text, bad ? 'warn' : 'info');
        bridgeLog(Object.assign({ event: 'power_change' }, change));
    }
    // A count of the link that must stay 0 went up: said once for each rise. Counts that
    // went back move the base for good.
    function takeLink(now) {
        const t = Date.now();
        if (!now) {
            B.link = null;
            history.add('link', null);
            return;
        }
        const r = Core.linkRebase(B.linkBase, B.link || B.linkLast, now);
        B.linkBase = r.base;
        if (r.restarted) {
            B.linkFrom = 'restart';
            B.linkSaid = 0;
            clog('USB link: the controller’s counts went back. They are shown from there.', 'warn');
        } else if (B.linkLast && B.linkAt && t > B.linkAt) {
            history.add('link', (1000 * (now.run - B.linkLast.run)) / (t - B.linkAt));
        }
        B.link = B.linkLast = now;
        B.linkAt = t;
        const d = Core.linkSince(B.linkBase, now);
        if (d && d.faults > B.linkSaid)
            clog(
                'USB link: ' + Core.linkFaultsText(d) + ' ' + Core.linkFromText(B.linkFrom) + '.',
                'warn'
            );
        if (d) B.linkSaid = d.faults;
    }

    async function readOutputs(lane) {
        const get = lane || ask;
        B.roles = Wire.decodeDioRole(await get(Wire.encodeGetDioRole()));
        B.d34 = Wire.decodeDio34(await get(Wire.encodeGetDio34()));
        B.aoMv = Wire.decodeAoVoltage(await get(Wire.encodeGetAoVoltage()));
    }

    async function readInventory() {
        const r = await Core.readPanelList(async (first) =>
            Wire.decodePanelInventory(
                await ask(
                    first ? Wire.encodeGetPanelInventory(first) : Wire.encodeGetPanelInventory()
                )
            )
        );
        B.inv = r.inv;
        B.invWhy = r.why;
        if (r.inv) B.invAt = Date.now();
        Studio.panels = r.inv ? PI.summarize({ pages: [r.inv], entries: r.inv.entries }) : null;
        Studio.panelsStatus = r.inv ? (Core.panelsScanned(r.inv) ? 'ok' : 'not_scanned') : 'failed';
        $('pvPanels').textContent = Studio.panels ? PI.describe(Studio.panels) : 'not read';
        return Studio.panels;
    }
    // For the run log: the list as it is right before the run.
    Studio.refreshPanelInventory = async function (o) {
        if (!session.connected) return null;
        try {
            await readInventory();
        } catch (e) {
            B.inv = Studio.panels = null;
            B.invWhy = errText(e);
            Studio.panelsStatus = 'failed';
        }
        if (B.invWhy) clog('The panel list was not read: ' + B.invWhy + '.', 'warn');
        else if (!(o && o.quiet)) clog('Panels: ' + PI.describe(Studio.panels));
        renderRow();
        return Studio.panels;
    };

    // ───────────────────────── Connect: one reader ─────────────────────────

    async function initController(gen) {
        const stops = B.userStops;
        // A reconnect of the post-mortem owns the link until its probes are done.
        while (live(gen) && Studio._activePostmortem) await sleep(200);
        if (!live(gen)) return;
        Studio.controllerInitBusy = true;
        const step = async (what, fn) => {
            try {
                return await fn();
            } catch (e) {
                if (live(gen)) clog(what + ' was not read: ' + errText(e), 'warn');
                return null;
            }
        };
        try {
            history.start();
            const info = Wire.decodeControllerInfo(await ask(Wire.encodeGetControllerInfo()));
            const fw = Wire.decodeFirmwareVersion(await ask(Wire.encodeGetFirmwareVersion()));
            if (!live(gen)) return;
            if (!info || !fw) throw new Error('the controller did not say what it is');
            if (!Wire.hasFeature(info, Wire.FEATURE.FRAMED_LINK))
                throw new Error('its firmware is too old for this page');
            B.info = info;
            B.fw = fw;
            B.g = Core.gates(info);
            Studio.features = info.features || [];
            Studio.controllerId = info.mac || null;
            Studio.firmwareVersion = fw;
            Studio.firmware = fw.label;
            $('pvCtl').textContent = info.mac || '—';
            $('pvFw').textContent = Core.firmwareText(fw);
            await readMode();
            if (!live(gen)) return;
            const bad = Wire.modeProblem(B.mode);
            if (bad) clog('Mode: ' + bad + '.', 'warn');
            Studio.activeRows = B.rows = Wire.decodeActiveRows(
                await ask(Wire.encodeGetActiveRows())
            );
            clog(
                'Controller ' +
                    (info.mac || '') +
                    ': ' +
                    Core.boardText(fw, B.mode ? B.mode.boardId : 0, B.rows) +
                    ', firmware ' +
                    Core.firmwareText(fw)
            );
            const rowsBad = Core.rowsProblem(B.rows);
            if (rowsBad) clog(rowsBad, 'warn');
            if (B.g.power)
                await step('The power record', async () =>
                    takePower(Wire.decodePowerInput(await ask(Wire.encodeGetPowerInput())))
                );
            await step('The panel list', readInventory);
            if (B.invWhy) clog('The panel list was not read: ' + B.invWhy + '.', 'warn');
            else if (B.inv && !Core.panelsScanned(B.inv)) clog(Core.NOT_SCANNED_TEXT, 'warn');
            renderRow();
            // No rig was chosen: follow the hardware. Then its I/O, then what is in force.
            const g = geom();
            if (g && Studio.deriveRigFromController)
                Studio.deriveRigFromController(g.rows, g.cols, B.mode ? B.mode.boardId : 0);
            if (Studio.applyRigIo) await step('The rig’s I/O', () => rigIoAtConnect(gen, stops));
            await step('The outputs', () => readOutputs());
            await step('The link counters', async () =>
                takeLink(Wire.decodeLinkCounters(await ask(Wire.encodeGetLinkCounters())))
            );
            await step('The SD card record', async () => {
                const sd = (Studio.sdCard = Wire.decodeSdInfo(await ask(Wire.encodeGetSdInfo())));
                if (sd && !sd.mounted) clog('The controller found no SD card.', 'warn');
                if (sd && sd.sdDiag & 3)
                    clog(
                        'The controller’s SD test switches are on: every trial reads the card in a slow way. Restart the controller.',
                        'warn'
                    );
            });
            await step('The Analog In calibration', async () => {
                Studio.analogCal = Wire.decodeAnalogCal(await ask(Wire.encodeGetAnalogCal()));
            });
            if (!live(gen)) return;
            await sdRefresh();
            if (!live(gen)) return;
            if (Studio.initTelemetry) await step('The event store', () => Studio.initTelemetry());
            if (!live(gen)) return;
            B.ready = true;
            // Not awaited: a scan that takes its time never holds up the page.
            qwiicSetup().catch((e) => clog('Qwiic: ' + errText(e), 'err'));
            if (Studio.onConnected) await step('The course settings', () => Studio.onConnected());
        } catch (e) {
            if (live(gen)) {
                B.why = errText(e);
                clog('Reading the controller: ' + B.why, 'err');
                Studio.showBanner(
                    'The controller was not read: ' + B.why + '. Disconnect and connect again.'
                );
            }
        } finally {
            if (gen === B.gen) {
                Studio.controllerInitBusy = false;
                if (live(gen) && Studio.rigApply) Studio.rigApply.kick();
                Studio.refreshState();
                renderStrip();
                renderRow();
            }
        }
    }

    // The outputs of the rig are switched only for the connection, the rig and the wish they
    // were read for: a STOP pressed meanwhile sets Analog Out to 0 V, and that stays.
    async function rigIoAtConnect(gen, stops) {
        const rig = Studio.currentRig && Studio.currentRig.name;
        const r = await Studio.applyRigIo({
            stop: () =>
                !live(gen)
                    ? 'the connection ended'
                    : B.userStops !== stops
                      ? 'Stop was pressed'
                      : (Studio.currentRig && Studio.currentRig.name) !== rig
                        ? 'another rig was picked'
                        : ''
        });
        if (r && r.stopped && live(gen))
            clog(
                'Rig I/O of ' +
                    rig +
                    ': not completed (' +
                    r.stopped +
                    '). Disconnect and connect again to apply it.',
                'warn'
            );
    }

    function teardown() {
        Object.assign(B, EMPTY, { infos: new Map(), range: null, allOn: false });
        ld.sampler.reset();
        ld.schemaLogged = null;
        Studio.controllerInitBusy = false;
        for (const k of [
            'features',
            'controllerId',
            'firmware',
            'firmwareVersion',
            'activeRows',
            'panels',
            'sdCard',
            'analogCal',
            'boardNote'
        ])
            Studio[k] = null;
        Studio.panelsStatus = 'disconnected';
        for (const id of ['pvCtl', 'pvFw', 'pvPanels']) $(id).textContent = '—';
        if (Studio.rigApply) Studio.rigApply.reset(); // the next Connect applies the rig
        qwiicReset();
        say('');
    }

    let wasConnected = false;
    function onState() {
        const on = session.connected;
        if (on && !wasConnected) {
            wasConnected = true;
            B.gen++;
            initController(B.gen);
        } else if (!on && wasConnected) {
            wasConnected = false;
            B.gen++;
            teardown();
        }
        renderStrip();
        renderRow();
    }

    // ───────────────────────── the poll chain ─────────────────────────

    // Once a second the controller load, and behind it the slower reads. One chain, in the
    // background lane: it never goes ahead of a command. During a run it goes on, more slowly.
    const ld = {
        sampler: LD.createSampler(),
        run: LD.createRunRecorder(),
        schemaLogged: null // the bridge's log file that has the columns of the `cl` rows
    };
    let tickNo = 0;
    async function pollMode() {
        const gen = B.gen;
        try {
            takeMode(Wire.decodeOperatingMode(await poll(Wire.encodeGetOperatingMode())));
        } catch (e) {
            if (live(gen)) modeLost();
            throw e;
        }
    }
    async function slowReads() {
        const inRun = session.running;
        const n = tickNo++;
        const every = (idle, busy, at) => n % (inRun ? busy : idle) === at;
        if (every(2, 10, 1)) await pollMode();
        if (every(2, 5, 0))
            takeLink(Wire.decodeLinkCounters(await poll(Wire.encodeGetLinkCounters())));
        if (B.g && B.g.power && every(5, 10, 3))
            takePower(Wire.decodePowerInput(await poll(Wire.encodeGetPowerInput())));
    }
    const canPoll = () => {
        if (!session.connected || !B.ready) return { ok: false, reason: 'not connected' };
        if (Studio._activePostmortem) return { ok: false, reason: 'the post-mortem has the link' };
        if (session.outputInhibited) return { ok: false, reason: 'replay' };
        return { ok: true };
    };
    const poller = LD.createPoller({
        canPoll,
        read: async () => {
            const gen = B.gen;
            let h = null;
            let why = null;
            try {
                h = Wire.decodeHealth(await poll(Wire.encodeGetHealth()));
                if (!h || !h.load) throw new Error('the health record was not understood');
            } catch (e) {
                why = e;
            }
            try {
                if (live(gen)) await slowReads();
            } catch (e) {
                why = why || e;
            }
            if (!h) throw why;
            return h;
        },
        onHealth: (h) => {
            if (!session.connected) return;
            B.uptimeS = h.uptimeMs === undefined ? null : h.uptimeMs / 1000;
            const s = LD.sampleFromHealth(h);
            if (s) takeLoad(s);
        },
        onState: (state, why) => {
            if (state === 'error' && session.connected) clog('Status read failed: ' + why, 'warn');
        },
        timer: Runner.sleepTimer()
    });
    function takeLoad(s) {
        const now = Date.now();
        const a = ld.sampler.accept(s, now);
        B.load = s;
        if (!a.fresh) return;
        B.loadAt = now;
        history.add('load', s.busy / 10);
        const b = session.bridge;
        let stored = null; // null = no log is open
        if (b && b.connected && b.logging) {
            const file = (b.logFile || 'log') + '';
            if (ld.schemaLogged !== file) {
                ld.schemaLogged = file;
                b.log({
                    event: 'stream_schema',
                    streams: Object.assign({}, window.ArenaTelemetry.STREAM_SCHEMA, {
                        cl: LD.ROW_SCHEMA
                    })
                });
            }
            stored = b.logRows([LD.toRow(s, now)]) !== false;
        } else ld.schemaLogged = null;
        if (ld.run.active) ld.run.add(s, a.missed, now, stored);
    }
    // The row is drawn on its own clock, so a reading that stops coming gets old on it.
    setInterval(() => {
        renderRow();
        if (B.mode && !B.modeBad && Date.now() - B.modeAt > Row.MODE_OLD_MS) modeLost();
    }, 1000);

    Studio.load = {
        beginRun: () => ld.run.begin(B.load),
        markTrial(index, condition) {
            if (ld.run.active)
                ld.run.mark({ trial: index + 1, condition: condition || null, t: Date.now() });
        },
        idle: () => poller.idle(),
        async finishRun() {
            if (!ld.run.active) return null;
            const bounded = (p) => Promise.race([p, sleep(2500)]);
            try {
                await bounded(poller.idle());
                if (canPoll().ok) await bounded(poller.tick());
            } catch (_) {
                /* the summary is made from what was read */
            }
            const sum = ld.run.finish();
            if (!sum) return null;
            bridgeLog(Object.assign({ event: 'controller_load_summary' }, sum));
            Studio.rawLog(LD.formatSummary(sum), 'info');
            return sum;
        }
    };
    function bridgeLog(o) {
        const b = session.bridge;
        if (b && b.connected && b.logging) b.log(o);
    }

    // ───────────────────────── the strip of the Console tab ─────────────────────────

    // The tools of the Console draw themselves again when what they show can have changed.
    const watchers = [];
    let telling = false;
    function changed() {
        if (telling) return;
        telling = true;
        setTimeout(() => {
            telling = false;
            for (const fn of watchers)
                try {
                    fn();
                } catch (e) {
                    console.error(e); // the other tools still get it
                }
        }, 0);
    }
    let said = { text: '', level: '' };
    let sayTimer = null;
    function say(text, level, ms) {
        clearTimeout(sayTimer);
        said = { text: text || '', level: level || '' };
        if (text && ms) sayTimer = setTimeout(() => say(''), ms);
        renderStrip();
    }
    const modeButtons = Wire.MODES.map((m) => {
        const b = document.createElement('button');
        b.type = 'button';
        b.textContent = m.label;
        b.dataset.mode = m.key;
        b.title = Row.MODE_TEXT[m.key] + ' Frames: ' + m.refreshHz + ' per second.';
        b.addEventListener('click', () => guarded('Mode', () => setMode(m.value)));
        $('stripMode').append(b);
        return { b, m };
    });
    const rangeButtons = [];
    for (let r = 0; r <= Wire.RANGE_MAX; r++) {
        const b = document.createElement('button');
        b.type = 'button';
        b.setAttribute('role', 'radio');
        b.dataset.range = String(r);
        b.addEventListener('click', () => guarded('Range', () => setRange(r)));
        $('stripRange').append(b);
        rangeButtons.push(b);
    }
    // '' or why nothing may be displayed from here now.
    function blocked() {
        if (!session.connected) return 'Not connected.';
        if (session.running) return 'A run is active. Stop it first.';
        if (session.outputInhibited) return 'A replay is open. Stop it first.';
        if (!B.ready)
            return B.why ? 'The controller was not read.' : 'The controller is being read.';
        return holds.length ? holds[0].text : '';
    }
    // What has the controller for itself now: a run that is being prepared or closed, an
    // upload, the reading of the whole card. Nothing else is started meanwhile.
    const holds = [];
    function held() {
        return holds.length ? holds[0].text : '';
    }
    /** → { say(text), release() } */
    function hold(text) {
        const h = { text };
        const tell = () => {
            renderStrip();
            Studio.updateRunGate();
        };
        holds.push(h);
        tell();
        return {
            say(t) {
                h.text = t;
                tell();
            },
            release() {
                const at = holds.indexOf(h);
                if (at < 0) return;
                holds.splice(at, 1);
                tell();
            }
        };
    }
    let working = false;
    async function guarded(what, fn) {
        if (working) return;
        const why = blocked();
        if (why) return say(what + ': ' + why, 'warn', 8000);
        working = true;
        try {
            say('');
            await fn();
        } catch (e) {
            say(errText(e), 'warn', 15000);
        } finally {
            working = false;
            Studio.updateRunGate();
            renderStrip();
            renderRow();
        }
    }
    /** Selects a mode and checks the record that comes back. → the record; throws when it is not in force. */
    async function selectMode(value) {
        const label = Wire.modeLabel(value);
        const check = sinceNow();
        await readMode();
        check();
        // The controller changes its mode only with the display stopped. All off darkens the
        // display and leaves the outputs as they are.
        if (B.mode && B.mode.running)
            await command('All off (before the mode change)', Wire.encodeAllOff());
        check();
        const rec = Wire.decodeOperatingMode(
            await command('Mode: ' + label, Wire.encodeSetOperatingMode(value))
        );
        takeMode(rec);
        const bad = Wire.modeProblem(rec, value);
        if (bad) throw new Error('Mode ' + label + ' is not in force: ' + bad + '.');
        return rec;
    }
    async function setMode(value) {
        const rec = await selectMode(value);
        say(Core.modeStatus(rec).text + ' is in force.', '', 5000);
        Studio.updateRunGate();
    }
    // While the display is on, the new range is the one shown when the controller took it.
    async function setRange(r) {
        if (B.allOn) return allOn(r);
        B.range = r;
        renderStrip();
    }
    async function allOn(range) {
        // The mode decides what the command does, so it is read now.
        const check = sinceNow();
        const rec = await readMode();
        const bad = Wire.modeProblem(rec);
        if (bad) throw new Error('All on: ' + bad + '.');
        const r = range === undefined ? B.range : range; // the read above can be the first one
        check();
        try {
            await command('All on, range ' + r, Wire.encodeAllOn(r));
        } catch (e) {
            modeLost(); // it may be on: not known until the next reading
            throw e;
        }
        B.range = r;
        B.allOn = true;
        const twoP = Wire.modeByValue(B.mode.mode);
        say(
            [
                'All on at range ' + r + '.',
                twoP && twoP.key === '2p_imaging'
                    ? 'In 2P imaging the LEDs light only with the trigger.'
                    : '',
                Core.rangeLimitNote(B.mode, r)
            ]
                .filter(Boolean)
                .join(' ')
        );
    }
    // The controller confirmed that it shows nothing: known before the next reading.
    function dark() {
        B.allOn = false;
        if (B.mode && B.mode.running) B.mode = Object.assign({}, B.mode, { running: false });
    }
    // Why a replay may not open: it locks every output of the page, its Stop too.
    Studio.replayRefusal = () =>
        !session.connected
            ? session.starting
                ? 'The controller is starting.'
                : ''
            : held() ||
              (B.ready
                  ? ''
                  : B.why
                    ? 'The controller was not read. Disconnect it first.'
                    : 'The controller is being read.') ||
              (working ? 'A command is being sent.' : '') ||
              (Studio.rigApply && Studio.rigApply.busy
                  ? 'The rig is being applied to the controller.'
                  : '') ||
              (!B.mode || B.modeBad
                  ? 'It is not known whether the arena shows something. Press STOP, and wait for the mode in the status row.'
                  : B.allOn || B.mode.running
                    ? 'The arena shows something. Press STOP first.'
                    : '');
    async function allOff() {
        B.userStops++;
        await command('All off', Wire.encodeAllOff());
        dark();
        say('All off.', '', 4000);
    }
    /** STOP, from every button: the page says when the controller did not confirm it. */
    async function stop() {
        if (!session.connected) return;
        B.userStops++; // a run that is being prepared does not start
        // Nor does a rig that was picked switch its outputs on again behind this Stop.
        const rig = Studio.rigApply && Studio.rigApply.busy;
        if (rig) Studio.rigApply.reset('Stop was pressed');
        clog('STOP   [30]', 'tx');
        if (rig)
            clog(
                'The rig that was picked is not applied further. Disconnect and connect again to apply it.',
                'warn'
            );
        try {
            const r = await session.stop();
            if (!r || !r.ok)
                throw new Error(
                    r
                        ? 'the controller refused it (status ' +
                              r.status +
                              '): ' +
                              Wire.refusalText(r)
                        : 'no reply'
                );
            dark();
            say('Stopped.', '', 4000);
        } catch (e) {
            const text = 'STOP was not confirmed: ' + errText(e) + '. Check the arena.';
            clog(text, 'err');
            Studio.rawLog(text, 'err');
            Studio.showRunAlert(text);
            say(text, 'warn');
        }
        renderStrip();
    }
    $('stripAllOn').addEventListener('click', () => guarded('All on', () => allOn()));
    $('stripAllOff').addEventListener('click', () => guarded('All off', allOff));
    $('stripStop').addEventListener('click', () => Studio.doStop());

    function renderStrip() {
        const why = blocked();
        const bad = B.modeBad
            ? 'it was not read at the last try'
            : B.mode
              ? Wire.modeProblem(B.mode)
              : '';
        const mode = B.modeBad ? null : B.mode; // an old mode says nothing of the ranges
        const now = mode && !mode.custom && !bad ? mode.mode : null;
        for (const { b, m } of modeButtons) {
            const on = session.connected && now === m.value;
            b.classList.toggle('on', on);
            b.setAttribute('aria-pressed', String(on));
            b.disabled = !!why || working;
        }
        const r = B.range === null ? 2 : B.range;
        rangeButtons.forEach((b, i) => {
            const on = session.connected && B.range === i;
            b.textContent = i + (Core.rangeInexact(mode, i) ? '*' : '');
            b.title = 'Range ' + Core.rangeText(mode, i) + '. Used by All on.';
            b.setAttribute('aria-checked', String(on));
            b.classList.toggle('on', on);
            b.disabled = !!why || working;
        });
        $('stripRangeCap').textContent = session.connected
            ? r
                ? Core.rangeText(mode, r) + ' of full light'
                : 'full light'
            : '';
        const notice = said.text
            ? said
            : !session.connected
              ? { text: 'Not connected.', level: '' }
              : B.mode && B.mode.custom
                ? {
                      text: 'Custom settings are in force. Choose Standard or 2P imaging.',
                      level: 'warn'
                  }
                : bad
                  ? {
                        text: 'Mode: ' + bad + '.' + (B.modeBad ? '' : ' Choose the mode again.'),
                        level: 'warn'
                    }
                  : why
                    ? { text: why, level: '' }
                    : { text: Core.rangeLimitNote(mode, r), level: '' };
        const n = $('stripNotice');
        n.textContent = notice.text;
        n.title = notice.text;
        n.classList.toggle('warn', notice.level === 'warn');
        for (const id of ['stripAllOn', 'stripAllOff', 'btnAllOn', 'btnAllOff'])
            $(id).disabled = !!why || working;
        $('stripStop').disabled = !session.connected;
        changed();
    }

    // Nothing may be displayed while the card is written or read as a whole.
    async function quiesceDisplay() {
        const rec = await readMode();
        if (rec && !rec.running) return;
        await command('All off', Wire.encodeAllOff());
        dark();
    }
    Studio.quiesceDisplay = quiesceDisplay;

    // ───────────────────────── the card ─────────────────────────

    async function sdRefresh() {
        if (!session.connected) return;
        const gen = B.gen;
        const names = [];
        try {
            const count = Wire.decodeFileCount(await ask(Wire.encodeGetFileCount()));
            if (count === null)
                throw new Error('the controller did not say how many files there are');
            for (let i = 1; i <= count; i++) {
                let name = null;
                try {
                    name = Wire.decodePatternFilename(await ask(Wire.encodeGetPatternFilename(i)));
                } catch (e) {
                    if (!live(gen)) return;
                }
                names.push(name);
            }
        } catch (e) {
            if (!live(gen)) return;
            B.names = [];
            B.lookup = null;
            B.listed = false;
            B.infos = new Map();
            changed();
            clog('The SD card was not listed: ' + errText(e), 'err');
            if (Studio.onSdListing) Studio.onSdListing([]);
            return;
        }
        if (!live(gen)) return;
        B.names = names;
        B.lookup = Core.patternLookup(names);
        B.listed = true;
        B.infos = new Map();
        changed();
        const lost = names.filter((n) => !n).length;
        clog(
            'SD card: ' +
                Rec.plural(names.length, 'pattern') +
                (lost ? ', ' + lost + ' without a name' : ''),
            lost ? 'warn' : 'info'
        );
        if (Studio.onSdListing) Studio.onSdListing(names);
    }
    Studio.sdRefresh = sdRefresh;

    /** The 0x88 record of a file (frames, rows, columns, old file), read once per listing. */
    async function patternInfo(index, lane) {
        if (B.infos.has(index)) return B.infos.get(index);
        const gen = B.gen;
        const infos = B.infos;
        const info = Wire.decodePatternInfo(await (lane || ask)(Wire.encodeGetPatternInfo(index)));
        if (live(gen) && info) {
            infos.set(index, info);
            changed();
        }
        return info;
    }

    // Every pattern upload of the page. files = [{ name, bytes }]. A name keeps its number
    // in front: the order of the card is the order of the names.
    /** `conn`: session.connectionCount when the upload was asked for; another connection, no upload. */
    async function sdUploadFiles(files, from, conn) {
        const list = (files || []).filter((f) => f && f.name && f.bytes && f.bytes.length);
        const tag = from ? ' (' + from + ')' : '';
        if (!list.length) return { done: 0, failed: 0 };
        const why =
            blocked() ||
            (working ? 'A command is being sent.' : '') ||
            (conn !== undefined && conn !== session.connectionCount
                ? 'The controller was connected again since the files were chosen. Choose them again.'
                : '');
        if (why) {
            clog('Upload: ' + why, 'err');
            Studio.showBanner('Upload: ' + why);
            return { done: 0, failed: list.length };
        }
        const h = hold('Patterns are being uploaded.');
        try {
            return await uploadHeld(list, tag, session.connectionCount);
        } finally {
            h.release();
        }
    }
    const CARD_MAX = 256; // files that the controller lists (`pattern_max_count` of the firmware)
    const CARD_FULL = 'the controller lists at most ' + CARD_MAX + ' files. Delete some first';
    async function uploadHeld(list, tag, conn) {
        const done = [];
        clog('Upload: ' + Rec.plural(list.length, 'file') + tag);
        try {
            await quiesceDisplay();
        } catch (e) {
            const why = 'Upload: nothing was written, the display was not stopped: ' + errText(e);
            clog(why, 'err');
            say(why, 'warn');
            return { done: 0, failed: list.length };
        }
        const rig = Studio.rigArena ? Studio.rigArena() : null;
        const known = B.lookup;
        // From the first byte written, the listing is not the card any more.
        B.listed = false;
        for (let i = 0; i < list.length; i++) {
            const f = list[i];
            const at = i + 1 + ' of ' + list.length + ', ' + f.name;
            let full = !!known && known.count + done.length >= CARD_MAX;
            try {
                if (full) throw new Error(CARD_FULL);
                const chk = PS.checkSdFilename(f.name);
                if (chk && chk.level === 'error')
                    throw new Error('bad name: ' + chk.problems.join('; '));
                if (chk && chk.level === 'warn')
                    clog(f.name + ': ' + chk.problems.join('; '), 'warn');
                if (known && known.byName.has(Core.sdLogicalName(f.name)))
                    clog(
                        f.name +
                            ' is on the card already. This copy is stored beside it as X001_…: delete the old one to replace it.',
                        'warn'
                    );
                const play = PS.g6PlaybackWarning ? PS.g6PlaybackWarning(f.bytes, rig) : null;
                if (play) clog(f.name + ': ' + play, 'warn');
                await session.upload(Wire.UPLOAD_TARGET_STAGING, f.bytes, {
                    onProgress: (sent, size) =>
                        say('Uploading ' + at + ': ' + Math.round((100 * sent) / size) + ' %')
                });
                const named = await session.send(Wire.encodeSetPatternFilename(0, f.name), {
                    silent: true,
                    quiet: true
                });
                const index = Wire.decodeSetPatternFilenameResponse(named);
                if (index === null)
                    throw new Error(
                        'it was written, but not named: ' +
                            (Wire.refusalText(named) || 'no usable reply')
                    );
                // Number 0: the file has its name, and there was no room for it in the list.
                full = index === 0;
                if (full) throw new Error('it is on the card, but not in the list: ' + CARD_FULL);
                done.push(f);
                clog('Uploaded ' + at + ' (' + Math.round(f.bytes.length / 1024) + ' KB)');
            } catch (e) {
                clog('Upload of ' + at + ' failed: ' + errText(e), 'err');
            }
            if (full) break; // the rest has no room either
            if (!session.connected || session.connectionCount !== conn) break; // another card
        }
        const failed = list.length - done.length;
        say(
            'Uploaded ' + done.length + ' of ' + list.length + tag + '.',
            failed ? 'warn' : '',
            failed ? 0 : 6000
        );
        if (done.length && Studio.registerUploadedPreviews) Studio.registerUploadedPreviews(done);
        await sdRefresh();
        return { done: done.length, failed };
    }
    Studio.sdUploadFiles = sdUploadFiles;

    // ───────────────────────── a run ─────────────────────────

    let run = null; // the controller's part of the active run's record
    const benchRun = {
        get active() {
            return run;
        },
        /**
         * Before the plan of a run is made: everything it is judged by is read now, not
         * taken from the last poll. Throws when one of it was not read.
         */
        async prepare() {
            const rec = await readMode();
            if (!rec) throw new Error(Wire.modeProblem(rec));
            await readOutputs();
            if (!B.roles) throw new Error('the roles of the Digital IO ports were not read');
            const rows = Wire.decodeActiveRows(await ask(Wire.encodeGetActiveRows()));
            if (!rows) throw new Error('the controller did not say how many rows it drives');
            Studio.activeRows = B.rows = rows;
            if (!B.listed) await sdRefresh();
        },
        /**
         * Read the controller right before a run and make the record of its start.
         * The mode of the protocol is in force by then (selectMode); it is checked again.
         */
        async start(plan, rows) {
            const rec = await readMode();
            const bad = Wire.modeProblem(rec, plan.setsMode ? plan.mode.mode : undefined);
            if (bad) throw new Error(bad);
            if (rec.custom && plan.setsMode)
                throw new Error('the controller went into custom settings meanwhile');
            await readOutputs();
            if (B.g && B.g.power)
                takePower(Wire.decodePowerInput(await ask(Wire.encodeGetPowerInput())));
            const link = Wire.decodeLinkCounters(await ask(Wire.encodeGetLinkCounters()));
            takeLink(link);
            const met = Wire.decodeMetronome(await ask(Wire.encodeGetMetronome()));
            run = {
                refusals: Rec.createRefusals(),
                powerChanges: [],
                startRecord: Rec.startRecord(
                    {
                        plan,
                        opMode: B.mode,
                        boardId: B.mode ? B.mode.boardId : null,
                        board: Core.boardText(B.fw, B.mode ? B.mode.boardId : 0, B.rows),
                        firmware: Core.firmwareText(B.fw),
                        geom: geom(),
                        roles: B.roles,
                        dio34: B.d34,
                        aoMv: B.aoMv,
                        power: B.g && B.g.power ? B.power : null,
                        link,
                        metronome: met
                    },
                    rows.patterns
                )
            };
            return run;
        },
        /** A status event of the run. → the refusal it was, or null */
        note: (s) => (run ? run.refusals.note(s) : null),
        /** Refused frames of the closed loop, for the run's error count. */
        frames: () => (run ? run.refusals.frames : 0),
        /** The record of its end. The counters are read once more when the link is there. */
        async end(summary) {
            const r = run;
            if (!r) return null;
            const last = { mode: null, power: null, link: null, met: null };
            try {
                if (canPoll().ok) {
                    last.mode = await readMode();
                    if (B.g.power) {
                        last.power = Wire.decodePowerInput(await ask(Wire.encodeGetPowerInput()));
                        takePower(last.power); // a change that is seen now belongs to this run
                    }
                    last.link = Wire.decodeLinkCounters(await ask(Wire.encodeGetLinkCounters()));
                    last.met = Wire.decodeMetronome(await ask(Wire.encodeGetMetronome()));
                }
            } catch (e) {
                clog('The controller was not read after the run: ' + errText(e), 'warn');
            }
            run = null;
            return Rec.endRecord(r.startRecord, {
                summary,
                refusals: r.refusals.list,
                opMode: last.mode,
                power: last.power,
                powerChanges: r.powerChanges,
                link: last.link,
                metronome: last.met
            });
        }
    };

    // ───────────────────────── Qwiic: what the rig declares ─────────────────────────

    const qw = { bus: null, found: null, decl: null, chain: Promise.resolve() };
    const qwiicBus = () =>
        qw.bus ||
        (qw.bus = QD.createBus((c, o) => session.send(c, o), {
            Wire,
            sendOpts: { silent: true, quiet: true }
        }));
    Studio.qwiicBus = qwiicBus;
    function qwiicChip() {
        const st = Studio.qwiic;
        const el = $('qwiicChip');
        const show = !!(
            session.connected &&
            st &&
            (st.available || (st.declared && st.declared.length))
        );
        el.style.display = show ? '' : 'none';
        if (!show) return;
        const chip = SQ.chipState(st);
        el.textContent = chip.text;
        el.title = chip.title;
        el.className = 'chip qwiic-chip qw-' + chip.level;
    }
    function qwiicReset() {
        qw.found = qw.decl = qw.bus = null;
        Studio.qwiic = null;
        qwiicChip();
    }
    // Scan, compare with the rig file in both directions, configure what is declared and
    // there. One at a time: a rig applied right after Connect waits for the first.
    function qwiicSetup() {
        const next = qw.chain.then(qwiicSetupInner, qwiicSetupInner);
        qw.chain = next.catch(() => {});
        return next;
    }
    Studio.qwiicSetup = qwiicSetup;
    async function qwiicSetupInner() {
        const gen = B.gen;
        if (!live(gen)) return null;
        const decl = (Studio.fetchRigPeripherals && (await Studio.fetchRigPeripherals())) || {
            list: [],
            warnings: []
        };
        if (!live(gen)) return null;
        if (!B.g || !B.g.qwiic) {
            Studio.qwiic = {
                available: false,
                reason: 'this controller has no Qwiic jack',
                declared: decl.list
            };
            if (decl.list.length)
                clog(
                    'Qwiic: the rig file declares ' +
                        Rec.plural(decl.list.length, 'device') +
                        ', and this controller has no Qwiic jack.',
                    'warn'
                );
            qwiicChip();
            return Studio.qwiic;
        }
        if (session.running || session.outputInhibited) return null; // the scan holds the controller for 10 ms
        const found = await SQ.discover(qwiicBus());
        if (!live(gen)) return null;
        qw.found = found;
        qw.decl = decl;
        if (found.error) {
            Studio.qwiic = {
                available: true,
                declared: decl.list,
                discovery: found,
                check: null,
                at: found.at
            };
            clog('Qwiic: the scan failed: ' + found.error.message, 'err');
            qwiicChip();
            return Studio.qwiic;
        }
        const check = SQ.checkAgainstScan(decl.list, found);
        Studio.qwiic = {
            available: true,
            declared: decl.list,
            discovery: found,
            check,
            at: found.at
        };
        decl.warnings.forEach((w) => clog('Qwiic: rig file: ' + w, 'warn'));
        check.entries
            .filter((e) => e.status !== 'ok')
            .forEach((e) => clog('Qwiic: ' + e.detail, 'err'));
        check.undeclared
            .filter((u) => !u.mux)
            .forEach((u) =>
                clog('Qwiic: ' + u.label + ' is attached and not in the rig file.', 'warn')
            );
        if (check.entries.some((e) => e.status === 'ok')) {
            const res = await SQ.applySetup(qwiicBus(), check, { armBump: false });
            if (!live(gen)) return null;
            Studio.qwiic.applied = res.applied;
            Studio.qwiic.setupErrors = res.errors.length;
            const names = Object.keys(res.applied);
            if (names.length) clog('Qwiic: configured ' + names.join(', '));
            res.errors.forEach((er) =>
                clog('Qwiic: setup of ' + er.name + ' failed: ' + er.message, 'err')
            );
        }
        qwiicChip();
        return Studio.qwiic;
    }
    // Another rig file: compare the last scan with it. No new scan.
    Studio.qwiicRecheck = async function () {
        if (!qw.found || qw.found.error) return;
        const decl = Studio.fetchRigPeripherals ? await Studio.fetchRigPeripherals() : null;
        if (!decl || !qw.found) return;
        Studio.qwiic = Object.assign({}, Studio.qwiic, {
            declared: decl.list,
            check: SQ.checkAgainstScan(decl.list, qw.found)
        });
        qwiicChip();
    };
    // Before a Disconnect: servos go limp in place of holding their last position.
    Studio.qwiicReleaseServos = async function () {
        const applied = (Studio.qwiic && Studio.qwiic.applied) || {};
        if (!qw.found || qw.found.error || !session.connected) return;
        const names = new Set(Object.keys(applied));
        const check = Studio.qwiic && Studio.qwiic.check;
        const servos = ((check && check.entries) || [])
            .filter(
                (e) =>
                    e.item && e.item.kind === 'pca9685' && e.item.driver && names.has(e.decl.name)
            )
            .map((e) => e.item);
        if (!servos.length) return;
        const work = Promise.all(
            servos.map((it) =>
                QD.withDevice(qwiicBus(), it.dev, () => it.driver.allOff()).catch(() => {})
            )
        );
        await Promise.race([work, sleep(800)]);
    };

    // ───────────────────────── the rig bridge ─────────────────────────

    const BRIDGE_KEY = 'g6studio_bridge_url';
    const BRIDGE_DEFAULT = 'ws://localhost:8765';
    Studio.bridgeUrl = () => ($('rigBridgeUrl').value || '').trim() || BRIDGE_DEFAULT;
    /** Which record the connected bridge writes: 'mcap' (the rig gateway) or 'behavior_v2'. */
    Studio.recordType = function () {
        const b = session.bridge;
        if (!b || !b.connected) return null;
        const info = b.bridgeInfo;
        if (!info) return null; // not said yet, or a bridge that is too old to say
        return info.record === 'mcap' ? 'mcap' : 'behavior_v2';
    };
    Studio.RECORD_LABEL = { mcap: 'MCAP', behavior_v2: 'behavior log' };
    (function initBridge() {
        const bridge = session.bridge;
        if (!bridge) return;
        try {
            $('rigBridgeUrl').value = localStorage.getItem(BRIDGE_KEY) || '';
        } catch (_) {
            /* private window */
        }
        $('rigBridgeUrl').addEventListener('change', () => {
            try {
                localStorage.setItem(BRIDGE_KEY, $('rigBridgeUrl').value.trim());
            } catch (_) {
                /* private window */
            }
        });
        // The closed loop may move the display only while a run is active.
        bridge.setCanApply(() => session.running && session.connected);
        function sendConfig() {
            const cfg = { coupling: 1 };
            const dpf = Studio.rigDegPerFrame ? Studio.rigDegPerFrame() : null; // 360 / pixels around the arena
            if (Number.isFinite(dpf) && dpf > 0) cfg.deg_per_frame = dpf;
            bridge.setConfig(cfg);
        }
        function biasText() {
            const b = bridge.bias;
            if (!b || b.type === 'none') return '';
            const head =
                b.type === 'constant'
                    ? 'constant ' + b.amplitude + '°/s'
                    : b.type + ' ' + b.amplitude + '°/s @' + Math.abs(b.frequency) + ' Hz';
            const a = bridge.biasAngleDeg;
            return (
                'bias: ' +
                head +
                (a === null || a === undefined
                    ? ''
                    : ' · ' + (a > 0 ? '+' : '') + a.toFixed(1) + '°')
            );
        }
        function render() {
            const on = bridge.connected;
            const s = bridge.stats;
            $('rbDot').classList.toggle('on', on);
            $('rbConnBtn').textContent = on ? 'Disconnect' : 'Connect';
            $('rbStatus').textContent = on ? 'connected' : 'disconnected';
            const rec = Studio.recordType();
            $('rbRecord').textContent = !on
                ? ''
                : 'Record: ' + (rec ? Studio.RECORD_LABEL[rec] : 'not known');
            $('rbCount').textContent =
                on && s && s.recv
                    ? 'rx ' +
                      s.recv +
                      ' · applied ' +
                      s.applied +
                      (s.stale ? ' · stale ' + s.stale : '')
                    : '';
            $('rbClosedLoop').classList.toggle('active', on && bridge.apply);
            $('rbBias').textContent = on ? biasText() : '';
        }
        for (const ev of ['status', 'stats', 'apply', 'bias', 'loglevel']) bridge.on(ev, render);
        // A frame of the closed loop that the controller refused, or did not answer. Its answer
        // can come after the last Stop: it still belongs to the run (`beforeEnd` of runSteps).
        bridge.on('applyfailed', (e) => {
            if (!run) return;
            const entry = run.refusals.noteFrame(e && e.error);
            if (entry.count === 1) {
                const text =
                    entry.status === null
                        ? 'A frame of the closed loop had no reply: ' + entry.reason
                        : 'A frame of the closed loop was refused: ' + entry.controller_text;
                Studio.rawLog('✗ ' + text, 'err');
                bridgeLog(
                    Object.assign(
                        { event: entry.status === null ? 'frame_unanswered' : 'command_refused' },
                        entry
                    )
                );
            }
        });
        $('rbConnBtn').addEventListener('click', () => {
            if (bridge.connected) {
                if (session.running || held())
                    return Studio.showBanner(
                        'The bridge writes the record of the run. ' +
                            (session.running ? 'Stop the run first.' : held())
                    );
                return bridge.disconnect();
            }
            sendConfig();
            bridge.connect(Studio.bridgeUrl());
        });
        render();
    })();

    // ───────────────────────── start ─────────────────────────

    Studio.bench = {
        state: B,
        get ready() {
            return B.ready;
        },
        get why() {
            return B.why;
        },
        geom,
        history,
        command,
        selectMode,
        patternInfo: (i, background) => patternInfo(i, background ? poll : ask),
        readOutputs,
        allOn: () => guarded('All on', () => allOn()),
        allOff: () => guarded('All off', allOff),
        stop,
        guarded, // one command of the user at a time; its error goes to the strip
        say, // a notice in the strip
        onChange: (fn) => watchers.push(fn),
        blocked: () => blocked() || (working ? 'A command is being sent.' : ''),
        hold,
        get held() {
            return held();
        },
        run: benchRun,
        renderRow,
        log
    };
    session.on('log', (m) => {
        if (!session.running) clog(m);
    });
    session.on('error', (e) => clog(errText(e), 'err'));
    session.on('runstatus', () => renderStrip());
    session.on('state', onState);
    poller.start();
    onState();
})();
