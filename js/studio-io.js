/**
 * studio-io.js — pure helpers for the Console's I/O tool (Analog Out, Digital IO 1/2).
 *
 * The tool shows two things per connector and keeps them apart:
 *   · the REQUEST: the role selector (the rig's role, or a session override), and
 *   · the CONFIRMED state: what the controller answered (role, level), shown as "now: …".
 * A write counts only when the controller's reply says ok (checkReply): a reply that
 * arrives is not an acceptance.
 *
 * Classic dual-export (window.StudioIo + CommonJS), no bare ES `export`.
 */
(function (root) {
    'use strict';

    /**
     * Throw unless the controller accepted the request. `what` names it for the message.
     * The firmware puts a readable reason in the payload of an error reply.
     */
    function checkReply(Wire, resp, what) {
        const d = resp ? Wire.decodeResponse(resp) : null;
        if (d && d.ok) return d;
        let reason = 'no reply';
        if (d) {
            let text = '';
            try {
                text = new TextDecoder()
                    .decode(d.payload || new Uint8Array(0))
                    .replace(/\0+$/, '')
                    .trim();
            } catch (_) {
                text = '';
            }
            reason = 'status ' + d.status + (text ? ' «' + text + '»' : '');
        }
        throw new Error((what ? what + ': ' : '') + 'the controller refused (' + reason + ')');
    }

    /**
     * The confirmed state of Digital IO 1/2 from whichever read the firmware has.
     *   roles  = Wire.decodeDioRole() result (io_ext firmware), or null
     *   levels = [level1, level2] from GET_DIGITAL_OUT (older firmware), or null
     * → [{port, role|null, level|null}] for ports 1 and 2, or null when neither is known.
     */
    function dioState(roles, levels) {
        if (roles && roles.length >= 2) {
            return roles.slice(0, 2).map((p) => ({
                port: p.port,
                role: p.role,
                level: p.level ? 1 : 0
            }));
        }
        if (levels && levels.length >= 2) {
            return [1, 2].map((port, i) => ({ port, role: null, level: levels[i] ? 1 : 0 }));
        }
        return null;
    }

    /**
     * "now: out_programmable · HIGH" | "now: HIGH" | "" (not read). A stale reading (something
     * else may have changed the output since) is shown as "was: …", never as "now".
     */
    function nowText(st, stale) {
        if (!st) return '';
        const parts = [];
        if (st.role) parts.push(st.role);
        if (st.level != null) parts.push(st.level ? 'HIGH' : 'LOW');
        return parts.length ? (stale ? 'was: ' : 'now: ') + parts.join(' · ') : '';
    }

    /**
     * True when the controller's role is not the one the selector asks for. A selector on
     * "keep" (leave as is) asks for nothing, so it never disagrees; "off" is a real role.
     */
    function roleDiffers(requested, st) {
        if (!st || !st.role || !requested || requested === 'keep') return false;
        return st.role !== requested;
    }

    /**
     * LOW / HIGH act only on an output: the controller must report the role out_programmable.
     * A reading without a role may be driven only on firmware KNOWN to have no roles (`legacy`
     * true: the capabilities were read and lack io_ext; there SET_DIGITAL_OUT makes the pin an
     * output itself). Capabilities not read yet are not "legacy". No reading, no drive.
     */
    function canDrive(st, legacy) {
        if (!st) return false;
        if (st.role) return st.role === 'out_programmable';
        return legacy === true;
    }

    /** Why LOW / HIGH are refused, in the user's words. */
    function driveBlockedText(st) {
        if (!st) return 'the controller did not report this connector.';
        if (!st.role)
            return 'the controller has not been identified yet, so its role is not known.';
        return 'the controller reports the role ' + st.role + ' for this connector.';
    }

    /** Which level button to light: only an output has a level the tool set. null = neither. */
    function litLevel(st) {
        if (!st || st.level == null) return null;
        if (st.role && st.role !== 'out_programmable') return null;
        return st.level ? 1 : 0;
    }

    /**
     * The read side of the tool: asks the controller what Digital IO 1/2 and Analog Out are
     * doing and publishes a snapshot {state, aoMv, staleDio, staleAo, at}.
     *
     * Rules (each one is tested):
     *   · a result is published only when the link is the same one, still connected, and no run
     *     is active: checked before EACH query and again before publishing;
     *   · one read at a time; a request that arrives during a read runs one more read after it
     *     (so the last click always gets a fresh answer, and readbacks never pile up);
     *   · Digital IO and Analog Out are separate: one that does not answer does not hold back
     *     or erase the other;
     *   · markStale() is for every other writer (a run, the LED controls, a sweep): a stale
     *     value is kept for display as "was: …" and is never called "now".
     *
     * deps: { session, Wire, hasExt: () => bool, onChange: (snapshot) => void, now: () => ms }
     */
    function createReader(deps) {
        const session = deps.session;
        const Wire = deps.Wire;
        const now = deps.now || (() => Date.now());
        let gen = 0;
        let inflight = null;
        let again = false;
        const snap = { state: null, aoMv: null, staleDio: false, staleAo: false, at: null };
        const publish = () => {
            if (deps.onChange) deps.onChange(snap);
        };
        const usable = (g) => g === gen && !!session.connected && !session.running;
        const q = async (bytes) => {
            try {
                return await session.send(bytes, { timeoutMs: 2000 });
            } catch (_) {
                return null;
            }
        };
        // The Digital IO half: → the fresh state array, null (no answer), or undefined (the link
        // changed or a run started: nothing was published).
        async function dioPart(g) {
            let roles = null;
            let levels = null;
            if (deps.hasExt && deps.hasExt()) {
                roles = Wire.decodeDioRole(await q(Wire.encodeGetDioRole()));
            } else {
                const r = await q(Wire.encodeGetDigitalOut());
                const d = r ? Wire.decodeResponse(r) : null;
                if (d && d.ok && d.payload.length >= 2) levels = [d.payload[0], d.payload[1]];
            }
            if (!usable(g)) return undefined;
            const st = dioState(roles, levels);
            if (st) {
                snap.state = st;
                snap.staleDio = false;
            } else if (snap.state) {
                snap.staleDio = true; // no answer: the old value is no longer "now"
            }
            snap.at = now();
            publish();
            return st;
        }
        /**
         * Digital IO only, for a caller that must know the role before it writes (LOW / HIGH).
         * It does not wait for Analog Out or for a queued refresh. → [{port, role, level} ×2],
         * or null when there is no fresh answer.
         */
        async function readDio() {
            const g = gen;
            if (!usable(g)) return null;
            return (await dioPart(g)) || null;
        }
        async function once() {
            const g = gen;
            if (!usable(g)) return null;
            const st = await dioPart(g);
            if (st === undefined) return null;
            const mv = Wire.decodeAoVoltage(await q(Wire.encodeGetAoVoltage()));
            if (!usable(g)) return null;
            if (mv != null) {
                snap.aoMv = mv;
                snap.staleAo = false;
            } else if (snap.aoMv != null) {
                snap.staleAo = true;
            }
            snap.at = now();
            publish();
            return { dio: !!st, ao: mv != null };
        }
        function read() {
            if (inflight) {
                again = true;
                return inflight;
            }
            inflight = (async () => {
                let r;
                do {
                    again = false;
                    r = await once();
                } while (again);
                return r;
            })().finally(() => {
                inflight = null;
            });
            return inflight;
        }
        /** which: 'dio' | 'ao' | undefined (both). */
        function markStale(which) {
            let changed = false;
            if (which !== 'ao' && snap.state && !snap.staleDio) changed = snap.staleDio = true;
            if (which !== 'dio' && snap.aoMv != null && !snap.staleAo)
                changed = snap.staleAo = true;
            if (changed) publish();
        }
        /** The link is gone: nothing read from it describes the next controller. */
        function reset() {
            gen++;
            snap.state = null;
            snap.aoMv = null;
            snap.staleDio = snap.staleAo = false;
            snap.at = null;
            publish();
        }
        return { read, readDio, markStale, reset, snapshot: () => snap };
    }

    /**
     * Why the session rig cannot be changed by hand now, or null. The change is applied to the
     * connected controller at once (createRigApply), so it is refused while something else owns
     * the controller or holds an output. Not connected: nothing to apply, Connect does it.
     *   s = {connected, running, soak, postmortem, batch, calOpen, sweeping, replay}
     */
    function rigChangeBlocked(s) {
        if (!s || !s.connected) return null;
        if (s.running) return 'a run owns the controller';
        if (s.soak) return 'a soak test is running';
        if (s.postmortem) return 'a controller check is in progress';
        if (s.batch) return 'panel programming is in progress';
        if (s.calOpen) return 'an Analog In calibration is open';
        if (s.sweeping) return 'an Analog Out loopback sweep is running';
        if (s.replay) return 'a run-log replay is open';
        return null;
    }

    /**
     * Applies a changed session rig to the connected controller: one at a time, the latest
     * request wins (a rig picked while another is being applied replaces any rig still waiting).
     *   io.connected() → bool
     *   io.waiting()   → true while the connect-time setup still runs; it calls kick() at its end
     *   io.blocked()   → reason | null, asked again right before each apply
     *   io.current()   → the session rig's name now (a request for another rig is out of date)
     *   io.apply(name, token) → Promise; the rig-dependent part of the connect-time setup. It
     *                    stops at its next step when token.cancelled is set
     *   io.timeoutMs   → time limit for one apply (20 s). Past it the token is cancelled, so the
     *                    apply stops before its next write; the queue stays busy until it returns
     * request(name) / kick() → 'idle' | 'queued' | 'waiting' | 'done'
     */
    function createRigApply(io) {
        let busy = false;
        let pending = null;
        let active = null;
        const limitMs = io.timeoutMs > 0 ? io.timeoutMs : 20000;
        async function drain() {
            if (busy) return 'queued';
            if (pending == null) return 'idle';
            if (!io.connected()) {
                pending = null; // Connect applies the rig that is current then
                return 'idle';
            }
            if (io.waiting && io.waiting()) return 'waiting';
            busy = true;
            try {
                while (pending != null) {
                    const name = pending;
                    pending = null;
                    if (!io.connected()) break;
                    if (io.current && io.current() !== name) continue;
                    const why = io.blocked ? io.blocked() : null;
                    if (why) {
                        if (io.skipped) io.skipped(name, why);
                        continue;
                    }
                    // A token the apply reads before EVERY write. The time limit and reset() only
                    // set it: the queue (and with it the refusal of runs) stays held until the
                    // apply has really returned, so no write of it can land under a later owner.
                    const token = { cancelled: false, reason: '' };
                    active = token;
                    const timer = setTimeout(() => {
                        if (token.cancelled) return;
                        token.cancelled = true;
                        token.reason = 'it took longer than ' + Math.round(limitMs / 1000) + ' s';
                    }, limitMs);
                    try {
                        await io.apply(name, token);
                        if (token.cancelled && io.skipped) io.skipped(name, token.reason);
                    } catch (e) {
                        if (io.skipped) io.skipped(name, (e && e.message) || String(e));
                    } finally {
                        clearTimeout(timer);
                        if (active === token) active = null;
                    }
                }
            } finally {
                busy = false;
            }
            return 'done';
        }
        return {
            request(name) {
                pending = name;
                return drain();
            },
            kick: drain,
            /** Drops what waits and ends what is being applied. `why`: for the line of the log. */
            reset(why) {
                pending = null;
                if (active) {
                    active.cancelled = true;
                    active.reason = why || 'the connection ended';
                }
            },
            get busy() {
                return busy || pending != null;
            }
        };
    }

    /**
     * The rig a controller's own answers point at, for a session with no rig picked by hand.
     * The controller reports no board name: 10 columns WITH the Qwiic jack is the arena_10-14
     * board (10 of a 14-column ring; the 10-10 and 2-10 boards have no jack), and 12 columns is
     * the arena_12-18 board (12 of 18).
     *   index = [{name, arena}] (configs/rigs/index.json), c = {rows, cols, features}
     * Order: the rig for that board's ring ("G6_3x10of14"), else the full-circle rig
     * ("G6_3x10"), else the first rig with these rows and columns. → index entry | null
     */
    function rigForController(index, c) {
        const rows = Number(c && c.rows);
        const cols = Number(c && c.cols);
        if (!(rows > 0 && cols > 0) || !Array.isArray(index)) return null;
        const feats = c && Array.isArray(c.features) ? c.features : [];
        const ring = cols === 10 && feats.includes('qwiic_i2c') ? 14 : cols === 12 ? 18 : null;
        const hits = [];
        for (const r of index) {
            const m = /^G6_(\d+)x(\d+)(?:of(\d+))?$/.exec(String((r && r.arena) || ''));
            if (m && Number(m[1]) === rows && Number(m[2]) === cols) {
                hits.push({ rig: r, of: m[3] ? Number(m[3]) : null });
            }
        }
        const pick =
            (ring && hits.find((h) => h.of === ring)) || hits.find((h) => h.of === null) || hits[0];
        return pick ? pick.rig : null;
    }

    const api = {
        rigForController,
        checkReply,
        dioState,
        nowText,
        roleDiffers,
        canDrive,
        driveBlockedText,
        litLevel,
        createReader,
        rigChangeBlocked,
        createRigApply
    };
    if (typeof module !== 'undefined' && module.exports) module.exports = api;
    if (root) root.StudioIo = api;
})(typeof window !== 'undefined' ? window : typeof globalThis !== 'undefined' ? globalThis : null);
