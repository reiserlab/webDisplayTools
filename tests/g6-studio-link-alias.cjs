/**
 * Preload for tests/test-g6-studio-link.js (node --require): a test file of the shared
 * link that asks for js/arena-link.js gets G6 Studio's own copy, js/g6-studio-link.js.
 * So the shared link's own tests run against the copy, unchanged.
 *
 * At exit it writes one line to stderr with how often the copy was handed out; the
 * caller fails when that is zero (the test would have run against the shared file).
 * Not a test itself: the name does not match tests/test-*.
 */
'use strict';
const Module = require('module');
const path = require('path');

const shared = path.join(__dirname, '..', 'js', 'arena-link.js');
const copy = path.join(__dirname, '..', 'js', 'g6-studio-link.js');
let handedOut = 0;

const resolve = Module._resolveFilename;
Module._resolveFilename = function (request, ...rest) {
    const found = resolve.call(this, request, ...rest);
    if (found === shared) {
        handedOut++;
        return copy;
    }
    return found;
};

process.on('exit', () => {
    process.stderr.write(
        '\nG6-LINK-ALIAS handed out js/g6-studio-link.js ' + handedOut + ' time(s)\n'
    );
});
