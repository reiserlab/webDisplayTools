#!/usr/bin/env python3
"""Offline tests for the two-tier release tooling (scripts/tiers/): candidate.py planning
+ the stamp.py site assembly. No network and no `gh`: every git operation runs against a
throwaway repo in a temp dir, so this runs the same on macOS, Linux and Windows
(CI runs it on all three).

Covers: ET stamps (zoneinfo vs the built-in US rule), version bumps, footer read/write,
PR-body release notes, notes folding, PR ordering (stacks explicit, forks refused, WIP
limit), CI rollup, validation-note matching, release naming, docs-only drift, the merge
loop (clean + conflict), manifest trailer → stamp, meta/banner injection, the placeholder,
the reserved next/ path, the production-tree self-check, and the G6 side tier at /g6/
(the g6-studio branch: there on every deploy, a push to main included; never blocks a deploy).

Run: python tests/test-tiers-candidate.py
"""
import argparse
import datetime as dt
import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
TIERS = HERE.parent / 'scripts' / 'tiers'
sys.path.insert(0, str(TIERS))


def _load(name):
    spec = importlib.util.spec_from_file_location(name, TIERS / f'{name}.py')
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


T = _load('tierlib')
C = _load('candidate')
S = _load('stamp')

total = 0
failures = 0


def check(name, got, expected):
    global total, failures
    total += 1
    ok = got == expected
    print(f"  {'PASS' if ok else 'FAIL'}  {name}" + ('' if ok else f' — got {got!r}, expected {expected!r}'))
    if not ok:
        failures += 1


def raises(name, fn, needle=''):
    global total, failures
    total += 1
    try:
        fn()
    except Exception as e:  # noqa: BLE001
        ok = needle.lower() in str(e).lower()
        print(f"  {'PASS' if ok else 'FAIL'}  {name}" + ('' if ok else f' — raised {e!r}, wanted {needle!r}'))
        if not ok:
            failures += 1
        return
    failures += 1
    print(f'  FAIL  {name} — did not raise')


# ── ET stamps ────────────────────────────────────────────────────────────────
print('=== ET stamps ===')
U = dt.timezone.utc
cases = [
    (dt.datetime(2026, 9, 27, 20, 8, tzinfo=U), '2026-09-27 16:08 ET'),   # EDT
    (dt.datetime(2026, 1, 15, 12, 0, tzinfo=U), '2026-01-15 07:00 ET'),   # EST
    (dt.datetime(2026, 3, 8, 6, 59, tzinfo=U), '2026-03-08 01:59 ET'),    # just before spring-forward
    (dt.datetime(2026, 3, 8, 7, 0, tzinfo=U), '2026-03-08 03:00 ET'),     # just after
    (dt.datetime(2026, 11, 1, 5, 59, tzinfo=U), '2026-11-01 01:59 ET'),   # EDT, before fall-back
    (dt.datetime(2026, 11, 1, 6, 0, tzinfo=U), '2026-11-01 01:00 ET'),    # EST, after
]
for utc, want in cases:
    check(f'rule {utc:%Y-%m-%d %H:%M}Z', T.to_et(utc, use_zoneinfo=False).strftime('%Y-%m-%d %H:%M') + ' ET', want)
try:
    from zoneinfo import ZoneInfo  # noqa: F401

    ZoneInfo('America/New_York')
    for utc, want in cases:
        check(f'zoneinfo {utc:%Y-%m-%d %H:%M}Z', T.et_stamp(utc), want)
except Exception:  # noqa: BLE001
    print('  (zoneinfo unavailable here — the built-in rule is what runs)')

# ── versions + footers ───────────────────────────────────────────────────────
print('=== versions + footers ===')
check('bump v0.90', T.bump_version('v0.90'), 'v0.91')
check('bump v0.99', T.bump_version('v0.99'), 'v0.100')
check('bump v9', T.bump_version('v9'), 'v10')
check('bump v0.9.31', T.bump_version('v0.9.31'), 'v0.9.32')
raises('bump garbage', lambda: T.bump_version('beta'), 'not a version')
page = ('<footer>Arena Studio v0.90 | 2026-09-26 15:50 ET · <a href="x">GitHub</a></footer>'
        '<script>/Arena Studio v[0-9.]+/</script>')
check('read footer', T.read_footer(page, 'studio'), ('v0.90', '2026-09-26 15:50'))
new = T.set_footer(page, 'studio', 'v0.91', '2026-10-02 14:05 ET')
check('set footer', T.read_footer(new, 'studio'), ('v0.91', '2026-10-02 14:05'))
check('set footer keeps the link', '· <a href="x">GitHub</a>' in new, True)
raises('two footers refused', lambda: T.read_footer(page + page, 'studio'), 'exactly one')
raises('stamp must say ET', lambda: T.set_footer(page, 'studio', 'v0.91', '2026-10-02 14:05'), 'ET')
check('pattern designer footer', T.read_footer('Pattern Designer v0.10 | 2026-07-05 13:40 ET · ', 'pattern-designer'),
      ('v0.10', '2026-07-05 13:40'))
check('resolve "Arena Studio"', T.resolve_tool('Arena Studio'), 'studio')
check('resolve "pattern editor"', T.resolve_tool('pattern editor'), 'pattern-designer')
check('resolve unknown', T.resolve_tool('Toaster'), None)

# ── release notes ────────────────────────────────────────────────────────────
print('=== release notes ===')
body = """## Summary
stuff

## Release notes
<!-- hint: user voice -->
### Studio
- **Closed-loop trials open at their frame.** Detail.
  continuation line
### Pattern Designer
- **GS2 guard.**

## Test plan
- [x] tests
"""
n = T.parse_release_notes(body)
check('notes present', n['present'], True)
check('notes tools', sorted(n['tools']), ['pattern-designer', 'studio'])
check('studio lines', n['tools']['studio'], ['- **Closed-loop trials open at their frame.** Detail.', '  continuation line'])
check('section ends at next ##', any('tests' in l for l in n['tools']['pattern-designer']), False)
check('none declared', T.parse_release_notes('## Release notes\nNone.\n')['none'], True)
check('missing section', T.parse_release_notes('## Summary\nx')['present'], False)
d = T.parse_release_notes('## Release notes\n- bare bullet\n')
check('bare bullets → studio', (d['tools'], d['default_used']), ({'studio': ['- bare bullet']}, True))
check('unknown tool heading', T.parse_release_notes('## Release notes\n### Toaster\n- x\n')['unknown'], ['Toaster'])
tmpl = Path(HERE.parent / '.github' / 'pull_request_template.md')
if tmpl.exists():
    check('untouched PR template → no notes', T.parse_release_notes(tmpl.read_text(encoding='utf-8'))['tools'], {})
check('CRLF bodies', T.parse_release_notes('## Release notes\r\n### Studio\r\n- a\r\n')['tools'], {'studio': ['- a']})
existing = '# Arena Studio — release notes\n\nIntro.\n\n## v0.90 (2026-09-26) · Old\n\n- old\n'
folded = T.fold_notes(existing, 'Arena Studio', 'v0.91 (2026-10-02) · New', [(225, ['- new'])])
check('fold: newest first', folded.index('## v0.91') < folded.index('## v0.90'), True)
check('fold: intro kept', folded.startswith('# Arena Studio — release notes\n\nIntro.\n\n## v0.91'), True)
check('fold: PR marker', '<!-- #225 -->\n- new' in folded, True)
created = T.fold_notes(None, 'Pattern Designer', 'v0.11 (2026-10-02)', [(43, ['- x'])])
check('fold: creates a missing file', created.startswith('# Pattern Designer — release notes') and '## v0.11' in created, True)
check('clean title', T.clean_title('feat(closed loop): a trial opens at its frame — Studio v0.91'), 'A trial opens at its frame')

# ── PR ordering / CI / validation / naming ───────────────────────────────────
print('=== planning ===')


def pr(n, head, base='main', **kw):
    return {'number': n, 'headRefName': head, 'baseRefName': base, 'state': 'OPEN', 'isCrossRepository': False,
            'title': f'PR {n}', **kw}


check('order: given order', [p['number'] for p in C.order_prs([pr(1, 'a'), pr(2, 'b')])], [1, 2])
check('order: parent first', [p['number'] for p in C.order_prs([pr(2, 'b', base='a'), pr(1, 'a')])], [1, 2])
raises('stack parent missing', lambda: C.order_prs([pr(2, 'b', base='a')]), 'stacked on "a"')
raises('fork refused', lambda: C.order_prs([pr(1, 'a', isCrossRepository=True)]), 'fork')
raises('WIP limit', lambda: C.order_prs([pr(i, f'b{i}') for i in range(5)]), 'WIP limit')
check('WIP override', len(C.order_prs([pr(i, f'b{i}') for i in range(5)], wip_limit=6)), 5)
raises('closed PR refused', lambda: C.order_prs([pr(1, 'a', state='MERGED')]), 'not open')
raises('empty list', lambda: C.order_prs([]), 'no PRs')

check('ci none', C.ci_state({'statusCheckRollup': []}), 'none')
check('ci green', C.ci_state({'statusCheckRollup': [{'conclusion': 'SUCCESS'}, {'conclusion': 'SKIPPED'}]}), 'green')
check('ci pending', C.ci_state({'statusCheckRollup': [{'conclusion': 'SUCCESS'}, {'status': 'IN_PROGRESS'}]}), 'pending')
check('ci red', C.ci_state({'statusCheckRollup': [{'conclusion': 'FAILURE'}, {'status': 'IN_PROGRESS'}]}), 'red')
check('ci status context', C.ci_state({'statusCheckRollup': [{'state': 'SUCCESS'}]}), 'green')
# A job named "allowed to fail" is advisory: it never makes a candidate red or pending.
_ADV = 'lyrical rehearsal (ubuntu-24.04, allowed to fail)'
check('ci advisory failure ignored', C.ci_state({'statusCheckRollup': [
    {'name': 'test', 'conclusion': 'SUCCESS'}, {'name': _ADV, 'conclusion': 'FAILURE'}]}), 'green')
check('ci advisory pending ignored', C.ci_state({'statusCheckRollup': [
    {'name': 'test', 'conclusion': 'SUCCESS'}, {'name': _ADV, 'status': 'IN_PROGRESS'}]}), 'green')
check('ci required failure still red', C.ci_state({'statusCheckRollup': [
    {'name': 'test', 'conclusion': 'FAILURE'}, {'name': _ADV, 'conclusion': 'SUCCESS'}]}), 'red')
check('ci required pending still pending', C.ci_state({'statusCheckRollup': [
    {'name': 'test', 'status': 'QUEUED'}, {'name': _ADV, 'conclusion': 'FAILURE'}]}), 'pending')
check('ci only advisory checks', C.ci_state({'statusCheckRollup': [{'name': _ADV, 'conclusion': 'FAILURE'}]}), 'none')
# The rule is an exact list (the Lyrical rehearsal jobs), not any name with the phrase.
check('ci negated name still gates', C.ci_state({'statusCheckRollup': [
    {'name': 'test', 'conclusion': 'SUCCESS'}, {'name': 'jazzy (not allowed to fail)', 'conclusion': 'FAILURE'}]}), 'red')
check('ci other job with the phrase still gates', C.ci_state({'statusCheckRollup': [
    {'name': 'test', 'conclusion': 'SUCCESS'}, {'name': 'nightly (allowed to fail)', 'conclusion': 'FAILURE'}]}), 'red')
check('ci status context is never advisory', C.ci_state({'statusCheckRollup': [
    {'state': 'SUCCESS'}, {'context': _ADV, 'state': 'FAILURE'}]}), 'red')
check('ci advisory problems are listed', C.advisory_problems({'statusCheckRollup': [
    {'name': 'test', 'conclusion': 'FAILURE'}, {'name': _ADV, 'conclusion': 'FAILURE'},
    {'name': 'lyrical rehearsal (windows-2022, allowed to fail)', 'conclusion': 'SUCCESS'}]}), [_ADV + ': failure'])
# The list must match the job name the rig-graph workflow really uses.
_wf = (HERE.parent / '.github' / 'workflows' / 'rig-graph.yml').read_text(encoding='utf-8')
check('ci advisory name matches the workflow', 'name: lyrical rehearsal (${{ matrix.os }}, allowed to fail)' in _wf, True)

sha = 'abc1234def5678' + '0' * 26
check('validation: matching sha', len(C.validation_ok([{'body': '✅ **Validated** `abc1234` on rig5'}], sha)), 1)
check('validation: other sha', len(C.validation_ok([{'body': 'Validated `fff1234`'}], sha)), 0)
check('validation: sha without the word', len(C.validation_ok([{'body': 'looked at abc1234'}], sha)), 0)

# --notes-file: the note survives byte-for-byte (backticks, newlines), and the posted body
# is still recognized as a validation of this SHA.
_man = {'name': '2026-09-28', 'rc': 1}
_notes_path = Path(tempfile.mkdtemp()) / 'notes.md'
_notes_text = 'Closed loop on `pr225.yaml`:\n\n- epoch A 400/400 at idx 25\n- `run_metadata.channel: next`\n'
T.write_text_exact(_notes_path, _notes_text)
_args = argparse.Namespace(notes='', notes_file=str(_notes_path))
check('notes-file: read verbatim (trailing newline stripped)', C.read_notes(_args), _notes_text.strip())
check('notes: plain --notes still works', C.read_notes(argparse.Namespace(notes='short', notes_file=None)), 'short')
_body = C.validation_body(sha, _man, 'bench', 'MR', C.read_notes(_args))
check('validation body: carries the note', '`pr225.yaml`' in _body and 'epoch A 400/400' in _body, True)
check('validation body: recognized for its sha', len(C.validation_ok([{'body': _body}], sha)), 1)
check('name: plain', C.release_name('2026-10-02', set(), False), '2026-10-02')
check('name: second same day', C.release_name('2026-10-02', {'release-2026-10-02'}, False), '2026-10-02.2')
check('name: hotfix', C.release_name('2026-10-02', set(), True), '2026-10-02-hotfix')
check('docs-only drift', T.docs_only(['docs/x.md', 'README.md', '.claude/skills/a/SKILL.md', 'releases/r.json']), True)
check('code drift', T.docs_only(['docs/x.md', 'arena_studio.html']), False)
check('course md is docs', T.docs_only(['course/cshl-2026/docs/p3.md']), True)

html_main = {'studio': page, 'pattern-designer': 'Pattern Designer v0.10 | 2026-07-05 13:40 ET'}
plan = C.plan_versions(['js/arena-runner-g6.js'], {225: T.parse_release_notes(body)}, html_main)
check('plan: tools from notes', plan, {'pattern-designer': {'from': 'v0.10', 'to': 'v0.11'},
                                        'studio': {'from': 'v0.90', 'to': 'v0.91'}})
plan2 = C.plan_versions(['arena_studio.html'], {1: {'tools': {}}}, html_main)
check('plan: tool from a changed page', plan2, {'studio': {'from': 'v0.90', 'to': 'v0.91'}})
plan3 = C.plan_versions([], {}, html_main, {'studio': 'v1.0'})
check('plan: override', plan3, {'studio': {'from': 'v0.90', 'to': 'v1.0'}})
man = {'name': '2026-10-02', 'kind': 'candidate', 'rc': 2, 'versions': plan2, 'prs': [{'number': 225, 'title': 't'}]}
msg = C.commit_message(man)
check('commit message trailer', T.trailer_manifest(msg), 'releases/2026-10-02.json')
check('commit message subject', msg.split('\n')[0], 'release: 2026-10-02 rc2 — Arena Studio v0.91')


# ── git fixtures ─────────────────────────────────────────────────────────────
def g(repo, *args):
    env = dict(os.environ, GIT_AUTHOR_NAME='t', GIT_AUTHOR_EMAIL='t@x', GIT_COMMITTER_NAME='t',
               GIT_COMMITTER_EMAIL='t@x', GIT_CONFIG_NOSYSTEM='1')
    p = subprocess.run(['git', '-c', 'init.defaultBranch=main', '-c', 'commit.gpgsign=false',
                        '-c', 'core.autocrlf=false', *args], cwd=repo, capture_output=True, text=True, env=env)
    if p.returncode != 0 and args[0] not in ('merge',):
        raise RuntimeError(f'git {args}: {p.stderr}')
    return p.stdout.strip()


def write(repo, rel, text):
    p = Path(repo) / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(text.encode('utf-8'))


STUDIO = ('<!doctype html>\n<html>\n<head>\n<title>S</title>\n</head>\n<body>\n<p>line A</p>\n'
          '<footer>Arena Studio v0.90 | 2026-09-26 15:50 ET · <a href="gh">GitHub</a></footer>\n</body>\n</html>\n')
os.environ.setdefault('GIT_AUTHOR_NAME', 't')
os.environ.setdefault('GIT_AUTHOR_EMAIL', 't@x')
os.environ.setdefault('GIT_COMMITTER_NAME', 't')
os.environ.setdefault('GIT_COMMITTER_EMAIL', 't@x')

with tempfile.TemporaryDirectory() as tmp:
    repo = Path(tmp) / 'repo'
    repo.mkdir()
    g(repo, 'init', '-q')
    # repo-local, so candidate.py's own git calls see it too (Windows runners default to
    # core.autocrlf=true, which would make this fixture differ from the helper's view)
    g(repo, 'config', 'core.autocrlf', 'false')
    write(repo, 'arena_studio.html', STUDIO)
    write(repo, 'flasher/index.html', '<html><head></head><body>flash</body></html>\n')
    write(repo, 'docs/fragment.html', '<p>no head here</p>\n')
    write(repo, 'js/a.js', 'one\n')
    g(repo, 'add', '-A')
    g(repo, 'commit', '-qm', 'base')
    main_sha = g(repo, 'rev-parse', 'HEAD')

    print('=== byte-exact I/O (Windows line endings) ===')
    crlf_page = STUDIO.replace('\n', '\r\n')
    cp = Path(tmp) / 'crlf.html'
    T.write_text_exact(cp, crlf_page)
    T.write_text_exact(cp, T.set_footer(T.read_text_exact(cp), 'studio', 'v0.91', '2026-10-02 14:05 ET'))
    raw = cp.read_bytes()
    check('CRLF page keeps every CRLF', (raw.count(b'\r\n'), raw.count(b'\n')),
          (crlf_page.count('\r\n'), crlf_page.count('\r\n')))
    lp = Path(tmp) / 'lf.html'
    T.write_text_exact(lp, STUDIO)
    T.write_text_exact(lp, T.set_footer(T.read_text_exact(lp), 'studio', 'v0.91', '2026-10-02 14:05 ET'))
    check('LF page gains no CR', lp.read_bytes().count(b'\r'), 0)

    print('=== merge loop ===')
    g(repo, 'checkout', '-qb', 'feat-a')
    write(repo, 'js/a.js', 'one\ntwo\n')
    g(repo, 'commit', '-qam', 'a')
    a_sha = g(repo, 'rev-parse', 'HEAD')
    g(repo, 'checkout', '-q', 'main')
    g(repo, 'checkout', '-qb', 'feat-b')
    write(repo, 'arena_studio.html', STUDIO.replace('line A', 'line B'))
    g(repo, 'commit', '-qam', 'b')
    b_sha = g(repo, 'rev-parse', 'HEAD')
    g(repo, 'checkout', '-q', 'main')
    g(repo, 'checkout', '-qb', 'feat-c')
    write(repo, 'arena_studio.html', STUDIO.replace('line A', 'line C'))
    g(repo, 'commit', '-qam', 'c')
    c_sha = g(repo, 'rev-parse', 'HEAD')
    g(repo, 'checkout', '-q', '--detach', main_sha)
    prs = [{'number': 1, 'title': 'A', 'headRefOid': a_sha}, {'number': 2, 'title': 'B', 'headRefOid': b_sha}]
    C.merge_prs(repo, prs)
    check('clean merges', g(repo, 'show', 'HEAD:js/a.js').split('\n'), ['one', 'two'])
    check('both heads are ancestors',
          all(subprocess.run(['git', 'merge-base', '--is-ancestor', s, 'HEAD'], cwd=repo).returncode == 0
              for s in (a_sha, b_sha)), True)
    check('merge commits (--no-ff)', g(repo, 'log', '--merges', '--format=%s', f'{main_sha}..HEAD').split('\n'),
          ['Merge #2: B', 'Merge #1: A'])
    try:
        C.merge_prs(repo, [{'number': 3, 'title': 'C', 'headRefOid': c_sha}])
        check('conflict raised', False, True)
    except C.Conflict as e:
        check('conflict names the PR + file', (e.pr, e.files), (3, ['arena_studio.html']))
    g(repo, 'merge', '--abort')

    print('=== release commit ===')
    notes = {1: T.parse_release_notes('## Release notes\n### Studio\n- **A thing.**\n')}
    plan = C.plan_versions(C._changed_paths(main_sha, 'HEAD', repo), notes,
                           {'studio': g(repo, 'show', f'{main_sha}:arena_studio.html')})
    man = {'schema': 1, 'name': '2026-10-02', 'kind': 'candidate', 'rc': 1, 'main_sha': main_sha,
           'prs': [{'number': 1, 'title': 'A', 'head_sha': a_sha}, {'number': 2, 'title': 'B', 'head_sha': b_sha}],
           'versions': plan, 'hotfix_reason': None}
    C.write_release_commit(repo, man, notes, 'A thing', '2026-10-02 14:05 ET')
    cand = g(repo, 'rev-parse', 'HEAD')
    check('footer bumped', T.read_footer((repo / 'arena_studio.html').read_text(encoding='utf-8'), 'studio'),
          ('v0.91', '2026-10-02 14:05'))
    rn = (repo / 'docs/development/arena-studio-release-notes.md').read_text(encoding='utf-8')
    check('notes file created with the entry', '## v0.91 (2026-10-02) · A thing' in rn and '- **A thing.**' in rn, True)
    check('manifest committed', json.loads(g(repo, 'show', f'{cand}:releases/2026-10-02.json'))['rc'], 1)
    check('stamp finds the manifest', S.candidate_manifest(cand, cwd=repo)['name'], '2026-10-02')
    g(repo, 'branch', '-f', 'next', cand)

    print('=== stamp: meta + banner ===')
    b = {'channel': 'production', 'sha': 'x"<y'}
    out = S.inject_meta(STUDIO, b)
    check('meta after <head>', out.split('\n')[2].startswith('<head>') and out.split('\n')[3].startswith('<meta name="wdt-build"'), True)
    check('meta escaped', '&quot;' in out and 'x"<y' not in out, True)
    check('meta idempotent', S.inject_meta(out, b), out)
    check('meta strip round-trip', S.META_RE.sub('', out, count=1), STUDIO)
    check('no <head> → skipped', S.inject_meta('<p>x</p>', b), None)
    bn = S.inject_banner(out, {'channel': 'next', 'candidate': {'label': 'candidate 2026-10-02-rc1',
                                                                'prs': [{'number': 1}]}}, '../arena_studio.html')
    check('banner before </body>', bn.index('wdt-next-banner') < bn.rindex('</body>'), True)
    check('banner links back to Production', 'href="../arena_studio.html"' in bn, True)
    check('prod href depth 0', S.prod_href_for(Path('arena_studio.html')), '../arena_studio.html')
    check('prod href depth 1', S.prod_href_for(Path('flasher/index.html')), '../../flasher/index.html')

    print('=== stamp: build ===')
    site = Path(tmp) / '_site'
    res = S.build_site(site, main_sha, 'next', cwd=repo)
    check('root sha', res['root_sha'], main_sha)
    check('next sha', res['next_sha'], cand)
    check('root build.json', json.loads((site / 'build.json').read_text())['channel'], 'production')
    nb = json.loads((site / 'next' / 'build.json').read_text())
    check('next build.json candidate', (nb['channel'], nb['candidate']['name'], nb['candidate']['rc']),
          ('next', '2026-10-02', 1))
    nxt_page = (site / 'next' / 'arena_studio.html').read_text(encoding='utf-8')
    check('next page is the candidate (v0.91)', T.read_footer(nxt_page, 'studio')[0], 'v0.91')
    check('next page has the banner', 'wdt-next-banner' in nxt_page, True)
    check('prod page has no banner', 'wdt-next-banner' in (site / 'arena_studio.html').read_text(encoding='utf-8'), False)
    check('prod page is main (v0.90)', T.read_footer((site / 'arena_studio.html').read_text(encoding='utf-8'), 'studio')[0], 'v0.90')
    check('fragment without <head> untouched', (site / 'docs/fragment.html').read_text(), '<p>no head here</p>\n')
    check('production verified', S.verify_root(site, main_sha, cwd=repo), [])
    (site / 'js/a.js').write_text('tampered\n')
    check('tampering detected', S.verify_root(site, main_sha, cwd=repo), [f'differs from {main_sha[:10]}: js/a.js'])

    res2 = S.build_site(site, main_sha, 'none', cwd=repo)
    ph = (site / 'next' / 'arena_studio.html').read_text(encoding='utf-8')
    check('placeholder when no candidate', (res2['next_sha'], 'no candidate is live' in ph), (None, True))
    check('placeholder for nested pages', (site / 'next' / 'flasher' / 'index.html').exists(), True)
    check('placeholder links to Production', 'href="../../flasher/index.html"' in
          (site / 'next' / 'flasher' / 'index.html').read_text(encoding='utf-8'), True)
    check('placeholder build.json', json.loads((site / 'next' / 'build.json').read_text())['candidate'], None)

    res3 = S.build_site(site, main_sha, 'no-such-ref', cwd=repo)
    check('bad Next ref → placeholder, production still builds', (res3['next_sha'], res3['root_sha']), (None, main_sha))
    g(repo, 'checkout', '-q', '--detach', main_sha)
    g(repo, 'checkout', '-qb', 'stray')
    write(repo, 'js/a.js', 'stray\n')
    g(repo, 'commit', '-qam', 'stray')
    stray = g(repo, 'rev-parse', 'HEAD')
    raises('arbitrary commit refused as Next', lambda: S.resolve_next(stray, cwd=repo), 'not on the next branch')

    write(repo, 'next/index.html', '<html><head></head></html>\n')
    g(repo, 'add', '-A')
    g(repo, 'commit', '-qm', 'reserved')
    bad = g(repo, 'rev-parse', 'HEAD')
    raises('reserved next/ in main refused', lambda: S.build_site(site, bad, 'none', cwd=repo), 'reserved')

    # ── the G6 side tier: the g6-studio branch at /g6/ ───────────────────────
    print('=== stamp: G6 side tier ===')

    def g6_build(root_ref=None, next_spec='next', **kw):
        return S.build_site(site, root_ref or main_sha, next_spec, cwd=repo, **kw)

    def g6_json():
        return json.loads((site / 'g6' / 'build.json').read_text(encoding='utf-8'))

    def text(rel):
        return (site / rel).read_text(encoding='utf-8')

    res = g6_build()
    check('no g6-studio branch → no /g6/, not an error', (res['g6']['sha'], res['g6']['note'], (site / 'g6').exists()),
          (None, 'no g6-studio branch', False))
    check('no g6-studio branch → Production and Next as before', (res['root_sha'], res['next_sha']), (main_sha, cand))

    G6_PAGE = '<!doctype html>\n<html>\n<head>\n<title>G6</title>\n</head>\n<body>\n<p>g6 page</p>\n</body>\n</html>\n'
    g(repo, 'checkout', '-q', '--detach', main_sha)
    g(repo, 'checkout', '-qb', 'g6-studio')
    write(repo, 'g6_studio.html', G6_PAGE)
    write(repo, 'arena_studio.html', STUDIO.replace('line A', 'line G6'))
    write(repo, 'js/g6/link.js', 'g6 link\n')
    g(repo, 'add', '-A')
    g(repo, 'commit', '-qm', 'g6 one')
    g6_one = g(repo, 'rev-parse', 'HEAD')

    res = g6_build()  # g6 left at its default, as on a push to main
    check('default: /g6/ is the tip of g6-studio', res['g6']['sha'], g6_one)
    gb = g6_json()
    check('g6 build.json', (gb['channel'], gb['sha'], gb['branch'], gb['ref']), ('g6', g6_one, 'g6-studio', 'auto'))
    gp = text('g6/g6_studio.html')
    check('g6 page stamped channel g6', '&quot;channel&quot;:&quot;g6&quot;' in gp and g6_one in gp, True)
    check('g6 page has the G6 banner', f'G6 · g6-studio · {g6_one[:7]}' in gp and 'wdt-next-banner' in gp, True)
    check('g6 banner says it is not a release tier', 'not a release tier' in gp, True)
    check('g6-only page links to the Production index', 'href="../"' in gp and 'href="../g6_studio.html"' not in gp, True)
    check('g6 copy of a Production page links to that page', 'href="../arena_studio.html"' in text('g6/arena_studio.html'), True)
    check('g6 nested page links to that page', 'href="../../flasher/index.html"' in text('g6/flasher/index.html'), True)
    check('g6 serves the branch tree', ('line G6' in text('g6/arena_studio.html'), text('g6/js/g6/link.js')), (True, 'g6 link\n'))
    check('Production untouched by the branch', ('line A' in text('arena_studio.html'), (site / 'g6_studio.html').exists(),
                                                 'wdt-next-banner' in text('arena_studio.html')), (True, False, False))
    check('Next untouched by the branch', T.read_footer(text('next/arena_studio.html'), 'studio')[0], 'v0.91')
    check('Production verified with /g6/ present', S.verify_root(site, main_sha, cwd=repo), [])
    check('summary names the G6 line', f'`/g6/` ← `{g6_one[:10]}`' in S._summary(res), True)
    check('link helper: page on Production', S.prod_link_for(Path('arena_studio.html'), site)[0], '../arena_studio.html')
    check('link helper: page not on Production', S.prod_link_for(Path('docs/new.html'), site)[0], '../../')

    res = g6_build(next_spec='none')
    check('Next placeholder has no stubs for G6 pages', ((site / 'next' / 'g6_studio.html').exists(),
                                                        (site / 'next' / 'g6').exists(), res['g6']['sha']), (False, False, g6_one))

    # "It stays up after a push to main": main moves, and the deploy is run the way the
    # workflow runs it on a push (no inputs → next and g6 are both "auto").
    print('=== stamp: /g6/ stays up after a push to main ===')
    g(repo, 'checkout', '-q', 'main')
    write(repo, 'js/a.js', 'one\nmain moved\n')
    g(repo, 'commit', '-qam', 'a push to main')
    main_two = g(repo, 'rev-parse', 'HEAD')
    cli_env = dict(os.environ, PYTHONUTF8='1', PYTHONIOENCODING='utf-8')
    cli_env.pop('GITHUB_STEP_SUMMARY', None)

    def cli(*args):
        return subprocess.run([sys.executable, str(TIERS / 'stamp.py'), 'build', '--out', str(site), *args],
                              cwd=repo, capture_output=True, text=True, encoding='utf-8', env=cli_env)

    run = cli('--root-ref', main_two, '--next', 'auto', '--ros', 'none', '--g6', 'auto')
    check('push deploy: exit 0', run.returncode, 0)
    check('push deploy: Production is the new main', json.loads(text('build.json'))['sha'], main_two)
    check('push deploy: /g6/ is still the branch tip', (g6_json()['sha'], (site / 'g6' / 'g6_studio.html').exists()),
          (g6_one, True))
    check('push deploy: Next is still the candidate', json.loads(text('next/build.json'))['sha'], cand)
    run = cli('--root-ref', main_two)
    check('no --g6 at all: /g6/ is still there', (run.returncode, g6_json()['sha']), (0, g6_one))
    wf = (HERE.parent / '.github' / 'workflows' / 'deploy-pages.yml').read_text(encoding='utf-8')
    check('workflow: a push has no inputs, so g6 falls back to auto', "G6_INPUT: ${{ inputs.g6 || 'auto' }}" in wf, True)
    check('workflow: the build gets --g6', '--g6="$G6_INPUT"' in wf, True)
    g6_input = re.search(r"\n            g6:\n(?:                .*\n)+", wf)
    check('workflow: the g6 input defaults to auto', bool(g6_input) and "default: 'auto'" in g6_input.group(0), True)
    check('workflow: deploys on a push to main', re.search(r'on:\n    push:\n        branches: \[main\]', wf) is not None, True)

    print('=== stamp: G6 refs and failures ===')
    g(repo, 'checkout', '-q', 'g6-studio')
    write(repo, 'g6_studio.html', G6_PAGE.replace('g6 page', 'g6 page two'))
    g(repo, 'commit', '-qam', 'g6 two')
    g6_two = g(repo, 'rev-parse', 'HEAD')
    res = g6_build(main_two)
    check('auto follows the branch to its new tip', (res['g6']['sha'], 'g6 page two' in text('g6/g6_studio.html')),
          (g6_two, True))
    res = g6_build(main_two, g6_spec=g6_one)
    check('a named commit on the branch is served', (res['g6']['sha'], 'g6 page two' in text('g6/g6_studio.html')),
          (g6_one, False))
    res = g6_build(main_two, g6_spec='none')
    check('none → no /g6/', (res['g6']['note'], (site / 'g6').exists()), ('not requested', False))
    check('none → summary is silent about G6', '/g6/' in S._summary(res), False)
    res = g6_build(main_two, g6_spec=stray)
    check('a commit off the branch is refused, deploy goes on',
          (res['g6']['sha'], 'not on the g6-studio branch' in res['g6']['note'], (site / 'g6').exists(),
           res['root_sha'], res['next_sha']), (None, True, False, main_two, cand))
    check('a skipped G6 tier is named in the summary', '`/g6/` ← none (skipped:' in S._summary(res), True)
    check('… and Production still verifies', S.verify_root(site, main_two, cwd=repo), [])
    res = g6_build(main_two, g6_spec=stray, allow_any_g6=True)
    check('preview may serve any commit', res['g6']['sha'], stray)
    res = g6_build(main_two, g6_spec='no-such-ref')
    check('bad G6 ref → skipped, Production and Next still build',
          (res['g6']['sha'], (site / 'g6').exists(), res['root_sha'], res['next_sha']), (None, False, main_two, cand))
    real_stamp_tree = S.stamp_tree

    def broken_stamp_tree(root, *a, **kw):
        if Path(root).name == 'g6':
            raise RuntimeError('boom')
        return real_stamp_tree(root, *a, **kw)

    S.stamp_tree = broken_stamp_tree
    try:
        res = g6_build(main_two)
    finally:
        S.stamp_tree = real_stamp_tree
    check('any error inside the G6 tier is skipped, not raised',
          (res['g6']['sha'], res['g6']['note'], (site / 'g6').exists(), res['root_sha'], res['next_sha']),
          (None, 'skipped: boom', False, main_two, cand))
    check('… and Production still verifies', S.verify_root(site, main_two, cwd=repo), [])
    check('resolve_g6 auto', S.resolve_g6('auto', cwd=repo), (g6_two, 'tip of g6-studio (local)'))
    check('resolve_g6 empty → auto', S.resolve_g6('', cwd=repo)[0], g6_two)
    check('resolve_g6 none', S.resolve_g6('none', cwd=repo), (None, 'not requested'))
    raises('resolve_g6 off-branch commit', lambda: S.resolve_g6(stray, cwd=repo), 'not on the g6-studio branch')

    check('resolve_g6 by the branch name = auto', S.resolve_g6('g6-studio', cwd=repo)[0], g6_two)
    run = cli('--root-ref', main_two, '--g6=-bad')
    check('malformed input (leading dash) → skipped, exit 0',
          (run.returncode, (site / 'g6').exists(), json.loads(text('build.json'))['sha']), (0, False, main_two))

    # what would fail later, in the upload, is refused here (the link is made in the index, so
    # this needs no symlink rights on Windows)
    g(repo, 'checkout', '-q', 'g6-studio')
    write(repo, 'target.txt', 'nowhere/at-all')
    blob = g(repo, 'hash-object', '-w', 'target.txt')
    (repo / 'target.txt').unlink()
    g(repo, 'update-index', '--add', '--cacheinfo', f'120000,{blob},dangling')
    g(repo, 'commit', '-qm', 'a dangling symlink')
    linked = g(repo, 'rev-parse', 'HEAD')
    g(repo, 'reset', '-q', '--hard', g6_two)
    res = g6_build(main_two, g6_spec=linked, allow_any_g6=True)
    check('a symlink in the tree → skipped, deploy goes on',
          (res['g6']['sha'], (site / 'g6').exists(), res['root_sha'], res['next_sha']), (None, False, main_two, cand))
    limit, S.G6_MAX_BYTES = S.G6_MAX_BYTES, 10
    try:
        res = g6_build(main_two)
    finally:
        S.G6_MAX_BYTES = limit
    check('an oversized tree → skipped', (res['g6']['sha'], 'the limit is' in res['g6']['note'], (site / 'g6').exists()),
          (None, True, False))
    check('no build leftovers beside the site', [q.name for q in site.parent.glob('.g6-build-*')], [])

    print('=== stamp: the branch, not a tag; origin first ===')
    g(repo, 'update-ref', 'refs/remotes/origin/g6-studio', g6_one)
    check("origin's branch wins over the local one", S.resolve_g6('auto', cwd=repo), (g6_one, 'tip of g6-studio (origin)'))
    raises("a commit only on the local branch is refused", lambda: S.resolve_g6(g6_two, cwd=repo), 'not on the g6-studio')
    g(repo, 'tag', 'g6-studio', stray)
    g(repo, 'tag', 'origin/g6-studio', stray)
    check('a tag with the same name does not shadow the branch', S.resolve_g6('auto', cwd=repo)[0], g6_one)
    g(repo, 'update-ref', '-d', 'refs/remotes/origin/g6-studio')
    g(repo, 'checkout', '-q', '--detach', main_two)
    g(repo, 'update-ref', '-d', 'refs/heads/g6-studio')
    check('a tag alone is not the branch', S.resolve_g6('auto', cwd=repo), (None, 'no g6-studio branch'))
    raises('a tag alone does not admit its commit', lambda: S.resolve_g6(stray, cwd=repo), 'not on the g6-studio')
    g(repo, 'tag', 'refs/remotes/origin/g6-studio', stray)
    check('a tag named like the full ref is not the branch', S.resolve_g6('auto', cwd=repo), (None, 'no g6-studio branch'))
    g(repo, 'tag', '-d', 'g6-studio', 'origin/g6-studio', 'refs/remotes/origin/g6-studio')

    print('=== g6-publish ===')
    done = [{'status': 'completed', 'url': 'u'}]
    check('publish: clear', C.g6_publish_blockers(main_two, {'sha': main_two}, done), [])
    check('publish: a waiting deploy blocks',
          [b[:31] for b in C.g6_publish_blockers(main_two, {'sha': main_two}, [{'status': 'queued', 'url': 'u'}] + done)],
          ['a deploy is running or waiting:'])
    check('publish: a rollback blocks',
          'emergency rollback' in ' '.join(C.g6_publish_blockers(main_two, {'sha': main_sha}, done)), True)
    check('publish: an unreadable or malformed live build.json blocks',
          [len(C.g6_publish_blockers(main_two, v, done)) for v in (None, {}, [1], {'sha': 7})], [1, 1, 1, 1])

    # the command itself, against a local "origin", with gh and the live site replaced
    origin = Path(tmp) / 'origin.git'
    g(repo, 'clone', '-q', '--bare', str(repo), str(origin))
    g(origin, 'update-ref', 'refs/heads/g6-studio', g6_two)
    g(origin, 'update-ref', 'refs/heads/main', main_two)
    g(repo, 'remote', 'add', 'origin', str(origin))
    sent, real_run, real_gh, real_fetch = [], C.T.run, C.gh_json, C.fetch_json

    def fake_run(args, **kw):
        if args[0] == 'gh':
            sent.append(list(args))
            return ''
        return real_run(args, **kw)

    def publish(live_sha, force=False):
        sent.clear()
        C.fetch_json = lambda url: {'sha': live_sha}
        return C.cmd_g6_publish(argparse.Namespace(force=force), repo), list(sent)

    C.T.run, C.gh_json = fake_run, lambda *a, **kw: done
    try:
        want = ['gh', 'workflow', 'run', 'deploy-pages.yml', '--ref', 'main', '-f', f'g6={g6_two}']
        check('publish: dispatches from main with the fetched tip', publish(main_two), (0, [want]))
        check('publish: refused during a rollback, nothing sent', publish(main_sha), (3, []))
        check('publish: --force sends it', publish(main_sha, force=True), (0, [want]))
    finally:
        C.T.run, C.gh_json, C.fetch_json = real_run, real_gh, real_fetch

    g(repo, 'checkout', '-q', 'main')
    write(repo, 'g6/index.html', '<html><head></head></html>\n')
    g(repo, 'add', '-A')
    g(repo, 'commit', '-qm', 'reserved g6')
    raises('reserved g6/ in main refused', lambda: S.build_site(site, g(repo, 'rev-parse', 'HEAD'), 'none', cwd=repo),
           'reserved')

print('\n=== Summary ===')
print(f'{total - failures} / {total} checks passed')
sys.exit(1 if failures else 0)
