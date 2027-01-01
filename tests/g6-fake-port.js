/**
 * tests/g6-fake-port.js: a serial port that is not there, and the faults a real one can have.
 *
 * Behind the port stands the controller that is built from the firmware (sim/arena-sim-*.js,
 * sim/README.md). This file knows nothing about the controller: bytes go in, bytes come
 * out. What is here is the line between them, and what Web Serial promises about a port.
 *
 *   const port = new Port(ctl);          // ctl: { write(bytes), onData }
 *   const serial = installSerial([port]); // navigator.serial is now this one
 *   await link.connect();
 *   port.faults.holdWrites = true;              // the port takes nothing until release()
 *
 * The streams are the real ones of the browser (or of Node), so the rules for a locked,
 * an aborted and a failed stream are not copied here.
 *
 * FAULTS (port.faults; each stays until it is taken back):
 *   holdWrites    a write reaches the device, and is reported, only at release(); when the
 *                 writer is aborted before that, its bytes are dropped
 *   abortLeaks    with holdWrites: an abort does not drop them, release() still delivers
 *   holdReports   a write reaches the device at once and is reported only at release()
 *   failWrite     an Error: the next write fails with it and nothing reaches the device
 *   toHost        fn(bytes) → a list of chunks to give the page in place of these bytes
 *                 ([] loses them); bytes: what the device sent at once, whole replies
 *   holdClose     close() settles only at release()
 * and at once: breakLine(name, message) ends the read stream with an error; unplug() does
 * too, and tells navigator.serial; plug(device) makes the port usable again.
 */
'use strict';

function named(name, message) {
    const e = new Error(message);
    e.name = name;
    return e;
}

class Port {
    constructor(device, info) {
        this.device = device;
        this.info = info || { usbVendorId: 0x16c0, usbProductId: 0x0483 };
        this.faults = {
            holdWrites: false,
            abortLeaks: false,
            holdReports: false,
            failWrite: null,
            toHost: null,
            holdClose: false
        };
        this.readable = null;
        this.writable = null;
        this.gone = false; // unplugged
        this.opens = 0;
        this.closes = 0;
        this.serial = null; // set by installSerial
        this._held = [];
        this._in = null; // controller of the read stream
    }

    getInfo() {
        return this.info;
    }

    async open() {
        if (this.writable) throw named('InvalidStateError', 'The port is already open.');
        if (this.device && this.device.ready) await this.device.ready;
        if (this.gone) throw named('NetworkError', 'Failed to open serial port.');
        this.opens++;
        this._openRead();
        this.writable = new WritableStream({
            write: (bytes, controller) => this._take(new Uint8Array(bytes), controller.signal)
        });
        this.device.onData = (bytes) => this._give(bytes);
    }

    async close() {
        if (!this.writable) throw named('InvalidStateError', 'The port is already closed.');
        if (this.writable.locked || (this.readable && this.readable.locked))
            throw new TypeError('Cannot close a port with a locked stream');
        if (this.faults.holdClose) await new Promise((go) => this._held.push(go));
        this.closes++;
        this.device.onData = null;
        this.readable = this.writable = this._in = null;
    }

    _openRead() {
        this.readable = new ReadableStream({ start: (c) => (this._in = c) });
    }

    // One write of the page, until the port reports it.
    _take(bytes, aborted) {
        const f = this.faults;
        if (f.failWrite) {
            const e = f.failWrite;
            f.failWrite = null;
            throw e;
        }
        if (this.gone) throw named('NetworkError', 'The device has been lost.');
        if (f.holdWrites) {
            return new Promise((resolve, reject) => {
                let dropped = false;
                if (!f.abortLeaks)
                    aborted.addEventListener('abort', () => {
                        dropped = true;
                        reject(named('AbortError', 'The write was aborted.'));
                    });
                this._held.push(() => {
                    if (!dropped) this.device.write(bytes);
                    resolve();
                });
            });
        }
        this.device.write(bytes);
        if (f.holdReports) return new Promise((resolve) => this._held.push(resolve));
        return undefined;
    }

    // What the device sends.
    _give(bytes) {
        const chunks = this.faults.toHost ? this.faults.toHost(bytes) : [bytes];
        for (const c of chunks) this.inject(c);
    }

    /** Bytes for the page that no device sent. */
    inject(bytes) {
        try {
            if (this._in && bytes.length) this._in.enqueue(Uint8Array.from(bytes));
        } catch (_) {
            /* the page has canceled the stream */
        }
    }

    /** What holdWrites, holdReports and holdClose held back goes on, in its order. */
    release() {
        const held = this._held;
        this._held = [];
        held.forEach((go) => go());
    }

    /** The read stream ends with this error. A BreakError leaves the port a new one. */
    breakLine(name, message) {
        const c = this._in;
        if (!c) return;
        if (name === 'NetworkError') this.readable = this._in = null;
        else this._openRead();
        c.error(named(name, message || name));
    }

    unplug() {
        this.gone = true;
        if (this.device) this.device.onData = null;
        this.breakLine('NetworkError', 'The device has been lost.');
        if (this.serial) this.serial.dispatch('disconnect', this);
    }

    /** The device is back: the same one, or another behind the same port. */
    plug(device) {
        if (device) this.device = device;
        this.gone = false;
    }
}

/**
 * navigator.serial with these ports. `pick` is the one the chooser gives (the first).
 * A device that needs its clock driven (`run()`: the simulated controller) is driven
 * here; stop() ends that.
 */
function installSerial(ports) {
    const listeners = {};
    const serial = {
        simulated: true,
        granted: ports,
        pick: ports[0],
        requestPort: async () => serial.pick,
        getPorts: async () => serial.granted.filter((p) => !p.gone),
        addEventListener: (type, fn) => (listeners[type] = listeners[type] || []).push(fn),
        removeEventListener: (type, fn) => {
            listeners[type] = (listeners[type] || []).filter((f) => f !== fn);
        },
        dispatch: (type, target) => (listeners[type] || []).forEach((fn) => fn({ target })),
        stop: () => clearInterval(clock)
    };
    let busy = false;
    const clock = setInterval(async () => {
        if (busy) return;
        busy = true;
        try {
            for (const p of serial.granted) {
                const d = p.device;
                if (!d || !d.run) continue;
                if (d.ready) await d.ready;
                d.run();
            }
        } finally {
            busy = false;
        }
    }, 2);
    for (const p of ports) p.serial = serial;
    // (Node's own `navigator` is a getter.)
    Object.defineProperty(globalThis, 'navigator', {
        value: { serial },
        configurable: true,
        writable: true
    });
    return serial;
}

/** Request number, opcode and status of one whole reply frame (the escapes taken out). */
function partsOf(frame) {
    const b = [];
    for (let i = 1; i < frame.length; i++)
        b.push(frame[i] === 0xf6 ? (frame[++i] === 1 ? 0xf5 : 0xf6) : frame[i]);
    return { reqNo: b[2], opcode: b[3], status: b[4] };
}

module.exports = { Port, installSerial, partsOf };
