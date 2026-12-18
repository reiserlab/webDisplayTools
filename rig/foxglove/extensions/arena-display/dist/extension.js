/* G6 Arena Display — a Foxglove panel (PROTOTYPE).
 *
 * Draws every LED of the arena from two small topics instead of an image stream:
 *   /arena/pattern        once per pattern change: { name, sha256, layout, pat: <base64 .pat file> }
 *   /arena/display_state  per displayed frame:     { idx, duty, state: "trial"|"dark"|"idle", sha256 }
 * (a std_msgs/String carrying the same JSON in `data` works too).
 *
 * One WebGL2 quad or cylinder; the frame is one byte per LED in an R8 texture, the fragment
 * shader draws the LED shapes and the panel color mosaic (js/panel-color.js rules:
 * bank(row, col) = 2 * ((row + 1) % 2) + (col % 2), host row 0 = bottom).
 * Hand-written CommonJS, no build step.
 */
'use strict';

var PANEL = 20;
var OFF = [0x1e / 255, 0x23 / 255, 0x29 / 255];
var CH = {
    green: [153, 255, 51], violet: [150, 60, 255], blue: [40, 120, 255],
    yellow: [255, 170, 20], red: [255, 50, 40], ir: [190, 70, 110]
};
var LAYOUTS = {
    'g6-green': ['green', 'green', 'green', 'green'],
    'four-color': ['violet', 'blue', 'green', 'yellow'],
    'red-ir-v0.4r2': ['red', 'ir', 'ir', 'red'],
    'red-ir-v0.4r1': ['red', 'ir', 'red', 'ir']
};

/** G6PT V1/V2 .pat bytes → { rows, cols, gs, numFrames, w, h, frames: Uint8Array[] (0..255, row 0 = bottom) }. */
function parsePat(b) {
    if (b[0] !== 0x47 || b[1] !== 0x36 || b[2] !== 0x50 || b[3] !== 0x54) throw new Error('not a G6PT pattern');
    var version = b[4] === 1 || b[4] === 2 ? b[4] : b[4] >> 4;
    var gsRaw, headerSize, trailer;
    if (version === 1) { gsRaw = b[5]; headerSize = 17; trailer = 0; }
    else if (version === 2) { gsRaw = b[10]; headerSize = 18; trailer = 2; }
    else throw new Error('unknown G6PT version ' + version);
    var numFrames = b[6] | (b[7] << 8), rows = b[8], cols = b[9];
    var gs = gsRaw === 2 ? 16 : 2, panelBytes = gs === 16 ? 203 : 53;
    var w = cols * PANEL, h = rows * PANEL, frames = [], off = headerSize;
    for (var f = 0; f < numFrames; f++) {
        if (b[off] !== 0x46 || b[off + 1] !== 0x52) throw new Error('frame header missing at ' + off);
        off += 4;
        var out = new Uint8Array(w * h);
        for (var pr = 0; pr < rows; pr++) {
            for (var pc = 0; pc < cols; pc++) {
                var d = off + 2;
                for (var r = 0; r < PANEL; r++) {
                    var o = (pr * PANEL + (PANEL - 1 - r)) * w + pc * PANEL; // undo the encoder's row flip
                    for (var c = 0; c < PANEL; c++) {
                        var i = r * PANEL + c, v;
                        if (gs === 16) { var by = b[d + (i >> 1)]; v = (i & 1 ? by & 15 : by >> 4) * 17; }
                        else v = (b[d + (i >> 3)] >> (7 - (i & 7))) & 1 ? 255 : 0;
                        out[o + c] = v;
                    }
                }
                off += panelBytes;
            }
        }
        off += trailer;
        frames.push(out);
    }
    return { version: version, rows: rows, cols: cols, gs: gs, numFrames: numFrames, w: w, h: h, frames: frames };
}

function b64ToBytes(s) {
    var bin = atob(s), n = bin.length, u = new Uint8Array(n);
    for (var i = 0; i < n; i++) u[i] = bin.charCodeAt(i);
    return u;
}

var VS = '#version 300 es\nin vec3 aPos; in vec2 aUv; uniform mat4 uMvp; uniform vec2 uV; out vec2 vUv;\n' +
    'void main(){ vUv = vec2(aUv.x, uV.x + aUv.y * uV.y); gl_Position = uMvp * vec4(aPos, 1.0); }';
var FS = '#version 300 es\nprecision highp float;\nin vec2 vUv; out vec4 o;\n' +
    'uniform sampler2D uTex; uniform vec2 uSize; uniform vec3 uCol[4]; uniform vec3 uOff; uniform float uDuty; uniform float uGrid;\n' +
    'void main(){\n' +
    '  vec2 p = vUv * uSize; vec2 cell = floor(p); vec2 f = fract(p) - 0.5;\n' +
    '  float b = texelFetch(uTex, ivec2(clamp(cell, vec2(0.0), uSize - 1.0)), 0).r * uDuty;\n' +
    '  int bank = 2 * int(mod(cell.y + 1.0, 2.0)) + int(mod(cell.x, 2.0));\n' +
    '  vec3 led = b > 0.0 ? uCol[bank] * b : uOff;\n' +
    '  float px = max(fwidth(p.x), fwidth(p.y));            /* LED cells per screen pixel */\n' +
    '  float d = abs(f.x) + abs(f.y);                        /* 45-degree rotated LED package */\n' +
    '  float m = 1.0 - smoothstep(0.5 - px, 0.5 + px, d);\n' +
    '  m = mix(m, 1.0, clamp((px - 0.2) / 0.25, 0.0, 1.0)); /* too small to resolve: fill the cell */\n' +
    '  vec3 bg = vec3(0.059, 0.078, 0.098);\n' +
    '  vec3 c = mix(bg, led, m);\n' +
    '  vec2 pf = fract(p / 20.0); vec2 pw = fwidth(p / 20.0);\n' +
    '  float edge = uGrid * max(step(pf.x, pw.x), step(pf.y, pw.y));\n' +
    '  o = vec4(mix(c, vec3(0.35, 0.40, 0.45), edge * 0.6), 1.0);\n' +
    '}';

function mat4mul(a, b) {
    var o = new Float32Array(16);
    for (var c = 0; c < 4; c++) for (var r = 0; r < 4; r++) {
        var s = 0; for (var k = 0; k < 4; k++) s += a[k * 4 + r] * b[c * 4 + k];
        o[c * 4 + r] = s;
    }
    return o;
}
function perspective(fovy, aspect, n, f) {
    var t = 1 / Math.tan(fovy / 2), o = new Float32Array(16);
    o[0] = t / aspect; o[5] = t; o[10] = (f + n) / (n - f); o[11] = -1; o[14] = 2 * f * n / (n - f);
    return o;
}
function lookAt(e, c, u) {
    var z = [e[0] - c[0], e[1] - c[1], e[2] - c[2]], l = Math.hypot(z[0], z[1], z[2]); z = [z[0] / l, z[1] / l, z[2] / l];
    var x = [u[1] * z[2] - u[2] * z[1], u[2] * z[0] - u[0] * z[2], u[0] * z[1] - u[1] * z[0]]; l = Math.hypot(x[0], x[1], x[2]); x = [x[0] / l, x[1] / l, x[2] / l];
    var y = [z[1] * x[2] - z[2] * x[1], z[2] * x[0] - z[0] * x[2], z[0] * x[1] - z[1] * x[0]];
    return new Float32Array([x[0], y[0], z[0], 0, x[1], y[1], z[1], 0, x[2], y[2], z[2], 0,
        -(x[0] * e[0] + x[1] * e[1] + x[2] * e[2]), -(y[0] * e[0] + y[1] * e[1] + y[2] * e[2]), -(z[0] * e[0] + z[1] * e[1] + z[2] * e[2]), 1]);
}

function initPanel(context) {
    var root = context.panelElement;
    root.style.cssText = 'position:relative;width:100%;height:100%;background:#0f1419;overflow:hidden';
    var canvas = document.createElement('canvas');
    canvas.style.cssText = 'width:100%;height:100%;display:block';
    var hud = document.createElement('div');
    hud.style.cssText = 'position:absolute;left:8px;top:6px;font:11px "IBM Plex Mono",monospace;color:#8b949e;pointer-events:none;white-space:pre';
    root.appendChild(canvas); root.appendChild(hud);
    var gl = canvas.getContext('webgl2', { antialias: true, preserveDrawingBuffer: true });
    var S = Object.assign({ view: '2d', layout: 'auto', grid: true, patternTopic: '/arena/pattern', stateTopic: '/arena/display_state' }, context.initialState || {});
    var patterns = {}, current = null, st = { idx: 0, duty: 255, state: 'idle' }, patLayout = null;
    var cam = { yaw: Math.PI, pitch: 0.95, dist: 3.1 } /* from behind and above the fly: straight ahead is up, an open back is at the bottom */, stats = { draws: 0, ms: 0, parseMs: 0 };
    var texW = 0, texH = 0, lastDrawn = null, dirty = true, circleCols = 0, rowsShown = 0, row0 = 0;

    function sh(type, src) { var s = gl.createShader(type); gl.shaderSource(s, src); gl.compileShader(s); if (!gl.getShaderParameter(s, gl.COMPILE_STATUS)) throw new Error(gl.getShaderInfoLog(s)); return s; }
    var prog = gl.createProgram(); gl.attachShader(prog, sh(gl.VERTEX_SHADER, VS)); gl.attachShader(prog, sh(gl.FRAGMENT_SHADER, FS)); gl.linkProgram(prog); gl.useProgram(prog);
    var U = {}; ['uMvp', 'uV', 'uTex', 'uSize', 'uCol', 'uOff', 'uDuty', 'uGrid'].forEach(function (n) { U[n] = gl.getUniformLocation(prog, n); });
    var tex = gl.createTexture(); gl.bindTexture(gl.TEXTURE_2D, tex);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.NEAREST); gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.NEAREST);
    gl.pixelStorei(gl.UNPACK_ALIGNMENT, 1);
    var quad = mesh([-1, -1, 0, 0, 0, 1, -1, 0, 1, 0, -1, 1, 0, 0, 1, 1, 1, 0, 1, 1]), cyl = null, cylKey = '';

    function mesh(arr) {
        var vao = gl.createVertexArray(); gl.bindVertexArray(vao);
        var buf = gl.createBuffer(); gl.bindBuffer(gl.ARRAY_BUFFER, buf); gl.bufferData(gl.ARRAY_BUFFER, new Float32Array(arr), gl.STATIC_DRAW);
        var a = gl.getAttribLocation(prog, 'aPos'), u = gl.getAttribLocation(prog, 'aUv');
        gl.enableVertexAttribArray(a); gl.vertexAttribPointer(a, 3, gl.FLOAT, false, 20, 0);
        gl.enableVertexAttribArray(u); gl.vertexAttribPointer(u, 2, gl.FLOAT, false, 20, 12);
        return { vao: vao, n: arr.length / 5 };
    }
    /**
     * Arena wall of radius 1, z up. `circle` = LED columns on the FULL circle (a partial arena, e.g.
     * 10 of 14 panel columns, stores only the installed columns and leaves the rest open at the
     * back). The pattern's middle is straight ahead at +X; columns run clockwise seen from above,
     * so from inside the left of the flat view is on the fly's left.
     */
    function cylinder(w, h, circle) {
        var full = Math.max(w, circle || w), arc = 2 * Math.PI * w / full, hh = (2 * Math.PI / full) * h;
        var seg = Math.max(24, Math.round(120 * w / full)), a = [];
        for (var i = 0; i <= seg; i++) {
            var u = i / seg, th = -(u - 0.5) * arc, x = Math.cos(th), y = Math.sin(th);
            a.push(x, y, -hh / 2, u, 0, x, y, hh / 2, u, 1);
        }
        return mesh(a);
    }

    function settings() {
        context.updatePanelSettingsEditor({
            actionHandler: function (action) {
                if (action.action !== 'update') return;
                S[action.payload.path[1]] = action.payload.value;
                context.saveState(S); settings(); subscribe(); dirty = true; draw();
            },
            nodes: {
                general: {
                    label: 'Arena display',
                    fields: {
                        view: { label: 'View', input: 'select', value: S.view, options: [{ label: 'Flat (unrolled)', value: '2d' }, { label: 'Cylinder (3D)', value: '3d' }] },
                        layout: { label: 'Panel colors', input: 'select', value: S.layout, options: [{ label: 'From the pattern topic', value: 'auto' }].concat(Object.keys(LAYOUTS).map(function (k) { return { label: k, value: k }; })) },
                        grid: { label: 'Panel boundaries', input: 'boolean', value: S.grid },
                        patternTopic: { label: 'Pattern topic', input: 'string', value: S.patternTopic },
                        stateTopic: { label: 'State topic', input: 'string', value: S.stateTopic }
                    }
                }
            }
        });
    }
    function subscribe() { context.subscribe([{ topic: S.patternTopic }, { topic: S.stateTopic }]); }

    function onPattern(m) {
        if (!m || !m.pat) return;
        var key = m.sha256 || m.name;
        if (!patterns[key]) {
            var t0 = performance.now();
            patterns[key] = parsePat(b64ToBytes(m.pat)); patterns[key].name = m.name;
            stats.parseMs = performance.now() - t0;
        }
        current = patterns[key]; patLayout = m.layout || null; circleCols = (m.circle_cols | 0) * 20; rowsShown = m.rows | 0; row0 = m.row0 | 0; dirty = true;
    }
    function onState(m) { st = { idx: m.idx | 0, duty: m.duty == null ? 255 : m.duty, state: m.state || 'trial' }; dirty = true; }
    function body(msg) { var m = msg.message; if (m && typeof m.data === 'string') { try { m = JSON.parse(m.data); } catch (e) { return null; } } return m; }

    function draw() {
        var dpr = window.devicePixelRatio || 1, cw = Math.max(1, Math.round(canvas.clientWidth * dpr)), chh = Math.max(1, Math.round(canvas.clientHeight * dpr));
        if (canvas.width !== cw || canvas.height !== chh) { canvas.width = cw; canvas.height = chh; dirty = true; }
        if (!dirty) return;
        dirty = false;
        var t0 = performance.now();
        gl.viewport(0, 0, cw, chh); gl.clearColor(0.059, 0.078, 0.098, 1); gl.clear(gl.COLOR_BUFFER_BIT | gl.DEPTH_BUFFER_BIT);
        if (!current) { hud.textContent = 'no pattern yet (' + S.patternTopic + ')'; return; }
        var p = current, lit = st.state === 'trial', fr = p.frames[((st.idx % p.numFrames) + p.numFrames) % p.numFrames];
        if (texW !== p.w || texH !== p.h) { gl.texImage2D(gl.TEXTURE_2D, 0, gl.R8, p.w, p.h, 0, gl.RED, gl.UNSIGNED_BYTE, fr); texW = p.w; texH = p.h; lastDrawn = fr; }
        else if (lastDrawn !== fr) { gl.texSubImage2D(gl.TEXTURE_2D, 0, 0, 0, p.w, p.h, gl.RED, gl.UNSIGNED_BYTE, fr); lastDrawn = fr; }
        var lay = LAYOUTS[S.layout === 'auto' ? patLayout : S.layout] || LAYOUTS['g6-green'], cols = [];
        lay.forEach(function (n) { cols.push(CH[n][0] / 255, CH[n][1] / 255, CH[n][2] / 255); });
        gl.uniform3fv(U.uCol, new Float32Array(cols)); gl.uniform3fv(U.uOff, OFF); gl.uniform2f(U.uSize, p.w, p.h);
        gl.uniform1f(U.uDuty, lit ? st.duty / 255 : 0); gl.uniform1f(U.uGrid, S.grid ? 1 : 0); gl.uniform1i(U.uTex, 0);
        /* Installed panel rows: a controller frame can be taller than the arena (4-row frame, 2 rows of panels). */
        var sr = rowsShown > 0 ? Math.min(rowsShown, p.rows) : p.rows, r0 = Math.min(Math.max(row0, 0), p.rows - sr), sh2 = sr * PANEL;
        gl.uniform2f(U.uV, r0 / p.rows, sr / p.rows);
        var mvp, m;
        if (S.view === '3d') {
            var key = p.w + 'x' + sh2 + '/' + circleCols; if (cylKey !== key) { cyl = cylinder(p.w, sh2, circleCols); cylKey = key; }
            var e = [cam.dist * Math.cos(cam.pitch) * Math.cos(cam.yaw), cam.dist * Math.cos(cam.pitch) * Math.sin(cam.yaw), cam.dist * Math.sin(cam.pitch)];
            mvp = mat4mul(perspective(0.7, cw / chh, 0.05, 50), lookAt(e, [0, 0, 0], [0, 0, 1]));
            gl.enable(gl.DEPTH_TEST); gl.enable(gl.CULL_FACE); gl.cullFace(gl.FRONT); // look through the near wall at the inside of the far wall
            m = cyl;
        } else {
            var ar = (p.w / sh2) / (cw / chh), sx = ar > 1 ? 0.98 : 0.98 * ar, sy = ar > 1 ? 0.98 / ar : 0.98;
            mvp = new Float32Array([sx, 0, 0, 0, 0, sy, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1]);
            gl.disable(gl.DEPTH_TEST); gl.disable(gl.CULL_FACE);
            m = quad;
        }
        gl.uniformMatrix4fv(U.uMvp, false, mvp); gl.bindVertexArray(m.vao); gl.drawArrays(gl.TRIANGLE_STRIP, 0, m.n);
        stats.draws++; stats.ms += performance.now() - t0;
        hud.textContent = (p.name || '') + '  ' + (sr < p.rows ? sr + ' of ' : '') + p.rows + '×' + p.cols + ' GS' + p.gs + '  frame ' + (st.idx % p.numFrames) + '/' + p.numFrames + (lit ? '  duty ' + st.duty : '  ' + st.state);
    }

    var drag = null;
    canvas.addEventListener('pointerdown', function (e) { drag = [e.clientX, e.clientY]; canvas.setPointerCapture(e.pointerId); });
    canvas.addEventListener('pointerup', function () { drag = null; });
    canvas.addEventListener('pointermove', function (e) {
        if (!drag || S.view !== '3d') return;
        cam.yaw -= (e.clientX - drag[0]) * 0.01; cam.pitch = Math.min(1.55, Math.max(-1.55, cam.pitch + (e.clientY - drag[1]) * 0.01));
        drag = [e.clientX, e.clientY]; dirty = true; draw();
    });
    canvas.addEventListener('wheel', function (e) { if (S.view !== '3d') return; e.preventDefault(); cam.dist = Math.min(12, Math.max(0.2, cam.dist * Math.exp(e.deltaY * 0.001))); dirty = true; draw(); }, { passive: false });

    context.onRender = function (renderState, done) {
        var msgs = renderState.currentFrame || [];
        for (var i = 0; i < msgs.length; i++) {
            var m = body(msgs[i]); if (!m) continue;
            if (msgs[i].topic === S.patternTopic) onPattern(m); else if (msgs[i].topic === S.stateTopic) onState(m);
        }
        draw(); done();
    };
    context.watch('currentFrame'); context.watch('didSeek');
    subscribe(); settings();
    new ResizeObserver(function () { dirty = true; draw(); }).observe(root);
    root.__arenaDisplay = { stats: stats, draw: function () { dirty = true; draw(); }, S: S, gl: gl };
    return function () { };
}

/**
 * "Arena Dial": one number, drawn as a dial with the value in digits and its recent history.
 * Reads `data` of the latest message on one topic (std_msgs/Float64 or JSON {data}).
 */
function initDial(context) {
    var root = context.panelElement;
    root.style.cssText = 'position:relative;width:100%;height:100%;background:#0f1419;overflow:hidden';
    var canvas = document.createElement('canvas');
    canvas.style.cssText = 'width:100%;height:100%;display:block';
    root.appendChild(canvas);
    var g = canvas.getContext('2d');
    var S = Object.assign({ topic: '', label: '', unit: '', min: 0, max: 100, decimals: 1, color: '#56B4E9', historySec: 600, staleSec: 8 }, context.initialState || {});
    var value = null, hist = [], seen = 0;   // hist: [t seconds, value]; seen: wall clock of the last message

    function settings() {
        var f = function (label, key, input) { return { label: label, input: input, value: S[key] }; };
        context.updatePanelSettingsEditor({
            actionHandler: function (action) {
                if (action.action !== 'update') return;
                S[action.payload.path[1]] = action.payload.value;
                context.saveState(S); settings(); context.subscribe(S.topic ? [{ topic: S.topic }] : []); hist = []; draw();
            },
            nodes: { general: { label: 'Dial', fields: {
                topic: f('Topic', 'topic', 'string'), label: f('Label', 'label', 'string'), unit: f('Unit', 'unit', 'string'),
                min: f('Minimum', 'min', 'number'), max: f('Maximum', 'max', 'number'), decimals: f('Decimals', 'decimals', 'number'),
                historySec: f('History (s)', 'historySec', 'number'), color: f('Color', 'color', 'rgb')
            } } }
        });
    }

    function draw() {
        var dpr = window.devicePixelRatio || 1, W = Math.max(1, Math.round(canvas.clientWidth * dpr)), H = Math.max(1, Math.round(canvas.clientHeight * dpr));
        if (canvas.width !== W || canvas.height !== H) { canvas.width = W; canvas.height = H; }
        g.clearRect(0, 0, W, H);
        var mono = '"IBM Plex Mono", monospace', lo = Number(S.min), hi = Number(S.max), dec = Math.max(0, S.decimals | 0);
        var sparkMin = hist.length > 1 ? Math.round(H * 0.25) : 0, top = H - sparkMin;
        /* 240-degree arc, open at the bottom; the radius is the largest that fits the box above the history */
        var A0 = Math.PI * 5 / 6, A1 = Math.PI * 13 / 6, r = Math.min(W * 0.46, (top - 6 * dpr) / 1.55), cx = W / 2, cy = 4 * dpr + r;
        var lw = Math.max(2 * dpr, r * 0.09);
        var dialBottom = Math.round(cy + r * 0.72), sparkH = sparkMin ? H - dialBottom : 0;   /* the history takes all the room the dial leaves */
        top = H - sparkH;
        g.lineCap = 'butt'; g.lineWidth = lw;
        g.strokeStyle = '#2d3640'; g.beginPath(); g.arc(cx, cy, r - lw / 2, A0, A1); g.stroke();
        /* a source that went quiet: the last value stays, grayed (live only: a paused recording also grays) */
        var stale = Number(S.staleSec) > 0 && seen > 0 && Date.now() - seen > Number(S.staleSec) * 1000;
        var has = value != null && isFinite(value), fr = has && hi > lo ? Math.min(1, Math.max(0, (value - lo) / (hi - lo))) : 0;
        if (has) {
            g.strokeStyle = stale ? '#6e7681' : S.color; g.beginPath(); g.arc(cx, cy, r - lw / 2, A0, A0 + (A1 - A0) * fr); g.stroke();
            var a = A0 + (A1 - A0) * fr;    // needle
            g.strokeStyle = '#e6edf3'; g.lineWidth = Math.max(1.5 * dpr, r * 0.025);
            g.beginPath(); g.moveTo(cx + Math.cos(a) * (r - lw * 1.9), cy + Math.sin(a) * (r - lw * 1.9)); g.lineTo(cx + Math.cos(a) * r, cy + Math.sin(a) * r); g.stroke();
        }
        g.textAlign = 'center'; g.textBaseline = 'middle';
        g.fillStyle = has && !stale ? '#e6edf3' : '#6e7681'; g.font = '600 ' + Math.round(r * 0.46) + 'px ' + mono;
        g.fillText(has ? value.toFixed(dec) : '—', cx, cy);
        g.fillStyle = '#8b949e'; g.font = Math.round(Math.max(9 * dpr, r * 0.17)) + 'px ' + mono;
        g.fillText((S.label ? S.label + ' ' : '') + S.unit, cx, cy + r * 0.42);
        g.font = Math.round(Math.max(8 * dpr, r * 0.13)) + 'px ' + mono;
        var ex = Math.cos(A0) * (r - lw / 2), ey = Math.sin(A0) * r + r * 0.14;
        g.fillText(String(lo), cx + ex, cy + ey); g.fillText(String(hi), cx - ex, cy + ey);
        if (sparkH) {   // history, autoscaled; its range in digits at the right
            var mn = Infinity, mx = -Infinity, i;
            for (i = 0; i < hist.length; i++) { mn = Math.min(mn, hist[i][1]); mx = Math.max(mx, hist[i][1]); }
            var pad = 4 * dpr, lblW = Math.round(g.measureText(mx.toFixed(dec)).width + 2 * pad), x0 = pad, x1 = W - lblW, y0 = top + pad, y1 = H - pad;
            var t0 = hist[0][0], t1 = hist[hist.length - 1][0], span = mx - mn || 1;
            g.strokeStyle = S.color; g.lineWidth = Math.max(1, dpr); g.beginPath();
            for (i = 0; i < hist.length; i++) {
                var x = x0 + (x1 - x0) * (t1 > t0 ? (hist[i][0] - t0) / (t1 - t0) : 1), y = y1 - (y1 - y0) * (hist[i][1] - mn) / span;
                if (i) g.lineTo(x, y); else g.moveTo(x, y);
            }
            g.stroke();
            g.fillStyle = '#8b949e'; g.textAlign = 'right';
            g.fillText(mx.toFixed(dec), W - pad, y0 + pad); g.fillText(mn.toFixed(dec), W - pad, y1 - pad);
        }
    }

    context.onRender = function (renderState, done) {
        if (renderState.didSeek) { hist = []; value = null; }
        var msgs = renderState.currentFrame || [];
        for (var i = 0; i < msgs.length; i++) {
            if (msgs[i].topic !== S.topic) continue;
            var m = msgs[i].message, v = m && typeof m.data === 'string' ? parseFloat(m.data) : m && Number(m.data);
            if (!isFinite(v)) continue;
            var rt = msgs[i].receiveTime, t = rt ? rt.sec + rt.nsec / 1e9 : 0;
            value = v; seen = Date.now(); hist.push([t, v]);
            while (hist.length > 2 && t - hist[0][0] > Number(S.historySec)) hist.shift();
        }
        draw(); done();
    };
    context.watch('currentFrame'); context.watch('didSeek');
    context.subscribe(S.topic ? [{ topic: S.topic }] : []); settings();
    new ResizeObserver(draw).observe(root);
    var timer = setInterval(draw, 2000);
    root.__arenaDial = { S: S, value: function () { return value; }, hist: function () { return hist.length; } };
    return function () { clearInterval(timer); };
}

/**
 * "Arena Text": the latest text (or number) on one topic, in large type. Reads `data` of the latest message
 * (std_msgs/String, Float64, Bool or JSON {data}). A value that starts with `good` is green, with `bad` red;
 * with no message for `staleSec` seconds the panel shows a dash (so it also tells that the source went quiet).
 */
function initText(context) {
    var root = context.panelElement;
    root.style.cssText = 'display:flex;flex-direction:column;align-items:center;justify-content:center;width:100%;height:100%;background:#0f1419;overflow:hidden;font-family:"IBM Plex Mono",monospace';
    var val = document.createElement('div'), sub = document.createElement('div');
    val.style.cssText = 'font-weight:600;white-space:nowrap;line-height:1.15';
    sub.style.cssText = 'color:#8b949e;white-space:nowrap';
    root.appendChild(val); root.appendChild(sub);
    var S = Object.assign({ topic: '', label: '', good: '', bad: '', staleSec: 3 }, context.initialState || {});
    var value = null, seen = 0;

    function settings() {
        var f = function (label, key, input) { return { label: label, input: input, value: S[key] }; };
        context.updatePanelSettingsEditor({
            actionHandler: function (action) {
                if (action.action !== 'update') return;
                S[action.payload.path[1]] = action.payload.value;
                context.saveState(S); settings(); context.subscribe(S.topic ? [{ topic: S.topic }] : []); draw();
            },
            nodes: { general: { label: 'Text', fields: {
                topic: f('Topic', 'topic', 'string'), label: f('Label', 'label', 'string'),
                good: f('Green when it starts with', 'good', 'string'), bad: f('Red when it starts with', 'bad', 'string'),
                staleSec: f('Dash after (s) without a message', 'staleSec', 'number')
            } } }
        });
    }

    function draw() {
        var W = root.clientWidth || 1, H = root.clientHeight || 1;
        var fresh = value != null && (!(Number(S.staleSec) > 0) || Date.now() - seen < Number(S.staleSec) * 1000);
        var text = fresh ? String(value) : '—';
        var size = Math.max(11, Math.min(H * (S.label ? 0.42 : 0.55), W * 1.55 / Math.max(4, text.length)));
        val.textContent = text; val.style.fontSize = Math.round(size) + 'px';
        val.style.color = !fresh ? '#8b949e' : S.good && text.indexOf(S.good) === 0 ? '#3fb950' : S.bad && text.indexOf(S.bad) === 0 ? '#f85149' : '#e6edf3';
        sub.textContent = S.label || ''; sub.style.fontSize = Math.round(Math.max(10, Math.min(H * 0.16, 15))) + 'px';
    }

    context.onRender = function (renderState, done) {
        var msgs = renderState.currentFrame || [];
        for (var i = 0; i < msgs.length; i++) {
            if (msgs[i].topic !== S.topic) continue;
            var m = msgs[i].message;
            if (m && m.data != null) { value = m.data; seen = Date.now(); }
        }
        draw(); done();
    };
    context.watch('currentFrame');
    context.subscribe(S.topic ? [{ topic: S.topic }] : []); settings();
    new ResizeObserver(draw).observe(root);
    var timer = setInterval(draw, 1000);
    root.__arenaText = { S: S, value: function () { return value; } };
    return function () { clearInterval(timer); };
}

/**
 * Pure helpers of "Arena Scope" (also used by the Node test, tests/test_arena_scope.js).
 * splitList('a, b') → ['a', 'b'];  niceRange(lo, hi) → a padded [lo, hi] that never has zero height.
 */
function splitList(s) {
    return String(s == null ? '' : s).split(',').map(function (x) { return x.trim(); }).filter(function (x) { return x; });
}
function niceRange(lo, hi) {
    if (!isFinite(lo) || !isFinite(hi)) return [0, 1];
    if (hi < lo) { var t = lo; lo = hi; hi = t; }
    var span = hi - lo, pad = span > 0 ? span * 0.08 : Math.max(Math.abs(hi) * 0.1, 0.5);
    return [lo - pad, hi + pad];
}
/** Drop samples older than `windowSec` before `tEnd`; keeps one sample before the window so the line reaches the left edge. */
function trimSeries(pts, tEnd, windowSec) {
    var cut = tEnd - windowSec, i = 0;
    while (i < pts.length - 1 && pts[i + 1][0] < cut) i++;
    if (i > 0) pts.splice(0, i);
    return pts;
}

/**
 * "Arena Scope": up to four numbers against time, like an oscilloscope in roll mode. Reads `data` of every
 * message on each topic (std_msgs/Float64 or JSON {data}). The right edge is the newest sample, so the trace
 * cannot freeze on a stopped time axis. A trace with no message for `staleSec` seconds grays (each trace
 * on its own), and a pause longer than `gapSec` between two samples is left open, not bridged by a line.
 * Minimum and maximum empty = the range follows the data.
 */
function initScope(context) {
    var root = context.panelElement;
    root.style.cssText = 'position:relative;width:100%;height:100%;background:#0f1419;overflow:hidden';
    var canvas = document.createElement('canvas');
    canvas.style.cssText = 'width:100%;height:100%;display:block';
    root.appendChild(canvas);
    var g = canvas.getContext('2d');
    var S = Object.assign({ topics: '', labels: '', colors: '#00e676,#4fa8ff,#E69F00,#CC79A7', unit: '', windowSec: 10, min: '', max: '',
        decimals: 2, staleSec: 3, gapSec: 1.5 }, context.initialState || {});
    var topics = [], series = {}, seen = {};   // series[topic] = [[t seconds, value]]; seen[topic] = wall clock of its last message

    function resubscribe() {
        topics = splitList(S.topics).slice(0, 4);
        var keep = {};
        topics.forEach(function (t) { keep[t] = series[t] || []; });
        series = keep;
        context.subscribe(topics.map(function (t) { return { topic: t }; }));
    }

    function settings() {
        var f = function (label, key, input) { return { label: label, input: input, value: S[key] }; };
        context.updatePanelSettingsEditor({
            actionHandler: function (action) {
                if (action.action !== 'update') return;
                S[action.payload.path[1]] = action.payload.value;
                context.saveState(S); settings(); resubscribe(); draw();
            },
            nodes: { general: { label: 'Scope', fields: {
                topics: f('Topics (comma-separated, up to 4)', 'topics', 'string'), labels: f('Labels (comma-separated)', 'labels', 'string'),
                colors: f('Colors (comma-separated)', 'colors', 'string'), unit: f('Unit', 'unit', 'string'),
                windowSec: f('Time shown (s)', 'windowSec', 'number'), min: f('Minimum (empty = auto)', 'min', 'string'),
                max: f('Maximum (empty = auto)', 'max', 'string'), decimals: f('Decimals', 'decimals', 'number'),
                staleSec: f('Gray after (s) without a message', 'staleSec', 'number'),
                gapSec: f('Leave a gap after (s) without a sample', 'gapSec', 'number')
            } } }
        });
    }

    function draw() {
        var dpr = window.devicePixelRatio || 1, W = Math.max(1, Math.round(canvas.clientWidth * dpr)), H = Math.max(1, Math.round(canvas.clientHeight * dpr));
        if (canvas.width !== W || canvas.height !== H) { canvas.width = W; canvas.height = H; }
        g.clearRect(0, 0, W, H);
        var mono = '"IBM Plex Mono", monospace', dec = Math.max(0, S.decimals | 0), win = Math.max(0.5, Number(S.windowSec) || 10);
        var labels = splitList(S.labels), colors = splitList(S.colors), fs = Math.round(Math.max(10 * dpr, Math.min(H * 0.05, 15 * dpr)));
        var isStale = function (t) { return Number(S.staleSec) > 0 && seen[t] > 0 && Date.now() - seen[t] > Number(S.staleSec) * 1000; };
        var gap = Number(S.gapSec) > 0 ? Number(S.gapSec) : Infinity;
        var tEnd = -Infinity, mn = Infinity, mx = -Infinity, i, k;
        for (k = 0; k < topics.length; k++) { var p = series[topics[k]]; if (p.length) tEnd = Math.max(tEnd, p[p.length - 1][0]); }
        for (k = 0; k < topics.length; k++) {
            var q = trimSeries(series[topics[k]], tEnd, win);
            for (i = 0; i < q.length; i++) { if (q[i][0] >= tEnd - win) { mn = Math.min(mn, q[i][1]); mx = Math.max(mx, q[i][1]); } }
        }
        var fixedLo = S.min !== '' && S.min != null && isFinite(Number(S.min)), fixedHi = S.max !== '' && S.max != null && isFinite(Number(S.max));
        var auto = niceRange(mn, mx), lo = fixedLo ? Number(S.min) : auto[0], hi = fixedHi ? Number(S.max) : auto[1];
        if (!(hi > lo)) hi = lo + 1;
        g.font = fs + 'px ' + mono;
        var padL = Math.round(Math.max(g.measureText(lo.toFixed(dec)).width, g.measureText(hi.toFixed(dec)).width) + 10 * dpr);
        var x0 = padL, x1 = W - 8 * dpr, y0 = Math.round(fs * 1.9), y1 = H - Math.round(fs * 1.7);
        if (x1 <= x0 || y1 <= y0) return;
        var X = function (t) { return x1 - (x1 - x0) * (tEnd - t) / win; }, Y = function (v) { return y1 - (y1 - y0) * (v - lo) / (hi - lo); };
        /* grid: 4 horizontal divisions with their values, a vertical line every 1/5 of the window, zero line stronger */
        g.lineWidth = Math.max(1, dpr); g.textBaseline = 'middle'; g.textAlign = 'right';
        for (i = 0; i <= 4; i++) {
            var v = lo + (hi - lo) * i / 4, y = Math.round(Y(v)) + 0.5;
            g.strokeStyle = '#2d3640'; g.beginPath(); g.moveTo(x0, y); g.lineTo(x1, y); g.stroke();
            g.fillStyle = '#8b949e'; g.fillText((Math.abs(v) < 0.5 * Math.pow(10, -dec) ? 0 : v).toFixed(dec), x0 - 5 * dpr, y);
        }
        if (lo < 0 && hi > 0) { g.strokeStyle = '#8b949e'; g.beginPath(); g.moveTo(x0, Math.round(Y(0)) + 0.5); g.lineTo(x1, Math.round(Y(0)) + 0.5); g.stroke(); }
        g.textBaseline = 'top'; g.textAlign = 'center';
        for (i = 0; i <= 5; i++) {
            var x = Math.round(x0 + (x1 - x0) * i / 5) + 0.5;
            g.strokeStyle = '#2d3640'; g.beginPath(); g.moveTo(x, y0); g.lineTo(x, y1); g.stroke();
            g.textAlign = i === 5 ? 'right' : i === 0 ? 'left' : 'center';
            g.fillStyle = '#8b949e'; g.fillText(i === 5 ? 'now' : '-' + (win * (5 - i) / 5).toFixed(win < 5 ? 1 : 0) + ' s', x, y1 + 4 * dpr);
        }
        /* traces, clipped to the plot */
        g.save(); g.beginPath(); g.rect(x0, y0, x1 - x0, y1 - y0); g.clip();
        g.lineWidth = Math.max(1.5, 1.8 * dpr); g.lineJoin = 'round';
        for (k = 0; k < topics.length; k++) {
            var pts = series[topics[k]];
            if (!pts.length) continue;
            g.strokeStyle = isStale(topics[k]) ? '#6e7681' : (colors[k] || '#e6edf3'); g.beginPath();
            for (i = 0; i < pts.length; i++) {
                if (i && pts[i][0] - pts[i - 1][0] <= gap) g.lineTo(X(pts[i][0]), Y(pts[i][1])); else g.moveTo(X(pts[i][0]), Y(pts[i][1]));
            }
            g.stroke();
        }
        g.restore();
        /* legend with the latest values, top left */
        g.textBaseline = 'middle'; g.textAlign = 'left'; g.font = '600 ' + fs + 'px ' + mono;
        var lx = x0;
        for (k = 0; k < topics.length; k++) {
            var s = series[topics[k]], last = s.length ? s[s.length - 1][1] : null;
            var text = (labels[k] || topics[k]) + ' ' + (last == null ? '—' : last.toFixed(dec)) + (S.unit ? ' ' + S.unit : '');
            g.fillStyle = isStale(topics[k]) || last == null ? '#6e7681' : (colors[k] || '#e6edf3'); g.fillText(text, lx, Math.round(fs * 0.95));
            lx += g.measureText(text).width + 18 * dpr;
        }
    }

    context.onRender = function (renderState, done) {
        if (renderState.didSeek) { topics.forEach(function (t) { series[t] = []; }); }
        var msgs = renderState.currentFrame || [];
        for (var i = 0; i < msgs.length; i++) {
            var pts = series[msgs[i].topic];
            if (!pts) continue;
            var m = msgs[i].message, v = m && typeof m.data === 'string' ? parseFloat(m.data) : m && Number(m.data);
            if (!isFinite(v)) continue;
            var rt = msgs[i].receiveTime, t = rt ? rt.sec + rt.nsec / 1e9 : Date.now() / 1000;
            if (pts.length && t < pts[pts.length - 1][0]) pts.length = 0;   // time went back (a new recording, a loop)
            pts.push([t, v]); seen[msgs[i].topic] = Date.now();
        }
        draw(); done();
    };
    context.watch('currentFrame'); context.watch('didSeek');
    resubscribe(); settings();
    new ResizeObserver(draw).observe(root);
    var timer = setInterval(draw, 1000);
    root.__arenaScope = { S: S, points: function () { return topics.map(function (t) { return series[t].length; }); } };
    return function () { clearInterval(timer); };
}

module.exports = {
    activate: function (extensionContext) { extensionContext.registerPanel({ name: 'G6 Arena Display', initPanel: initPanel });
        extensionContext.registerPanel({ name: 'Arena Dial', initPanel: initDial });
        extensionContext.registerPanel({ name: 'Arena Text', initPanel: initText });
        extensionContext.registerPanel({ name: 'Arena Scope', initPanel: initScope });
    },
    _test: { parsePat: parsePat, splitList: splitList, niceRange: niceRange, trimSeries: trimSeries, initScope: initScope }
};
