/**
 * sim/card.js: small pattern files for the card of the simulated controller, made with
 * js/pat-encoder.js. The controller itself is the firmware's (sim/README.md).
 * G6SimCard.patterns(PatEncoder, rows, cols) → [{ name, bytes, frames, rows }]
 */
(function () {
    'use strict';
    function patterns(PatEncoder, rows, cols) {
        const C = cols * 20;
        const make = (name, numFrames, level, stored, patRows) => {
            const nRows = patRows || rows;
            const R = nRows * 20;
            const frames = [];
            for (let f = 0; f < numFrames; f++) {
                const g = new Uint8Array(R * C);
                for (let r = 0; r < R; r++)
                    for (let c = 0; c < C; c++) g[r * C + c] = level(f, r, c);
                frames.push(g);
            }
            const buf = PatEncoder.encode({
                generation: 'G6',
                gs_val: 16,
                numFrames,
                rowCount: nRows,
                colCount: cols,
                pixelRows: R,
                pixelCols: C,
                frames,
                stretchValues: new Array(numFrames).fill(stored)
            });
            return { name, bytes: new Uint8Array(buf), frames: numFrames, rows: nRows };
        };
        return [
            make('001_grating_20px.pat', 20, (f, r, c) => ((c + f) % 20 < 10 ? 15 : 0), 0),
            make('002_bar_4px.pat', 16, (f, r, c) => ((c + 4 * f) % 64 < 4 ? 15 : 0), 2),
            // stands for an old file that stores a duty
            make('003_old_duty_file.pat', 4, (f, r) => ((r + f) % 8 < 4 ? 15 : 0), 128),
            // Two more panel rows than the controller drives. Each panel row has its own
            // level (row 1 = 1, row 2 = 2, ...), and one bright column moves with the frame.
            make(
                '004_tall_' + (rows + 2) + 'x' + cols + '.pat',
                8,
                (f, r, c) => ((c + 5 * f) % 40 < 5 ? 15 : 1 + Math.floor(r / 20)),
                0,
                rows + 2
            )
        ];
    }
    const api = { patterns };
    if (typeof module !== 'undefined' && module.exports) module.exports = api;
    if (typeof window !== 'undefined') window.G6SimCard = api;
})();
