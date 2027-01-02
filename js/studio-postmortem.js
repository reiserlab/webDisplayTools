/**
 * studio-postmortem.js — the controller-fault lifecycle for the Arena Studio
 * (firmware issue #50: the Mode-3 wedge). One place that knows what to do once
 * the session/runner have declared `controller_unresponsive`:
 *
 *   quiet period → confirmation probe → probe window → policy (halt | reset →
 *   reconnect → verify identity → post-reset probe)
 *
 * Every probe goes through `session.send` (so it is an ordinary `arena_command`
 * row in the run log, with a LONG timeout so the degraded round trip is measured
 * instead of cut off at 500 ms) AND is written as a typed `probe` event with the
 * decoded reply + raw hex, because the compact `["a", …]` rows carry no payload.
 *
 * Pure orchestration: no DOM. Injected `session`, `wire`, `now`, `sleep`, `log`
 * make it testable in Node. Classic dual-export (window global + CommonJS), no
 * bare ES `export` — loaded by the Studio's classic layer.
 */
(function (global) {
    'use strict';

    const DEFAULTS = {
        quietMs: 1000, // ≥ one 0x70 timeout window: let a late reply land, then flush rx
        confirmTimeoutMs: 2000,
        probeTimeoutMs: 5000,
        probeWindowMs: 60000, // sample the degraded controller for a minute
        probeEveryMs: 2000,
        resetTimeoutMs: 3000,
        resetSettleMs: 3000, // SYSRESETREQ → re-enumeration
        reconnectTimeoutMs: 15000,
        degradedDtMs: 50, // a reply slower than this counts as "degraded" in summaries
        // GET_HEALTH loop_max_1s above this = the CONTROLLER itself is slow. Slow replies with a
        // fast controller loop are host-side latency (USB/browser) and must not veto recovery —
        // lab day 2026-09-15: every post-reset probe answered status 0 in 36–80 ms on a slow
        // Windows host, identity verified, and the soak halted with self-reset-failed.
        controllerBusyUs: 50000
    };

    // The request never left the page: the session refused to send (ArenaSession.send), or
    // the link rejected it before any byte of it was written (ArenaLink: ARENA_NOT_SENT).
    const UNSENT_CODES = ['ARENA_STARTING_UP', 'ARENA_OUTPUT_INHIBITED', 'ARENA_NOT_SENT'];

    const hex = (u8) =>
        u8 && u8.length
            ? Array.from(u8)
                  .map((b) => b.toString(16).padStart(2, '0'))
                  .join('')
            : '';

    // The bytes of a request or a reply for the record. The G6 stack (js/g6/) hands over
    // objects: a command is {opcode, body}, a reply {status, opcode, payload}.
    const bytesOf = (m) => {
        if (!m || m.length !== undefined || m.opcode === undefined) return m;
        const head = m.status === undefined ? [m.opcode] : [m.status, m.opcode];
        return head.concat(Array.from(m.body || m.payload || []));
    };
    const opcodeOf = (m) => (m && m.opcode !== undefined ? m.opcode : m[1]);

    /**
     * The probe set. `sd:true` marks commands that touch the card (the
     * hypothesis ladder separates SD-touching from RAM-only replies).
     * `cap` gates a probe on a 0xC2 capability name.
     */
    function probeSet(W) {
        const list = [
            {
                name: 'controller_info',
                enc: () => W.encodeGetControllerInfo(),
                dec: W.decodeControllerInfo
            },
            { name: 'frames_sent', enc: () => W.encodeGetFramesSent(), dec: W.decodeFramesSent },
            {
                name: 'frame_position',
                enc: () => W.encodeGetFramePosition(),
                dec: W.decodeFramePosition
            },
            { name: 'health', enc: () => W.encodeGetHealth(), dec: W.decodeHealth, cap: 'health' },
            // Build identity — so a post-mortem (and the post-reset probe) records
            // WHICH firmware wedged. Same capability gate as health.
            {
                name: 'firmware_version',
                enc: () => W.encodeGetFirmwareVersion(),
                dec: W.decodeFirmwareVersion,
                cap: 'health'
            },
            {
                name: 'pattern_info_1',
                enc: () => W.encodeGetPatternInfo(1),
                dec: W.decodePatternInfo,
                sd: true,
                optional: true
            },
            // 0xE3 reads /firmware/panel.bin's footer: status 1 ("no image") is
            // the normal answer on a card without a panel image — we want its
            // LATENCY (SD.open + seek + read), not its payload.
            {
                name: 'firmware_info',
                enc: () => W.encodeGetFirmwareInfo(),
                dec: W.decodeFirmwareInfo,
                sd: true,
                optional: true
            }
        ];
        // The G6 stack has no frames_sent counter.
        return list.filter(
            (p) => p.name !== 'frames_sent' || typeof W.encodeGetFramesSent === 'function'
        );
    }

    /**
     * @param {object} deps
     * @param {object} deps.session   ArenaSession-like: send(bytes,{timeoutMs}), connected,
     *                                bridge (.logging/.log), flushRx(), reconnect(opts)
     * @param {object} deps.wire      ArenaWireG6
     * @param {function} [deps.log]   (msg, kind) → Console/rawLog line
     * @param {function} [deps.now]   monotonic ms clock (default performance.now / Date.now)
     * @param {function} [deps.sleep] (ms) → Promise (default setTimeout)
     * @param {string[]} [deps.capabilities]  what the controller can do, when its 0xC2 record
     *                                does not name it (the G6 stack)
     * @param {object} [deps.opts]    overrides for DEFAULTS
     */
    function createPostmortem(deps) {
        const session = deps.session;
        const W = deps.wire;
        const opts = Object.assign({}, DEFAULTS, deps.opts || {});
        const now =
            deps.now ||
            (typeof performance !== 'undefined' && performance.now
                ? () => performance.now()
                : () => Date.now());
        const sleep = deps.sleep || ((ms) => new Promise((r) => setTimeout(r, ms)));
        const say = deps.log || (() => {});
        let aborted = false;

        // One typed row into the bridge log (the durable record) + the Console.
        function record(ev) {
            const row = Object.assign({ event: 'probe' }, ev);
            try {
                if (
                    session.bridge &&
                    session.bridge.logging &&
                    typeof session.bridge.log === 'function'
                ) {
                    session.bridge.log(row);
                }
            } catch (_) {
                /* logging must never break the lifecycle */
            }
            return row;
        }

        async function sendProbe(p, phase, caps) {
            // No blind probes: a capability-gated opcode is sent only when the
            // capability was POSITIVELY read (unknown opcodes put an error glyph
            // on the arena). caps == null (0xC2 timed out) ⇒ skip, recorded.
            if (p.cap && (!caps || !caps.includes(p.cap))) {
                // Recorded, so the log shows what was deliberately NOT sent.
                return record({
                    name: p.name,
                    phase,
                    skipped: caps ? 'capability ' + p.cap + ' absent' : 'capabilities unknown'
                });
            }
            let bytes;
            try {
                bytes = p.enc();
            } catch (e) {
                return { name: p.name, skipped: 'encoder: ' + (e && e.message) };
            }
            const t0 = now();
            const out = {
                name: p.name,
                phase,
                cmd: opcodeOf(bytes),
                req: hex(bytesOf(bytes)),
                sd: !!p.sd
            };
            if (p.optional) out.optional = true; // status≠0 is an expected answer, not a failure
            try {
                const resp = await session.send(bytes, { timeoutMs: opts.probeTimeoutMs });
                out.dt = Math.round(now() - t0);
                out.resp = hex(bytesOf(resp));
                const d = W.decodeResponse(resp);
                out.status = d ? d.status : null;
                out.ok = !!(d && d.ok);
                try {
                    const decoded = p.dec ? p.dec(resp) : null;
                    if (decoded !== null && decoded !== undefined) out.decoded = decoded;
                } catch (_) {
                    /* undecodable payload — the raw hex is still recorded */
                }
            } catch (e) {
                out.dt = Math.round(now() - t0);
                out.status = null;
                out.ok = null;
                out.error = (e && e.message) || String(e);
            }
            record(out);
            return out;
        }

        function summarize(results) {
            const answered = results.filter(
                (r) => r.ok !== null && r.ok !== undefined && !r.skipped
            );
            const timeouts = results.filter((r) => r.error && /timeout/i.test(r.error)).length;
            const errors = results.filter(
                (r) => r.error && !/timeout/i.test(r.error) && !r.skipped
            ).length;
            const skipped = results.filter((r) => r.skipped).length;
            const failedRequired = answered.filter((r) => r.ok === false && !r.optional).length;
            const dts = answered.map((r) => r.dt).filter((v) => Number.isFinite(v));
            const max = dts.length ? Math.max.apply(null, dts) : null;
            const sdDts = answered.filter((r) => r.sd).map((r) => r.dt);
            const ramDts = answered.filter((r) => !r.sd).map((r) => r.dt);
            // The controller's own word on whether IT is slow: loop_max_1s from the health probe.
            // null when no decoded health (old firmware / probe skipped) → unknown.
            const health = results.find((r) => r.name === 'health' && r.decoded);
            const loopMax1sUs =
                health && Number.isFinite(health.decoded.loopMax1sUs)
                    ? health.decoded.loopMax1sUs
                    : null;
            const controllerSlow =
                loopMax1sUs === null ? null : loopMax1sUs > opts.controllerBusyUs;
            const med = (a) => {
                if (!a.length) return null;
                const s = a.slice().sort((x, y) => x - y);
                return s[Math.floor(s.length / 2)];
            };
            return {
                probes: results.length,
                answered: answered.length,
                timeouts,
                errors,
                skipped,
                failedRequired,
                maxDt: max,
                medianDtSd: med(sdDts),
                medianDtRam: med(ramDts),
                degraded: max !== null && max > opts.degradedDtMs,
                controllerLoopMax1sUs: loopMax1sUs,
                controllerSlow,
                unresponsive: answered.length === 0 && results.some((r) => !r.skipped)
            };
        }

        /** Stop an in-progress lifecycle at the next step boundary (operator STOP). */
        function abort() {
            aborted = true;
        }

        /**
         * Quiet period + rx flush: with no request id on the wire, a late reply
         * to an earlier 0x70 would otherwise be taken as the answer to the first
         * probe. Nothing is sent for `quietMs`, then buffered bytes are dropped.
         */
        async function quiet(ms) {
            await sleep(ms || opts.quietMs);
            const n = typeof session.flushRx === 'function' ? session.flushRx() : 0;
            record({ phase: 'quiet', quietMs: ms || opts.quietMs, flushedBytes: n });
            return n;
        }

        /** Confirmation: one 0xC2 with a generous timeout. Resolves {confirmed, result}. */
        async function confirm() {
            const t0 = now();
            const ask = W.encodeGetControllerInfo();
            const out = {
                name: 'controller_info',
                phase: 'confirm',
                cmd: 0xc2,
                req: hex(bytesOf(ask))
            };
            let confirmed = false;
            let caps = null;
            let mac = null;
            try {
                const resp = await session.send(ask, {
                    timeoutMs: opts.confirmTimeoutMs
                });
                out.dt = Math.round(now() - t0);
                out.resp = hex(bytesOf(resp));
                const d = W.decodeResponse(resp);
                out.status = d ? d.status : null;
                out.ok = !!(d && d.ok);
                const info = W.decodeControllerInfo(resp);
                if (info) {
                    out.decoded = info;
                    caps = info.capabilities || deps.capabilities || [];
                    mac = info.mac || null;
                }
                // A reply that took longer than the normal 0x70 timeout is still a
                // wedge (a healthy controller answers 0xC2 in ~2 ms); only a fast,
                // ok reply clears the suspicion.
                confirmed = !(out.ok && out.dt < opts.degradedDtMs);
            } catch (e) {
                out.dt = Math.round(now() - t0);
                out.status = null;
                out.ok = null;
                out.error = (e && e.message) || String(e);
                confirmed = true;
            }
            record(out);
            return { confirmed, result: out, caps, mac };
        }

        /** One pass over the probe set. */
        async function probeOnce(phase, caps) {
            const results = [];
            for (const p of probeSet(W)) {
                if (aborted) break;
                results.push(await sendProbe(p, phase || 'probe', caps));
            }
            return results;
        }

        /** Repeated passes for `windowMs` (default probeWindowMs), every probeEveryMs. */
        async function probeWindow(caps, windowMs) {
            const end = now() + (windowMs != null ? windowMs : opts.probeWindowMs);
            const all = [];
            let pass = 0;
            do {
                if (aborted) break;
                // A link drop mid-window = the controller rebooted (hardware watchdog):
                // stop probing a port that is gone; run() takes the self-reset path.
                if (!session.connected && typeof session.reconnect === 'function') {
                    record({ phase: 'window-link-dropped', passes: pass });
                    break;
                }
                const r = await probeOnce('window', caps);
                r.forEach((x) => (x.pass = pass));
                all.push.apply(all, r);
                pass++;
                if (now() >= end) break;
                await sleep(opts.probeEveryMs);
            } while (now() < end && !aborted);
            const summary = summarize(all);
            record({ phase: 'window-summary', passes: pass, summary });
            return { results: all, summary, passes: pass };
        }

        /**
         * The reset experiment: SYSTEM_RESET 0x01 (ack then SYSRESETREQ), settle,
         * reconnect from the granted ports, verify it is the SAME controller by
         * MAC, then the post-reset probe — whose `health.prevBreadcrumb` /
         * `resetCause` are the payload of the whole exercise.
         * @param {object} a {expectMac?: string}
         */
        async function resetAndReconnect(a) {
            a = a || {};
            const out = { phase: 'reset', steps: [], selfReset: !!a.skipReset };
            const t0 = now();
            if (a.skipReset) {
                // The controller rebooted on its own (hardware watchdog, fw fb11681):
                // the link dropped, nothing to send — go straight to reconnect and
                // the evidence-first sequence below.
                out.resetAck = null;
                record(Object.assign({ name: 'self_reset' }, out));
                say(
                    'link dropped after the fault — controller reset itself (watchdog?); reconnecting',
                    'warn'
                );
            } else {
                try {
                    const resp = await session.send(W.encodeSystemReset(), {
                        timeoutMs: opts.resetTimeoutMs
                    });
                    const d = W.decodeResponse(resp);
                    out.resetAck = !!(d && d.ok);
                    out.resetDt = Math.round(now() - t0);
                    // The controller answered with an error status: it refused the reset
                    // and is the controller it was. Whatever the probes below say, this
                    // is not a controller that recovered after a reset (isRecovered).
                    if (d && !d.ok) {
                        out.resetRefused = true;
                        out.resetStatus = d.status;
                    }
                } catch (e) {
                    out.resetAck = false;
                    out.resetDt = Math.round(now() - t0);
                    out.resetError = (e && e.message) || String(e);
                    // The session refused the request (starting up, replay holds the
                    // outputs) or the link never wrote it (not connected): no reset was
                    // sent. Not recovered either. A reset that WAS written and lost its
                    // acknowledgement (the controller reset before it answered) is sent.
                    if (e && UNSENT_CODES.indexOf(e.code) >= 0) out.resetUnsent = true;
                }
                record(Object.assign({ name: 'system_reset' }, out));
                say(
                    out.resetRefused
                        ? 'SYSTEM_RESET refused by the controller (status ' +
                              out.resetStatus +
                              ') — it was NOT reset'
                        : out.resetUnsent
                          ? 'SYSTEM_RESET not sent (' +
                            out.resetError +
                            ') — the controller was NOT reset'
                          : 'SYSTEM_RESET sent (' +
                            (out.resetAck ? 'acked' : 'no ack') +
                            ') — waiting for re-enumeration',
                    out.resetRefused || out.resetUnsent ? 'err' : 'warn'
                );
                await sleep(opts.resetSettleMs);
            }
            const t1 = now();
            const bootBefore = session.bootGateResult || null;
            try {
                // The session's boot gate checks the unit before the session is connected
                // (`expectMac`): another controller is never initialized or written to.
                await session.reconnect({
                    timeoutMs: opts.reconnectTimeoutMs,
                    expectMac: a.expectMac || undefined
                });
                out.reconnected = true;
                out.reconnectDt = Math.round(now() - t1);
            } catch (e) {
                out.reconnected = false;
                out.reconnectDt = Math.round(now() - t1);
                out.reconnectError = (e && e.message) || String(e);
                // The session's boot gate: ARENA_NO_REPLY (the controller never answered
                // after the reset), ARENA_NOT_READY (it answered, but did not report ready
                // within the gate's limit: the port is closed again),
                // ARENA_WRONG_CONTROLLER (another unit answered: the port is closed again),
                // ARENA_CONNECT_CANCELLED (the operator disconnected).
                if (e && e.code) out.reconnectCode = e.code;
                if (e && e.code === 'ARENA_WRONG_CONTROLLER') {
                    out.identityOk = false;
                    out.identityError = out.reconnectError;
                    say('⚠ ' + out.identityError, 'err');
                }
                record(Object.assign({ name: 'reconnect' }, out));
                return out;
            }
            // reconnect() resolved: with the session's boot gate on, that is only when
            // the controller has started up (up to 120 s; it rejects, above, when the
            // controller never answered or never reported ready). So the probe times
            // below are the controller's own. A gate that had to wait goes into the record.
            const boot = session.bootGateResult || null;
            if (boot && boot.waited) {
                out.bootWait = { outcome: boot.outcome, ms: boot.elapsedMs };
            }
            // The gate of THIS reconnect found a display running. A controller that has
            // reset runs none: it did not reset, so this is no recovery (isRecovered). The
            // probes below still run, for the record.
            if (boot && boot !== bootBefore && boot.outcome === 'display_active') {
                out.displayActive = true;
                say('⚠ a display is still running: the controller did not reset', 'err');
            }
            // Identity check — VID/PID names a product, the MAC names the unit.
            const c = await confirm();
            out.mac = c.mac;
            // Identity must be POSITIVE: a decoded 0xC2 reply, and — when the unit's
            // MAC is known — the same MAC. A missing reply or a MAC-less reply is
            // NOT "ok" (review finding: it used to pass).
            // (confirm()'s `confirmed` means "wedge confirmed" — here we need the
            // opposite: a decoded, ok controller_info reply.)
            const answered = !!(c.result && c.result.ok && c.result.decoded);
            if (!answered) {
                out.identityOk = false;
                out.identityError = 'no controller_info reply after reset';
            } else if (a.expectMac && c.mac !== a.expectMac) {
                out.identityOk = false;
                out.identityError =
                    'reconnected to ' + (c.mac || '(no MAC)') + ', expected ' + a.expectMac;
            } else {
                out.identityOk = true;
            }
            if (!out.identityOk) say('⚠ ' + out.identityError, 'err');
            // EVIDENCE FIRST (review finding): read the breadcrumb + drain the ring
            // BEFORE any SD-touching probe re-enters the suspected failure path.
            out.health = await sendProbe(
                {
                    name: 'health',
                    enc: () => W.encodeGetHealth(),
                    dec: W.decodeHealth,
                    cap: 'health'
                },
                'post-reset-first',
                c.caps
            );
            if (typeof deps.afterReconnect === 'function') {
                try {
                    out.telemetry = await deps.afterReconnect(out);
                    record({
                        phase: 'telemetry-dump',
                        name: 'ring',
                        summary: out.telemetry || null
                    });
                } catch (e) {
                    out.telemetryError = (e && e.message) || String(e);
                }
            }
            out.post = await probeOnce('post-reset', c.caps);
            out.postSummary = summarize(out.post);
            const h = out.post.find((r) => r.name === 'health' && r.decoded);
            if (h) {
                out.prevBreadcrumb = h.decoded.prevBreadcrumbOp;
                out.resetCause = h.decoded.resetCause;
            }
            // The health replies of THIS reconnect. The gate asks whether a display runs
            // only while a fingerprint sweep is under way: with the scan and the sweep
            // done it answers 'ready' (and 'not_needed' without the boot feature) and
            // never asks. So both readings are looked at here: a controller that has
            // reset runs no display, and nothing above starts one. Either reading vetoes
            // recovery (isRecovered), and which one said so goes into the record. (The
            // firmware's flag is "not all off": an error glyph counts as a display too.)
            const activeIn = [];
            if (out.health && out.health.decoded && out.health.decoded.displayActive)
                activeIn.push('post-reset-first');
            if (h && h.decoded.displayActive) activeIn.push('post-reset');
            if (activeIn.length) {
                out.displayActiveHealth = activeIn;
                if (!out.displayActive) {
                    out.displayActive = true;
                    say('⚠ a display is still running: the controller did not reset', 'err');
                }
            }
            record(Object.assign({ name: 'reconnect' }, out));
            return out;
        }

        /**
         * "Recovered" = the reset was carried out (the controller did not refuse it and the
         * request was sent), reconnected to the SAME controller (with the
         * session's boot gate on, reconnect() resolves only for a controller that has
         * started up; one that never reported ready is a failed reconnect), no display was
         * still running at that reconnect (a controller that has reset runs none),
         * every required probe answered ok, no timeouts / errors, and the controller is not
         * slow BY ITS OWN ACCOUNT. Slow replies (summary.degraded) veto recovery only when the
         * health probe says the controller loop is slow too, or when there is no health
         * reading to tell host latency from a wedge.
         */
        function isRecovered(reset) {
            const ps = reset && reset.postSummary;
            if (!ps) return false;
            const hostSideOnly = ps.degraded && ps.controllerSlow === false;
            return !!(
                !reset.resetRefused &&
                !reset.resetUnsent &&
                !reset.displayActive &&
                reset.reconnected &&
                reset.identityOk &&
                (!ps.degraded || hostSideOnly) &&
                ps.answered > 0 &&
                ps.timeouts === 0 &&
                ps.failedRequired === 0 &&
                ps.errors === 0
            );
        }

        function slowNote(reset) {
            const ps = reset && reset.postSummary;
            if (!ps || !ps.degraded) return '';
            return (
                ' — replies slow (max ' +
                ps.maxDt +
                ' ms) but the controller loop is fast (loop max ' +
                ps.controllerLoopMax1sUs +
                ' µs): host-side latency'
            );
        }

        /**
         * The whole lifecycle after a declared fault.
         * @param {object} a {policy: 'halt'|'reset-continue', expectMac?, windowMs?, faultDetail?}
         * @returns {Promise<object>} {confirmed, window, reset?, outcome}
         */
        async function selfResetPath(a, policy, c) {
            const reset = await resetAndReconnect({
                expectMac: a.expectMac || (c && c.mac) || null,
                skipReset: true
            });
            const ps = reset.postSummary;
            const recovered = isRecovered(reset);
            const outcome = recovered ? 'self-reset' : 'self-reset-failed';
            record({
                phase: 'end',
                outcome,
                policy,
                selfReset: true,
                hostSlow: !!(recovered && ps && ps.degraded)
            });
            say(
                recovered
                    ? 'controller came back after resetting itself (prev breadcrumb: ' +
                          (reset.prevBreadcrumb || '?') +
                          ')' +
                          slowNote(reset)
                    : reset.displayActive
                      ? 'a display is still running: the controller did not reset — halting'
                      : 'controller reset itself but did NOT come back healthy — halting',
                recovered ? 'warn' : 'err'
            );
            return { confirmed: true, selfReset: true, reset, outcome, recovered };
        }

        async function run(a) {
            a = a || {};
            aborted = false;
            const policy = a.policy === 'reset-continue' ? 'reset-continue' : 'halt';
            record({ phase: 'begin', policy, fault: a.faultDetail || null });
            await quiet();
            // Hardware-watchdog world (fw fb11681): a hung controller resets itself
            // ~2 s after the hang and re-enumerates, so the link drops right about
            // now. That is a self-reset, not a wedge to probe: reconnect, verify
            // identity, read the evidence (health breadcrumb → ring → crash report),
            // then the ordinary post-reset probes — regardless of policy.
            if (!session.connected && typeof session.reconnect === 'function') {
                return await selfResetPath(a, policy, null);
            }
            const c = await confirm();
            if (!session.connected && typeof session.reconnect === 'function') {
                return await selfResetPath(a, policy, c);
            }
            if (!c.confirmed) {
                record({ phase: 'end', outcome: 'transient', policy });
                say(
                    'controller answered the confirmation probe normally — transient stall, not a wedge',
                    'warn'
                );
                return { confirmed: false, outcome: 'transient' };
            }
            say(
                'controller fault CONFIRMED — probing for ' +
                    Math.round((a.windowMs != null ? a.windowMs : opts.probeWindowMs) / 1000) +
                    ' s',
                'err'
            );
            const win = await probeWindow(c.caps, a.windowMs);
            if (aborted) {
                record({ phase: 'end', outcome: 'operator-stop', policy });
                return { confirmed: true, window: win, outcome: 'operator-stop' };
            }
            if (!session.connected && typeof session.reconnect === 'function') {
                const r = await selfResetPath(a, policy, c);
                r.window = win;
                return r;
            }
            if (policy === 'halt') {
                record({ phase: 'end', outcome: 'halted', policy });
                say(
                    'post-mortem complete — controller left as-is for inspection (halt policy)',
                    'err'
                );
                return { confirmed: true, window: win, outcome: 'halted' };
            }
            const reset = await resetAndReconnect({ expectMac: a.expectMac || c.mac });
            // "Recovered": see isRecovered(). Optional SD-image refusals (0xE3 status 1 on a
            // card without a panel image) do not disqualify.
            const ps = reset.postSummary;
            const recovered = isRecovered(reset);
            record({
                phase: 'end',
                outcome: recovered ? 'recovered' : 'reset-failed',
                policy,
                hostSlow: !!(recovered && ps && ps.degraded)
            });
            say(
                recovered
                    ? 'controller recovered after SYSTEM_RESET (prev breadcrumb: ' +
                          (reset.prevBreadcrumb || '?') +
                          ')' +
                          slowNote(reset)
                    : reset.resetRefused || reset.resetUnsent
                      ? 'the controller was NOT reset (SYSTEM_RESET ' +
                        (reset.resetRefused ? 'refused' : 'not sent') +
                        ') — halting'
                      : reset.displayActive
                        ? 'a display is still running: the controller did not reset — halting'
                        : 'controller did NOT recover after SYSTEM_RESET — halting',
                recovered ? 'warn' : 'err'
            );
            return {
                confirmed: true,
                window: win,
                reset,
                outcome: recovered ? 'recovered' : 'reset-failed'
            };
        }

        return {
            run,
            quiet,
            confirm,
            probeOnce,
            probeWindow,
            resetAndReconnect,
            summarize,
            abort,
            opts
        };
    }

    const StudioPostmortem = { createPostmortem, DEFAULTS, probeSet };

    if (typeof module !== 'undefined' && module.exports) {
        module.exports = StudioPostmortem;
    }
    if (typeof global !== 'undefined') {
        global.StudioPostmortem = StudioPostmortem;
    }
})(typeof window !== 'undefined' ? window : this);
