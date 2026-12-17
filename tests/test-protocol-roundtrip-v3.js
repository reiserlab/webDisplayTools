#!/usr/bin/env node
/**
 * Protocol v3 Roundtrip Tests
 *
 * Phase 1 gate: round-trip the two canonical v3 YAMLs from origin/version3
 * @ 649d7ef, plus all coverage-gap fixtures, preserving anchors and comments.
 *
 * MATLAB-side cross-check (Phase 1 gate item 4) lives in a separate manual
 * script (docs/development/v3-matlab-validation.md and Phase 8 work);
 * see README at top of that doc.
 *
 * Run via:
 *   node tests/test-protocol-roundtrip-v3.js
 *   npm run test:protocol-v3
 *
 * Exit code 0 = all passed, 1 = failures.
 */

'use strict';

const fs = require('fs');
const path = require('path');

const {
    parseV3Protocol,
    generateV3Protocol,
    validateReferences,
    collectBlockingErrors,
    collectExportWarnings,
    unsupportedRequires,
    V3ParseError,
    docSet,
    docDelete,
    docInsertCommand,
    docMoveCommand,
    docInsertCondition,
    docCloneCondition,
    docAppendSequenceEntry,
    docInsertSequenceEntry,
    docMoveSequenceEntry,
    docRemoveSequenceEntry,
    docReplaceSequenceEntry,
    docInsertTrialInBlock,
    docMoveTrialInBlock,
    docRemoveTrialFromBlock,
    docSetPluginCommandHead,
    docAddPluginParam,
    docDeletePluginParam,
    nodeIsAliasAt,
    aliasNameAt,
    // Phase 5 — anchor lifecycle
    docCreateVariable,
    docDeleteVariable,
    docRenameVariable,
    docSetVariableValue,
    docBindToAnchor,
    docUnbindAnchor,
    findAliasesTo,
    variableIsComplex,
    isValidAnchorName,
    anchorExists,
    // D4 (Milestone 1) — node-based section + splice helpers
    ensureTopLevelSection,
    docInsertConditionNode,
    docInsertVariableNode,
    docInsertPluginNode,
    docRemovePlugin,
    parseRigYAMLText
} = require('../js/protocol-yaml-v3.js');

const {
    findPluginDefByClass,
    getCommandsForClass,
    getV3PluginCommands,
    listV3PluginNames,
    getV3CommandParams,
    clampToSchema,
    createPluginEntry,
    LOG_PLUGIN,
    mapRigPluginToBuiltin,
    deriveRigPlugins,
    diffRigVsProtocol,
    parseRigIo,
    RIG_IO_ROLES
} = require('../js/plugin-registry.js');

// D4 — cross-document primitives (M1) + staging/commit pipeline (M2)
const {
    collectAliasReferences,
    resolveAlias,
    cloneNodeAcrossDocs,
    yamlNodeStructuralEquals,
    sortedJson,
    V3ImportError,
    derivePrefix,
    detectDuplicateAnchors,
    suggestUniqueName,
    createStagingBuffer,
    addToStaging,
    removeFromStaging,
    setStagingPrefix,
    setItemTargetName,
    setAnchorPlannedName,
    setPluginPlannedName,
    validateStaging,
    commitStaging
} = require('../js/v3-import.js');

// yaml@2 itself (for building raw source docs in import tests). Loaded from the
// vendored browser build — the same file the browser uses via its import map — so
// the suite needs no npm install. require() of an ES module needs Node >= 22.12
// (pinned in pixi.toml).
const YAML = require('../js/vendor/yaml/browser/dist/index.js');

// ─── Counters & helpers ─────────────────────────────────────────────────────

let totalTests = 0;
let passedTests = 0;
let failedTests = [];

function pass(label, detail) {
    totalTests++;
    passedTests++;
    console.log('  \x1b[32m✓\x1b[0m ' + label + (detail ? ' — ' + detail : ''));
}

function fail(label, detail) {
    totalTests++;
    failedTests.push(label);
    console.log('  \x1b[31m✗\x1b[0m ' + label + (detail ? ' — ' + detail : ''));
}

function check(label, actual, expected) {
    if (actual === expected) {
        pass(label, JSON.stringify(actual));
    } else {
        fail(label, 'got ' + JSON.stringify(actual) + ', expected ' + JSON.stringify(expected));
    }
}

function checkTrue(label, condition, detail) {
    if (condition) pass(label, detail);
    else fail(label, detail || 'expected truthy');
}

function checkThrows(label, fn, expectedCode) {
    try {
        fn();
        fail(label, 'expected throw with code ' + expectedCode + ', but did not throw');
    } catch (e) {
        if (expectedCode && e.code !== expectedCode) {
            fail(label, 'threw with code ' + e.code + ', expected ' + expectedCode);
        } else {
            pass(label, e.code + ': ' + e.message.slice(0, 80));
        }
    }
}

function dropDoc(experiment) {
    // For deep-equal comparisons: strip the YAML.Document handle (which holds
    // CST nodes that aren't JSON-serializable in a stable way).
    const { _doc, ...rest } = experiment;
    return rest;
}

function readFixture(name) {
    return fs.readFileSync(path.join(__dirname, 'fixtures', name), 'utf8');
}

// ─── Test Suite 1: Canonical round-trip (Phase 1 gate, priority 1) ──────────
console.log('\n--- Suite 1: Canonical round-trip ---');

for (const fname of ['v3_canonical_a.yaml', 'v3_canonical_b.yaml']) {
    const text = readFixture(fname);
    const exp1 = parseV3Protocol(text);
    const regen = generateV3Protocol(exp1);
    const exp2 = parseV3Protocol(regen);

    check(fname + ': version', exp1.version, 3);
    check(fname + ': conditions count', exp1.conditions.length, 11);
    check(fname + ': sequence length', exp1.sequence.length, 4);
    check(fname + ': sequence[0].kind', exp1.sequence[0].kind, 'ref');
    check(fname + ': sequence[2].kind', exp1.sequence[2].kind, 'block');
    check(fname + ': variables count', exp1.variables.length, 4);

    const refs = validateReferences(exp1);
    checkTrue(
        fname + ': all references resolve',
        refs.ok,
        refs.ok ? 'all bare refs + trials + intertrials resolve' : refs.errors.join('; ')
    );

    // Data-model deep equality (modulo _doc)
    checkTrue(
        fname + ': parse → generate → parse data model stable',
        JSON.stringify(dropDoc(exp1)) === JSON.stringify(dropDoc(exp2))
    );

    // Anchor & alias survival in regenerated YAML text
    for (const anchorName of ['dur_long', 'dur_short', 'color_command', 'color_power']) {
        checkTrue(
            fname + ': anchor "' + anchorName + '" defined in regen',
            regen.includes('&' + anchorName)
        );
        checkTrue(
            fname + ': anchor "' + anchorName + '" referenced as alias in regen',
            regen.includes('*' + anchorName)
        );
    }

    // Comment survival
    const origComments = text.split('\n').filter((l) => l.trimStart().startsWith('#')).length;
    const regenComments = regen.split('\n').filter((l) => l.trimStart().startsWith('#')).length;
    checkTrue(
        fname + ': comment lines preserved',
        regenComments === origComments,
        'orig=' + origComments + ', regen=' + regenComments
    );
}

// ─── Test Suite 2: Coverage-gap fixtures ────────────────────────────────────
console.log('\n--- Suite 2: Coverage-gap fixtures ---');

const coverageFixtures = [
    'v3_multi_block.yaml',
    'v3_no_randomize.yaml',
    'v3_no_variables.yaml',
    'v3_no_intertrial.yaml',
    'v3_consecutive_refs.yaml',
    'v3_future_keys.yaml',
    'v3_plugin_config.yaml',
    'v3_full_experiment.yaml'
];

for (const fname of coverageFixtures) {
    const text = readFixture(fname);
    let exp1;
    try {
        exp1 = parseV3Protocol(text);
        pass(fname + ': parses cleanly');
    } catch (e) {
        fail(fname + ': parse failed', e.message);
        continue;
    }
    const regen = generateV3Protocol(exp1);
    const exp2 = parseV3Protocol(regen);
    checkTrue(
        fname + ': round-trip data model stable',
        JSON.stringify(dropDoc(exp1)) === JSON.stringify(dropDoc(exp2))
    );
    const refs = validateReferences(exp1);
    checkTrue(fname + ': references resolve', refs.ok, refs.ok ? '' : refs.errors.join('; '));
}

// ─── Test Suite 3: Multi-block fixture — structural details ─────────────────
console.log('\n--- Suite 3: Multi-block structural checks ---');

{
    const exp = parseV3Protocol(readFixture('v3_multi_block.yaml'));
    check('multi_block: sequence length', exp.sequence.length, 5);
    check('multi_block: seq[0] is bare ref', exp.sequence[0].kind, 'ref');
    check('multi_block: seq[1] is block', exp.sequence[1].kind, 'block');
    check('multi_block: block "pretest" reps', exp.sequence[1].repetitions, 1);
    check('multi_block: block "training" reps', exp.sequence[2].repetitions, 4);
    check('multi_block: block "training" randomize', exp.sequence[2].randomize, true);
    check('multi_block: block "training" intertrial', exp.sequence[2].intertrial, 'baseline');
    check(
        'multi_block: block "posttest" randomize defaults false',
        exp.sequence[3].randomize,
        false
    );
}

// ─── Test Suite 4: Future-keys passthrough ──────────────────────────────────
console.log('\n--- Suite 4: Forward-compat unknown-keys passthrough ---');

{
    const exp = parseV3Protocol(readFixture('v3_future_keys.yaml'));
    const block = exp.sequence[0];
    check('future_keys: block has known keys', block.kind, 'block');
    checkTrue(
        'future_keys: retry_on_fail preserved in _unknownKeys',
        block._unknownKeys && typeof block._unknownKeys.retry_on_fail === 'object'
    );
    checkTrue(
        'future_keys: abort_if preserved in _unknownKeys',
        block._unknownKeys && typeof block._unknownKeys.abort_if === 'string'
    );

    const regen = generateV3Protocol(exp);
    checkTrue('future_keys: retry_on_fail survives in regen YAML', regen.includes('retry_on_fail'));
    checkTrue('future_keys: abort_if survives in regen YAML', regen.includes('abort_if'));
    checkTrue(
        'future_keys: max_retries_per_trial nested value survives',
        regen.includes('max_retries_per_trial')
    );
}

// ─── Test Suite 5: Plugin config & params ──────────────────────────────────
console.log('\n--- Suite 5: Plugin config and command params ---');

{
    const exp = parseV3Protocol(readFixture('v3_plugin_config.yaml'));
    check('plugin_config: plugin count', exp.plugins.length, 2);
    check('plugin_config: camera plugin name', exp.plugins[0].name, 'camera');
    check('plugin_config: camera config.frame_rate', exp.plugins[0].config.frame_rate, 150);
    check('plugin_config: camera config.video_format', exp.plugins[0].config.video_format, 'avi');
    check('plugin_config: backlight config.port', exp.plugins[1].config.port, 'COM5');

    // Plugin command with params
    const setupCond = exp.conditions.find((c) => c.name === 'setup');
    checkTrue('plugin_config: setup condition found', !!setupCond);
    const irPower = setupCond.commands.find((c) => c.command_name === 'setIRLEDPower');
    checkTrue('plugin_config: setIRLEDPower command found', !!irPower);
    check('plugin_config: setIRLEDPower power param', irPower.params.power, 50);
}

// ─── Test Suite 6: Variables — types & order ────────────────────────────────
console.log('\n--- Suite 6: Variables (anchors) types and order ---');

{
    const exp = parseV3Protocol(readFixture('v3_canonical_a.yaml'));
    check('variables: count', exp.variables.length, 4);
    check('variables: order[0].name', exp.variables[0].name, 'dur_long');
    check('variables: order[0].value (number)', exp.variables[0].value, 10);
    check('variables: order[2].name', exp.variables[2].name, 'color_command');
    check('variables: order[2].value (string)', exp.variables[2].value, 'setRedLEDPower');
}

// ─── Test Suite 7: Validation error cases ───────────────────────────────────
console.log('\n--- Suite 7: Validation error cases ---');

checkThrows('rejects version: 1', () => parseV3Protocol('version: 1\nfoo: bar\n'), 'WRONG_VERSION');

checkThrows('rejects version: 2', () => parseV3Protocol('version: 2\nfoo: bar\n'), 'WRONG_VERSION');

checkThrows(
    'rejects missing rig',
    () =>
        parseV3Protocol(
            'version: 3\nexperiment_info: {name: x}\nexperiment: [foo]\nconditions: [{name: foo, commands: []}]\n'
        ),
    'INVALID_SCHEMA'
);

checkThrows(
    'rejects empty experiment',
    () =>
        parseV3Protocol(
            'version: 3\nexperiment_info: {name: x}\nrig: "/tmp/r.yaml"\nexperiment: []\nconditions: [{name: foo, commands: []}]\n'
        ),
    'INVALID_SCHEMA'
);

// Unknown command types passthrough (forward-compat) — preserves type and all
// fields so future MATLAB additions (branch, loop, etc.) round-trip safely.
{
    const yaml =
        [
            'version: 3',
            'experiment_info: {name: x}',
            'rig: "/tmp/r.yaml"',
            'experiment: [foo]',
            'conditions:',
            '  - name: foo',
            '    commands:',
            '      - {type: "branch", condition: "x > 0", goto: "next"}',
            '      - {type: "wait", duration: 1}'
        ].join('\n') + '\n';
    const exp = parseV3Protocol(yaml);
    const cmds = exp.conditions[0].commands;
    check('passthrough: unknown type preserved', cmds[0].type, 'branch');
    checkTrue('passthrough: _rawUnknownType flag set', !!cmds[0]._rawUnknownType);
    check('passthrough: extra field condition preserved', cmds[0].condition, 'x > 0');
    check('passthrough: extra field goto preserved', cmds[0].goto, 'next');
    check('passthrough: subsequent known command still parses', cmds[1].type, 'wait');

    // Round-trip via _doc.toString preserves unknown fields verbatim
    const regen = generateV3Protocol(exp);
    checkTrue('passthrough: "branch" survives in regen YAML', regen.includes('branch'));
    checkTrue(
        'passthrough: extra fields survive in regen YAML',
        regen.includes('condition') && regen.includes('goto')
    );

    const reparsed = parseV3Protocol(regen);
    const branch2 = reparsed.conditions[0].commands[0];
    check('passthrough: reparse preserves type', branch2.type, 'branch');
    check('passthrough: reparse preserves condition', branch2.condition, 'x > 0');
    check('passthrough: reparse preserves goto', branch2.goto, 'next');
}

// Still reject malformed commands — missing type entirely
checkThrows(
    'rejects command with no type field',
    () =>
        parseV3Protocol(
            [
                'version: 3',
                'experiment_info: {name: x}',
                'rig: "/tmp/r.yaml"',
                'experiment: [foo]',
                'conditions:',
                '  - name: foo',
                '    commands:',
                '      - {duration: 1}'
            ].join('\n') + '\n'
        ),
    'INVALID_SCHEMA'
);

// Still reject malformed commands — non-string type (number, bool, null)
checkThrows(
    'rejects command with non-string type',
    () =>
        parseV3Protocol(
            [
                'version: 3',
                'experiment_info: {name: x}',
                'rig: "/tmp/r.yaml"',
                'experiment: [foo]',
                'conditions:',
                '  - name: foo',
                '    commands:',
                '      - {type: 42, duration: 1}'
            ].join('\n') + '\n'
        ),
    'INVALID_SCHEMA'
);

// Reference validation catches dangling refs (returns errors, doesn't throw)
{
    const exp = parseV3Protocol(
        [
            'version: 3',
            'experiment_info: {name: x}',
            'rig: "/tmp/r.yaml"',
            'experiment: ["nonexistent"]',
            'conditions:',
            '  - name: foo',
            '    commands:',
            '      - {type: "wait", duration: 1}'
        ].join('\n') + '\n'
    );
    const refs = validateReferences(exp);
    check('validateReferences: dangling ref detected (ok=false)', refs.ok, false);
    checkTrue(
        'validateReferences: error message mentions "nonexistent"',
        refs.errors.some((e) => e.includes('nonexistent'))
    );
}

// Duplicate condition names
{
    const exp = parseV3Protocol(
        [
            'version: 3',
            'experiment_info: {name: x}',
            'rig: "/tmp/r.yaml"',
            'experiment: ["foo"]',
            'conditions:',
            '  - name: foo',
            '    commands: [{type: "wait", duration: 1}]',
            '  - name: foo',
            '    commands: [{type: "wait", duration: 2}]'
        ].join('\n') + '\n'
    );
    const refs = validateReferences(exp);
    check('validateReferences: duplicate condition name detected', refs.ok, false);
    checkTrue(
        'validateReferences: error message mentions "Duplicate"',
        refs.errors.some((e) => e.includes('Duplicate'))
    );
}

// ─── Test Suite 8b: Full-experiment fixture (Lisa, 2026-05-26) ──────────────
console.log("\n--- Suite 8b: Lisa's full_experiment_test_v3 fixture ---");

{
    const text = readFixture('v3_full_experiment.yaml');
    const exp = parseV3Protocol(text);
    check('full_exp: version', exp.version, 3);
    check('full_exp: conditions count', exp.conditions.length, 15);
    check('full_exp: variables count', exp.variables.length, 6);
    check('full_exp: sequence length', exp.sequence.length, 6);
    check('full_exp: seq[0] bare ref', exp.sequence[0].kind, 'ref');
    check('full_exp: seq[4] is block', exp.sequence[4].kind, 'block');
    check('full_exp: main block trials', exp.sequence[4].trials.length, 9);
    check('full_exp: main block reps', exp.sequence[4].repetitions, 3);
    check('full_exp: main block randomize', exp.sequence[4].randomize, false);
    check('full_exp: main block intertrial', exp.sequence[4].intertrial, 'intertrial');
    check('full_exp: seq[5] bare ref "shutdown"', exp.sequence[5].condition_name, 'shutdown');

    const refs = validateReferences(exp);
    checkTrue('full_exp: all references resolve', refs.ok, refs.ok ? '' : refs.errors.join('; '));

    // Anchor survival (variable names from Lisa's fixture)
    const regen = generateV3Protocol(exp);
    for (const anchor of [
        'IR_power',
        'trial_dur',
        'fr_rate',
        'led_power',
        'baseline_wait',
        'inter_wait'
    ]) {
        checkTrue('full_exp: anchor &' + anchor + ' in regen', regen.includes('&' + anchor));
        checkTrue('full_exp: alias *' + anchor + ' in regen', regen.includes('*' + anchor));
    }
}

// ─── Test Suite 8: Numeric type preservation ────────────────────────────────
console.log('\n--- Suite 8: Numeric type preservation ---');

{
    const exp = parseV3Protocol(readFixture('v3_canonical_a.yaml'));
    const block = exp.sequence[2];
    check('numeric: block.repetitions is number', typeof block.repetitions, 'number');
    check('numeric: block.repetitions value', block.repetitions, 3);

    const arenaCheck = exp.conditions.find((c) => c.name === 'arena check');
    const waitCmd = arenaCheck.commands.find((c) => c.type === 'wait');
    check('numeric: wait.duration is number', typeof waitCmd.duration, 'number');
    check('numeric: wait.duration value', waitCmd.duration, 3);

    // Variable value (number)
    check('numeric: variable dur_long is number', typeof exp.variables[0].value, 'number');
    check('numeric: variable color_power value', exp.variables[3].value, 5);
}

// ─── Test Suite 9: Editing — docSet, alias detection, comment survival ─────
console.log('\n--- Suite 9: docSet edits + alias detection ---');

{
    // 1. Edit a wait.duration in canonical_a and verify it round-trips.
    const orig = readFixture('v3_canonical_a.yaml');
    const exp = parseV3Protocol(orig);

    // Find condition "arena check" and its wait command
    const condIdx = exp.conditions.findIndex((c) => c.name === 'arena check');
    checkTrue('edit: arena check condition found', condIdx >= 0);
    const cmdIdx = exp.conditions[condIdx].commands.findIndex((c) => c.type === 'wait');
    checkTrue('edit: wait command found in arena check', cmdIdx >= 0);

    const oldDur = exp.conditions[condIdx].commands[cmdIdx].duration;
    check('edit: pre-edit wait.duration', oldDur, 3);

    // docSet to change the duration to 7
    docSet(exp, ['conditions', condIdx, 'commands', cmdIdx, 'duration'], 7);

    // JS model mirrored
    check('edit: JS model updated', exp.conditions[condIdx].commands[cmdIdx].duration, 7);

    // YAML emit contains the new value, not the old one (in the right place)
    const regen = generateV3Protocol(exp);
    const reparsed = parseV3Protocol(regen);
    check(
        'edit: reparsed wait.duration is 7',
        reparsed.conditions[condIdx].commands[cmdIdx].duration,
        7
    );

    // Comments survive the edit (count check)
    const origComments = orig.split('\n').filter((l) => l.trimStart().startsWith('#')).length;
    const regenComments = regen.split('\n').filter((l) => l.trimStart().startsWith('#')).length;
    checkTrue(
        'edit: comment count preserved through edit',
        origComments === regenComments,
        'orig=' + origComments + ', after-edit=' + regenComments
    );

    // Other anchors/aliases still intact in the regen
    checkTrue('edit: anchor &dur_long still in regen', regen.includes('&dur_long'));
    checkTrue('edit: alias *dur_long still in regen', regen.includes('*dur_long'));
}

{
    // 2. Alias detection — arena check's wait is *dur_short (alias);
    // start light and camera's wait is literal 0.5.
    const exp = parseV3Protocol(readFixture('v3_canonical_a.yaml'));

    const arenaCheckIdx = exp.conditions.findIndex((c) => c.name === 'arena check');
    const arenaWaitIdx = exp.conditions[arenaCheckIdx].commands.findIndex((c) => c.type === 'wait');
    const aliasPath = ['conditions', arenaCheckIdx, 'commands', arenaWaitIdx, 'duration'];

    checkTrue('alias: nodeIsAliasAt detects *dur_short binding', nodeIsAliasAt(exp, aliasPath));
    check('alias: aliasNameAt returns "dur_short"', aliasNameAt(exp, aliasPath), 'dur_short');

    const litCond = exp.conditions.find((c) => c.name === 'start light and camera');
    const litCondIdx = exp.conditions.indexOf(litCond);
    const litWaitIdx = litCond.commands.findIndex((c) => c.type === 'wait');
    const literalPath = ['conditions', litCondIdx, 'commands', litWaitIdx, 'duration'];

    check('alias: literal scalar returns null aliasName', aliasNameAt(exp, literalPath), null);
    checkTrue('alias: literal scalar is NOT detected as alias', !nodeIsAliasAt(exp, literalPath));
}

{
    // 3. Edit a string field (controller.command_name) — string round-trip
    const exp = parseV3Protocol(readFixture('v3_canonical_a.yaml'));
    const condIdx = exp.conditions.findIndex((c) => c.name === 'arena check');
    const ctrlIdx = exp.conditions[condIdx].commands.findIndex((c) => c.type === 'controller');
    docSet(exp, ['conditions', condIdx, 'commands', ctrlIdx, 'command_name'], 'allOff');
    check(
        'edit: string field JS model',
        exp.conditions[condIdx].commands[ctrlIdx].command_name,
        'allOff'
    );
    const reparsed = parseV3Protocol(generateV3Protocol(exp));
    check(
        'edit: string field reparsed',
        reparsed.conditions[condIdx].commands[ctrlIdx].command_name,
        'allOff'
    );
}

{
    // 4. Block property edits — repetitions, randomize, intertrial set + delete
    const exp = parseV3Protocol(readFixture('v3_canonical_a.yaml'));
    const blockIdx = exp.sequence.findIndex((e) => e.kind === 'block');
    checkTrue('block edit: block found in canonical_a sequence', blockIdx >= 0);

    docSet(exp, ['experiment', blockIdx, 'repetitions'], 5);
    docSet(exp, ['experiment', blockIdx, 'randomize'], false);
    check('block edit: JS reps mirrored', exp.sequence[blockIdx].repetitions, 5);
    check('block edit: JS randomize mirrored', exp.sequence[blockIdx].randomize, false);

    const reparsed = parseV3Protocol(generateV3Protocol(exp));
    check('block edit: reps round-trip', reparsed.sequence[blockIdx].repetitions, 5);
    check('block edit: randomize round-trip', reparsed.sequence[blockIdx].randomize, false);
}

{
    // 5. docDelete — clear block intertrial back to "none"
    const exp = parseV3Protocol(readFixture('v3_canonical_a.yaml'));
    const blockIdx = exp.sequence.findIndex((e) => e.kind === 'block');
    check('delete: pre-delete intertrial', exp.sequence[blockIdx].intertrial, 'intertrial');

    docDelete(exp, ['experiment', blockIdx, 'intertrial']);
    check('delete: JS intertrial cleared to null', exp.sequence[blockIdx].intertrial, null);

    const regen = generateV3Protocol(exp);
    checkTrue(
        'delete: intertrial line removed from YAML',
        !regen.includes('intertrial: "intertrial"')
    );
    const reparsed = parseV3Protocol(regen);
    check('delete: reparsed intertrial is null', reparsed.sequence[blockIdx].intertrial, null);
    // Anchors/comments still intact through a delete
    checkTrue('delete: &dur_long preserved', regen.includes('&dur_long'));
    checkTrue('delete: comment block preserved', regen.includes('# EXPERIMENT METADATA'));
}

{
    // 6. Block name — set and clear
    const exp = parseV3Protocol(readFixture('v3_canonical_a.yaml'));
    const blockIdx = exp.sequence.findIndex((e) => e.kind === 'block');
    check('block name: pre-edit', exp.sequence[blockIdx].name, 'main block');

    docSet(exp, ['experiment', blockIdx, 'name'], 'renamed block');
    check('block name: set JS', exp.sequence[blockIdx].name, 'renamed block');
    let reparsed = parseV3Protocol(generateV3Protocol(exp));
    check('block name: set round-trip', reparsed.sequence[blockIdx].name, 'renamed block');

    docDelete(exp, ['experiment', blockIdx, 'name']);
    check('block name: clear JS', exp.sequence[blockIdx].name, null);
    reparsed = parseV3Protocol(generateV3Protocol(exp));
    check('block name: clear round-trip', reparsed.sequence[blockIdx].name, null);
}

// ─── Test Suite 10: v3 plugin-registry lookups ──────────────────────────────
console.log('\n--- Suite 10: v3 plugin registry (class-based lookup + log) ---');

{
    // findPluginDefByClass — finds DAQ, Bias; returns null for unknown
    check(
        'registry: findPluginDefByClass(DAQThermometerPlugin)',
        findPluginDefByClass('DAQThermometerPlugin')?.name,
        'temperature'
    );
    check(
        'registry: findPluginDefByClass(BiasPlugin)',
        findPluginDefByClass('BiasPlugin')?.name,
        'camera'
    );
    check(
        'registry: findPluginDefByClass(LEDControllerPlugin)',
        findPluginDefByClass('LEDControllerPlugin')?.name,
        'backlight'
    );
    check('registry: findPluginDefByClass(Unknown) is null', findPluginDefByClass('Nope'), null);
    check('registry: findPluginDefByClass(undef) is null', findPluginDefByClass(undefined), null);
}

{
    // DAQ commands & log plugin shape
    const daqCmds = getCommandsForClass('DAQThermometerPlugin');
    check('registry: DAQ has 4 commands', Object.keys(daqCmds).length, 4);
    checkTrue('registry: DAQ.startContinuousLogging defined', !!daqCmds.startContinuousLogging);
    checkTrue('registry: DAQ.stopContinuousLogging defined', !!daqCmds.stopContinuousLogging);
    checkTrue('registry: DAQ.get_temperature defined', !!daqCmds.get_temperature);
    checkTrue('registry: DAQ.log_temperature defined', !!daqCmds.log_temperature);

    check('registry: LOG_PLUGIN.name', LOG_PLUGIN.name, 'log');
    check('registry: LOG_PLUGIN has 1 command', Object.keys(LOG_PLUGIN.commands).length, 1);
    check(
        'registry: LOG_PLUGIN.log.params.message.required',
        LOG_PLUGIN.commands.log.params.message.required,
        true
    );
    check(
        'registry: LOG_PLUGIN.log.params.level default',
        LOG_PLUGIN.commands.log.params.level.default,
        'INFO'
    );
}

{
    // Class-based resolution within a parsed experiment (canonical_a has camera + backlight)
    const exp = parseV3Protocol(readFixture('v3_canonical_a.yaml'));

    // listV3PluginNames includes the user's declared names + "log" at the end
    const names = listV3PluginNames(exp);
    check('lookup: list ends with "log"', names[names.length - 1], 'log');
    checkTrue('lookup: list includes camera', names.includes('camera'));
    checkTrue('lookup: list includes backlight', names.includes('backlight'));

    // getV3PluginCommands resolves via matlab.class
    const camCmds = getV3PluginCommands(exp, 'camera');
    checkTrue('lookup: camera resolves to BiasPlugin commands', !!camCmds.startRecording);
    checkTrue('lookup: camera has getTimestamp', !!camCmds.getTimestamp);

    const blCmds = getV3PluginCommands(exp, 'backlight');
    checkTrue('lookup: backlight resolves to LEDControllerPlugin commands', !!blCmds.setIRLEDPower);
    checkTrue('lookup: backlight has setRedLEDPower', !!blCmds.setRedLEDPower);

    // "log" always available even without declaration
    const logCmds = getV3PluginCommands(exp, 'log');
    checkTrue('lookup: "log" returns LOG_PLUGIN.commands', !!logCmds.log);

    // Unknown plugin name returns empty (designer should disable the picker)
    const noCmds = getV3PluginCommands(exp, 'nonexistent');
    check('lookup: unknown plugin name returns empty map', Object.keys(noCmds).length, 0);
}

{
    // User can name a plugin anything — class-based lookup still resolves it
    const customYaml =
        [
            'version: 3',
            'experiment_info: {name: x}',
            'rig: "/tmp/r.yaml"',
            'plugins:',
            '  - name: my_cam',
            '    type: class',
            '    matlab: {class: BiasPlugin}',
            'experiment: [setup]',
            'conditions:',
            '  - name: setup',
            '    commands: [{type: wait, duration: 1}]'
        ].join('\n') + '\n';
    const exp = parseV3Protocol(customYaml);
    const cmds = getV3PluginCommands(exp, 'my_cam');
    checkTrue('custom name: my_cam resolves Bias commands via class', !!cmds.startRecording);
    check(
        'custom name: listV3PluginNames returns ["my_cam", "log"]',
        JSON.stringify(listV3PluginNames(exp)),
        '["my_cam","log"]'
    );
}

{
    // getV3CommandParams routes controller, plugin, log all correctly
    const exp = parseV3Protocol(readFixture('v3_canonical_a.yaml'));

    const ctrlParams = getV3CommandParams(exp, 'controller', null, 'trialParams');
    checkTrue('params: controller.trialParams has pattern param', !!ctrlParams?.pattern);

    const startRec = getV3CommandParams(exp, 'plugin', 'camera', 'startRecording');
    checkTrue('params: plugin camera.startRecording has filename param', !!startRec?.filename);

    const logParams = getV3CommandParams(exp, 'plugin', 'log', 'log');
    checkTrue(
        'params: plugin log.log has message + level',
        !!logParams?.message && !!logParams?.level
    );

    const nope = getV3CommandParams(exp, 'plugin', 'camera', 'bogusCommand');
    check('params: unknown plugin command returns null', nope, null);
}

// ─── Test Suite 10b: Block `repetitions` validation ────────────────────────
console.log('\n--- Suite 10b: repetitions validation ---');

function v3WithReps(repsLiteral) {
    return (
        [
            'version: 3',
            'experiment_info: {name: x}',
            'rig: "/tmp/r.yaml"',
            'experiment:',
            '  - name: blk',
            '    trials: [c]',
            '    repetitions: ' + repsLiteral,
            'conditions:',
            '  - name: c',
            '    commands: [{type: wait, duration: 1}]'
        ].join('\n') + '\n'
    );
}

checkThrows('reps validation: rejects 0', () => parseV3Protocol(v3WithReps('0')), 'INVALID_SCHEMA');
checkThrows(
    'reps validation: rejects -1',
    () => parseV3Protocol(v3WithReps('-1')),
    'INVALID_SCHEMA'
);
checkThrows(
    'reps validation: rejects 1.5',
    () => parseV3Protocol(v3WithReps('1.5')),
    'INVALID_SCHEMA'
);
checkThrows(
    'reps validation: rejects non-numeric string',
    () => parseV3Protocol(v3WithReps('"three"')),
    'INVALID_SCHEMA'
);

{
    // Positive integer accepted
    const exp = parseV3Protocol(v3WithReps('3'));
    check('reps validation: accepts positive integer 3', exp.sequence[0].repetitions, 3);
}
{
    // Omitted → default 1
    const yamlNoReps =
        [
            'version: 3',
            'experiment_info: {name: x}',
            'rig: "/tmp/r.yaml"',
            'experiment:',
            '  - name: blk',
            '    trials: [c]',
            'conditions:',
            '  - name: c',
            '    commands: [{type: wait, duration: 1}]'
        ].join('\n') + '\n';
    const exp = parseV3Protocol(yamlNoReps);
    check('reps validation: omitted defaults to 1', exp.sequence[0].repetitions, 1);
}

// _buildSequenceEntry (builder path used by D4 / paste-import) must mirror the
// parser's positive-integer validation, so doc/JS-mirror can't diverge.
{
    const exp = parseV3Protocol(v3WithReps('1'));
    checkThrows(
        'reps validation: builder rejects 0',
        () => docInsertSequenceEntry(exp, 0, { kind: 'block', trials: ['c'], repetitions: 0 }),
        'INVALID_SCHEMA'
    );
    checkThrows(
        'reps validation: builder rejects -2',
        () => docInsertSequenceEntry(exp, 0, { kind: 'block', trials: ['c'], repetitions: -2 }),
        'INVALID_SCHEMA'
    );
    checkThrows(
        'reps validation: builder rejects 1.5',
        () => docInsertSequenceEntry(exp, 0, { kind: 'block', trials: ['c'], repetitions: 1.5 }),
        'INVALID_SCHEMA'
    );
    checkThrows(
        'reps validation: builder rejects non-number',
        () => docInsertSequenceEntry(exp, 0, { kind: 'block', trials: ['c'], repetitions: 'two' }),
        'INVALID_SCHEMA'
    );
    // Positive integer accepted on the builder path
    docInsertSequenceEntry(exp, 0, { kind: 'block', trials: ['c'], repetitions: 4 });
    check('reps validation: builder accepts 4', exp.sequence[0].repetitions, 4);
    // Omitted accepted on the builder path (becomes default 1 on mirror)
    docInsertSequenceEntry(exp, 0, { kind: 'block', trials: ['c'] });
    check('reps validation: builder accepts omitted', exp.sequence[0].repetitions, 1);
}

// ─── Test Suite 11: docInsertCommand / docMoveCommand / delete-command ────
console.log('\n--- Suite 11: command add / move / delete ---');

{
    // Insert a new wait command in the middle of "arena check"
    const exp = parseV3Protocol(readFixture('v3_canonical_a.yaml'));
    const condIdx = exp.conditions.findIndex((c) => c.name === 'arena check');
    const before = exp.conditions[condIdx].commands.length;

    docInsertCommand(exp, condIdx, 1, { type: 'wait', duration: 0.25 });
    check('insert: JS length grew by 1', exp.conditions[condIdx].commands.length, before + 1);
    check('insert: at index 1 is the new wait', exp.conditions[condIdx].commands[1].type, 'wait');
    check('insert: duration preserved', exp.conditions[condIdx].commands[1].duration, 0.25);

    const reparsed = parseV3Protocol(generateV3Protocol(exp));
    check('insert: round-trip length', reparsed.conditions[condIdx].commands.length, before + 1);
    check(
        'insert: round-trip new command type',
        reparsed.conditions[condIdx].commands[1].type,
        'wait'
    );
    check(
        'insert: round-trip new command duration',
        reparsed.conditions[condIdx].commands[1].duration,
        0.25
    );

    // Anchors/comments still alive after insert
    const regen = generateV3Protocol(exp);
    checkTrue(
        'insert: anchors preserved',
        regen.includes('&dur_short') && regen.includes('*dur_short')
    );
    checkTrue('insert: comments preserved', regen.includes('# EXPERIMENT METADATA'));
}

{
    // Append a plugin command (uses createNode with nested params map)
    const exp = parseV3Protocol(readFixture('v3_canonical_a.yaml'));
    const condIdx = exp.conditions.findIndex((c) => c.name === 'arena check');
    const before = exp.conditions[condIdx].commands.length;
    docInsertCommand(exp, condIdx, before, {
        type: 'plugin',
        plugin_name: 'log',
        command_name: 'log',
        params: { message: 'arena check done', level: 'INFO' }
    });

    const reparsed = parseV3Protocol(generateV3Protocol(exp));
    const appended = reparsed.conditions[condIdx].commands[before];
    check('insert plugin: type', appended.type, 'plugin');
    check('insert plugin: plugin_name', appended.plugin_name, 'log');
    check('insert plugin: command_name', appended.command_name, 'log');
    check('insert plugin: params.message', appended.params.message, 'arena check done');
    check('insert plugin: params.level', appended.params.level, 'INFO');
}

{
    // Move first command to last (swap arena check's allOn → allOff order)
    const exp = parseV3Protocol(readFixture('v3_canonical_a.yaml'));
    const condIdx = exp.conditions.findIndex((c) => c.name === 'arena check');
    const cmds = exp.conditions[condIdx].commands;
    const origFirstName = cmds[0].command_name;
    const origLastName = cmds[cmds.length - 1].command_name;

    docMoveCommand(exp, condIdx, 0, cmds.length - 1);
    // After moving [0] (controller allOn) to the end, the new order is:
    // [wait, controller allOff, controller allOn]
    check('move: JS new first is the wait', cmds[0].type, 'wait');
    check('move: original first is now at end', cmds[cmds.length - 1].command_name, origFirstName);

    const reparsed = parseV3Protocol(generateV3Protocol(exp));
    const reparsedCmds = reparsed.conditions[condIdx].commands;
    check(
        'move: round-trip last is original first',
        reparsedCmds[reparsedCmds.length - 1].command_name,
        origFirstName
    );
}

{
    // Delete a command via docDelete
    const exp = parseV3Protocol(readFixture('v3_canonical_a.yaml'));
    const condIdx = exp.conditions.findIndex((c) => c.name === 'arena check');
    const before = exp.conditions[condIdx].commands.length;
    docDelete(exp, ['conditions', condIdx, 'commands', 1]); // delete middle (the wait)

    check('delete cmd: JS length shrank', exp.conditions[condIdx].commands.length, before - 1);
    check(
        'delete cmd: middle is now what was last',
        exp.conditions[condIdx].commands[1].command_name,
        'allOff'
    );

    const reparsed = parseV3Protocol(generateV3Protocol(exp));
    check(
        'delete cmd: round-trip length',
        reparsed.conditions[condIdx].commands.length,
        before - 1
    );
    // The *dur_short anchor was previously used in the deleted wait; *dur_short
    // is still defined in `variables:` and used by no one (now orphaned).
    // Generation should still succeed.
    checkTrue('delete cmd: regen succeeds', generateV3Protocol(exp).length > 0);
}

{
    // Bounds-check: docMoveCommand with bad indices is a no-op
    const exp = parseV3Protocol(readFixture('v3_canonical_a.yaml'));
    const condIdx = exp.conditions.findIndex((c) => c.name === 'arena check');
    const before = JSON.stringify(exp.conditions[condIdx].commands.map((c) => c.type));
    docMoveCommand(exp, condIdx, 0, 0); // no-op
    docMoveCommand(exp, condIdx, 99, 0); // out of bounds
    docMoveCommand(exp, condIdx, -1, 0); // negative
    check(
        'move: no-op / bad indices preserve order',
        JSON.stringify(exp.conditions[condIdx].commands.map((c) => c.type)),
        before
    );
}

// ─── Test Suite 12: B1 select-typed schema fields preserve types ──────────
console.log('\n--- Suite 12: select-typed schema field type preservation ---');

{
    const yaml =
        [
            'version: 3',
            'experiment_info: {name: x}',
            'rig: "/tmp/r.yaml"',
            'experiment: [show]',
            'conditions:',
            '  - name: show',
            '    commands:',
            '      - type: controller',
            '        command_name: trialParams',
            '        pattern: "test.pat"',
            '        pattern_ID: 1',
            '        duration: 5',
            '        mode: 2',
            '        frame_index: 1',
            '        frame_rate: 60',
            '        gain: 0',
            '      - type: plugin',
            '        plugin_name: log',
            '        command_name: log',
            '        params:',
            '          message: "starting"',
            '          level: "DEBUG"'
        ].join('\n') + '\n';
    const exp = parseV3Protocol(yaml);
    const cmds = exp.conditions[0].commands;

    // 1. Initial types preserved through parse
    check('select: trialParams.mode is number', typeof cmds[0].mode, 'number');
    check('select: trialParams.mode value', cmds[0].mode, 2);
    check('select: log.level is string', typeof cmds[1].params.level, 'string');
    check('select: log.level value', cmds[1].params.level, 'DEBUG');

    // 2. Schema lookup returns the right type info
    const trialParamsSchema = getV3CommandParams(exp, 'controller', null, 'trialParams');
    check('select: trialParams.mode schema.type', trialParamsSchema.mode.type, 'select');
    check(
        'select: trialParams.mode schema.options[0].value type',
        typeof trialParamsSchema.mode.options[0].value,
        'number'
    );

    // setColorDepth was dropped (SWITCH_GRAYSCALE 0x06 is unsupported on G6) — it no
    // longer has a controller schema, which is how the editor flags it as unsupported.
    check(
        'dropped: setColorDepth has no controller schema',
        getV3CommandParams(exp, 'controller', null, 'setColorDepth'),
        null
    );

    const logSchema = getV3CommandParams(exp, 'plugin', 'log', 'log');
    check('select: log.level schema.type', logSchema.level.type, 'select');
    check(
        'select: log.level schema.options[0].value type',
        typeof logSchema.level.options[0].value,
        'string'
    );

    // 3. docSet with the right type preserves it through round-trip
    docSet(exp, ['conditions', 0, 'commands', 0, 'mode'], 4);
    docSet(exp, ['conditions', 0, 'commands', 1, 'params', 'level'], 'WARNING');

    const reparsed = parseV3Protocol(generateV3Protocol(exp));
    const r = reparsed.conditions[0].commands;
    check('select: round-trip mode stays number', typeof r[0].mode, 'number');
    check('select: round-trip mode value', r[0].mode, 4);
    check('select: round-trip level stays string', typeof r[1].params.level, 'string');
    check('select: round-trip level value', r[1].params.level, 'WARNING');

    // 4. The exported YAML should NOT quote the numeric selects
    const regen = generateV3Protocol(exp);
    checkTrue('select: regen YAML has unquoted numeric mode', /mode:\s*4\b/.test(regen));
}

// ─── Test Suite 13: docMoveCommand throws on doc/model divergence ──────────
console.log('\n--- Suite 13: docMoveCommand doc/model divergence is loud ---');

{
    // Synthesize divergence: parse normally, then nuke the commands node from
    // the YAML.Document while leaving the JS model intact. docMoveCommand
    // should surface this as a thrown error, not a silent no-op.
    const exp = parseV3Protocol(readFixture('v3_canonical_a.yaml'));
    const condIdx = exp.conditions.findIndex((c) => c.name === 'arena check');
    const condNode = exp._doc.getIn(['conditions', condIdx], true);
    // Delete the commands key from the YAML.Document only
    condNode.delete('commands');

    let threw = false;
    let code = null;
    try {
        docMoveCommand(exp, condIdx, 0, 1);
    } catch (e) {
        threw = true;
        code = e.code;
    }
    checkTrue('divergence: docMoveCommand throws', threw);
    check('divergence: error code is DOC_MODEL_DIVERGENCE', code, 'DOC_MODEL_DIVERGENCE');
}

// ─── Test Suite 14: docSetPluginCommandHead ────────────────────────────────
console.log('\n--- Suite 14: docSetPluginCommandHead (plugin/command rename) ---');

function makePluginExp() {
    return parseV3Protocol(
        [
            'version: 3',
            'experiment_info: {name: x}',
            'rig: "/tmp/r.yaml"',
            'plugins:',
            '  - name: backlight',
            '    type: class',
            '    matlab: {class: LEDControllerPlugin}',
            '  - name: camera',
            '    type: class',
            '    matlab: {class: BiasPlugin}',
            'experiment: [setup]',
            'conditions:',
            '  - name: setup',
            '    commands:',
            '      - type: plugin',
            '        plugin_name: backlight',
            '        command_name: setRedLEDPower',
            '        params:',
            '          power: 5',
            '          panel_num: 2',
            '          pattern: "1010"'
        ].join('\n') + '\n'
    );
}

{
    // Change command_name only — params preserved (same plugin, same params schema)
    const exp = makePluginExp();
    docSetPluginCommandHead(exp, 0, 0, {
        plugin_name: 'backlight',
        command_name: 'setBlueLEDPower',
        params: { power: 5, panel_num: 2, pattern: '1010' }
    });
    const cmd = exp.conditions[0].commands[0];
    check('head: command_name updated', cmd.command_name, 'setBlueLEDPower');
    check('head: plugin_name preserved', cmd.plugin_name, 'backlight');
    check('head: power kept', cmd.params.power, 5);
    check('head: panel_num kept', cmd.params.panel_num, 2);
    check('head: pattern kept', cmd.params.pattern, '1010');

    // Round-trip
    const reparsed = parseV3Protocol(generateV3Protocol(exp));
    const r = reparsed.conditions[0].commands[0];
    check('head: round-trip command_name', r.command_name, 'setBlueLEDPower');
    check('head: round-trip params.power', r.params.power, 5);
}

{
    // Change command_name to one with a different param shape — caller-side
    // reconciliation drops stale params. (Helper trusts the caller's params.)
    const exp = makePluginExp();
    docSetPluginCommandHead(exp, 0, 0, {
        plugin_name: 'backlight',
        command_name: 'turnOffLED',
        params: {} // caller reconciled away the LED-power params
    });
    const cmd = exp.conditions[0].commands[0];
    check('head: command_name changed', cmd.command_name, 'turnOffLED');
    checkTrue('head: empty params dropped from JS model', !cmd.params);

    const regen = generateV3Protocol(exp);
    checkTrue('head: empty params not in regen YAML', !regen.includes('params:'));
}

{
    // Change plugin_name to a different plugin
    const exp = makePluginExp();
    docSetPluginCommandHead(exp, 0, 0, {
        plugin_name: 'camera',
        command_name: 'startRecording',
        params: { filename: 'trial_001.avi' }
    });
    const cmd = exp.conditions[0].commands[0];
    check('head: plugin switched', cmd.plugin_name, 'camera');
    check('head: command switched', cmd.command_name, 'startRecording');
    check('head: new params populated', cmd.params.filename, 'trial_001.avi');
}

{
    // Reject non-plugin command target
    const exp = parseV3Protocol(readFixture('v3_canonical_a.yaml'));
    // Pick a condition whose first command is NOT a plugin
    const condIdx = exp.conditions.findIndex(
        (c) => c.commands[0] && c.commands[0].type !== 'plugin'
    );
    checkTrue('head: found non-plugin command for reject test', condIdx >= 0);
    checkThrows(
        'head: rejects non-plugin target',
        () =>
            docSetPluginCommandHead(exp, condIdx, 0, {
                plugin_name: 'backlight',
                command_name: 'setRedLEDPower'
            }),
        'INVALID_INPUT'
    );
}

// ─── Test Suite 15: docAddPluginParam ──────────────────────────────────────
console.log('\n--- Suite 15: docAddPluginParam (create params: if absent) ---');

{
    // Build a plugin command with NO params, then add one
    const exp = parseV3Protocol(
        [
            'version: 3',
            'experiment_info: {name: x}',
            'rig: "/tmp/r.yaml"',
            'plugins:',
            '  - name: backlight',
            '    type: class',
            '    matlab: {class: LEDControllerPlugin}',
            'experiment: [setup]',
            'conditions:',
            '  - name: setup',
            '    commands:',
            '      - {type: plugin, plugin_name: backlight, command_name: turnOffLED}'
        ].join('\n') + '\n'
    );
    const cmd0 = exp.conditions[0].commands[0];
    checkTrue('add: starts with no params', !cmd0.params);

    docAddPluginParam(exp, 0, 0, 'foo', 42);
    check('add: first param sets type number', cmd0.params.foo, 42);
    check('add: cmd.params exists', typeof cmd0.params, 'object');

    const reparsed = parseV3Protocol(generateV3Protocol(exp));
    check('add: round-trip foo', reparsed.conditions[0].commands[0].params.foo, 42);
}

{
    // Add to an existing params map
    const exp = makePluginExp();
    docAddPluginParam(exp, 0, 0, 'extra_field', 'hello');
    const cmd = exp.conditions[0].commands[0];
    check('add: existing params preserved', cmd.params.power, 5);
    check('add: new param added', cmd.params.extra_field, 'hello');

    const reparsed = parseV3Protocol(generateV3Protocol(exp));
    check(
        'add: round-trip new param',
        reparsed.conditions[0].commands[0].params.extra_field,
        'hello'
    );
}

// ─── Test Suite 16: docDeletePluginParam ───────────────────────────────────
console.log('\n--- Suite 16: docDeletePluginParam (params: removed when empty) ---');

{
    // Delete one of many — params: stays
    const exp = makePluginExp();
    docDeletePluginParam(exp, 0, 0, 'panel_num');
    const cmd = exp.conditions[0].commands[0];
    checkTrue('del: panel_num gone', !('panel_num' in (cmd.params || {})));
    check('del: power still present', cmd.params.power, 5);
    check('del: pattern still present', cmd.params.pattern, '1010');

    const regen = generateV3Protocol(exp);
    checkTrue('del: panel_num removed from YAML', !regen.includes('panel_num'));
    checkTrue('del: params: still present', regen.includes('params:'));
}

{
    // Delete the LAST param → params: map removed entirely
    const exp = parseV3Protocol(
        [
            'version: 3',
            'experiment_info: {name: x}',
            'rig: "/tmp/r.yaml"',
            'plugins:',
            '  - name: backlight',
            '    type: class',
            '    matlab: {class: LEDControllerPlugin}',
            'experiment: [setup]',
            'conditions:',
            '  - name: setup',
            '    commands:',
            '      - type: plugin',
            '        plugin_name: backlight',
            '        command_name: setRedLEDPower',
            '        params:',
            '          power: 5'
        ].join('\n') + '\n'
    );
    docDeletePluginParam(exp, 0, 0, 'power');
    const cmd = exp.conditions[0].commands[0];
    checkTrue('del-last: cmd.params removed', !cmd.params);

    const regen = generateV3Protocol(exp);
    checkTrue('del-last: params: removed from regen YAML', !regen.includes('params:'));
    // Command itself still present
    checkTrue('del-last: command still present', regen.includes('setRedLEDPower'));

    const reparsed = parseV3Protocol(regen);
    checkTrue('del-last: reparse — no params', !reparsed.conditions[0].commands[0].params);
}

{
    // Reject non-plugin command
    const exp = parseV3Protocol(readFixture('v3_canonical_a.yaml'));
    const condIdx = exp.conditions.findIndex(
        (c) => c.commands[0] && c.commands[0].type !== 'plugin'
    );
    checkThrows(
        'del: rejects non-plugin target',
        () => docDeletePluginParam(exp, condIdx, 0, 'foo'),
        'INVALID_INPUT'
    );
    checkThrows(
        'add: rejects non-plugin target',
        () => docAddPluginParam(exp, condIdx, 0, 'foo', 1),
        'INVALID_INPUT'
    );
}

// ─── Test Suite 17: collectExportWarnings ──────────────────────────────────
console.log('\n--- Suite 17: collectExportWarnings (soft-warn gate) ---');

{
    // Canonical_a has anchors and references — should produce no warnings.
    const exp = parseV3Protocol(readFixture('v3_canonical_a.yaml'));
    const { warnings, totalCount } = collectExportWarnings(exp);
    check('warn: clean fixture has 0 warnings', totalCount, 0);
    check('warn: warnings array empty', warnings.length, 0);
}

{
    // Add an unused condition by inserting one with no sequence reference.
    const exp = parseV3Protocol(readFixture('v3_canonical_a.yaml'));
    docInsertCondition(exp, 'orphan', [{ type: 'wait', duration: 1 }]);
    const { warnings } = collectExportWarnings(exp);
    const orphanWarn = warnings.find((w) => w.kind === 'unused-condition' && w.name === 'orphan');
    checkTrue('warn: unused-condition detected', !!orphanWarn);
    checkTrue('warn: orphan message mentions name', orphanWarn.message.includes('orphan'));
}

{
    // Build a YAML with an unreferenced anchor in variables:
    const yaml =
        [
            'version: 3',
            'experiment_info: {name: x}',
            'rig: "/tmp/r.yaml"',
            'variables:',
            '  used_anchor: &used 5',
            '  dangling_anchor: &dangling 99',
            'experiment: [foo]',
            'conditions:',
            '  - name: foo',
            '    commands:',
            '      - type: wait',
            '        duration: *used'
        ].join('\n') + '\n';
    const exp = parseV3Protocol(yaml);
    const { warnings } = collectExportWarnings(exp);
    const danglingWarn = warnings.find((w) => w.kind === 'unused-anchor' && w.name === 'dangling');
    checkTrue('warn: unused-anchor detected', !!danglingWarn);
    const usedWarn = warnings.find((w) => w.kind === 'unused-anchor' && w.name === 'used');
    checkTrue('warn: referenced anchor NOT flagged', !usedWarn);
}

{
    // Regression: SEQUENCE-style variables (the documented shape + every fixture)
    // with a STRING-valued anchor. The unused-anchor scan used to read
    // pair.value.anchor, which on a scalar string hit String.prototype.anchor
    // and produced a bogus "&function anchor() { [native code] }" warning even
    // for a referenced anchor. Both anchors here are referenced → zero warnings.
    const yaml =
        [
            'version: 3',
            'experiment_info: {name: x}',
            'rig: "/tmp/r.yaml"',
            'variables:',
            '  - &pat_name "G6_2x10_grating_20px"',
            '  - &dur 4',
            'experiment: [foo]',
            'conditions:',
            '  - name: foo',
            '    commands:',
            '      - type: controller',
            '        command_name: trialParams',
            '        pattern: *pat_name',
            '        pattern_ID: 2',
            '        duration: *dur',
            '        mode: 2',
            '        frame_index: 0',
            '        frame_rate: 5',
            '        gain: 0',
            '      - type: wait',
            '        duration: *dur'
        ].join('\n') + '\n';
    const exp = parseV3Protocol(yaml);
    const { warnings } = collectExportWarnings(exp);
    const anchorWarns = warnings.filter((w) => w.kind === 'unused-anchor');
    checkTrue('warn: sequence-style string anchor not falsely flagged', anchorWarns.length === 0);
    checkTrue(
        'warn: no [native code] garbage anchor name',
        !warnings.some((w) => String(w.name || '').includes('native code'))
    );
}

{
    // Plugin used but not declared in plugins:
    const yaml =
        [
            'version: 3',
            'experiment_info: {name: x}',
            'rig: "/tmp/r.yaml"',
            'plugins: []',
            'experiment: [foo]',
            'conditions:',
            '  - name: foo',
            '    commands:',
            '      - {type: plugin, plugin_name: ghost, command_name: ping}'
        ].join('\n') + '\n';
    const exp = parseV3Protocol(yaml);
    const { warnings } = collectExportWarnings(exp);
    const ghost = warnings.find((w) => w.kind === 'undeclared-plugin' && w.name === 'ghost');
    checkTrue('warn: undeclared-plugin detected', !!ghost);

    // log plugin is built-in and should NEVER warn even when undeclared
    const yaml2 = yaml.replace('ghost', 'log').replace('ping', 'log');
    const exp2 = parseV3Protocol(yaml2);
    const w2 = collectExportWarnings(exp2).warnings;
    checkTrue('warn: log plugin never flagged', !w2.find((w) => w.kind === 'undeclared-plugin'));
}

{
    // Raw command card → informational warning
    const yaml =
        [
            'version: 3',
            'experiment_info: {name: x}',
            'rig: "/tmp/r.yaml"',
            'experiment: [foo]',
            'conditions:',
            '  - name: foo',
            '    commands:',
            '      - {type: "loop", count: 5}'
        ].join('\n') + '\n';
    const exp = parseV3Protocol(yaml);
    const { warnings } = collectExportWarnings(exp);
    const rawWarn = warnings.find((w) => w.kind === 'raw-command' && w.name === 'loop');
    checkTrue('warn: raw-command detected', !!rawWarn);
}

// ─── Test Suite 18: docInsertCondition ─────────────────────────────────────
console.log('\n--- Suite 18: docInsertCondition (library add) ---');

{
    const exp = parseV3Protocol(readFixture('v3_canonical_a.yaml'));
    const before = exp.conditions.length;
    docInsertCondition(exp, 'new_cond', [{ type: 'wait', duration: 2 }]);
    check('insert-cond: JS conditions grew by 1', exp.conditions.length, before + 1);
    check('insert-cond: name set', exp.conditions[before].name, 'new_cond');
    check('insert-cond: commands set', exp.conditions[before].commands[0].duration, 2);

    const reparsed = parseV3Protocol(generateV3Protocol(exp));
    check('insert-cond: round-trip length', reparsed.conditions.length, before + 1);
    check('insert-cond: round-trip name', reparsed.conditions[before].name, 'new_cond');
}

checkThrows(
    'insert-cond: rejects duplicate name',
    () => {
        const exp = parseV3Protocol(readFixture('v3_canonical_a.yaml'));
        docInsertCondition(exp, exp.conditions[0].name, [{ type: 'wait', duration: 1 }]);
    },
    'DUPLICATE_NAME'
);

checkThrows(
    'insert-cond: rejects empty commands',
    () => {
        const exp = parseV3Protocol(readFixture('v3_canonical_a.yaml'));
        docInsertCondition(exp, 'x', []);
    },
    'INVALID_INPUT'
);

// ─── Test Suite 19: docCloneCondition (anchor preservation) ────────────────
console.log('\n--- Suite 19: docCloneCondition (preserves aliases) ---');

{
    // canonical_a has condition "arena check" with a wait using *dur_short.
    // After clone, the duplicate must still have the *dur_short alias node,
    // not the resolved literal — otherwise edits to dur_short won't propagate.
    const exp = parseV3Protocol(readFixture('v3_canonical_a.yaml'));
    const srcIdx = exp.conditions.findIndex((c) => c.name === 'arena check');
    checkTrue('clone: arena check source found', srcIdx >= 0);

    docCloneCondition(exp, srcIdx, 'arena check copy');
    const dupIdx = exp.conditions.findIndex((c) => c.name === 'arena check copy');
    checkTrue('clone: duplicate present in JS model', dupIdx >= 0);

    // Find the wait command in the duplicate
    const dupCmds = exp.conditions[dupIdx].commands;
    const dupWaitIdx = dupCmds.findIndex((c) => c.type === 'wait');
    checkTrue('clone: wait command in duplicate', dupWaitIdx >= 0);

    // The YAML node for the cloned wait's duration must still be an Alias
    const aliasName = aliasNameAt(exp, ['conditions', dupIdx, 'commands', dupWaitIdx, 'duration']);
    check('clone: cloned wait.duration is still *dur_short alias', aliasName, 'dur_short');

    // Round-trip exports the cloned condition with the alias preserved
    const regen = generateV3Protocol(exp);
    checkTrue('clone: regen YAML contains arena check copy', regen.includes('arena check copy'));
    // The alias name should appear at least 2x (original + clone)
    const aliasOccurrences = (regen.match(/\*dur_short/g) || []).length;
    checkTrue(
        'clone: *dur_short alias appears in regen at least twice',
        aliasOccurrences >= 2,
        'occurrences=' + aliasOccurrences
    );
}

checkThrows(
    'clone: rejects duplicate name',
    () => {
        const exp = parseV3Protocol(readFixture('v3_canonical_a.yaml'));
        docCloneCondition(exp, 0, exp.conditions[0].name);
    },
    'DUPLICATE_NAME'
);

// ─── Test Suite 20: docAppendSequenceEntry ─────────────────────────────────
console.log('\n--- Suite 20: docAppendSequenceEntry (ref + block append) ---');

{
    // Append a bare ref — fixture has 4 entries, should grow to 5.
    const exp = parseV3Protocol(readFixture('v3_canonical_a.yaml'));
    const before = exp.sequence.length;
    docInsertCondition(exp, 'tail', [{ type: 'wait', duration: 1 }]);
    docAppendSequenceEntry(exp, { kind: 'ref', condition_name: 'tail' });
    check('seq-append: length grew by 1', exp.sequence.length, before + 1);
    check('seq-append: last is ref', exp.sequence[before].kind, 'ref');
    check('seq-append: last condition_name', exp.sequence[before].condition_name, 'tail');

    const reparsed = parseV3Protocol(generateV3Protocol(exp));
    check(
        'seq-append: round-trip last is "tail"',
        reparsed.sequence[before].condition_name,
        'tail'
    );
}

{
    // Append a block entry
    const exp = parseV3Protocol(readFixture('v3_canonical_a.yaml'));
    const before = exp.sequence.length;
    docAppendSequenceEntry(exp, {
        kind: 'block',
        name: 'extras',
        trials: ['arena check'],
        repetitions: 2
    });
    check('seq-append-block: length grew', exp.sequence.length, before + 1);
    check('seq-append-block: kind block', exp.sequence[before].kind, 'block');
    check('seq-append-block: reps', exp.sequence[before].repetitions, 2);
    check('seq-append-block: name', exp.sequence[before].name, 'extras');
}

checkThrows(
    'seq-append: rejects bad kind',
    () => {
        const exp = parseV3Protocol(readFixture('v3_canonical_a.yaml'));
        docAppendSequenceEntry(exp, { kind: 'bogus' });
    },
    'INVALID_INPUT'
);

// ─── Test Suite 21: BLANK_TEMPLATE skeleton ────────────────────────────────
console.log('\n--- Suite 21: BLANK_TEMPLATE skeleton parses + round-trips ---');

{
    // This mirrors the BLANK_TEMPLATE const in experiment_designer_v3.html.
    // If the template changes there, update here so this test stays in sync.
    const BLANK = [
        'version: 3',
        'experiment_info:',
        '  name: "New Experiment"',
        '  author: ""',
        'rig: "./configs/rigs/your_rig.yaml"',
        'plugins: []',
        'experiment:',
        '  - "setup"',
        'conditions:',
        '  - name: "setup"',
        '    commands:',
        '      - type: "wait"',
        '        duration: 1',
        ''
    ].join('\n');

    const exp = parseV3Protocol(BLANK);
    check('blank: version', exp.version, 3);
    check('blank: experiment_info.name', exp.experiment_info.name, 'New Experiment');
    check('blank: rig_path', exp.rig_path, './configs/rigs/your_rig.yaml');
    check('blank: 0 plugins', exp.plugins.length, 0);
    check('blank: 1 condition', exp.conditions.length, 1);
    check('blank: 1 sequence entry', exp.sequence.length, 1);
    check('blank: sequence is bare ref', exp.sequence[0].kind, 'ref');
    check('blank: ref points to setup', exp.sequence[0].condition_name, 'setup');

    const refs = validateReferences(exp);
    checkTrue('blank: references resolve', refs.ok, refs.errors.join('; '));

    const reparsed = parseV3Protocol(generateV3Protocol(exp));
    check('blank: round-trip stable', reparsed.conditions.length, 1);
}

// ─── Test Suite 22: docInsertSequenceEntry ─────────────────────────────────
console.log('\n--- Suite 22: docInsertSequenceEntry (insert anywhere) ---');

{
    // Insert at start, middle, end of canonical_a's sequence (length 4).
    const exp = parseV3Protocol(readFixture('v3_canonical_a.yaml'));
    const before = exp.sequence.length;
    docInsertSequenceEntry(exp, 0, { kind: 'ref', condition_name: 'arena check' });
    check('insert-seq: at start grows length', exp.sequence.length, before + 1);
    check('insert-seq: idx 0 is the new ref', exp.sequence[0].condition_name, 'arena check');

    docInsertSequenceEntry(exp, 2, { kind: 'ref', condition_name: 'arena check' });
    check('insert-seq: middle places ref', exp.sequence[2].condition_name, 'arena check');

    docInsertSequenceEntry(exp, exp.sequence.length, {
        kind: 'ref',
        condition_name: 'arena check'
    });
    check(
        'insert-seq: at end appends',
        exp.sequence[exp.sequence.length - 1].condition_name,
        'arena check'
    );

    // Round-trip stable
    const reparsed = parseV3Protocol(generateV3Protocol(exp));
    check('insert-seq: round-trip length', reparsed.sequence.length, before + 3);
}

{
    // Insert a block
    const exp = parseV3Protocol(readFixture('v3_canonical_a.yaml'));
    docInsertSequenceEntry(exp, 1, {
        kind: 'block',
        name: 'extras',
        trials: ['arena check'],
        repetitions: 2
    });
    check('insert-seq-block: at idx 1 is block', exp.sequence[1].kind, 'block');
    check('insert-seq-block: name', exp.sequence[1].name, 'extras');
    check('insert-seq-block: reps', exp.sequence[1].repetitions, 2);

    const reparsed = parseV3Protocol(generateV3Protocol(exp));
    check('insert-seq-block: round-trip name', reparsed.sequence[1].name, 'extras');
}

{
    // Out-of-range atIdx is clamped (no throw)
    const exp = parseV3Protocol(readFixture('v3_canonical_a.yaml'));
    docInsertSequenceEntry(exp, -5, { kind: 'ref', condition_name: 'arena check' });
    check('insert-seq: negative idx clamps to 0', exp.sequence[0].condition_name, 'arena check');

    const exp2 = parseV3Protocol(readFixture('v3_canonical_a.yaml'));
    const len2 = exp2.sequence.length;
    docInsertSequenceEntry(exp2, 999, { kind: 'ref', condition_name: 'arena check' });
    check(
        'insert-seq: too-large idx clamps to length',
        exp2.sequence[len2].condition_name,
        'arena check'
    );
}

checkThrows(
    'insert-seq: rejects bad entry kind',
    () => {
        const exp = parseV3Protocol(readFixture('v3_canonical_a.yaml'));
        docInsertSequenceEntry(exp, 0, { kind: 'bogus' });
    },
    'INVALID_INPUT'
);

// ─── Test Suite 23: docMoveSequenceEntry ───────────────────────────────────
console.log('\n--- Suite 23: docMoveSequenceEntry (reorder) ---');

{
    // canonical_a sequence: [ref arena_check, ref start_light, block main_block, ref posttrial]
    // Move idx 0 to idx 2 — order becomes [start_light, main_block, arena_check, posttrial]
    const exp = parseV3Protocol(readFixture('v3_canonical_a.yaml'));
    const origNames = exp.sequence.map((e) => (e.kind === 'ref' ? e.condition_name : e.name));
    docMoveSequenceEntry(exp, 0, 2);
    check(
        'move-seq: first moves to position 2',
        exp.sequence.map((e) => (e.kind === 'ref' ? e.condition_name : e.name)).join('|'),
        [origNames[1], origNames[2], origNames[0], origNames[3]].join('|')
    );

    const reparsed = parseV3Protocol(generateV3Protocol(exp));
    check(
        'move-seq: round-trip preserves new order',
        reparsed.sequence.map((e) => (e.kind === 'ref' ? e.condition_name : e.name)).join('|'),
        [origNames[1], origNames[2], origNames[0], origNames[3]].join('|')
    );
}

{
    // No-op cases: same index, out-of-range
    const exp = parseV3Protocol(readFixture('v3_canonical_a.yaml'));
    const before = JSON.stringify(
        exp.sequence.map((e) => (e.kind === 'ref' ? e.condition_name : e.name))
    );
    docMoveSequenceEntry(exp, 1, 1);
    docMoveSequenceEntry(exp, 99, 0);
    docMoveSequenceEntry(exp, -1, 0);
    check(
        'move-seq: no-op / out-of-range preserves order',
        JSON.stringify(exp.sequence.map((e) => (e.kind === 'ref' ? e.condition_name : e.name))),
        before
    );
}

{
    // Doc/model divergence throws
    const exp = parseV3Protocol(readFixture('v3_canonical_a.yaml'));
    exp._doc.delete('experiment'); // nuke the doc-side sequence
    let threw = false;
    let code = null;
    try {
        docMoveSequenceEntry(exp, 0, 1);
    } catch (e) {
        threw = true;
        code = e.code;
    }
    checkTrue('move-seq: throws on doc/model divergence', threw);
    check('move-seq: error code DOC_MODEL_DIVERGENCE', code, 'DOC_MODEL_DIVERGENCE');
}

// ─── Test Suite 24: docRemoveSequenceEntry ─────────────────────────────────
console.log('\n--- Suite 24: docRemoveSequenceEntry (delete) ---');

{
    const exp = parseV3Protocol(readFixture('v3_canonical_a.yaml'));
    const before = exp.sequence.length;
    const removedName = exp.sequence[0].condition_name;
    docRemoveSequenceEntry(exp, 0);
    check('remove-seq: length shrinks', exp.sequence.length, before - 1);
    checkTrue(
        'remove-seq: removed entry gone from JS model',
        !exp.sequence.some((e) => e.kind === 'ref' && e.condition_name === removedName)
    );

    const reparsed = parseV3Protocol(generateV3Protocol(exp));
    check('remove-seq: round-trip length', reparsed.sequence.length, before - 1);
}

{
    // Remove a block
    const exp = parseV3Protocol(readFixture('v3_canonical_a.yaml'));
    const blockIdx = exp.sequence.findIndex((e) => e.kind === 'block');
    docRemoveSequenceEntry(exp, blockIdx);
    checkTrue('remove-seq-block: block gone', !exp.sequence.some((e) => e.kind === 'block'));
}

checkThrows(
    'remove-seq: rejects out-of-bounds',
    () => {
        const exp = parseV3Protocol(readFixture('v3_canonical_a.yaml'));
        docRemoveSequenceEntry(exp, 999);
    },
    'BAD_PATH'
);

checkThrows(
    'remove-seq: rejects negative idx',
    () => {
        const exp = parseV3Protocol(readFixture('v3_canonical_a.yaml'));
        docRemoveSequenceEntry(exp, -1);
    },
    'BAD_PATH'
);

// ─── Test Suite 25: docInsertTrialInBlock ──────────────────────────────────
console.log('\n--- Suite 25: docInsertTrialInBlock (drop library row on block) ---');

{
    // canonical_a has a block at sequence[2] (main block, 7 trials)
    const exp = parseV3Protocol(readFixture('v3_canonical_a.yaml'));
    const blockIdx = exp.sequence.findIndex((e) => e.kind === 'block');
    const before = exp.sequence[blockIdx].trials.length;

    docInsertTrialInBlock(exp, blockIdx, 0, 'arena check');
    check('insert-trial: at start grows length', exp.sequence[blockIdx].trials.length, before + 1);
    check('insert-trial: trial[0] is the new one', exp.sequence[blockIdx].trials[0], 'arena check');

    docInsertTrialInBlock(exp, blockIdx, 3, 'arena check');
    check('insert-trial: middle places trial', exp.sequence[blockIdx].trials[3], 'arena check');

    docInsertTrialInBlock(exp, blockIdx, exp.sequence[blockIdx].trials.length, 'arena check');
    check(
        'insert-trial: at end appends',
        exp.sequence[blockIdx].trials[exp.sequence[blockIdx].trials.length - 1],
        'arena check'
    );

    const reparsed = parseV3Protocol(generateV3Protocol(exp));
    check('insert-trial: round-trip length', reparsed.sequence[blockIdx].trials.length, before + 3);
}

{
    // Index clamping
    const exp = parseV3Protocol(readFixture('v3_canonical_a.yaml'));
    const blockIdx = exp.sequence.findIndex((e) => e.kind === 'block');
    docInsertTrialInBlock(exp, blockIdx, -5, 'arena check');
    check('insert-trial: negative clamps to 0', exp.sequence[blockIdx].trials[0], 'arena check');

    const exp2 = parseV3Protocol(readFixture('v3_canonical_a.yaml'));
    const blockIdx2 = exp2.sequence.findIndex((e) => e.kind === 'block');
    const len = exp2.sequence[blockIdx2].trials.length;
    docInsertTrialInBlock(exp2, blockIdx2, 999, 'arena check');
    check(
        'insert-trial: too-large clamps to end',
        exp2.sequence[blockIdx2].trials[len],
        'arena check'
    );
}

checkThrows(
    'insert-trial: rejects non-block target',
    () => {
        const exp = parseV3Protocol(readFixture('v3_canonical_a.yaml'));
        // sequence[0] is a ref, not a block
        docInsertTrialInBlock(exp, 0, 0, 'arena check');
    },
    'INVALID_INPUT'
);

checkThrows(
    'insert-trial: rejects empty condName',
    () => {
        const exp = parseV3Protocol(readFixture('v3_canonical_a.yaml'));
        const blockIdx = exp.sequence.findIndex((e) => e.kind === 'block');
        docInsertTrialInBlock(exp, blockIdx, 0, '');
    },
    'INVALID_INPUT'
);

// ─── Test Suite 26: docMoveTrialInBlock ────────────────────────────────────
console.log('\n--- Suite 26: docMoveTrialInBlock (reorder trial within block) ---');

{
    const exp = parseV3Protocol(readFixture('v3_canonical_a.yaml'));
    const blockIdx = exp.sequence.findIndex((e) => e.kind === 'block');
    const origTrials = exp.sequence[blockIdx].trials.slice();

    docMoveTrialInBlock(exp, blockIdx, 0, 2);
    check(
        'move-trial: first moves to position 2',
        exp.sequence[blockIdx].trials.join('|'),
        [origTrials[1], origTrials[2], origTrials[0], ...origTrials.slice(3)].join('|')
    );

    const reparsed = parseV3Protocol(generateV3Protocol(exp));
    check('move-trial: round-trip new order', reparsed.sequence[blockIdx].trials[2], origTrials[0]);
}

{
    // No-op / out-of-range
    const exp = parseV3Protocol(readFixture('v3_canonical_a.yaml'));
    const blockIdx = exp.sequence.findIndex((e) => e.kind === 'block');
    const before = exp.sequence[blockIdx].trials.join('|');
    docMoveTrialInBlock(exp, blockIdx, 1, 1);
    docMoveTrialInBlock(exp, blockIdx, 99, 0);
    docMoveTrialInBlock(exp, blockIdx, -1, 0);
    check(
        'move-trial: no-op / OOR preserves order',
        exp.sequence[blockIdx].trials.join('|'),
        before
    );
}

// ─── Test Suite 27: docRemoveTrialFromBlock ────────────────────────────────
console.log('\n--- Suite 27: docRemoveTrialFromBlock (✕ on trial chip) ---');

{
    const exp = parseV3Protocol(readFixture('v3_canonical_a.yaml'));
    const blockIdx = exp.sequence.findIndex((e) => e.kind === 'block');
    const before = exp.sequence[blockIdx].trials.length;
    const removed = exp.sequence[blockIdx].trials[0];

    docRemoveTrialFromBlock(exp, blockIdx, 0);
    check('remove-trial: length shrinks', exp.sequence[blockIdx].trials.length, before - 1);
    checkTrue('remove-trial: removed gone', !exp.sequence[blockIdx].trials.includes(removed));

    const reparsed = parseV3Protocol(generateV3Protocol(exp));
    check('remove-trial: round-trip length', reparsed.sequence[blockIdx].trials.length, before - 1);
}

checkThrows(
    'remove-trial: rejects out-of-bounds',
    () => {
        const exp = parseV3Protocol(readFixture('v3_canonical_a.yaml'));
        const blockIdx = exp.sequence.findIndex((e) => e.kind === 'block');
        docRemoveTrialFromBlock(exp, blockIdx, 999);
    },
    'BAD_PATH'
);

checkThrows(
    'remove-trial: rejects removing last trial (would leave block empty)',
    () => {
        // Build a synthetic 1-trial block
        const yaml =
            [
                'version: 3',
                'experiment_info: {name: x}',
                'rig: "/tmp/r.yaml"',
                'experiment:',
                '  - name: blk',
                '    trials: [only_one]',
                'conditions:',
                '  - name: only_one',
                '    commands: [{type: wait, duration: 1}]'
            ].join('\n') + '\n';
        const exp = parseV3Protocol(yaml);
        docRemoveTrialFromBlock(exp, 0, 0);
    },
    'INVALID_INPUT'
);

// ─── Test Suite 28: docReplaceSequenceEntry ─────────────────────────────────
console.log('\n--- Suite 28: docReplaceSequenceEntry (ref↔block convert) ---');

{
    // Convert a bare ref to a single-trial block
    const exp = parseV3Protocol(readFixture('v3_canonical_a.yaml'));
    const refIdx = 0;
    const condName = exp.sequence[refIdx].condition_name;
    docReplaceSequenceEntry(exp, refIdx, {
        kind: 'block',
        name: condName + ' block',
        trials: [condName],
        repetitions: 1
    });
    check('replace: ref → block kind', exp.sequence[refIdx].kind, 'block');
    check('replace: block has 1 trial', exp.sequence[refIdx].trials.length, 1);
    check('replace: trial is original cond', exp.sequence[refIdx].trials[0], condName);

    const reparsed = parseV3Protocol(generateV3Protocol(exp));
    check('replace: round-trip kind', reparsed.sequence[refIdx].kind, 'block');
    check('replace: round-trip trial', reparsed.sequence[refIdx].trials[0], condName);
}

{
    // Convert a block back to a ref
    const exp = parseV3Protocol(readFixture('v3_canonical_a.yaml'));
    const blockIdx = exp.sequence.findIndex((e) => e.kind === 'block');
    const firstTrial = exp.sequence[blockIdx].trials[0];
    docReplaceSequenceEntry(exp, blockIdx, { kind: 'ref', condition_name: firstTrial });
    check('replace: block → ref kind', exp.sequence[blockIdx].kind, 'ref');
    check('replace: ref condition_name', exp.sequence[blockIdx].condition_name, firstTrial);

    const reparsed = parseV3Protocol(generateV3Protocol(exp));
    check('replace: round-trip kind', reparsed.sequence[blockIdx].kind, 'ref');
    check('replace: round-trip name', reparsed.sequence[blockIdx].condition_name, firstTrial);
}

checkThrows(
    'replace: rejects out-of-bounds',
    () => {
        const exp = parseV3Protocol(readFixture('v3_canonical_a.yaml'));
        docReplaceSequenceEntry(exp, 999, { kind: 'ref', condition_name: 'x' });
    },
    'BAD_PATH'
);

checkThrows(
    'replace: rejects bad entry kind',
    () => {
        const exp = parseV3Protocol(readFixture('v3_canonical_a.yaml'));
        docReplaceSequenceEntry(exp, 0, { kind: 'bogus' });
    },
    'INVALID_INPUT'
);

// ─── Test Suite 29: Variable lifecycle + anchor binding (Phase 5) ─────────
console.log('\n--- Suite 29: Variable lifecycle + anchor binding ---');

// Helper: canonical_a has 4 variables with anchors that match their map keys:
//   dur_long: &dur_long 10
//   dur_short: &dur_short 3
//   color_command: &color_command "setRedLEDPower"
//   color_power: &color_power 5
// `*dur_long` is referenced in the trialParams duration for several trials.

// 29.1 — docCreateVariable emits `&name: value` line in regen
{
    const exp = parseV3Protocol(readFixture('v3_canonical_a.yaml'));
    docCreateVariable(exp, 'gain_low', 2);
    const regen = generateV3Protocol(exp);
    checkTrue('var-create: anchor line in regen', /&gain_low\b/.test(regen));
    checkTrue('var-create: value in regen', / 2\b/.test(regen));
    check(
        'var-create: mirror has new entry name',
        exp.variables[exp.variables.length - 1].name,
        'gain_low'
    );
    check(
        'var-create: mirror has new entry value',
        exp.variables[exp.variables.length - 1].value,
        2
    );
    // Re-parse confirms round-trip integrity
    const exp2 = parseV3Protocol(regen);
    checkTrue(
        'var-create: round-trip preserves variable',
        exp2.variables.some((v) => v.name === 'gain_low' && v.value === 2)
    );
}

// 29.2 — docCreateVariable rejects duplicate name
checkThrows(
    'var-create: rejects duplicate name',
    () => {
        const exp = parseV3Protocol(readFixture('v3_canonical_a.yaml'));
        docCreateVariable(exp, 'dur_long', 999);
    },
    'INVALID_INPUT'
);

// 29.3 — docCreateVariable rejects invalid name
checkThrows(
    'var-create: rejects name with space',
    () => {
        const exp = parseV3Protocol(readFixture('v3_canonical_a.yaml'));
        docCreateVariable(exp, 'bad name', 1);
    },
    'INVALID_INPUT'
);
checkThrows(
    'var-create: rejects empty name',
    () => {
        const exp = parseV3Protocol(readFixture('v3_canonical_a.yaml'));
        docCreateVariable(exp, '', 1);
    },
    'INVALID_INPUT'
);

// 29.4 — docDeleteVariable blocks when references exist
{
    const exp = parseV3Protocol(readFixture('v3_canonical_a.yaml'));
    const refs = findAliasesTo(exp, 'dur_long');
    checkTrue(
        'var-delete: dur_long has refs (precondition)',
        refs.length > 0,
        refs.length + ' refs'
    );
    let threw = null;
    try {
        docDeleteVariable(exp, 'dur_long');
    } catch (e) {
        threw = e;
    }
    checkTrue('var-delete: throws on referenced anchor', !!threw);
    check('var-delete: error code', threw && threw.code, 'ANCHOR_HAS_REFS');
    check('var-delete: refCount on error', threw && threw.refCount, refs.length);
}

// 29.5 — docDeleteVariable({cascadeUnbind:true}) cascades correctly
{
    const exp = parseV3Protocol(readFixture('v3_canonical_a.yaml'));
    const refs = findAliasesTo(exp, 'dur_long');
    const refCount = refs.length;
    docDeleteVariable(exp, 'dur_long', { cascadeUnbind: true });
    const regen = generateV3Protocol(exp);
    checkTrue('var-delete-cascade: no anchor in regen', !/\*dur_long\b/.test(regen));
    checkTrue('var-delete-cascade: no anchor decl in regen', !/&dur_long\b/.test(regen));
    // Mirror: variable entry removed
    checkTrue(
        'var-delete-cascade: mirror entry removed',
        !exp.variables.some((v) => v.name === 'dur_long')
    );
    // Reparse + count literal `duration: 10`s — should match the alias count
    const exp2 = parseV3Protocol(regen);
    checkTrue('var-delete-cascade: round-trip parses', exp2 != null);
    // refCount-many former aliases now hold literal 10
    let literalCount = 0;
    for (const cond of exp2.conditions) {
        for (const cmd of cond.commands || []) {
            if (cmd.duration === 10) literalCount++;
        }
    }
    checkTrue(
        'var-delete-cascade: literals replaced aliases',
        literalCount >= refCount,
        literalCount + ' literals found, ' + refCount + ' refs originally'
    );
}

// 29.6 / 29.7 — docRenameVariable updates anchor at definition + all aliases
{
    const exp = parseV3Protocol(readFixture('v3_canonical_a.yaml'));
    const origRefs = findAliasesTo(exp, 'dur_long');
    docRenameVariable(exp, 'dur_long', 'duration_long');
    const regen = generateV3Protocol(exp);
    checkTrue('var-rename: new anchor declared', /&duration_long\b/.test(regen));
    checkTrue('var-rename: old anchor gone', !/&dur_long\b/.test(regen));
    const oldAliasCount = (regen.match(/\*dur_long\b/g) || []).length;
    const newAliasCount = (regen.match(/\*duration_long\b/g) || []).length;
    check('var-rename: old aliases all gone', oldAliasCount, 0);
    check('var-rename: new aliases match orig count', newAliasCount, origRefs.length);
    // Mirror
    check(
        'var-rename: mirror name updated',
        exp.variables.find((v) => v.name === 'duration_long')?.value,
        10
    );
    checkTrue(
        'var-rename: old name gone from mirror',
        !exp.variables.some((v) => v.name === 'dur_long')
    );
}

// 29.8 — docRenameVariable rejects collision with existing anchor
checkThrows(
    'var-rename: blocks newName collision',
    () => {
        const exp = parseV3Protocol(readFixture('v3_canonical_a.yaml'));
        docRenameVariable(exp, 'dur_long', 'dur_short');
    },
    'INVALID_INPUT'
);

// 29.9 — docBindToAnchor converts literal to alias
{
    // Take an unbound literal scalar: conditions[0].commands[?].duration
    // The first condition is "arena_check". Find a literal duration there.
    const exp = parseV3Protocol(readFixture('v3_canonical_a.yaml'));
    // Find a literal-bearing path
    let targetPath = null;
    for (let ci = 0; ci < exp.conditions.length && !targetPath; ci++) {
        const cmds = exp.conditions[ci].commands || [];
        for (let cmdi = 0; cmdi < cmds.length; cmdi++) {
            const p = ['conditions', ci, 'commands', cmdi, 'duration'];
            if (cmds[cmdi].duration !== undefined && !nodeIsAliasAt(exp, p)) {
                targetPath = p;
                break;
            }
        }
    }
    checkTrue('var-bind: found a literal duration path (precondition)', !!targetPath);
    if (targetPath) {
        const before = (generateV3Protocol(exp).match(/\*dur_short\b/g) || []).length;
        docBindToAnchor(exp, targetPath, 'dur_short');
        checkTrue('var-bind: path now Alias', nodeIsAliasAt(exp, targetPath));
        check('var-bind: aliasNameAt returns anchor', aliasNameAt(exp, targetPath), 'dur_short');
        const regen = generateV3Protocol(exp);
        const after = (regen.match(/\*dur_short\b/g) || []).length;
        check('var-bind: regen has one more alias', after, before + 1);
        // Mirror: resolved to anchor value (3)
        // Walk JS-mirror path
        let cur = exp;
        for (const k of targetPath) {
            cur = cur[k === 'conditions' ? k : k]; // identity
            // The above is a defensive walk
        }
        // Direct readout
        const ci = targetPath[1],
            cmdi = targetPath[3];
        check(
            'var-bind: mirror resolved to anchor value',
            exp.conditions[ci].commands[cmdi].duration,
            3
        );
    }
}

// 29.10 — bind → unbind round-trip restores literal
{
    const exp = parseV3Protocol(readFixture('v3_canonical_a.yaml'));
    // Find a literal duration path
    let targetPath = null;
    for (let ci = 0; ci < exp.conditions.length && !targetPath; ci++) {
        const cmds = exp.conditions[ci].commands || [];
        for (let cmdi = 0; cmdi < cmds.length; cmdi++) {
            const p = ['conditions', ci, 'commands', cmdi, 'duration'];
            if (cmds[cmdi].duration !== undefined && !nodeIsAliasAt(exp, p)) {
                targetPath = p;
                break;
            }
        }
    }
    if (targetPath) {
        const origVal = exp._doc.getIn(targetPath); // resolved literal
        docBindToAnchor(exp, targetPath, 'dur_short');
        checkTrue('var-bind-unbind: bound to alias', nodeIsAliasAt(exp, targetPath));
        docUnbindAnchor(exp, targetPath);
        checkTrue('var-bind-unbind: alias removed', !nodeIsAliasAt(exp, targetPath));
        // After unbind, scalar holds the resolved value (3 for dur_short)
        check('var-bind-unbind: final literal is anchor value', exp._doc.getIn(targetPath), 3);
    }
}

// 29.11 — docSetVariableValue preserves anchor; aliases still point to anchor
{
    const exp = parseV3Protocol(readFixture('v3_canonical_a.yaml'));
    const origAliasCount = (generateV3Protocol(exp).match(/\*dur_long\b/g) || []).length;
    docSetVariableValue(exp, 'dur_long', 99);
    const regen = generateV3Protocol(exp);
    checkTrue('var-setval: anchor declaration preserved', /&dur_long\b/.test(regen));
    checkTrue('var-setval: new value in regen', /&dur_long\s*99\b/.test(regen));
    const aliasCount = (regen.match(/\*dur_long\b/g) || []).length;
    check('var-setval: alias count unchanged', aliasCount, origAliasCount);
    // Mirror: variable + every aliased path got the new value
    check(
        'var-setval: variable mirror',
        exp.variables.find((v) => v.name === 'dur_long').value,
        99
    );
    // At least one aliased path: walk conditions for any duration === 99
    let found99 = false;
    for (const c of exp.conditions) {
        for (const cmd of c.commands || []) {
            if (cmd.duration === 99) found99 = true;
        }
    }
    checkTrue('var-setval: aliased mirror values updated to 99', found99);
}

// 29.12 — findAliasesTo count matches manual grep
{
    const yamlText = readFixture('v3_canonical_a.yaml');
    const exp = parseV3Protocol(yamlText);
    const refs = findAliasesTo(exp, 'dur_long');
    const grepCount = (yamlText.match(/\*dur_long\b/g) || []).length;
    check('findAliasesTo: count matches grep', refs.length, grepCount);
    checkTrue(
        'findAliasesTo: each ref has a path',
        refs.every((r) => Array.isArray(r.path) && r.path.length > 0)
    );
    checkTrue(
        'findAliasesTo: each ref has a humanLabel',
        refs.every((r) => typeof r.humanLabel === 'string')
    );
}

// 29.13 — Comments survive a rename
{
    const orig = readFixture('v3_canonical_a.yaml');
    const exp = parseV3Protocol(orig);
    docRenameVariable(exp, 'color_command', 'led_command');
    const regen = generateV3Protocol(exp);
    const origCommentLines = (orig.match(/^\s*#.*$/gm) || []).length;
    const regenCommentLines = (regen.match(/^\s*#.*$/gm) || []).length;
    check('var-rename: comment line count preserved', regenCommentLines, origCommentLines);
}

// 29.14 — Merge keys cascade on rename (`<<: *foo`)
{
    // Construct a small YAML inline with a merge-key alias
    const yamlText =
        [
            'version: 3',
            'experiment_info: {name: x}',
            'rig: "/tmp/r.yaml"',
            'variables:',
            '  base: &base_cfg {a: 1, b: 2}',
            'experiment:',
            '  - "arena check"',
            'conditions:',
            '  - name: "arena check"',
            '    commands:',
            '      - type: wait',
            '        duration: 1',
            '        params:',
            '          <<: *base_cfg',
            '          c: 3'
        ].join('\n') + '\n';
    const exp = parseV3Protocol(yamlText);
    // Confirm the alias is reachable via findAliasesTo
    const refs = findAliasesTo(exp, 'base_cfg');
    checkTrue('var-merge: findAliasesTo finds merge-key alias', refs.length >= 1);
    // Rename and verify cascade
    docRenameVariable(exp, 'base_cfg', 'new_base');
    const regen = generateV3Protocol(exp);
    checkTrue('var-merge: anchor renamed', /&new_base\b/.test(regen));
    checkTrue('var-merge: merge-key alias renamed', /\*new_base\b/.test(regen));
    checkTrue('var-merge: old anchor gone', !/&base_cfg\b/.test(regen));
    checkTrue('var-merge: old alias gone', !/\*base_cfg\b/.test(regen));
}

// 29.15 — variableIsComplex detects map/seq anchors
{
    // The merge-key fixture's `&base_cfg` is a map → complex
    const yamlText =
        [
            'version: 3',
            'experiment_info: {name: x}',
            'rig: "/tmp/r.yaml"',
            'variables:',
            '  base: &base_cfg {a: 1}',
            '  simple: &simple_n 42',
            'experiment: ["c"]',
            'conditions:',
            '  - name: c',
            '    commands: [{type: wait, duration: 1}]'
        ].join('\n') + '\n';
    const exp = parseV3Protocol(yamlText);
    checkTrue('var-complex: map anchor is complex', variableIsComplex(exp, 'base_cfg'));
    checkTrue('var-complex: scalar anchor is not complex', !variableIsComplex(exp, 'simple_n'));
}

// 29.16 — isValidAnchorName / anchorExists basics
checkTrue('valid-name: alphanum_dashes', isValidAnchorName('foo_bar-1'));
checkTrue('valid-name: rejects space', !isValidAnchorName('foo bar'));
checkTrue('valid-name: rejects empty', !isValidAnchorName(''));
checkTrue('valid-name: rejects non-string', !isValidAnchorName(42));
{
    const exp = parseV3Protocol(readFixture('v3_canonical_a.yaml'));
    checkTrue('anchorExists: existing returns true', anchorExists(exp, 'dur_long'));
    checkTrue('anchorExists: nonexistent returns false', !anchorExists(exp, 'no_such_anchor'));
}

// ─── Test Suite 30: Phase 6 blocking validation + library delete ────────────
console.log('\n--- Suite 30: collectBlockingErrors + library delete ---');

// 30.1 — clean fixture has no blocking errors
{
    const exp = parseV3Protocol(readFixture('v3_canonical_a.yaml'));
    const report = collectBlockingErrors(exp);
    checkTrue('block: clean fixture ok', report.ok, report.errors.join('; '));
    check('block: clean fixture 0 errors', report.errors.length, 0);
}

// 30.2 / 30.3 — duplicate anchor name detected (exactly once per name)
{
    const yaml =
        [
            'version: 3',
            'experiment_info: {name: x}',
            'rig: "/tmp/r.yaml"',
            'variables:',
            '  a: &dup 1',
            '  b: &dup 2',
            'experiment: [foo]',
            'conditions:',
            '  - name: foo',
            '    commands: [{type: wait, duration: 1}]'
        ].join('\n') + '\n';
    const exp = parseV3Protocol(yaml);
    const report = collectBlockingErrors(exp);
    checkTrue('block: duplicate anchor blocks', !report.ok);
    const dupErrs = report.errors.filter((e) => /Duplicate anchor.*dup/.test(e));
    check('block: exactly one duplicate-anchor error', dupErrs.length, 1);
}

// 30.4 / 30.5 — dangling alias safety net (deduped). A fully-dangling alias
// throws at import (toJS), so we construct the in-memory state by parsing a
// valid doc, then stripping the anchor declaration off the _doc while leaving
// the *alias references intact — exactly the mutation-model state this guards.
{
    const yaml =
        [
            'version: 3',
            'experiment_info: {name: x}',
            'rig: "/tmp/r.yaml"',
            'variables:',
            '  d: &d 7',
            'experiment: [foo, bar]',
            'conditions:',
            '  - name: foo',
            '    commands: [{type: wait, duration: *d}]',
            '  - name: bar',
            '    commands: [{type: wait, duration: *d}]'
        ].join('\n') + '\n';
    const exp = parseV3Protocol(yaml);
    // Strip the anchor declaration off the variables value node, leaving the
    // two *d aliases dangling.
    const varsNode = exp._doc.get('variables', true);
    for (const pair of varsNode.items) {
        if (pair.value && pair.value.anchor === 'd') pair.value.anchor = undefined;
    }
    const report = collectBlockingErrors(exp);
    checkTrue('block: dangling alias blocks', !report.ok);
    const danglingErrs = report.errors.filter((e) => /Dangling alias.*\bd\b/.test(e));
    check('block: dangling alias deduped to one error', danglingErrs.length, 1);
}

// 30.6 — alias to an anchor declared OUTSIDE variables: is NOT flagged
{
    const yaml =
        [
            'version: 3',
            'experiment_info: {name: x}',
            'rig: "/tmp/r.yaml"',
            'experiment: [foo, bar]',
            'conditions:',
            '  - name: foo',
            '    commands: [{type: wait, duration: &dwell 7}]',
            '  - name: bar',
            '    commands: [{type: wait, duration: *dwell}]'
        ].join('\n') + '\n';
    const exp = parseV3Protocol(yaml);
    const report = collectBlockingErrors(exp);
    checkTrue(
        'block: alias to anchor declared in conditions not flagged',
        report.ok,
        report.errors.join('; ')
    );
}

// 30.7 — folds in validateReferences errors (duplicate condition name)
{
    const yaml =
        [
            'version: 3',
            'experiment_info: {name: x}',
            'rig: "/tmp/r.yaml"',
            'experiment: [foo]',
            'conditions:',
            '  - name: foo',
            '    commands: [{type: wait, duration: 1}]',
            '  - name: foo',
            '    commands: [{type: wait, duration: 2}]'
        ].join('\n') + '\n';
    const exp = parseV3Protocol(yaml);
    const report = collectBlockingErrors(exp);
    checkTrue('block: duplicate condition name blocks', !report.ok);
    checkTrue(
        'block: surfaces validateReferences error',
        report.errors.some((e) => /Duplicate condition name.*foo/.test(e))
    );
}

// 30.8 — no _doc → graceful, equals validateReferences result, never throws
{
    const bare = {
        conditions: [{ name: 'a', commands: [] }],
        sequence: [{ kind: 'ref', condition_name: 'a' }]
    };
    let report;
    let threw = false;
    try {
        report = collectBlockingErrors(bare);
    } catch (e) {
        threw = true;
    }
    checkTrue('block: no _doc does not throw', !threw);
    checkTrue(
        'block: no _doc ok matches validateReferences',
        report.ok === validateReferences(bare).ok
    );
}

// 30.9 / 30.10 — library delete via docDelete: mirror splice + clean round-trip
{
    const exp = parseV3Protocol(readFixture('v3_canonical_a.yaml'));
    const origCount = exp.conditions.length;
    // Add an unused condition (docInsertCondition does not touch the sequence),
    // then delete it — a deletion that leaves all references intact.
    docInsertCondition(exp, 'tmp_del', [{ type: 'wait', duration: 1 }]);
    check('lib-del: insert grew library', exp.conditions.length, origCount + 1);
    const delIdx = exp.conditions.length - 1;
    docDelete(exp, ['conditions', delIdx]);
    check('lib-del: delete shrank library', exp.conditions.length, origCount);
    checkTrue(
        'lib-del: deleted name gone from mirror',
        !exp.conditions.some((c) => c.name === 'tmp_del')
    );

    const regen = generateV3Protocol(exp);
    checkTrue('lib-del: deleted name absent from regen', !/\btmp_del\b/.test(regen));
    const reparsed = parseV3Protocol(regen);
    check('lib-del: round-trip condition count', reparsed.conditions.length, origCount);
    checkTrue('lib-del: round-trip still validates', collectBlockingErrors(reparsed).ok);
}

// ─── Test Suite 31: Phase 7 — comments, anchor edge cases, randomize, lines ──
console.log(
    '\n--- Suite 31: comment preservation + anchor edge cases + randomize + line numbers ---'
);

// 31.1 — validation error line numbers: duplicate anchor reports its lines
{
    const yaml =
        [
            'version: 3',
            'experiment_info: {name: x}',
            'rig: "/tmp/r.yaml"',
            'variables:',
            '  a: &dup 1',
            '  b: &dup 2',
            'experiment: [foo]',
            'conditions:',
            '  - name: foo',
            '    commands: [{type: wait, duration: 1}]'
        ].join('\n') + '\n';
    const exp = parseV3Protocol(yaml);
    const dupErr = collectBlockingErrors(exp).errors.find((e) => /Duplicate anchor/.test(e));
    checkTrue(
        'lines: duplicate-anchor error carries line numbers',
        /\(lines \d+, \d+\)/.test(dupErr),
        dupErr
    );
}

// 31.2 — dangling alias: still detected via graceful fallback. A dangling
// alias makes the doc non-serializable (toString throws "Unresolved alias"),
// so the line-number re-parse can't run — detection must still work without a
// line number, and collectBlockingErrors must not throw.
{
    const yaml =
        [
            'version: 3',
            'experiment_info: {name: x}',
            'rig: "/tmp/r.yaml"',
            'variables:',
            '  d: &d 7',
            'experiment: [foo]',
            'conditions:',
            '  - name: foo',
            '    commands: [{type: wait, duration: *d}]'
        ].join('\n') + '\n';
    const exp = parseV3Protocol(yaml);
    const varsNode = exp._doc.get('variables', true);
    for (const pair of varsNode.items) {
        if (pair.value && pair.value.anchor === 'd') pair.value.anchor = undefined;
    }
    let report;
    let threw = false;
    try {
        report = collectBlockingErrors(exp);
    } catch (_e) {
        threw = true;
    }
    checkTrue('lines: collectBlockingErrors survives unserializable doc', !threw);
    checkTrue(
        'lines: dangling alias still detected on fallback',
        report && !report.ok && report.errors.some((e) => /Dangling alias.*\bd\b/.test(e))
    );
}

// 31.3 — clean doc produces no spurious line-suffixed errors
{
    const exp = parseV3Protocol(readFixture('v3_canonical_a.yaml'));
    const report = collectBlockingErrors(exp);
    checkTrue('lines: clean doc has no errors at all', report.ok && report.errors.length === 0);
}

// 31.4 — comment preservation at strategic positions (head / section / inline)
{
    const yaml =
        [
            '# HEAD comment line',
            'version: 3',
            'experiment_info: {name: x}',
            'rig: "/tmp/r.yaml"',
            '# SECTION comment before variables',
            'variables:',
            '  speed: &speed 12  # INLINE trailing comment',
            'experiment: [foo, bar]',
            'conditions:',
            '  # BETWEEN comment before first condition',
            '  - name: foo',
            '    commands: [{type: wait, duration: *speed}]',
            '  - name: bar',
            '    commands: [{type: wait, duration: 1}]'
        ].join('\n') + '\n';
    const regen = generateV3Protocol(parseV3Protocol(yaml));
    checkTrue('comments: HEAD comment preserved', regen.includes('# HEAD comment line'));
    checkTrue(
        'comments: SECTION comment preserved',
        regen.includes('# SECTION comment before variables')
    );
    checkTrue(
        'comments: INLINE trailing comment preserved',
        regen.includes('# INLINE trailing comment')
    );
    checkTrue(
        'comments: BETWEEN comment preserved',
        regen.includes('# BETWEEN comment before first condition')
    );
    // round-trip stability: comment count stable across a second pass
    const c1 = regen.split('\n').filter((l) => l.includes('#')).length;
    const c2 = generateV3Protocol(parseV3Protocol(regen))
        .split('\n')
        .filter((l) => l.includes('#')).length;
    check('comments: count stable on second round-trip', c2, c1);
}

// 31.5 — two distinct anchors with the SAME value both round-trip independently
{
    const yaml =
        [
            'version: 3',
            'experiment_info: {name: x}',
            'rig: "/tmp/r.yaml"',
            'variables:',
            '  first: &first 5',
            '  second: &second 5',
            'experiment: [foo]',
            'conditions:',
            '  - name: foo',
            '    commands:',
            '      - {type: wait, duration: *first}',
            '      - {type: wait, duration: *second}'
        ].join('\n') + '\n';
    const exp = parseV3Protocol(yaml);
    const regen = generateV3Protocol(exp);
    checkTrue('anchors-same-value: &first declared', /&first\b/.test(regen));
    checkTrue('anchors-same-value: &second declared', /&second\b/.test(regen));
    checkTrue('anchors-same-value: *first referenced', /\*first\b/.test(regen));
    checkTrue('anchors-same-value: *second referenced', /\*second\b/.test(regen));
    checkTrue(
        'anchors-same-value: no blocking errors (not treated as dup)',
        collectBlockingErrors(exp).ok
    );
}

// 31.6 — binding one field leaves an unrelated anchor's references intact
{
    const exp = parseV3Protocol(readFixture('v3_canonical_a.yaml'));
    const shortBefore = findAliasesTo(exp, 'dur_short').length;
    // bind some literal to dur_long; dur_short references must be untouched
    const longRefs = findAliasesTo(exp, 'dur_long');
    checkTrue('anchor-isolation: precondition dur_long has refs', longRefs.length > 0);
    docBindToAnchor(exp, longRefs[0].path.slice(), 'dur_short'); // rebind one to dur_short via path
    const shortAfter = findAliasesTo(exp, 'dur_short').length;
    check(
        'anchor-isolation: dur_short ref count increased by exactly 1',
        shortAfter,
        shortBefore + 1
    );
}

// 31.7 — randomize:true round-trips (canonical_a block)
{
    const exp = parseV3Protocol(readFixture('v3_canonical_a.yaml'));
    const block = exp.sequence.find((e) => e.kind === 'block');
    checkTrue('randomize: canonical block has randomize true', block && block.randomize === true);
    const regen = generateV3Protocol(exp);
    checkTrue('randomize: true survives in regen', /randomize:\s*true/.test(regen));
}

// 31.8 — randomize:false explicit is NOT dropped on round-trip
{
    const exp = parseV3Protocol(readFixture('v3_no_randomize.yaml'));
    const block = exp.sequence.find((e) => e.kind === 'block');
    checkTrue(
        'randomize: no_randomize block parses randomize false',
        block && block.randomize === false
    );
    const regen = generateV3Protocol(exp);
    checkTrue('randomize: explicit false preserved in regen', /randomize:\s*false/.test(regen));
    // repetitions survive too
    checkTrue('randomize: repetitions preserved', block.repetitions === 2);
}

// ════════════════════════════════════════════════════════════════════════════
// D4 — Cross-library import, Milestone 1 (suites N1–N6)
// Cross-doc primitives (js/v3-import.js) + node-based splice helpers
// (js/protocol-yaml-v3.js). See docs/development/v3-d4-design.md §10.
// ════════════════════════════════════════════════════════════════════════════

// Small builder: a raw source YAML.Document (no v3 validation) for primitive tests.
function rawDoc(text) {
    return YAML.parseDocument(text, { keepSourceTokens: true });
}

// ─── Suite N1: collectAliasReferences ───────────────────────────────────────
console.log('\n--- Suite N1: collectAliasReferences ---');
{
    const src = parseV3Protocol(readFixture('v3_sibling_source.yaml'));
    const cond = src._doc.getIn(['conditions', 0], true); // "sibling check"
    const aliases = collectAliasReferences(cond);
    const sources = aliases.map((a) => a.source);
    check('N1: direct aliases found in condition', sources.length, 2);
    checkTrue(
        'N1: aliases are dur_short then dur_long (document order)',
        sources[0] === 'dur_short' && sources[1] === 'dur_long'
    );
    checkTrue(
        'N1: every collected node is an Alias',
        aliases.every((a) => YAML.isAlias(a))
    );

    // transitive: the &led_settings value node itself contains *color_power
    const ledVal = src._doc.getIn(['variables', 'led_settings'], true);
    const nested = collectAliasReferences(ledVal).map((a) => a.source);
    check('N1: transitive aliases inside a value node', nested.join(','), 'color_power');

    // zero-alias subtree
    const noAlias = rawDoc('a:\n  b: 1\n  c: [2, 3]\n').getIn(['a'], true);
    check('N1: zero aliases → empty array', collectAliasReferences(noAlias).length, 0);

    // works on a whole document
    checkTrue('N1: walks a whole Document', collectAliasReferences(src._doc).length >= 2);
}

// ─── Suite N2: resolveAlias (last-wins) ──────────────────────────────────────
console.log('\n--- Suite N2: resolveAlias ---');
{
    const src = parseV3Protocol(readFixture('v3_sibling_source.yaml'));
    const cond = src._doc.getIn(['conditions', 0], true);
    const aliases = collectAliasReferences(cond);
    const v = resolveAlias(aliases[0], src._doc); // *dur_short
    checkTrue('N2: resolves to the source value node (scalar 3)', v && v.value === 3);

    // last-wins: with two anchors of the same name, an alias binds to the LAST
    // definition appearing before it in document order.
    const dup = rawDoc('first: &a 1\nsecond: &a 2\nuse: *a\n');
    let useAlias = null;
    YAML.visit(dup, {
        Alias(_, n) {
            useAlias = n;
        }
    });
    const resolved = resolveAlias(useAlias, dup);
    checkTrue('N2: last-wins — *a after two &a resolves to 2', resolved && resolved.value === 2);

    // broken alias → null (no matching anchor anywhere)
    const broken = rawDoc('x: *nope\n');
    let brokenAlias = null;
    YAML.visit(broken, {
        Alias(_, n) {
            brokenAlias = n;
        }
    });
    check('N2: broken alias resolves to null', resolveAlias(brokenAlias, broken), null);
    check('N2: null aliasNode → null', resolveAlias(null, src._doc), null);
}

// ─── Suite N3: cloneNodeAcrossDocs ───────────────────────────────────────────
console.log('\n--- Suite N3: cloneNodeAcrossDocs ---');
{
    const src = parseV3Protocol(readFixture('v3_sibling_source.yaml'));
    const target = parseV3Protocol(readFixture('v3_canonical_a.yaml'));
    const cond = src._doc.getIn(['conditions', 0], true);

    // rewrite dur_short, leave dur_long untouched
    const cloned = cloneNodeAcrossDocs(cond, target._doc, { dur_short: 'sib__dur_short' });
    const clonedSources = collectAliasReferences(cloned)
        .map((a) => a.source)
        .sort();
    check(
        'N3: mapped alias rewritten, unmapped left alone',
        clonedSources.join(','),
        'dur_long,sib__dur_short'
    );

    // deep clone: mutating the clone does not affect the source
    cloned.set('name', 'mutated_clone');
    check(
        'N3: source condition name unchanged after clone mutation',
        src._doc.getIn(['conditions', 0, 'name']),
        'sibling check'
    );

    // inline anchor DEFINITION rewrite (the rev-3 review fix)
    const inline = rawDoc('cmd:\n  duration: &dur 5\n  wait: *dur\n').getIn(['cmd'], true);
    const clonedInline = cloneNodeAcrossDocs(inline, target._doc, { dur: 'sib__dur' });
    let foundAnchor = null;
    YAML.visit(clonedInline, {
        Node(_, n) {
            if (n && n.anchor) foundAnchor = n.anchor;
        }
    });
    const inlineAliasSrc = collectAliasReferences(clonedInline).map((a) => a.source);
    check('N3: inline anchor DEFINITION rewritten', foundAnchor, 'sib__dur');
    check('N3: inline alias rewritten to match', inlineAliasSrc.join(','), 'sib__dur');

    // comment preservation on clone — the cloned node keeps its commentBefore…
    const commented = rawDoc('m:\n  # keep me\n  a: 1\n').getIn(['m'], true);
    const clonedCommented = cloneNodeAcrossDocs(commented, target._doc, {});
    checkTrue(
        'N3: commentBefore preserved on the cloned node',
        clonedCommented.commentBefore && clonedCommented.commentBefore.includes('keep me')
    );
    // …and it actually serializes when spliced into a real document
    const condComment = rawDoc(
        'conditions:\n  - name: c\n    # inside comment\n    commands: [{type: wait, duration: 1}]\n'
    ).getIn(['conditions', 0], true);
    const clonedCondComment = cloneNodeAcrossDocs(condComment, target._doc, {});
    target._doc.getIn(['conditions'], true).items.push(clonedCondComment);
    checkTrue(
        'N3: comment emitted in full-document toString()',
        target._doc.toString().includes('inside comment')
    );
}

// ─── Suite N4: yamlNodeStructuralEquals + sortedJson ─────────────────────────
console.log('\n--- Suite N4: yamlNodeStructuralEquals ---');
{
    check(
        'N4: sortedJson is key-order-independent (flat)',
        sortedJson({ b: 1, a: 2 }),
        sortedJson({ a: 2, b: 1 })
    );
    check(
        'N4: sortedJson is key-order-independent (nested)',
        sortedJson({ x: { d: 4, c: 3 } }),
        sortedJson({ x: { c: 3, d: 4 } })
    );
    checkTrue(
        'N4: sortedJson preserves array order',
        sortedJson([1, 2, 3]) !== sortedJson([3, 2, 1])
    );
    check('N4: sortedJson handles null', sortedJson({ a: null }), '{"a":null}');

    const docA = rawDoc('p:\n  class: BiasPlugin\n  config: {a: 1, b: 2}\n');
    const docB = rawDoc('p:\n  config: {b: 2, a: 1}\n  class: BiasPlugin\n'); // reordered
    const docC = rawDoc('p:\n  class: BiasPlugin\n  config: {a: 1, b: 3}\n'); // b differs
    const nA = docA.getIn(['p'], true);
    const nB = docB.getIn(['p'], true);
    const nC = docC.getIn(['p'], true);
    checkTrue(
        'N4: structurally-equal maps (key order ignored) → true',
        yamlNodeStructuralEquals(nA, docA, nB, docB)
    );
    checkTrue('N4: differing value → false', !yamlNodeStructuralEquals(nA, docA, nC, docC));
    // different types
    const scalarDoc = rawDoc('s: 5\n');
    checkTrue(
        'N4: map vs scalar → false',
        !yamlNodeStructuralEquals(nA, docA, scalarDoc.getIn(['s'], true), scalarDoc)
    );
    // broken alias inside → false (toJS throws → caught)
    const brokenDoc = rawDoc('q:\n  x: *missing\n');
    checkTrue(
        'N4: unresolvable alias → false',
        !yamlNodeStructuralEquals(brokenDoc.getIn(['q'], true), brokenDoc, nA, docA)
    );
}

// ─── Suite N5: ensureTopLevelSection ─────────────────────────────────────────
console.log('\n--- Suite N5: ensureTopLevelSection ---');
{
    // idempotent on an existing section (canonical_a has variables: already)
    const exp = parseV3Protocol(readFixture('v3_canonical_a.yaml'));
    const before = exp._doc.getIn(['variables'], true);
    const got = ensureTopLevelSection(exp, 'variables', 'map');
    checkTrue('N5: returns the existing section node (same identity)', got === before);
    const varCount = (exp._doc.toString().match(/^variables:/gm) || []).length;
    check('N5: existing section not duplicated', varCount, 1);

    // creates a missing section, placed BEFORE conditions:
    const noVars = parseV3Protocol(readFixture('v3_no_variables.yaml'));
    checkTrue(
        'N5: precondition — no variables: in fixture',
        !noVars._doc.getIn(['variables'], true)
    );
    const created = ensureTopLevelSection(noVars, 'variables', 'map');
    checkTrue('N5: creates a YAMLMap', YAML.isMap(created));
    const out = noVars._doc.toString();
    const vIdx = out.indexOf('variables:');
    const cIdx = out.indexOf('conditions:');
    checkTrue('N5: created variables: lands BEFORE conditions:', vIdx >= 0 && vIdx < cIdx);
    // and before experiment: too
    const eIdx = out.indexOf('\nexperiment:');
    checkTrue('N5: created variables: lands before experiment:', vIdx < eIdx);
    checkTrue(
        'N5: doc still re-parses after section creation',
        (() => {
            try {
                parseV3Protocol(out);
                return true;
            } catch (e) {
                return false;
            }
        })()
    );

    // creates a seq section when asked
    const noPlugins = parseV3Protocol(readFixture('v3_no_variables.yaml'));
    const pl = ensureTopLevelSection(noPlugins, 'plugins', 'seq');
    checkTrue('N5: creates a YAMLSeq for plugins', YAML.isSeq(pl));
}

// ─── Suite N6: docInsert{Condition,Variable,Plugin}Node ──────────────────────
console.log('\n--- Suite N6: node-based splice helpers ---');
{
    const src = parseV3Protocol(readFixture('v3_sibling_source.yaml'));

    // (a) insert variable into an EXISTING variables: section + mirror + round-trip
    const target = parseV3Protocol(readFixture('v3_canonical_a.yaml'));
    const durNode = cloneNodeAcrossDocs(
        src._doc.getIn(['variables', 'dur_short'], true),
        target._doc,
        {}
    );
    docInsertVariableNode(target, 'sib__dur_short', durNode);
    checkTrue(
        'N6a: mirror variable added',
        target.variables.some((v) => v.name === 'sib__dur_short' && v.value === 3)
    );
    const tOut = target._doc.toString();
    checkTrue('N6a: anchor &sib__dur_short emitted', /&sib__dur_short\b/.test(tOut));
    checkTrue(
        'N6a: round-trips',
        (() => {
            try {
                parseV3Protocol(tOut);
                return true;
            } catch (e) {
                return false;
            }
        })()
    );

    // (b) insert variable when variables: is ABSENT → section created, condition
    //     aliasing it still re-parses (the headline placement guarantee)
    const noVars = parseV3Protocol(readFixture('v3_no_variables.yaml'));
    const durNode2 = cloneNodeAcrossDocs(
        src._doc.getIn(['variables', 'dur_short'], true),
        noVars._doc,
        {}
    );
    docInsertVariableNode(noVars, 'sib__dur_short', durNode2);
    const condClone = cloneNodeAcrossDocs(src._doc.getIn(['conditions', 0], true), noVars._doc, {
        dur_short: 'sib__dur_short',
        dur_long: 'sib__dur_long'
    });
    // import dur_long too so the second alias in that condition resolves
    const durLong = cloneNodeAcrossDocs(
        src._doc.getIn(['variables', 'dur_long'], true),
        noVars._doc,
        {}
    );
    docInsertVariableNode(noVars, 'sib__dur_long', durLong);
    condClone.set('name', 'imported check');
    docInsertConditionNode(noVars, condClone);
    const nvOut = noVars._doc.toString();
    checkTrue(
        'N6b: created variables: precedes conditions:',
        nvOut.indexOf('variables:') < nvOut.indexOf('conditions:')
    );
    checkTrue(
        'N6b: doc with imported alias re-parses cleanly',
        (() => {
            try {
                parseV3Protocol(nvOut);
                return true;
            } catch (e) {
                return false;
            }
        })()
    );

    // (c) docInsertConditionNode derives the mirror INTERNALLY with resolved values
    const mirror = noVars.conditions.find((c) => c.name === 'imported check');
    checkTrue('N6c: condition mirror added', !!mirror);
    const waitCmd = mirror && mirror.commands.find((c) => c.type === 'wait');
    check('N6c: aliased duration resolved in mirror', waitCmd && waitCmd.duration, 3);

    // (d) docInsertPluginNode → doc + extractPlugin mirror + round-trip
    const target2 = parseV3Protocol(readFixture('v3_no_variables.yaml'));
    const camNode = cloneNodeAcrossDocs(src._doc.getIn(['plugins', 0], true), target2._doc, {});
    const beforeCount = target2.plugins.length;
    docInsertPluginNode(target2, camNode);
    check('N6d: plugin mirror count +1', target2.plugins.length, beforeCount + 1);
    const added = target2.plugins[target2.plugins.length - 1];
    checkTrue(
        'N6d: plugin mirror shaped by extractPlugin',
        added.name === 'camera' && added.matlab && added.matlab.class === 'BiasPlugin'
    );
    checkTrue(
        'N6d: plugins: section round-trips',
        (() => {
            try {
                parseV3Protocol(target2._doc.toString());
                return true;
            } catch (e) {
                return false;
            }
        })()
    );

    // (e) full round-trip stability after a node insert (parse→gen→parse model equal)
    const stable = parseV3Protocol(readFixture('v3_canonical_a.yaml'));
    const cp = cloneNodeAcrossDocs(
        src._doc.getIn(['variables', 'color_power'], true),
        stable._doc,
        {}
    );
    docInsertVariableNode(stable, 'sib__color_power', cp);
    const regen = generateV3Protocol(stable);
    const re = parseV3Protocol(regen);
    checkTrue(
        'N6e: model stable across regen after insert',
        JSON.stringify(dropDoc(re).variables) === JSON.stringify(dropDoc(stable).variables)
    );
}

// ════════════════════════════════════════════════════════════════════════════
// D4 — Cross-library import, Milestone 2 (suites N7–N10)
// Staging buffer + commit pipeline (js/v3-import.js). See design §5/§7/§10.
// ════════════════════════════════════════════════════════════════════════════

// Builders for inline source/target protocols used by the import tests.
function mkProtocol(parts) {
    return (
        [
            'version: 3',
            'experiment_info: {name: ' + (parts.name || 'p') + '}',
            'rig: ' + JSON.stringify(parts.rig || '/tmp/r.yaml'),
            parts.variables || null,
            parts.plugins || null,
            'experiment: [' + (parts.experiment || 'c0') + ']',
            'conditions:',
            parts.conditions
        ]
            .filter((x) => x !== null)
            .join('\n') + '\n'
    );
}

// ─── Suite N7: staging dry-run (build / add / adjust prefix / commit) ─────────
console.log('\n--- Suite N7: staging buffer dry-run ---');
{
    const src = parseV3Protocol(readFixture('v3_sibling_source.yaml'));
    const yours = parseV3Protocol(readFixture('v3_no_variables.yaml'));

    const staging = createStagingBuffer(src, 'sibling_source.yaml');
    check('N7: prefix derived from filename', staging.prefix, 'sibling_source__');

    addToStaging(staging, 0, yours); // "sibling check" → dur_short, dur_long, camera
    check('N7: one item staged', staging.items.length, 1);
    check('N7: target name defaults to original', staging.items[0].targetName, 'sibling check');
    const planned = [...staging.batch.anchorRegistry.values()].map((e) => e.plannedName).sort();
    checkTrue(
        'N7: anchors planned with prefix',
        planned.includes('sibling_source__dur_short') &&
            planned.includes('sibling_source__dur_long')
    );

    // adjust prefix → non-overridden planned names recompute
    setStagingPrefix(staging, 'sib__');
    const planned2 = [...staging.batch.anchorRegistry.values()].map((e) => e.plannedName);
    checkTrue('N7: prefix change recomputes anchor names', planned2.includes('sib__dur_short'));

    // explicit anchor override persists across a later prefix change (#4-defaults)
    setAnchorPlannedName(staging, 'dur_short', 'my_short');
    setStagingPrefix(staging, 'other__');
    check(
        'N7: explicit anchor override persists across prefix change',
        staging.batch.anchorRegistry.get('dur_short').plannedName,
        'my_short'
    );
    checkTrue(
        'N7: non-overridden anchor still follows new prefix',
        staging.batch.anchorRegistry.get('dur_long').plannedName === 'other__dur_long'
    );

    // commit and assert the doc
    const summary = commitStaging(staging, yours);
    check('N7: summary conditionsAdded', summary.conditionsAdded.join(','), 'sibling check');
    check('N7: bare ref appended by default', summary.bareRefsAdded, 1);
    const out = yours._doc.toString();
    checkTrue('N7: committed condition present', /name:\s*"?sibling check"?/.test(out));
    checkTrue('N7: overridden anchor &my_short emitted', /&my_short\b/.test(out));
    checkTrue('N7: bare ref present in experiment:', /-\s*"?sibling check"?/.test(out));
    checkTrue('N7: provenance stamp present', out.includes('# imported from sibling_source.yaml'));
    checkTrue(
        'N7: committed doc re-parses',
        (() => {
            try {
                parseV3Protocol(out);
                return true;
            } catch (e) {
                return false;
            }
        })()
    );

    // addBareRefs=false → no new refs
    const yours2 = parseV3Protocol(readFixture('v3_no_variables.yaml'));
    const seqLenBefore = yours2.sequence.length;
    const st2 = createStagingBuffer(src, 'sibling_source.yaml', { addBareRefs: false });
    addToStaging(st2, 0, yours2);
    const sum2 = commitStaging(st2, yours2);
    check('N7: addBareRefs=false adds no refs', sum2.bareRefsAdded, 0);
    check('N7: sequence length unchanged', yours2.sequence.length, seqLenBefore);
}

// ─── Suite N8: conflicts + built-ins ─────────────────────────────────────────
console.log('\n--- Suite N8: conflicts + built-ins ---');
{
    const src = parseV3Protocol(readFixture('v3_sibling_source.yaml'));

    // (a) condition name collision → blocking + suggestion → resolve → commit ok
    const yoursA = parseV3Protocol(
        mkProtocol({
            name: 'yoursA',
            conditions: '  - name: "sibling check"\n    commands: [{type: wait, duration: 1}]'
        })
    );
    const stA = createStagingBuffer(src, 'sib.yaml');
    addToStaging(stA, 0, yoursA);
    checkTrue('N8a: condition-name collision detected (blocking)', !stA._validation.ok);
    checkTrue(
        'N8a: collision suggestion offered',
        stA.items[0].conditionNameCollision === 'sibling check_2'
    );
    checkThrows(
        'N8a: commit blocked by collision',
        () => commitStaging(stA, yoursA),
        'COMMIT_BLOCKED'
    );
    setItemTargetName(stA, 0, 'sibling check 2');
    checkTrue('N8a: resolved → validation ok', stA._validation.ok);
    const sumA = commitStaging(stA, yoursA);
    check('N8a: commit after resolve', sumA.conditionsAdded.join(','), 'sibling check 2');

    // (b) plugin MERGE when class+config match (same rig)
    const srcMerge = parseV3Protocol(
        mkProtocol({
            name: 'theirs',
            rig: '/shared/rig.yaml',
            plugins:
                'plugins:\n  - {name: cam, type: class, matlab: {class: BiasPlugin}, config: {ip: "1.2.3.4"}}',
            conditions:
                '  - name: trial\n    commands:\n      - {type: plugin, plugin_name: cam, command_name: getTimestamp}'
        })
    );
    const yoursMerge = parseV3Protocol(
        mkProtocol({
            name: 'yours',
            rig: '/shared/rig.yaml',
            plugins:
                'plugins:\n  - {name: camera, type: class, matlab: {class: BiasPlugin}, config: {ip: "1.2.3.4"}}',
            experiment: 'existing',
            conditions: '  - name: existing\n    commands: [{type: wait, duration: 1}]'
        })
    );
    const stM = createStagingBuffer(srcMerge, 'theirs.yaml');
    addToStaging(stM, 0, yoursMerge);
    const camEntry = stM.batch.pluginRegistry.get('cam');
    check('N8b: matching plugin merges (action)', camEntry.action, 'merge');
    check('N8b: merge targets existing plugin', camEntry.mergeWith, 'camera');
    const pcountBefore = yoursMerge.plugins.length;
    const sumM = commitStaging(stM, yoursMerge);
    check('N8b: no plugin added on merge', yoursMerge.plugins.length, pcountBefore);
    check('N8b: merge recorded in summary', sumM.pluginsMerged.join(','), 'camera');
    checkTrue(
        'N8b: imported condition plugin_name rewritten to existing name',
        /plugin_name:\s*"?camera"?/.test(yoursMerge._doc.toString())
    );

    // (c) plugin merge FALSE-POSITIVE guard: same class, empty config, different rig → namespace
    const srcCl = parseV3Protocol(
        mkProtocol({
            name: 'theirs',
            rig: '/their/rig.yaml',
            plugins: 'plugins:\n  - {name: cam, type: class, matlab: {class: BiasPlugin}}',
            conditions:
                '  - name: trial\n    commands:\n      - {type: plugin, plugin_name: cam, command_name: getTimestamp}'
        })
    );
    const yoursCl = parseV3Protocol(
        mkProtocol({
            name: 'yours',
            rig: '/your/rig.yaml',
            plugins: 'plugins:\n  - {name: camera, type: class, matlab: {class: BiasPlugin}}',
            experiment: 'existing',
            conditions: '  - name: existing\n    commands: [{type: wait, duration: 1}]'
        })
    );
    const stCl = createStagingBuffer(srcCl, 'their.yaml');
    addToStaging(stCl, 0, yoursCl);
    check(
        'N8c: config-less + different rig → namespace (not merge)',
        stCl.batch.pluginRegistry.get('cam').action,
        'add'
    );

    // (d) plugin namespace collision (cross-buffer): planned name already in yours
    const yoursColl = parseV3Protocol(
        mkProtocol({
            name: 'yours',
            plugins:
                'plugins:\n' +
                '  - {name: camera, type: class, matlab: {class: BiasPlugin}, config: {ip: "9"}}\n' +
                '  - {name: their__cam, type: class, matlab: {class: Foo}}',
            experiment: 'existing',
            conditions: '  - name: existing\n    commands: [{type: wait, duration: 1}]'
        })
    );
    const stColl = createStagingBuffer(srcCl, 'their.yaml', { prefix: 'their__' });
    addToStaging(stColl, 0, yoursColl); // cam projection != camera (config differs) → add → their__cam, which EXISTS
    checkTrue('N8d: plugin namespace collision blocks', !stColl._validation.ok);
    checkTrue(
        'N8d: collision kind is plugin-name-collision',
        stColl._validation.blocking.some((b) => b.kind === 'plugin-name-collision')
    );
    setPluginPlannedName(stColl, 'cam', 'their__cam_2');
    checkTrue('N8d: bumping the planned name resolves it', stColl._validation.ok);

    // (e) alias-bound plugin_name → blocking
    const srcAB = parseV3Protocol(
        mkProtocol({
            name: 'theirs',
            variables: 'variables:\n  camref: &camref camera',
            plugins: 'plugins:\n  - {name: camera, type: class, matlab: {class: BiasPlugin}}',
            conditions:
                '  - name: trial\n    commands:\n      - {type: plugin, plugin_name: *camref, command_name: getTimestamp}'
        })
    );
    const yoursAB = parseV3Protocol(
        mkProtocol({
            name: 'yours',
            conditions: '  - name: x\n    commands: [{type: wait, duration: 1}]'
        })
    );
    const stAB = createStagingBuffer(srcAB, 'ab.yaml');
    addToStaging(stAB, 0, yoursAB);
    checkTrue(
        'N8e: alias-bound plugin_name recorded',
        stAB.items[0].aliasBoundPluginNames.includes('camref')
    );
    checkTrue('N8e: alias-bound plugin_name blocks commit', !stAB._validation.ok);
    checkThrows('N8e: commit blocked', () => commitStaging(stAB, yoursAB), 'COMMIT_BLOCKED');

    // (f) built-in plugin_name: log → not namespaced, not registered, left as-is
    const srcLog = parseV3Protocol(
        mkProtocol({
            name: 'theirs',
            conditions:
                '  - name: logtrial\n    commands:\n      - {type: plugin, plugin_name: log, command_name: info}'
        })
    );
    const yoursLog = parseV3Protocol(
        mkProtocol({
            name: 'yours',
            conditions: '  - name: x\n    commands: [{type: wait, duration: 1}]'
        })
    );
    const stLog = createStagingBuffer(srcLog, 'log.yaml');
    addToStaging(stLog, 0, yoursLog);
    checkTrue('N8f: log not registered as a plugin', !stLog.batch.pluginRegistry.has('log'));
    const sumLog = commitStaging(stLog, yoursLog);
    check('N8f: no plugin added for log', sumLog.pluginsAdded.length, 0);
    checkTrue(
        'N8f: plugin_name: log preserved verbatim',
        /plugin_name:\s*"?log"?/.test(yoursLog._doc.toString())
    );

    // (g) planned anchor-name collision with empty prefix → blocking
    const yoursAnch = parseV3Protocol(readFixture('v3_canonical_a.yaml')); // has &dur_short
    const stAnch = createStagingBuffer(src, 'sib.yaml', { prefix: '' });
    addToStaging(stAnch, 0, yoursAnch); // imports dur_short with empty prefix → collides with yours' dur_short
    checkTrue('N8g: empty-prefix anchor collision blocks', !stAnch._validation.ok);
    checkTrue(
        'N8g: collision kind is anchor-name-collision',
        stAnch._validation.blocking.some((b) => b.kind === 'anchor-name-collision')
    );

    // (h) unknown command type → warning (not blocking), still imports
    const srcUnk = parseV3Protocol(
        mkProtocol({
            name: 'theirs',
            conditions:
                '  - name: branchy\n    commands:\n      - {type: branch, target: foo}\n      - {type: wait, duration: 1}'
        })
    );
    const yoursUnk = parseV3Protocol(
        mkProtocol({
            name: 'yours',
            conditions: '  - name: x\n    commands: [{type: wait, duration: 1}]'
        })
    );
    const stUnk = createStagingBuffer(srcUnk, 'unk.yaml');
    addToStaging(stUnk, 0, yoursUnk);
    checkTrue(
        'N8h: unknown command type recorded',
        stUnk.items[0].unknownCommandTypes.includes('branch')
    );
    checkTrue('N8h: unknown command type does NOT block', stUnk._validation.ok);
    const sumUnk = commitStaging(stUnk, yoursUnk);
    check(
        'N8h: condition with unknown command still imports',
        sumUnk.conditionsAdded.join(','),
        'branchy'
    );
    checkTrue(
        'N8h: unknown command type surfaced as warning',
        sumUnk.warnings.some((w) => w.kind === 'unknown-command-type')
    );
    checkTrue(
        'N8h: raw command type preserved in output',
        /type:\s*branch/.test(yoursUnk._doc.toString())
    );

    // (i) transitive alias closure — led_settings pulls in color_power
    const yoursTr = parseV3Protocol(readFixture('v3_no_variables.yaml'));
    const stTr = createStagingBuffer(src, 'sib.yaml');
    addToStaging(stTr, 1, yoursTr); // "sibling led" → params: *led_settings (→ *color_power)
    checkTrue(
        'N8i: transitive closure registers led_settings + color_power',
        stTr.batch.anchorRegistry.has('led_settings') &&
            stTr.batch.anchorRegistry.has('color_power')
    );
}

// ─── Suite N9: edge cases ────────────────────────────────────────────────────
console.log('\n--- Suite N9: edge cases ---');
{
    const src = parseV3Protocol(readFixture('v3_sibling_source.yaml'));

    // no variables: in target → section created, commit re-parses
    const noVars = parseV3Protocol(readFixture('v3_no_variables.yaml'));
    const st1 = createStagingBuffer(src, 'sib.yaml');
    addToStaging(st1, 0, noVars);
    commitStaging(st1, noVars);
    const o1 = noVars._doc.toString();
    checkTrue(
        'N9: created variables: precedes conditions:',
        o1.indexOf('variables:') < o1.indexOf('conditions:')
    );
    checkTrue(
        'N9: no-variables target re-parses after import',
        (() => {
            try {
                parseV3Protocol(o1);
                return true;
            } catch (e) {
                return false;
            }
        })()
    );

    // no plugins: in target → plugin section created
    const noPlugins = parseV3Protocol(
        mkProtocol({
            name: 'yours',
            conditions: '  - name: x\n    commands: [{type: wait, duration: 1}]'
        })
    );
    checkTrue('N9: precondition target has no plugins:', noPlugins.plugins.length === 0);
    const st2 = createStagingBuffer(src, 'sib.yaml');
    addToStaging(st2, 0, noPlugins); // sibling check uses camera
    commitStaging(st2, noPlugins);
    // #89: `camera` is a canonical rig name — it must be added UN-prefixed so it
    // inherits the target rig's config at runtime (was sib__camera).
    checkTrue(
        'N9: plugins: section created + camera added (canonical, unprefixed)',
        noPlugins.plugins.some((p) => p.name === 'camera')
    );
    checkTrue(
        'N9: camera NOT namespaced (#89)',
        !noPlugins.plugins.some((p) => /__camera$/.test(p.name))
    );
    checkTrue(
        'N9: no-plugins target re-parses',
        (() => {
            try {
                parseV3Protocol(noPlugins._doc.toString());
                return true;
            } catch (e) {
                return false;
            }
        })()
    );

    // zero-alias condition → imports clean, no anchors
    const srcZero = parseV3Protocol(
        mkProtocol({
            name: 'theirs',
            conditions:
                '  - name: plain\n    commands: [{type: controller, command_name: allOn}, {type: wait, duration: 2}]'
        })
    );
    const yoursZero = parseV3Protocol(
        mkProtocol({
            name: 'yours',
            conditions: '  - name: x\n    commands: [{type: wait, duration: 1}]'
        })
    );
    const stZ = createStagingBuffer(srcZero, 'z.yaml');
    addToStaging(stZ, 0, yoursZero);
    check('N9: zero-alias condition → no anchors registered', stZ.batch.anchorRegistry.size, 0);
    const sumZ = commitStaging(stZ, yoursZero);
    check('N9: zero-alias condition imports', sumZ.conditionsAdded.join(','), 'plain');

    // depth-3 anchor chain a → b → c, topo order in output
    const srcChain = parseV3Protocol(
        mkProtocol({
            name: 'theirs',
            variables: 'variables:\n  c: &c 1\n  b: &b\n    inner: *c\n  a: &a\n    mid: *b',
            conditions:
                '  - name: chain\n    commands:\n      - {type: plugin, plugin_name: log, command_name: dump, params: *a}'
        })
    );
    const yoursChain = parseV3Protocol(
        mkProtocol({
            name: 'yours',
            conditions: '  - name: x\n    commands: [{type: wait, duration: 1}]'
        })
    );
    const stC = createStagingBuffer(srcChain, 'chain.yaml');
    addToStaging(stC, 0, yoursChain);
    check('N9: depth-3 chain registers all 3 anchors', stC.batch.anchorRegistry.size, 3);
    commitStaging(stC, yoursChain);
    const oc = yoursChain._doc.toString();
    const ia = oc.indexOf('&chain__a');
    const ib = oc.indexOf('&chain__b');
    const ic = oc.indexOf('&chain__c');
    checkTrue('N9: topo order — &c before &b before &a', ic < ib && ib < ia && ic >= 0);
    checkTrue(
        'N9: depth-3 chain re-parses',
        (() => {
            try {
                parseV3Protocol(oc);
                return true;
            } catch (e) {
                return false;
            }
        })()
    );

    // self-edge vs genuine cycle in the anchor topo sort (design §5c). A
    // self-referential anchor (&A {self: *A}) is a self-edge → ignored, no false
    // cycle. A true a↔b cycle → ANCHOR_CYCLE blocking. We exercise the topo logic
    // through validateStaging with a hand-built registry (a truly *circular* value
    // used as command params can't be JS-mirrored at all — a pre-existing
    // JSON.stringify-of-cycles limit in extractCommand, out of D4's scope).
    const yoursTopo = parseV3Protocol(
        mkProtocol({
            name: 'yours',
            conditions: '  - name: x\n    commands: [{type: wait, duration: 1}]'
        })
    );
    // self-edge: anchor "n" whose value references *n
    const selfDoc = rawDoc('n: &n {label: leaf}\n');
    const selfNode = selfDoc.getIn(['n'], true);
    selfNode.items.push(new YAML.Pair(selfDoc.createNode('self'), new YAML.Alias('n')));
    const selfStaging = {
        items: [],
        batch: {
            anchorRegistry: new Map([
                ['n', { srcValueNode: selfNode, plannedName: 'sib__n', override: false }]
            ]),
            pluginRegistry: new Map()
        }
    };
    const selfVal = validateStaging(selfStaging, yoursTopo);
    checkTrue('N9: self-edge anchor is NOT reported as a cycle', selfVal.ok);

    // genuine cycle: a → b and b → a
    const cycDoc = rawDoc('a: &a {x: 1}\nb: &b {y: 1}\n');
    const aN = cycDoc.getIn(['a'], true);
    const bN = cycDoc.getIn(['b'], true);
    aN.items[0].value = new YAML.Alias('b'); // a.x → *b
    bN.items[0].value = new YAML.Alias('a'); // b.y → *a
    const cycStaging = {
        items: [],
        batch: {
            anchorRegistry: new Map([
                ['a', { srcValueNode: aN, plannedName: 'sib__a', override: false }],
                ['b', { srcValueNode: bN, plannedName: 'sib__b', override: false }]
            ]),
            pluginRegistry: new Map()
        }
    };
    const cycVal = validateStaging(cycStaging, yoursTopo);
    checkTrue('N9: genuine a↔b cycle is blocked', !cycVal.ok);
    checkTrue(
        'N9: cycle reported as anchor-cycle',
        cycVal.blocking.some((b) => b.kind === 'anchor-cycle')
    );

    // failed-commit rollback: sabotage the LATER topo anchor; assert partial mutations reverted
    const yoursRb = parseV3Protocol(readFixture('v3_no_variables.yaml'));
    const stRb = createStagingBuffer(src, 'sib.yaml');
    addToStaging(stRb, 1, yoursRb); // color_power (first) + led_settings (second)
    const before = yoursRb._doc.toString();
    stRb.batch.anchorRegistry.get('led_settings').srcValueNode = {}; // not cloneable → throws after color_power inserted
    checkThrows(
        'N9: sabotaged commit throws COMMIT_FAILED',
        () => commitStaging(stRb, yoursRb),
        'COMMIT_FAILED'
    );
    check('N9: rollback restored yours._doc exactly', yoursRb._doc.toString(), before);
    checkTrue(
        'N9: rollback restored mirror (no partial anchors)',
        !yoursRb.variables.some((v) => /^sib(ling_source)?__/.test(v.name))
    );
}

// ─── Suite N10: preflight rejection ──────────────────────────────────────────
console.log('\n--- Suite N10: preflight rejection ---');
{
    // duplicate anchor names in source → createStagingBuffer rejects
    const dupText = mkProtocol({
        name: 'theirs',
        variables: 'variables:\n  a: &dup 1\n  b: &dup 2',
        conditions: '  - name: c\n    commands: [{type: wait, duration: *dup}]'
    });
    const dupSrc = parseV3Protocol(dupText);
    check(
        'N10: detectDuplicateAnchors finds the dup',
        detectDuplicateAnchors(dupSrc._doc).join(','),
        'dup'
    );
    checkThrows(
        'N10: createStagingBuffer rejects duplicate-anchor source',
        () => createStagingBuffer(dupSrc, 'dup.yaml'),
        'DUPLICATE_ANCHOR_SOURCE'
    );

    // broken-alias source → parseV3Protocol throws (can never enter import mode)
    const brokenText = mkProtocol({
        name: 'theirs',
        conditions: '  - name: c\n    commands: [{type: wait, duration: *missing}]'
    });
    checkThrows('N10: broken-alias source rejected at parse (cannot enter import)', () =>
        parseV3Protocol(brokenText)
    );

    // derivePrefix sanitization
    check(
        'N10: derivePrefix strips path + ext',
        derivePrefix('/a/b/Sibling Lab.yaml'),
        'Sibling_Lab__'
    );
    check('N10: derivePrefix empty for empty name', derivePrefix(''), '');
    check(
        'N10: suggestUniqueName bumps suffix',
        suggestUniqueName('x', new Set(['x', 'x_2'])),
        'x_3'
    );
}

// ─── Suite N11: add/remove plugin from registry (v0.20 UI feature) ───────────
console.log('\n--- Suite N11: add/remove plugin from registry ---');
{
    // Add a registry plugin to a protocol that starts with `plugins: []`
    // (the blank-template / from-scratch shape). The UI builds the entry via
    // createPluginEntry → _doc.createNode → docInsertPluginNode.
    const yaml = mkProtocol({
        name: 'scratch',
        plugins: 'plugins: []',
        conditions: '  - name: c0\n    commands: [{type: wait, duration: 1}]'
    });
    const exp = parseV3Protocol(yaml);
    check('N11: starts with zero plugins', exp.plugins.length, 0);

    const entry = createPluginEntry('temperature');
    checkTrue(
        'N11: createPluginEntry builds temperature w/ matlab class',
        !!entry && entry.matlab && entry.matlab.class === 'DAQThermometerPlugin'
    );

    const node = exp._doc.createNode(entry);
    docInsertPluginNode(exp, node);
    check('N11: mirror has the plugin', exp.plugins.length, 1);
    // Plugin name matches the canonical rig key `temperature` (Lisa F., 2026-06-10),
    // so the rig's config carries over.
    check('N11: mirror plugin name', exp.plugins[0].name, 'temperature');

    // Commands now resolve via matlab.class → available in the Add-command picker
    checkTrue(
        'N11: temperature in listV3PluginNames',
        listV3PluginNames(exp).includes('temperature')
    );
    checkTrue(
        'N11: temperature commands resolve',
        Object.keys(getV3PluginCommands(exp, 'temperature')).length > 0
    );

    // Re-parse the regenerated YAML — the new plugin survives a roundtrip
    const reparsed = parseV3Protocol(generateV3Protocol(exp));
    check('N11: plugin survives roundtrip', reparsed.plugins.length, 1);
    check('N11: roundtrip plugin class', reparsed.plugins[0].matlab.class, 'DAQThermometerPlugin');

    // Now remove it — both the doc node and the mirror drop
    checkTrue('N11: docRemovePlugin returns true', docRemovePlugin(exp, 'temperature') === true);
    check('N11: mirror empty after remove', exp.plugins.length, 0);
    checkTrue(
        'N11: plugins: seq empty after remove',
        exp._doc.getIn(['plugins'], true).items.length === 0
    );
    const reparsed2 = parseV3Protocol(generateV3Protocol(exp));
    check('N11: removal survives roundtrip', reparsed2.plugins.length, 0);

    // Removing a non-existent plugin is a no-op
    checkTrue('N11: remove missing plugin → false', docRemovePlugin(exp, 'nope') === false);

    // Add into a protocol that has NO plugins: key at all — section is created
    const noPlug = parseV3Protocol(readFixture('v3_no_variables.yaml'));
    const before = noPlug.plugins.length;
    docInsertPluginNode(noPlug, noPlug._doc.createNode(createPluginEntry('camera')));
    check('N11: camera added to no-plugins-key protocol', noPlug.plugins.length, before + 1);
    checkTrue('N11: plugins: section now exists', !!noPlug._doc.getIn(['plugins'], true));
    parseV3Protocol(generateV3Protocol(noPlug)); // must not throw
    pass('N11: no-plugins-key protocol re-parses after add');
}

// ════════════════════════════════════════════════════════════════════════════
// Rig-aware plugin assist (#91) + canonical-name import binding (#89)
// ════════════════════════════════════════════════════════════════════════════

// ─── Suite N12: rig YAML parse + tolerant rig→class mapping ──────────────────
console.log('\n--- Suite N12: rig-aware plugin parse + mapping ---');
{
    const findKey = (derived, key) => derived.plugins.find((p) => p.key === key);

    // (a) test_rig_1 — richest case: backlight + camera ENABLED with type/config.
    const r1 = deriveRigPlugins(parseRigYAMLText(readFixture('rigs/test_rig_1.yaml')));
    check('N12a: test_rig_1 has 3 plugins', r1.plugins.length, 3);
    check(
        'N12a: backlight → LEDControllerPlugin',
        findKey(r1, 'backlight').matlabClass,
        'LEDControllerPlugin'
    );
    checkTrue('N12a: backlight enabled', findKey(r1, 'backlight').enabled === true);
    check(
        'N12a: camera (type "Bias") → BiasPlugin',
        findKey(r1, 'camera').matlabClass,
        'BiasPlugin'
    );
    checkTrue('N12a: camera enabled', findKey(r1, 'camera').enabled === true);
    check(
        'N12a: temperature → DAQThermometerPlugin',
        findKey(r1, 'temperature').matlabClass,
        'DAQThermometerPlugin'
    );
    checkTrue('N12a: temperature disabled', findKey(r1, 'temperature').enabled === false);
    check('N12a: nothing unmapped', r1.unmapped.length, 0);

    // (b) example_rig — schema variation: backlight has NO type (com_port/ir_power),
    // camera type is "BIAS" (different casing). Tolerant mapping must still resolve.
    const r2 = deriveRigPlugins(parseRigYAMLText(readFixture('rigs/example_rig.yaml')));
    check(
        'N12b: backlight maps via KEY despite missing type',
        findKey(r2, 'backlight').matlabClass,
        'LEDControllerPlugin'
    );
    check(
        'N12b: camera "BIAS" (casing) → BiasPlugin',
        findKey(r2, 'camera').matlabClass,
        'BiasPlugin'
    );
    check(
        'N12b: temperature maps via key',
        findKey(r2, 'temperature').matlabClass,
        'DAQThermometerPlugin'
    );
    checkTrue(
        'N12b: all disabled in example_rig',
        r2.plugins.every((p) => p.enabled === false)
    );

    // (c) test_rig_2 — minimal: all disabled, no config, still mapped via key.
    const r3 = deriveRigPlugins(parseRigYAMLText(readFixture('rigs/test_rig_2.yaml')));
    check('N12c: test_rig_2 has 3 plugins', r3.plugins.length, 3);
    checkTrue(
        'N12c: all mapped via key',
        r3.plugins.every((p) => p.mapped)
    );
    checkTrue(
        'N12c: all disabled',
        r3.plugins.every((p) => p.enabled === false)
    );

    // (d) tolerant fallback + unknown degradation
    check(
        'N12d: mapRigPluginToBuiltin("camera") → camera',
        mapRigPluginToBuiltin('camera').builtinName,
        'camera'
    );
    check(
        'N12d: mapRigPluginToBuiltin("temperature") → temperature',
        mapRigPluginToBuiltin('temperature').builtinName,
        'temperature'
    );
    check(
        'N12d: legacy "thermometer" rig key still maps → temperature',
        mapRigPluginToBuiltin('thermometer').builtinName,
        'temperature'
    );
    // fictrac: physical fly-on-ball capability. Maps by key + by type; a
    // fictrac-using experiment is flagged unsupported on a rig that lacks it.
    check(
        'N12d: mapRigPluginToBuiltin("fictrac") → fictrac',
        mapRigPluginToBuiltin('fictrac').builtinName,
        'fictrac'
    );
    check(
        'N12d: fictrac maps via TYPE "FicTrac" too',
        mapRigPluginToBuiltin('ball', 'FicTrac').builtinName,
        'fictrac'
    );
    const rigBall = deriveRigPlugins(
        parseRigYAMLText('plugins:\n  fictrac:\n    enabled: true\n    type: "fictrac"\n')
    );
    checkTrue(
        'N12d: fictrac rig plugin → FicTracPlugin + enabled',
        findKey(rigBall, 'fictrac').mapped &&
            findKey(rigBall, 'fictrac').matlabClass === 'FicTracPlugin' &&
            findKey(rigBall, 'fictrac').enabled === true
    );
    checkTrue(
        'N12d: fictrac experiment UNSUPPORTED on a no-fictrac rig',
        diffRigVsProtocol(deriveRigPlugins(parseRigYAMLText('plugins: {}\n')).plugins, [
            { name: 'fictrac' }
        ]).unsupported.includes('fictrac')
    );
    checkTrue(
        'N12d: fictrac experiment SUPPORTED on a fly-on-ball rig',
        !diffRigVsProtocol(rigBall.plugins, [{ name: 'fictrac' }]).unsupported.includes('fictrac')
    );
    check(
        'N12d: unknown key + known TYPE falls back',
        mapRigPluginToBuiltin('cam2', 'LED Controller').builtinName,
        'backlight'
    );
    checkTrue(
        'N12d: unknown key + unknown type → null',
        mapRigPluginToBuiltin('zorp', 'Quantum Flux') === null
    );
    const weird = deriveRigPlugins(
        parseRigYAMLText('plugins:\n  zorp:\n    enabled: true\n    type: "Quantum Flux"\n')
    );
    checkTrue(
        'N12d: unmapped plugin surfaced (mapped=false)',
        findKey(weird, 'zorp').mapped === false
    );
    checkTrue('N12d: unmapped key listed in .unmapped', weird.unmapped.includes('zorp'));

    // (e) graceful degradation — never throws on null/partial input
    check('N12e: deriveRigPlugins(null) → empty', deriveRigPlugins(null).plugins.length, 0);
    check('N12e: deriveRigPlugins({}) → empty', deriveRigPlugins({}).plugins.length, 0);
    check(
        'N12e: deriveRigPlugins({plugins:null}) → empty',
        deriveRigPlugins({ plugins: null }).plugins.length,
        0
    );
    check(
        'N12e: empty rig text parses to {}',
        JSON.stringify(parseRigYAMLText('# only a comment\n')),
        '{}'
    );
    checkThrows(
        'N12e: malformed rig YAML throws RIG_PARSE_ERROR',
        () => parseRigYAMLText('a: [b: c: d'),
        'RIG_PARSE_ERROR'
    );
    checkThrows(
        'N12e: non-mapping rig root throws',
        () => parseRigYAMLText('- a\n- b\n'),
        'RIG_PARSE_ERROR'
    );

    // (f) diffRigVsProtocol — mismatch detection (name-based)
    const d1 = diffRigVsProtocol(r1.plugins, [{ name: 'backlight' }]);
    check('N12f: backlight declared → not unsupported', d1.unsupported.length, 0);
    checkTrue('N12f: camera enabled-but-unused flagged', d1.unused.includes('camera'));
    checkTrue(
        'N12f: disabled temperature not flagged as unused',
        !d1.unused.includes('temperature')
    );
    const d2 = diffRigVsProtocol(r1.plugins, [{ name: 'thermometer' }]);
    checkTrue(
        'N12f: thermometer name not an enabled rig key → unsupported',
        d2.unsupported.includes('thermometer')
    );
    const d3 = diffRigVsProtocol(r1.plugins, [
        { name: 'log' },
        { name: 'camera' },
        { name: 'backlight' }
    ]);
    checkTrue('N12f: log excluded from unsupported', !d3.unsupported.includes('log'));
    check('N12f: all enabled rig plugins declared → none unused', d3.unused.length, 0);
}

// ─── Suite N12io: rig io: block — roles + power-on defaults (#135) ───────────
console.log('\n--- Suite N12io: rig io: block (#135) ---');
{
    // (a) full fixture: both ports, fw-gated roles, 5 V AO idle. Ports are
    // 1-BASED — matching the board silkscreen ("Digital IO 1/2 (5V)") and the
    // 0xAA wire channel, so one number names the BNC everywhere.
    const io = parseRigIo(parseRigYAMLText(readFixture('rigs/io_rig.yaml')));
    check('N12io-a: ports are 1-based (silkscreen numbering)', io.dio[0].port, 1);
    check('N12io-a: second slot is port 2', io.dio[1].port, 2);
    check('N12io-a: port 1 role', io.dio[0].role, 'out_programmable');
    check('N12io-a: port 1 default high', io.dio[0].default, 1);
    check('N12io-a: port 2 fw-gated role kept', io.dio[1].role, 'out_debug_framescan');
    check('N12io-a: port 2 default (unset) → 0', io.dio[1].default, 0);
    check('N12io-a: ai role in', io.ai.role, 'in');
    check('N12io-a: ao role programmable', io.ao.role, 'programmable');
    check('N12io-a: ao default 5 V (volts, not mV)', io.ao.default, 5);
    check('N12io-a: clean fixture has no warnings', io.warnings.length, 0);

    // (b) graceful degradation — the never-throws contract.
    const off = parseRigIo(null);
    check('N12io-b: null rigData → port 1 off', off.dio[0].role, 'off');
    check('N12io-b: null rigData → ao off', off.ao.role, 'off');
    check('N12io-b: null rigData → ao default null', off.ao.default, null);
    check('N12io-b: missing io: block → all off', parseRigIo({ arena: 'G6_2x10' }).ai.role, 'off');
    check('N12io-b: io: not a mapping → all off', parseRigIo({ io: 'yes' }).dio[1].role, 'off');
    // existing rig fixtures (no io: block) parse to all-off without warnings
    const legacy = parseRigIo(parseRigYAMLText(readFixture('rigs/test_rig_1.yaml')));
    check('N12io-b: legacy rig (no io:) → all off', legacy.dio[0].role, 'off');
    check('N12io-b: legacy rig (no io:) → no warnings', legacy.warnings.length, 0);

    // (c) malformed entries degrade to off WITH a warning. port: 0 is the
    // 0-based trap (the early #135 sketch used it) — rejected with a warning
    // that names the silkscreen convention, never silently remapped.
    const bad = parseRigIo({
        io: {
            dio: [
                { port: 7, role: 'out_programmable' },
                { port: 0, role: 'out_programmable' },
                { port: 1, role: 'sideways' },
                'junk'
            ],
            ai: { role: 'telepathy' },
            ao: { role: 'programmable', default: 'lots' }
        }
    });
    check('N12io-c: out-of-range port ignored', bad.dio[1].role, 'off');
    check('N12io-c: unknown dio role → off', bad.dio[0].role, 'off');
    checkTrue(
        'N12io-c: 0-based port rejected, warning names the silkscreen',
        bad.warnings.some((w) => /port "0"/.test(w) && /Digital IO n \(5V\)/.test(w)),
        bad.warnings.join(' | ')
    );
    check('N12io-c: unknown ai role → off', bad.ai.role, 'off');
    check('N12io-c: non-numeric ao default → null', bad.ao.default, null);
    check('N12io-c: five warnings, one per fault', bad.warnings.length, 5);
    checkTrue(
        'N12io-c: warning names the bad role',
        bad.warnings.some((w) => /sideways/.test(w)),
        bad.warnings.join(' | ')
    );

    // (c2) #168: Digital IO 1 has no route to the panels' EINT trigger net — in_trigger on
    // port 1 degrades to off with a warning naming Digital IO 2; port 2 keeps it.
    const trig = parseRigIo({
        io: {
            dio: [
                { port: 1, role: 'in_trigger' },
                { port: 2, role: 'in_trigger' }
            ]
        }
    });
    check('N12io-c2: port 1 in_trigger → off (no EINT route)', trig.dio[0].role, 'off');
    check('N12io-c2: port 2 in_trigger kept (the EINT route)', trig.dio[1].role, 'in_trigger');
    checkTrue(
        'N12io-c2: one warning, naming Digital IO 2',
        trig.warnings.length === 1 &&
            /port 1 cannot be in_trigger/.test(trig.warnings[0]) &&
            /Digital IO 2/.test(trig.warnings[0]),
        trig.warnings.join(' | ')
    );
    // The Studio side: Digital IO 1 offers no in_trigger option at all (the reason is in its
    // tooltip), capability gating never adds it back, and the apply path refuses to send it.
    const studioHtml = fs.readFileSync(path.join(__dirname, '..', 'arena_studio.html'), 'utf8');
    const dio1Select = (studioHtml.match(/<select id="cIoRoleDio1"[\s\S]*?<\/select>/) || [''])[0];
    checkTrue('N12io-c2: Studio DIO 1 select found', dio1Select.length > 0, 'select missing');
    checkTrue(
        'N12io-c2: Studio DIO 1 has no in_trigger option',
        !/value="in_trigger"/.test(dio1Select),
        dio1Select
    );
    checkTrue(
        'N12io-c2: Studio DIO 1 tooltip says why (only Digital IO 2 reaches EINT)',
        /id="cIoRoleDio1" title="[^"]*only Digital IO 2 reaches the panels' trigger input \(EINT\)/.test(
            studioHtml
        ),
        'tooltip changed'
    );
    checkTrue(
        'N12io-c2: capability gating never enables DIO 1 in_trigger',
        !/gate\('cIoRoleDio1',\s*'in_trigger'/.test(studioHtml),
        'found a gate() call for cIoRoleDio1 in_trigger'
    );
    checkTrue(
        'N12io-c2: apply path skips in_trigger on channel 1',
        /if \(ch === 1 && r === 'in_trigger'\)/.test(studioHtml),
        'apply guard missing'
    );

    // (d) value clamping.
    const clamp = parseRigIo({
        io: {
            dio: [{ port: 1, role: 'out_programmable', default: true }],
            ao: { role: 'programmable', default: 9 }
        }
    });
    check('N12io-d: boolean default → 1', clamp.dio[0].default, 1);
    check('N12io-d: ao default clamped to 5 V', clamp.ao.default, 5);
    checkTrue(
        'N12io-d: clamp warns',
        clamp.warnings.some((w) => /clamped/.test(w))
    );

    // (e) role vocabularies exported for the UI (fw-gated greying).
    checkTrue('N12io-e: RIG_IO_ROLES.dio lists all four roles', RIG_IO_ROLES.dio.length === 4);
    checkTrue(
        'N12io-e: fw-gated roles are a subset of the role lists',
        RIG_IO_ROLES.fwGated.dio.every((r) => RIG_IO_ROLES.dio.includes(r)) &&
            RIG_IO_ROLES.fwGated.ao.every((r) => RIG_IO_ROLES.ao.includes(r)) &&
            RIG_IO_ROLES.fwGated.ai.every((r) => RIG_IO_ROLES.ai.includes(r))
    );
    checkTrue(
        'N12io-e: the apply-at-connect roles are NOT fw-gated',
        !RIG_IO_ROLES.fwGated.dio.includes('out_programmable') &&
            !RIG_IO_ROLES.fwGated.ao.includes('programmable')
    );
}

// ─── Suite N12io34: rig io: ports 3/4 — the Digital IO 3/4 pair ──────────────
console.log('\n--- Suite N12io34: rig io: Digital IO 3/4 pair ---');
{
    // Arrays are compared by value in this suite (the file's check() is ===).
    const checkEq = (label, got, want) => check(label, JSON.stringify(got), JSON.stringify(want));
    const none = parseRigIo({ io: { dio: [{ port: 1, role: 'out_programmable' }] } });
    checkEq('N12io34: not listed → not declared', none.dio34.declared, false);
    check("N12io34: not listed → mode null (don't touch)", none.dio34.mode, null);
    checkEq('N12io34: dio stays exactly two entries', none.dio.length, 2);
    checkEq('N12io34: parseRigIo(null) has the pair', parseRigIo(null).dio34.ports.length, 2);

    const ins = parseRigIo({
        io: {
            dio: [
                { port: 3, role: 'in', edges: 'rising' },
                { port: 4, role: 'in', edges: 'Both' }
            ]
        }
    });
    checkEq('N12io34: both in → inputs', [ins.dio34.declared, ins.dio34.mode], [true, 'inputs']);
    checkEq(
        'N12io34: per-port edges',
        ins.dio34.ports.map((p) => p.port + ':' + p.edges),
        ['3:rising', '4:both']
    );
    checkEq('N12io34: no warnings', ins.warnings, []);

    const oneIn = parseRigIo({ io: { dio: [{ port: 4, role: 'in', edges: 'falling' }] } });
    checkEq('N12io34: one in + one unlisted → inputs', oneIn.dio34.mode, 'inputs');
    checkEq('N12io34: the unlisted port logs nothing', oneIn.dio34.ports[0].edges, 'off');

    const offs = parseRigIo({
        io: {
            dio: [
                { port: 3, role: 'off' },
                { port: 4, role: 'off' }
            ]
        }
    });
    checkEq(
        'N12io34: both off → declared (the BNCs exist) but not applied',
        [offs.dio34.declared, offs.dio34.mode],
        [true, null]
    );

    const outs = parseRigIo({
        io: {
            dio: [
                { port: 3, role: 'out_programmable', default: 1 },
                { port: 4, role: 'out_programmable' }
            ]
        }
    });
    checkEq('N12io34: both out → outputs', outs.dio34.mode, 'outputs');
    checkEq(
        'N12io34: output defaults',
        outs.dio34.ports.map((p) => p.default),
        [1, 0]
    );

    const mixed = parseRigIo({
        io: {
            dio: [
                { port: 3, role: 'in', edges: 'both' },
                { port: 4, role: 'out_programmable' }
            ]
        }
    });
    checkEq('N12io34: in + out is a conflict → not applied', mixed.dio34.mode, null);
    checkEq('N12io34: …and no edge logging survives it', mixed.dio34.ports[0].edges, 'off');
    checkTrue(
        'N12io34: …with a warning naming the shared direction line',
        mixed.warnings.some((w) => /share one direction line/.test(w))
    );

    const bad = parseRigIo({
        io: {
            dio: [
                { port: 3, role: 'in_trigger' },
                { port: 4, role: 'out_programmable', edges: 'rising', trigger: 'stop' },
                { port: 5, role: 'in' }
            ]
        }
    });
    checkEq('N12io34: no panel-trigger role on port 3', bad.dio34.ports[0].role, 'off');
    checkEq('N12io34: edges on an output are ignored', bad.dio34.ports[1].edges, 'off');
    checkTrue(
        'N12io34: unknown role warned',
        bad.warnings.some((w) => /unknown dio port 3 role/.test(w))
    );
    checkTrue(
        'N12io34: edges-on-output warned',
        bad.warnings.some((w) => /edge logging needs role in/.test(w))
    );
    checkTrue(
        'N12io34: trigger is reserved, warned',
        bad.warnings.some((w) => /trigger is reserved/.test(w))
    );
    checkTrue(
        'N12io34: port 5 rejected with the 1-to-4 message',
        bad.warnings.some((w) => /ports are 1 to 4/.test(w))
    );

    const badEdge = parseRigIo({ io: { dio: [{ port: 3, role: 'in', edges: 'change' }] } });
    checkEq('N12io34: unknown edges → off', badEdge.dio34.ports[0].edges, 'off');
    checkTrue(
        'N12io34: …with a warning',
        badEdge.warnings.some((w) => /unknown dio port 3 edges/.test(w))
    );

    checkEq('N12io34: role vocabulary', RIG_IO_ROLES.dio34, ['off', 'in', 'out_programmable']);
    checkEq('N12io34: edge vocabulary matches the wire', RIG_IO_ROLES.dio34Edges, [
        'off',
        'rising',
        'falling',
        'both'
    ]);

    // The shipped 10-of-14 rig lists the ports (its controller board has them).
    const shipped = parseRigIo(
        parseRigYAMLText(
            fs.readFileSync(
                path.join(__dirname, '..', 'configs', 'rigs', 'g6_3x10of14.yaml'),
                'utf8'
            )
        )
    );
    checkEq(
        'N12io34: g6_3x10of14.yaml declares the pair as inputs, logging off',
        [
            shipped.dio34.declared,
            shipped.dio34.mode,
            shipped.dio34.ports[0].edges,
            shipped.dio34.ports[1].edges
        ],
        [true, 'inputs', 'off', 'off']
    );
    checkEq('N12io34: g6_3x10of14.yaml parses without warnings', shipped.warnings, []);
}

// ─── Suite N13: D4 import binds canonical rig plugin names (#89) ─────────────
console.log('\n--- Suite N13: import canonical plugin binding (#89) ---');
{
    const camSrc = (name) =>
        mkProtocol({
            name: name || 'theirs',
            rig: '/their/rig.yaml',
            plugins: 'plugins:\n  - {name: camera, type: class, matlab: {class: BiasPlugin}}',
            conditions:
                '  - name: cam trial\n    commands:\n      - {type: plugin, plugin_name: camera, command_name: getTimestamp}'
        });

    // (a) camera-less target: canonical `camera` is added UN-prefixed, never namespaced.
    const src = parseV3Protocol(camSrc());
    const yours = parseV3Protocol(
        mkProtocol({
            name: 'yours',
            rig: '/your/rig.yaml',
            conditions: '  - name: x\n    commands: [{type: wait, duration: 1}]'
        })
    );
    const st = createStagingBuffer(src, 'their_lib.yaml');
    addToStaging(st, 0, yours);
    const entry = st.batch.pluginRegistry.get('camera');
    check('N13a: action is add (target lacks camera)', entry.action, 'add');
    checkTrue('N13a: marked canonical', entry.canonical === true);
    check('N13a: planned name is canonical (unprefixed)', entry.plannedName, 'camera');
    const sum = commitStaging(st, yours);
    checkTrue('N13a: camera reported added', sum.pluginsAdded.includes('camera'));
    checkTrue(
        'N13a: camera declared with canonical name',
        yours.plugins.some((p) => p.name === 'camera')
    );
    const outA = yours._doc.toString();
    checkTrue('N13a: plugin_name stays "camera"', /plugin_name:\s*"?camera"?/.test(outA));
    checkTrue(
        'N13a: NEVER prefixed (#89)',
        !/their_lib__camera/.test(outA) && !yours.plugins.some((p) => /__camera$/.test(p.name))
    );

    // (b) target already declares camera → merge (protocol authoritative), no new plugin.
    const src2 = parseV3Protocol(camSrc());
    const yoursDecl = parseV3Protocol(
        mkProtocol({
            name: 'yours',
            rig: '/your/rig.yaml',
            plugins:
                'plugins:\n  - {name: camera, type: class, matlab: {class: BiasPlugin}, config: {frame_rate: 60}}',
            experiment: 'existing',
            conditions: '  - name: existing\n    commands: [{type: wait, duration: 1}]'
        })
    );
    const st2 = createStagingBuffer(src2, 'their_lib.yaml');
    addToStaging(st2, 0, yoursDecl);
    const e2 = st2.batch.pluginRegistry.get('camera');
    check('N13b: canonical name present in target → merge', e2.action, 'merge');
    check('N13b: merges with existing camera', e2.mergeWith, 'camera');
    const pcount = yoursDecl.plugins.length;
    const sum2 = commitStaging(st2, yoursDecl);
    check('N13b: no plugin added on canonical merge', yoursDecl.plugins.length, pcount);
    checkTrue('N13b: merge recorded', sum2.pluginsMerged.includes('camera'));
    checkTrue(
        'N13b: target camera config preserved (authoritative)',
        yoursDecl.plugins.find((p) => p.name === 'camera').config.frame_rate === 60
    );

    // (c) non-canonical custom plugin with no rig support → still namespaced (regression guard).
    const srcCustom = parseV3Protocol(
        mkProtocol({
            name: 'theirs',
            rig: '/their/rig.yaml',
            plugins:
                'plugins:\n  - {name: widget, type: class, matlab: {class: WidgetPlugin}, config: {chan: 2}}',
            conditions:
                '  - name: w trial\n    commands:\n      - {type: plugin, plugin_name: widget, command_name: go}'
        })
    );
    const yoursC = parseV3Protocol(
        mkProtocol({
            name: 'yours',
            conditions: '  - name: x\n    commands: [{type: wait, duration: 1}]'
        })
    );
    const stC = createStagingBuffer(srcCustom, 'their_lib.yaml');
    addToStaging(stC, 0, yoursC);
    const eC = stC.batch.pluginRegistry.get('widget');
    check('N13c: non-canonical custom plugin → add', eC.action, 'add');
    checkTrue('N13c: not marked canonical', !eC.canonical);
    check('N13c: still namespaced with prefix', eC.plannedName, 'their_lib__widget');

    // (d) opts.rigPluginNames extends the canonical set with loaded-rig names.
    const srcRig = parseV3Protocol(
        mkProtocol({
            name: 'theirs',
            rig: '/their/rig.yaml',
            plugins: 'plugins:\n  - {name: specialCam, type: class, matlab: {class: BiasPlugin}}',
            conditions:
                '  - name: s trial\n    commands:\n      - {type: plugin, plugin_name: specialCam, command_name: getTimestamp}'
        })
    );
    const yoursR = parseV3Protocol(
        mkProtocol({
            name: 'yours',
            conditions: '  - name: x\n    commands: [{type: wait, duration: 1}]'
        })
    );
    const stR = createStagingBuffer(srcRig, 'their_lib.yaml', { rigPluginNames: ['specialCam'] });
    addToStaging(stR, 0, yoursR);
    const eR = stR.batch.pluginRegistry.get('specialCam');
    checkTrue('N13d: rig-declared name marked canonical', eR.canonical === true);
    check('N13d: rig-declared name not prefixed', eR.plannedName, 'specialCam');
    // setPluginPlannedName must be a no-op on a canonical bind (can't re-break it).
    setPluginPlannedName(stR, 'specialCam', 'their_lib__specialCam');
    check(
        'N13d: canonical bind is non-renamable',
        stR.batch.pluginRegistry.get('specialCam').plannedName,
        'specialCam'
    );
    // prefix change must not re-prefix a canonical bind either.
    setStagingPrefix(stR, 'zzz__');
    check(
        'N13d: prefix change leaves canonical bind alone',
        stR.batch.pluginRegistry.get('specialCam').plannedName,
        'specialCam'
    );
}

// ─── Suite 31: variables-section ORDERING — the "frozen editor" bug ───────────
// docCreateVariable must insert `variables:` BEFORE the alias-bearing sections
// (experiment:/conditions:). When the section was appended at the end (old
// doc.set), a freshly-created anchor sat AFTER the command alias bound to it, so
// experiment._doc.toString() threw "Unresolved alias" — which fires from
// snapshotState() on the NEXT pushUndo, freezing the editor.
console.log('\n--- Suite 32: variables ordering (frozen-editor bugfix) ---');
{
    const yaml =
        [
            'version: 3',
            'experiment_info: {name: t}',
            'rig: "/tmp/r.yaml"',
            'experiment: [c1]',
            'conditions:',
            '  - name: c1',
            '    commands:',
            '      - type: wait',
            '        duration: 5'
        ].join('\n') + '\n';
    const exp = parseV3Protocol(yaml); // NO variables: section
    docCreateVariable(exp, 'pause_short', 1);
    docBindToAnchor(exp, ['conditions', 0, 'commands', 0, 'duration'], 'pause_short');

    let text = null;
    let threw = null;
    try {
        text = exp._doc.toString();
    } catch (e) {
        threw = e.message;
    }
    checkTrue(
        '31.1: toString() does not throw after binding on a no-variables doc',
        threw === null,
        threw || ''
    );
    if (text) {
        const ai = text.indexOf('&pause_short');
        const li = text.indexOf('*pause_short');
        checkTrue(
            '31.2: anchor &pause_short precedes alias *pause_short',
            ai >= 0 && li >= 0 && ai < li,
            'anchorIdx=' + ai + ' aliasIdx=' + li
        );
        checkTrue(
            '31.3: variables: section sits before conditions:',
            text.indexOf('\nvariables:') >= 0 &&
                text.indexOf('\nvariables:') < text.indexOf('\nconditions:'),
            text.slice(0, 90)
        );
        const re = parseV3Protocol(text);
        check(
            '31.4: rebound field resolves to the anchor value',
            re.conditions[0].commands[0].duration,
            1
        );
    }
}

// ─── Suite 33: G6-only I/O commands (setAnalogOut / setDigitalOut) ──────────
console.log('\n--- Suite 33: G6-only analog/digital output commands ---');
{
    const text = readFixture('v3_g6_io.yaml');
    const exp1 = parseV3Protocol(text);
    const regen = generateV3Protocol(exp1);
    const exp2 = parseV3Protocol(regen);

    check('33.1: version', exp1.version, 3);
    check('33.2: single condition', exp1.conditions.length, 1);

    const cmds = exp1.conditions[0].commands;
    const dOn = cmds.find((c) => c.command_name === 'setDigitalOut' && c.state === 1);
    const ao = cmds.find((c) => c.command_name === 'setAnalogOut');
    const dOff = cmds.find((c) => c.command_name === 'setDigitalOut' && c.state === 0);

    checkTrue('33.3: setDigitalOut (HIGH) parsed', !!dOn);
    check('33.4: setDigitalOut channel preserved', dOn && dOn.channel, 1);
    check('33.5: setDigitalOut state=1 preserved', dOn && dOn.state, 1);
    checkTrue('33.6: setAnalogOut parsed', !!ao);
    check('33.7: setAnalogOut mv preserved', ao && ao.mv, 2500);
    checkTrue('33.8: setDigitalOut (LOW) parsed', !!dOff);
    check('33.9: setDigitalOut state=0 preserved', dOff && dOff.state, 0);

    // Fields must NOT be swallowed into _unknownKeys (they're first-class keys).
    checkTrue(
        '33.10: mv is not an unknown key',
        !(ao && ao._unknownKeys && 'mv' in ao._unknownKeys)
    );

    // parse → generate → parse is stable
    checkTrue(
        '33.11: parse → generate → parse data model stable',
        JSON.stringify(dropDoc(exp1)) === JSON.stringify(dropDoc(exp2))
    );
    checkTrue('33.12: mv survives in regen YAML', regen.includes('mv: 2500'));
    checkTrue('33.13: channel survives in regen YAML', /channel: 1/.test(regen));

    // Export warnings: G6-only command warns on a non-G6 arena, not on G6.
    const warnG6 = collectExportWarnings(exp1, 'G6');
    const warnG41 = collectExportWarnings(exp1, 'G4.1');
    const warnNone = collectExportWarnings(exp1); // no generation → no g6 warning
    const g6Warns = (w) => w.warnings.filter((x) => x.kind === 'g6-only-command');
    check('33.14: no g6-only warning on G6', g6Warns(warnG6).length, 0);
    check('33.15: two g6-only warnings on G4.1 (AO + DO)', g6Warns(warnG41).length, 2);
    check('33.16: no g6-only warning when generation unknown', g6Warns(warnNone).length, 0);
    checkTrue(
        '33.17: warning names the command + generation',
        g6Warns(warnG41).some((x) => x.name === 'setAnalogOut' && /G4\.1/.test(x.message))
    );

    // Instantaneous: neither command contributes a duration (only trialParams
    // duration 3 + wait 3 count). We assert no duration field leaked onto them.
    checkTrue('33.18: setAnalogOut has no duration field', ao && ao.duration === undefined);
    checkTrue('33.19: setDigitalOut has no duration field', dOn && dOn.duration === undefined);
}

// ─── Suite 33b: ledDrive (BuckPuck LED %) roundtrip + g6-only ───────────────
// ledDrive is a G6-only controller command taking a `percent` (0–100); the
// runner maps % → control voltage → SET_AO_VOLTAGE. Here we only assert the
// authoring/YAML contract: `percent` is a first-class key that survives
// generate → parse and that ledDrive warns g6-only off a G6 arena. (Built on the
// known-good g6_io fixture so we don't hand-author YAML or touch a shared file.)
console.log('\n--- Suite 33b: ledDrive (BuckPuck LED %) ---');
{
    // Author ledDrive INTO the YAML text (so the parsed doc + object both carry
    // it) rather than mutating the projection — generate serializes from the doc.
    const text =
        readFixture('v3_g6_io.yaml').trimEnd() +
        '\n' +
        '      - type: "controller"\n' +
        '        command_name: "ledDrive"\n' +
        '        percent: 62.5\n';
    const exp1 = parseV3Protocol(text);
    const regen = generateV3Protocol(exp1);
    const exp2 = parseV3Protocol(regen);
    const led = exp2.conditions[0].commands.find((c) => c.command_name === 'ledDrive');

    checkTrue('33b.1: ledDrive roundtrips through generate → parse', !!led);
    check('33b.2: percent preserved', led && led.percent, 62.5);
    checkTrue(
        '33b.3: percent is a first-class key (not swallowed as unknown)',
        led && !(led._unknownKeys && 'percent' in led._unknownKeys)
    );
    checkTrue('33b.4: percent survives in regen YAML', /percent:\s*62\.5/.test(regen));
    checkTrue('33b.5: ledDrive has no duration field', led && led.duration === undefined);

    const ledWarns = (gen) =>
        collectExportWarnings(exp1, gen).warnings.filter(
            (x) => x.kind === 'g6-only-command' && x.name === 'ledDrive'
        );
    check('33b.6: ledDrive warns g6-only on G4.1', ledWarns('G4.1').length, 1);
    check('33b.7: no ledDrive g6-only warning on G6', ledWarns('G6').length, 0);
}

// ─── Suite 34: negative frame_rate = Mode-2 reverse (fw ee74c33, fw #4) ─────
console.log('\n--- Suite 34: negative frame_rate (Mode-2 reverse playback) ---');
{
    // Round-trip: a negative rate must survive parse → regen → parse as a
    // signed number (older tooling clamped/rejected it; firmware reads int16).
    const text = [
        'version: 3',
        '',
        'experiment_info:',
        '  name: "reverse playback"',
        '',
        'rig: "./configs/rigs/cshl_g6_2x10.yaml"',
        '',
        'experiment:',
        '  - "reverse"',
        '',
        'conditions:',
        '  - name: "reverse"',
        '    commands:',
        '      - type: "controller"',
        '        command_name: "trialParams"',
        '        pattern: "grating_sq"',
        '        pattern_ID: 2',
        '        duration: 3',
        '        mode: 2',
        '        frame_index: 0',
        '        frame_rate: -30',
        '        gain: 0',
        ''
    ].join('\n');
    const exp = parseV3Protocol(text);
    const tp = exp.conditions[0].commands[0];
    check('34.1: frame_rate parses signed', tp.frame_rate, -30);
    const regen = generateV3Protocol(exp);
    checkTrue(
        '34.2: negative rate survives regen',
        /frame_rate: -30/.test(regen),
        regen.slice(0, 60)
    );
    check(
        '34.3: re-parse matches',
        parseV3Protocol(regen).conditions[0].commands[0].frame_rate,
        -30
    );
    check('34.4: no blocking errors', collectBlockingErrors(exp).errors.length, 0);

    // Schema (clamp-to-legal in the designer): negatives are in-range now, and
    // the max dropped to 32767 — a u16-era 65535 would alias to reverse on the
    // signed firmware, so the clamp must catch it.
    const schema = getV3CommandParams(exp, 'controller', null, 'trialParams').frame_rate;
    check('34.5: schema min is -32768', schema.min, -32768);
    check('34.6: schema max is 32767 (not 65535)', schema.max, 32767);
    check('34.7: clamp keeps -30', clampToSchema(-30, schema).value, -30);
    checkTrue('34.7b: in-range value unchanged', clampToSchema(-30, schema).changed === false);
    check('34.8: clamp pulls -40000 up to -32768', clampToSchema(-40000, schema).value, -32768);
    check(
        '34.9: clamp pulls u16-era 65535 down to 32767',
        clampToSchema(65535, schema).value,
        32767
    );
}

// ─── Suite 35: per-trial duty (fw #33) + int16 gain (fw #4) on trialParams ──
// duty is the optional 12th TRIAL_PARAMS byte: a per-trial brightness override,
// 0 = the pattern's stored duty_cycle. Authoring contract: `duty` is a
// first-class trialParams key (roundtrips, not `_unknownKeys`), OPTIONAL in the
// schema (absent stays absent — the runner sends 0 for it), default 0 so a
// designer-seeded field is a visible no-op until edited. gain widened to int16.
console.log('\n--- Suite 35: trialParams duty (per-trial brightness) + int16 gain ---');
{
    const text = [
        'version: 3',
        '',
        'experiment_info:',
        '  name: "duty override"',
        '',
        'rig: "./configs/rigs/cshl_g6_2x10.yaml"',
        '',
        'experiment:',
        '  - "dimmed"',
        '  - "plain"',
        '',
        'conditions:',
        '  - name: "dimmed"',
        '    commands:',
        '      - type: "controller"',
        '        command_name: "trialParams"',
        '        pattern: "grating_sq"',
        '        pattern_ID: 2',
        '        duration: 3',
        '        mode: 2',
        '        frame_index: 0',
        '        frame_rate: 30',
        '        gain: -500',
        '        duty: 200',
        '  - name: "plain"',
        '    commands:',
        '      - type: "controller"',
        '        command_name: "trialParams"',
        '        pattern: "grating_sq"',
        '        pattern_ID: 2',
        '        duration: 3',
        '        mode: 2',
        '        frame_index: 0',
        '        frame_rate: 30',
        '        gain: 0',
        ''
    ].join('\n');
    const exp = parseV3Protocol(text);
    const dimmed = exp.conditions[0].commands[0];
    const plain = exp.conditions[1].commands[0];

    check('35.1: duty parses as a first-class key', dimmed.duty, 200);
    checkTrue(
        '35.2: duty not swallowed into _unknownKeys',
        !(dimmed._unknownKeys && 'duty' in dimmed._unknownKeys)
    );
    checkTrue('35.3: omitted duty stays absent (no default injection)', plain.duty === undefined);

    const regen = generateV3Protocol(exp);
    checkTrue('35.4: duty survives regen YAML', /duty:\s*200/.test(regen));
    const exp2 = parseV3Protocol(regen);
    check('35.5: re-parse matches', exp2.conditions[0].commands[0].duty, 200);
    checkTrue(
        '35.6: omitted duty still absent after regen -> parse',
        exp2.conditions[1].commands[0].duty === undefined
    );
    check('35.7: no blocking errors', collectBlockingErrors(exp).errors.length, 0);

    // Schema: optional-with-default so designer-created commands seed 128 but
    // the parser never injects it into loaded protocols.
    const schema = getV3CommandParams(exp, 'controller', null, 'trialParams');
    checkTrue('35.8: duty in trialParams schema', !!schema.duty);
    checkTrue('35.9: duty is optional (required falsy)', !schema.duty.required);
    check('35.10: duty default 0 (no override)', schema.duty.default, 0);
    check('35.11: duty min 0', schema.duty.min, 0);
    check('35.12: duty max 255', schema.duty.max, 255);
    check('35.13: clamp pulls 300 down to 255', clampToSchema(300, schema.duty).value, 255);

    // gain rode the same fw #4 re-layout: int8 -> int16 on the wire; the
    // schema must accept the widened range (and the -500 above must parse).
    check('35.14: gain -500 parses (past old int8 floor)', dimmed.gain, -500);
    check('35.15: gain schema min -32768', schema.gain.min, -32768);
    check('35.16: gain schema max 32767', schema.gain.max, 32767);
}

// ─── Suite 36: conditional LED activation (nested object on trialParams) ────
// led_activation is a nested { level, hysteresis, on_ranges:[[a,b],...] } object
// on a trialParams command — the first NON-scalar controller param. Authoring
// contract: it's a first-class key (round-trips, not `_unknownKeys`), preserves
// nested structure, is OPTIONAL with no default (absent stays absent), and the
// schema advertises it as an object with sub-field metadata.
console.log('\n--- Suite 36: trialParams led_activation (conditional LED) ---');
{
    const text = [
        'version: 3',
        '',
        'experiment_info:',
        '  name: "conditional LED"',
        '',
        'rig: "./configs/rigs/cshl_g6_2x10.yaml"',
        '',
        'experiment:',
        '  - "gated"',
        '  - "plain"',
        '',
        'conditions:',
        '  - name: "gated"',
        '    commands:',
        '      - type: "controller"',
        '        command_name: "trialParams"',
        '        pattern: "closed_loop_grating"',
        '        pattern_ID: 2',
        '        duration: 30',
        '        mode: 3',
        '        frame_index: 0',
        '        frame_rate: 0',
        '        gain: 0',
        '        led_activation:',
        '          level: 20',
        '          hysteresis: 3',
        '          on_ranges:',
        '            - [50, 100]',
        '            - [150, 180]',
        '  - name: "plain"',
        '    commands:',
        '      - type: "controller"',
        '        command_name: "trialParams"',
        '        pattern: "closed_loop_grating"',
        '        pattern_ID: 2',
        '        duration: 30',
        '        mode: 3',
        '        frame_index: 0',
        '        frame_rate: 0',
        '        gain: 0',
        ''
    ].join('\n');
    const exp = parseV3Protocol(text);
    const gated = exp.conditions[0].commands[0];
    const plain = exp.conditions[1].commands[0];

    checkTrue('36.1: led_activation parses as a first-class key', !!gated.led_activation);
    checkTrue(
        '36.2: not swallowed into _unknownKeys',
        !(gated._unknownKeys && 'led_activation' in gated._unknownKeys)
    );
    check('36.3: nested level preserved', gated.led_activation.level, 20);
    check('36.4: nested hysteresis preserved', gated.led_activation.hysteresis, 3);
    check(
        '36.5: nested on_ranges preserved',
        JSON.stringify(gated.led_activation.on_ranges),
        '[[50,100],[150,180]]'
    );
    checkTrue(
        '36.6: omitted stays absent (no default injection)',
        plain.led_activation === undefined
    );

    const regen = generateV3Protocol(exp);
    checkTrue('36.7: led_activation survives regen YAML', /led_activation:/.test(regen));
    checkTrue('36.8: nested on_ranges survive regen', /on_ranges/.test(regen) && /180/.test(regen));
    const exp2 = parseV3Protocol(regen);
    check('36.9: re-parse level matches', exp2.conditions[0].commands[0].led_activation.level, 20);
    check(
        '36.10: re-parse on_ranges match',
        JSON.stringify(exp2.conditions[0].commands[0].led_activation.on_ranges),
        '[[50,100],[150,180]]'
    );
    check('36.11: no blocking errors', collectBlockingErrors(exp).errors.length, 0);

    const sch = getV3CommandParams(exp, 'controller', null, 'trialParams');
    checkTrue('36.12: led_activation in schema', !!sch.led_activation);
    check('36.13: schema type is object', sch.led_activation.type, 'object');
    checkTrue('36.14: led_activation is optional', !sch.led_activation.required);
    checkTrue('36.15: no default (not auto-seeded)', sch.led_activation.default === undefined);
    checkTrue(
        '36.16: schema advertises sub-fields',
        !!(sch.led_activation.fields && sch.led_activation.fields.level)
    );

    // v0.86 graded zones: baseline + zones[{level, ramp_in, ramp_out}] round-trip
    // as nested structure (lists of lists inside a list of maps), and the legacy
    // sugar keys stay untouched beside them.
    const zText = [
        'version: 3',
        '',
        'experiment_info:',
        '  name: "graded LED"',
        '',
        'rig: "./configs/rigs/cshl_g6_2x10.yaml"',
        '',
        'experiment:',
        '  - "graded"',
        '',
        'conditions:',
        '  - name: "graded"',
        '    commands:',
        '      - type: "controller"',
        '        command_name: "trialParams"',
        '        pattern: "closed_loop_grating"',
        '        pattern_ID: 2',
        '        duration: 30',
        '        mode: 3',
        '        frame_index: 0',
        '        frame_rate: 0',
        '        gain: 0',
        '        led_activation:',
        '          baseline: 2',
        '          zones:',
        '            - level: 10.5',
        '              ramp_in: [40, 50]',
        '              ramp_out: [100, 110]',
        '            - level: 5',
        '              ramp_in: 190',
        '              ramp_out: [5, 5]',
        ''
    ].join('\n');
    const zexp = parseV3Protocol(zText);
    const zla = zexp.conditions[0].commands[0].led_activation;
    check('36.17: baseline parses', zla.baseline, 2);
    check('36.18: two zones parse', zla.zones.length, 2);
    check('36.19: fractional zone level preserved', zla.zones[0].level, 10.5);
    check('36.20: ramp_in pair preserved', JSON.stringify(zla.zones[0].ramp_in), '[40,50]');
    check('36.21: bare-int ramp preserved as authored', zla.zones[1].ramp_in, 190);
    check('36.22: no blocking errors (zones)', collectBlockingErrors(zexp).errors.length, 0);
    const zregen = generateV3Protocol(zexp);
    const zexp2 = parseV3Protocol(zregen);
    check(
        '36.23: zones survive regen byte-for-byte (structure)',
        JSON.stringify(zexp2.conditions[0].commands[0].led_activation),
        JSON.stringify(zla)
    );
    checkTrue('36.24: schema advertises baseline', !!sch.led_activation.fields.baseline);
    checkTrue('36.25: schema advertises zoneFields', !!sch.led_activation.zoneFields);
    checkTrue(
        '36.26: hysteresis no longer in the schema fields',
        !sch.led_activation.fields.hysteresis
    );
}

// ─── Suite 38: closed-loop bias params on startClosedLoop (LAB-185) ─────────
// The bias/disturbance waveform is authored as three params on the `fictrac`
// plugin's startClosedLoop command. Nothing in protocol-yaml-v3.js knows about
// them by name — plugin `params` is a whitelisted, deep-cloned free-form mapping —
// so this suite PINS that assumption instead of trusting it, and closes a real
// coverage gap: v3_fictrac_closed_loop.yaml matches the CI path filter but was
// previously loaded by no test at all.
console.log('\n--- Suite 38: startClosedLoop bias params (closed-loop disturbance) ---');
{
    const text = readFixture('v3_fictrac_closed_loop.yaml');
    const exp = parseV3Protocol(text);

    const byName = (n) => exp.conditions.find((c) => c.name === n);
    const biasCond = byName('closed_loop_bias_sine');
    checkTrue('38.1: the bias condition parses', !!biasCond);
    const scl = biasCond.commands.find((c) => c.command_name === 'startClosedLoop');
    checkTrue('38.2: startClosedLoop command found', !!scl);
    check('38.3: bias_type parses', scl.params.bias_type, 'sine');
    check('38.4: bias_amplitude parses (deg/s peak)', scl.params.bias_amplitude, 90);
    check('38.5: bias_frequency parses', scl.params.bias_frequency, 0.5);
    check('38.6: no retired gain in the fixture', scl.params.gain, undefined);
    check(
        '38.6b: the coupling param parses on the plain closed-loop condition',
        (
            exp.conditions
                .find((c) => c.name === 'closed_loop_rotation')
                .commands.find((c) => c.command_name === 'startClosedLoop').params || {}
        ).coupling,
        1
    );
    checkTrue(
        '38.7: bias params are NOT swallowed into _unknownKeys',
        !(scl._unknownKeys && 'params' in scl._unknownKeys)
    );
    // The plain closed-loop condition must stay bias-free — no default injection.
    const plain = byName('closed_loop_rotation');
    const plainScl = plain.commands.find((c) => c.command_name === 'startClosedLoop');
    checkTrue('38.8: omitting bias leaves it absent', plainScl.params.bias_type === undefined);

    const regen = generateV3Protocol(exp);
    checkTrue('38.9: bias_type survives regen YAML', /bias_type:/.test(regen));
    checkTrue('38.10: bias_amplitude survives regen', /bias_amplitude:/.test(regen));
    checkTrue('38.11: bias_frequency survives regen', /bias_frequency:/.test(regen));
    const exp2 = parseV3Protocol(regen);
    const scl2 = exp2.conditions
        .find((c) => c.name === 'closed_loop_bias_sine')
        .commands.find((c) => c.command_name === 'startClosedLoop');
    check('38.12: re-parse bias_type matches', scl2.params.bias_type, 'sine');
    check('38.13: re-parse bias_amplitude matches', scl2.params.bias_amplitude, 90);
    check('38.14: re-parse bias_frequency matches', scl2.params.bias_frequency, 0.5);
    check('38.15: no blocking errors', collectBlockingErrors(exp).errors.length, 0);

    // The designer builds its param editors from the registry schema, so the three
    // fields must be discoverable through the same lookup the UI uses.
    const sch = getV3CommandParams(exp, 'plugin', 'fictrac', 'startClosedLoop');
    checkTrue('38.16: bias_type in schema', !!sch.bias_type);
    check('38.17: bias_type renders as a select', sch.bias_type.type, 'select');
    checkTrue('38.18: bias_amplitude in schema', !!sch.bias_amplitude);
    checkTrue('38.19: bias_frequency in schema', !!sch.bias_frequency);
    check('38.20: bias_frequency default is 1, not the illegal 0', sch.bias_frequency.default, 1);
}

// ═══════════════════════════════════════════════════════════════════════════
// Suite 37: led_activation sub-fields are addressable by path (v0.82)
// The Studio's LED activation pane binds level / hysteresis / range endpoints
// to anchors on their own paths. That needs (a) a plain object written via
// docSet to land as a real YAML node (setIn used to store the raw JS object,
// so any nested setIn threw "Expected YAML collection"), (b) in-place range
// append/delete, and (c) sibling edits that leave existing aliases alone.
// ═══════════════════════════════════════════════════════════════════════════
console.log('\n--- Suite 37: led_activation sub-fields by path (anchor binding) ---');
{
    const yaml37 = [
        'version: 3',
        'experiment_info:',
        '  name: "led37"',
        '  author: "test"',
        'rig: rigs/x.yaml',
        'variables:',
        '  led_level: &led_level 35',
        '  band_lo: &band_lo 50',
        'conditions:',
        '  - name: c1',
        '    commands:',
        '      - type: controller',
        '        command_name: trialParams',
        '        pattern: p.pat',
        '        duration: 5',
        '        mode: 3',
        '      - type: controller',
        '        command_name: trialParams',
        '        pattern: q.pat',
        '        duration: 5',
        '        mode: 3',
        '        led_activation:',
        '          level: *led_level',
        '          hysteresis: 2',
        '          on_ranges:',
        '            - [*band_lo, 100]',
        'experiment:',
        '  - c1',
        ''
    ].join('\n');
    const exp = parseV3Protocol(yaml37);
    const cmd0 = ['conditions', 0, 'commands', 0];
    const la0 = [...cmd0, 'led_activation'];

    // (a) wholesale seed (what "+ add led_activation" does) → nested writes work
    docSet(exp, la0, { level: 20, hysteresis: 0, on_ranges: [] });
    let threw = null;
    try {
        docSet(exp, [...la0, 'level'], 40);
    } catch (e) {
        threw = e.message;
    }
    check('37.1: nested docSet after a plain-object docSet does not throw', threw, null);
    check('37.2: nested value mirrored', exp.conditions[0].commands[0].led_activation.level, 40);
    checkTrue(
        '37.3: nested value in YAML',
        /led_activation:\n\s+level: 40\n/.test(generateV3Protocol(exp))
    );

    // bind level to an anchor by nested path
    docBindToAnchor(exp, [...la0, 'level'], 'led_level');
    check(
        '37.4: aliasNameAt sees the nested alias',
        aliasNameAt(exp, [...la0, 'level']),
        'led_level'
    );
    check(
        '37.5: mirror holds the resolved value',
        exp.conditions[0].commands[0].led_activation.level,
        35
    );
    checkTrue(
        '37.6: YAML has level: *led_level',
        /level: \*led_level/.test(generateV3Protocol(exp))
    );

    // (b) in-place range append / endpoint bind / delete
    docSet(exp, [...la0, 'on_ranges', 0], [0, 0]);
    docSet(exp, [...la0, 'on_ranges', 1], [10, 20]);
    check(
        '37.7: two ranges appended in place',
        JSON.stringify(exp.conditions[0].commands[0].led_activation.on_ranges),
        '[[0,0],[10,20]]'
    );
    threw = null;
    try {
        docSet(exp, [...la0, 'on_ranges', 1, 1], 25);
    } catch (e) {
        threw = e.message;
    }
    check('37.8: endpoint docSet on an appended range does not throw', threw, null);
    docBindToAnchor(exp, [...la0, 'on_ranges', 1, 0], 'band_lo');
    check('37.9: endpoint alias visible', aliasNameAt(exp, [...la0, 'on_ranges', 1, 0]), 'band_lo');
    check(
        '37.10: endpoint mirror resolved',
        JSON.stringify(exp.conditions[0].commands[0].led_activation.on_ranges[1]),
        '[50,25]'
    );
    docDelete(exp, [...la0, 'on_ranges', 0]);
    check(
        '37.11: docDelete removes one range, keeps the bound one',
        JSON.stringify(exp.conditions[0].commands[0].led_activation.on_ranges),
        '[[50,25]]'
    );
    checkTrue(
        '37.12: no anchor/alias pair synthesized for identical [0, 0] ranges',
        !/&a\d|\*a\d/.test(generateV3Protocol(exp))
    );

    // (c) sibling edits leave hand-written aliases alone (the v0.81 flattening bug)
    const la1 = ['conditions', 0, 'commands', 1, 'led_activation'];
    docSet(exp, [...la1, 'hysteresis'], 3);
    docSet(exp, [...la1, 'on_ranges', 1], [150, 180]);
    docDelete(exp, [...la1, 'on_ranges', 1]);
    check(
        '37.13: level alias survives sibling edits',
        aliasNameAt(exp, [...la1, 'level']),
        'led_level'
    );
    check(
        '37.14: range-endpoint alias survives',
        aliasNameAt(exp, [...la1, 'on_ranges', 0, 0]),
        'band_lo'
    );

    // (d) v0.86 zones: the Studio's zone editor appends a plain zone object,
    // then edits its level / ramp endpoints BY PATH (each 🔗-bindable), and
    // deletes one zone in place — same contract as the range rows.
    const zonesPath = [...la0, 'zones'];
    docSet(exp, zonesPath, [{ level: 20, ramp_in: [0, 0], ramp_out: [0, 0] }]);
    docSet(exp, [...zonesPath, 1], { level: 5, ramp_in: [100, 110], ramp_out: [150, 160] });
    check(
        '37.18: two zones appended in place',
        exp.conditions[0].commands[0].led_activation.zones.length,
        2
    );
    threw = null;
    try {
        docSet(exp, [...zonesPath, 0, 'ramp_in', 1], 10);
        docSet(exp, [...zonesPath, 0, 'ramp_out', 0], 50);
        docSet(exp, [...zonesPath, 0, 'ramp_out', 1], 60);
    } catch (e) {
        threw = e.message;
    }
    check('37.19: nested ramp endpoint docSet does not throw', threw, null);
    check(
        '37.20: zone 0 edited by path',
        JSON.stringify(exp.conditions[0].commands[0].led_activation.zones[0]),
        '{"level":20,"ramp_in":[0,10],"ramp_out":[50,60]}'
    );
    docBindToAnchor(exp, [...zonesPath, 1, 'level'], 'led_level');
    check(
        '37.21: zone level bound to an anchor',
        aliasNameAt(exp, [...zonesPath, 1, 'level']),
        'led_level'
    );
    check(
        '37.22: bound zone level mirrors the anchor value',
        exp.conditions[0].commands[0].led_activation.zones[1].level,
        35
    );
    docBindToAnchor(exp, [...zonesPath, 1, 'ramp_in', 0], 'band_lo');
    check(
        '37.23: zone ramp endpoint bound',
        aliasNameAt(exp, [...zonesPath, 1, 'ramp_in', 0]),
        'band_lo'
    );
    docDelete(exp, [...zonesPath, 0]);
    check(
        '37.24: docDelete removes one zone, keeps the bound one',
        JSON.stringify(exp.conditions[0].commands[0].led_activation.zones),
        '[{"level":35,"ramp_in":[50,110],"ramp_out":[150,160]}]'
    );
    checkTrue(
        '37.25: zone aliases survive in YAML',
        /level: \*led_level/.test(generateV3Protocol(exp)) &&
            /ramp_in:\s*\n?\s*-?\s*\[?\*band_lo/.test(
                generateV3Protocol(exp).replace(/\n\s+/g, ' ')
            )
    );

    // unbind by nested path → literal; round-trip
    docUnbindAnchor(exp, [...la0, 'level']);
    check('37.15: unbound nested field is literal', aliasNameAt(exp, [...la0, 'level']), null);
    const regen = generateV3Protocol(exp);
    const exp2 = parseV3Protocol(regen);
    check(
        '37.16: re-parse level (unbound literal)',
        exp2.conditions[0].commands[0].led_activation.level,
        35
    );
    check(
        '37.17: re-parse bound endpoint resolves',
        JSON.stringify(exp2.conditions[0].commands[0].led_activation.on_ranges),
        '[[50,25]]'
    );
    check(
        '37.18: re-parse cmd1 level still aliased',
        exp2.conditions[0].commands[1].led_activation.level,
        35
    );
    check('37.19: no blocking errors', collectBlockingErrors(exp2).errors.length, 0);
}

// ─── Suite 39: sequence-style `variables:` (`- &name value`) keep their identity ──
// The 2P protocols declare every variable as an anchored scalar ITEM, not a mapping
// pair. extractVariables used to read `.anchor` off the item's primitive value — on a
// string that is String.prototype.anchor — so the Studio warned about a variable named
// "function anchor() { [native code] }" being defined 17 times (Bergamo, 2026-10-16).
console.log('\n--- Suite 39: sequence-style variables identity ---');
{
    const yaml38 = [
        'version: 3',
        'experiment_info:',
        '  name: seq_vars',
        'rig: ./configs/rigs/cshl_g6_2x10.yaml',
        'variables:',
        '  - &pat_a "G6_2x10_toprow_grat20_violet_gs16"',
        '  - &id_a 7',
        '  - &dur 3.5',
        '  - &flag true',
        'experiment:',
        '  - c1',
        'conditions:',
        '  - name: c1',
        '    commands:',
        '      - type: controller',
        '        command_name: trialParams',
        '        pattern: *pat_a',
        '        pattern_ID: *id_a',
        '        duration: *dur',
        '        mode: 2',
        '        frame_rate: 10',
        '        gain: 0',
        ''
    ].join('\n');
    const exp38 = parseV3Protocol(yaml38);
    check(
        '39.1: four variables, named by their anchors',
        exp38.variables.map((v) => v.name).join(','),
        'pat_a,id_a,dur,flag'
    );
    check('39.2: string value kept', exp38.variables[0].value, 'G6_2x10_toprow_grat20_violet_gs16');
    check('39.3: integer value kept', exp38.variables[1].value, 7);
    check('39.4: float value kept', exp38.variables[2].value, 3.5);
    check('39.5: boolean value kept', exp38.variables[3].value, true);
    checkTrue(
        '39.6: no variable is named after String.prototype.anchor or "undefined"',
        exp38.variables.every((v) => v.name !== 'undefined' && !/native code/.test(v.name))
    );
    // The protocol itself lives in the private 2P rig repo since 2026-10-29 (LAB-227);
    // this fixture is the copy the test parses.
    const protocol2p = readFixture('v3_g6_2p_color_led_sweep.yaml');
    const exp2p = parseV3Protocol(protocol2p);
    const names2p = exp2p.variables.map((v) => v.name);
    checkTrue('39.7: the 2P sweep protocol parses', exp2p.variables.length > 10);
    checkTrue(
        '39.8: every 2P variable name is unique and a real anchor',
        new Set(names2p).size === names2p.length &&
            names2p.every((n) => /^[a-z][a-z0-9_]*$/.test(n))
    );
}

// ─── Results ────────────────────────────────────────────────────────────────
// ─── Test Suite 39: controller: block (sticky controller settings) ─────────
console.log('\n--- Suite 39: controller: block ---');

{
    const exp = parseV3Protocol(readFixture('v3_controller_block.yaml'));
    check('controller: declared', exp.controller.declared, true);
    check('controller: panel_mode "triggered" → 2', exp.controller.panel_mode, 2);
    check('controller: refresh_policy', exp.controller.refresh_policy, 'line_sync_safe');
    check('controller: refresh_hz absent → null', exp.controller.refresh_hz, null);
    check('controller: panel_firmware', exp.controller.panel_firmware, '2p');
    check('controller: no errors', exp.controller.errors.length, 0);
    check(
        'controller: not an unknown top-level key',
        Object.keys(exp._unknownTopLevel || {}).includes('controller'),
        false
    );
    check(
        'requires: controller_block is a web-runner capability',
        unsupportedRequires(exp).length,
        0
    );
    check(
        'controller: fixture has no blocking errors',
        collectBlockingErrors(exp).errors.length,
        0
    );
    checkTrue(
        'controller: fixture has no export warnings',
        collectExportWarnings(exp).warnings.length === 0
    );
    const regen = generateV3Protocol(exp);
    checkTrue(
        'controller: block survives regen',
        /controller:\s*\n\s+panel_mode: triggered/.test(regen)
    );
    const again = parseV3Protocol(regen);
    check('controller: round-trip stable', again.controller.panel_mode, 2);
}
{
    // absent block → undeclared, no warnings
    const exp = parseV3Protocol(readFixture('v3_canonical_a.yaml'));
    check('controller: absent → declared false', exp.controller.declared, false);
    checkTrue(
        'controller: absent adds no warnings',
        !collectExportWarnings(exp).warnings.some((w) => /controller/.test(w.kind))
    );
}
{
    // malformed values block; a block without the capability token warns
    const bad = readFixture('v3_controller_block.yaml')
        .replace('panel_mode: triggered', 'panel_mode: warp')
        .replace(
            'refresh_policy: line_sync_safe',
            'refresh_policy: line_sync_safe\n  refresh_hz: 300'
        )
        .replace('requires: [controller_block]', '');
    const exp = parseV3Protocol(bad);
    check('controller: bad mode + hz&policy → 2 errors', exp.controller.errors.length, 2);
    check(
        'controller: errors are blocking',
        collectBlockingErrors(exp).errors.filter((e) => e.kind === 'controller-block').length,
        2
    );
    checkTrue(
        'controller: missing requires token → warning',
        collectExportWarnings(exp).warnings.some((w) => w.kind === 'controller-block-unrequired')
    );
    const listy = parseV3Protocol(
        readFixture('v3_controller_block.yaml').replace(
            /controller:\n(  .*\n)+/,
            'controller: [2]\n'
        )
    );
    check('controller: a list is an error', listy.controller.errors.length, 1);
}

console.log('\n=== Results: ' + passedTests + '/' + totalTests + ' passed ===');
if (failedTests.length > 0) {
    console.log('\nFailed tests:');
    for (const t of failedTests) console.log('  - ' + t);
    process.exit(1);
}
process.exit(0);
