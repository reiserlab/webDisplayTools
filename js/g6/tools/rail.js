/**
 * rail.js: the frame of the Console's tools in g6_studio.html. The rail on the left opens and
 * closes them, each tool has its fixed column, and the page remembers which are open. Also the
 * grip that sets the height of the log.
 *
 * A tool is a module of its own in this folder. It calls
 *   Studio.tools.add({ key, title, side: 'left' | 'right', html })
 *     → { root, sub(text, warn) }   root: its <section>; sub: the small line on the rail
 * in the order of the rail.
 */
(function (root) {
    'use strict';

    const KEY = 'g6studio_console_tools';
    const LOG_KEY = 'g6studio_console_log_h';
    const FIRST = ['patterns', 'play', 'io', 'ai']; // open at the first start
    const LOG_MIN = 34;

    /** Is the tool open? `stored`: what the page remembers (text or null). */
    function isOpen(key, stored) {
        let m = null;
        try {
            m = JSON.parse(stored);
        } catch (_) {
            /* as if nothing was stored */
        }
        return m && typeof m[key] === 'boolean' ? m[key] : FIRST.includes(key);
    }
    /** The height of the log for a wanted one: at least two lines, at most half of the view. */
    function logHeight(wanted, view) {
        const most = Math.max(LOG_MIN, Math.round(view / 2));
        return Math.min(most, Math.max(LOG_MIN, Math.round(Number(wanted) || 0)));
    }
    const api = { isOpen, logHeight, FIRST };
    if (typeof module !== 'undefined' && module.exports) module.exports = api;
    if (!root.document) return;

    const Studio = root.Studio;
    const $ = Studio.$;
    const tools = new Map();

    function show(key, open) {
        const t = tools.get(key);
        t.root.hidden = !open;
        t.button.setAttribute('aria-pressed', String(open));
        $('conEmpty').hidden = [...tools.values()].some((x) => !x.root.hidden);
    }
    function toggle(key, open) {
        show(key, open);
        const m = {};
        for (const [k, t] of tools) m[k] = !t.root.hidden;
        localStorage.setItem(KEY, JSON.stringify(m));
    }
    function add(o) {
        const button = document.createElement('button');
        button.type = 'button';
        button.dataset.tool = o.key;
        button.title = 'Show or hide ' + o.title;
        button.textContent = o.title;
        const small = document.createElement('span');
        small.className = 'con-sub';
        button.append(small);
        const section = document.createElement('section');
        section.className = 'con-tool';
        section.dataset.panel = o.key;
        section.setAttribute('aria-label', o.title);
        section.innerHTML = o.html;
        const x = document.createElement('button');
        x.type = 'button';
        x.className = 'con-x';
        x.textContent = '✕';
        x.title = 'Close ' + o.title;
        x.setAttribute('aria-label', x.title);
        section.querySelector('.con-th').append(x);
        x.addEventListener('click', () => {
            toggle(o.key, false);
            button.focus();
        });
        button.addEventListener('click', () => toggle(o.key, section.hidden));
        $('conRail').append(button);
        $(o.side === 'right' ? 'conRight' : 'conLeft').append(section);
        tools.set(o.key, { root: section, button });
        show(o.key, isOpen(o.key, localStorage.getItem(KEY)));
        return {
            root: section,
            sub(text, warn) {
                if (small.textContent !== text) small.textContent = text;
                small.classList.toggle('warn', !!warn);
            }
        };
    }
    Studio.tools = { add, open: (key) => toggle(key, true) };

    // A menu of a tool closes with a choice, a click beside it, or Escape.
    const menus = () => document.querySelectorAll('#conStage .con-menu[open]');
    document.addEventListener('click', (e) => {
        for (const m of menus())
            if (!m.contains(e.target) || e.target.closest('.con-pop button')) m.open = false;
    });
    document.addEventListener('keydown', (e) => {
        if (e.key !== 'Escape') return;
        for (const m of menus()) {
            m.open = false;
            m.querySelector('summary').focus();
        }
    });

    // The grip above the log.
    const grip = $('conGrip');
    const log = $('cLog');
    function setLog(h) {
        log.style.height = logHeight(h, $('consoleView').clientHeight || root.innerHeight) + 'px';
    }
    const keep = () => localStorage.setItem(LOG_KEY, String(parseInt(log.style.height, 10)));
    const kept = () => localStorage.getItem(LOG_KEY) && setLog(localStorage.getItem(LOG_KEY));
    kept();
    root.addEventListener('resize', kept); // never more than half of the view
    grip.addEventListener('pointerdown', (e) => {
        const from = e.clientY + log.offsetHeight;
        const move = (m) => setLog(from - m.clientY);
        grip.setPointerCapture(e.pointerId);
        grip.addEventListener('pointermove', move);
        grip.addEventListener(
            'lostpointercapture',
            () => {
                grip.removeEventListener('pointermove', move);
                if (log.style.height) keep();
            },
            { once: true }
        );
    });
    grip.addEventListener('keydown', (e) => {
        const step = { ArrowUp: 17, ArrowDown: -17 }[e.key];
        if (!step) return;
        e.preventDefault();
        setLog(log.offsetHeight + step);
        keep();
    });
})(typeof window !== 'undefined' ? window : globalThis);
