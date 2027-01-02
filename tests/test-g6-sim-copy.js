/** The simulated controller in sim/ is the copy that sim/firmware.json names. */
'use strict';
const crypto = require('crypto');
const fs = require('fs');
const path = require('path');
const dir = path.join(__dirname, '..', 'sim');
const record = JSON.parse(fs.readFileSync(path.join(dir, 'firmware.json'), 'utf8'));
let failed = 0;
function check(what, ok) {
    if (!ok) failed++;
    console.log((ok ? 'PASS  ' : 'FAIL  ') + what);
}
check('a full firmware commit is named', /^[0-9a-f]{40}$/.test(record.commit));
check('three files', Object.keys(record.sha256).length === 3);
for (const [name, want] of Object.entries(record.sha256)) {
    const got = crypto
        .createHash('sha256')
        .update(fs.readFileSync(path.join(dir, name)))
        .digest('hex');
    check(name + ' is the recorded file (pixi run refresh-sim changes both)', got === want);
}
process.exit(failed ? 1 : 0);
