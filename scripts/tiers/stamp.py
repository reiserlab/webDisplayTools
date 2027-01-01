#!/usr/bin/env python3
"""Assemble the two-tier GitHub Pages site: Production at /, Next at /next/.

    python scripts/tiers/stamp.py build   --out _site [--root-ref REF] [--next auto|none|REF] [--ros none|REF]
                                          [--g6 auto|none|REF]
    python scripts/tiers/stamp.py preview [--next auto|none|REF] [--ros REF] [--g6 auto|none|REF]
                                          (local; then serve _site)
    python scripts/tiers/stamp.py verify  --site _site --root-ref REF

An optional THIRD path, /ros/ ("ROS Studio", LAB-303 Plan B spike): `--ros REF` archives that
branch's tree under <out>/ros/ with channel "ros" and a magenta banner. It is a side tier for
lab validation of the ROS 2 bridge graph: never Production, never a release candidate, off by
default (`none`), and a failure there never blocks the other two. `ros/` is reserved like `next/`.

A FOURTH path, /g6/ (the G6 development line): `--g6 auto` (the default, so it is there on EVERY
deploy, a push to main included) archives the tip of the `g6-studio` branch under <out>/g6/ with
channel "g6" and a mint banner. `--g6 REF` serves a named commit of that branch instead; `--g6 none`
leaves the path out. It is a side tier, not a release tier: never Production, never a candidate.
Any problem there (no branch, a bad ref, an archive or stamp error) means no /g6/ in this deploy
and a warning, never a failed deploy. `g6/` is reserved like `next/`.

`build` is what .github/workflows/deploy-pages.yml runs. It:
  1. resolves every input to a commit SHA ONCE (never archives a moving ref twice);
  2. `git archive`s the root commit into <out>/ and the Next candidate into <out>/next/
     (or writes a placeholder when no candidate is live);
  3. stamps each HTML page with a one-line `<meta name="wdt-build" content="{…}">`
     (the build identity of the HTML actually served — js/build-channel.js reads it)
     and writes build.json at each tier root; pages under /next/ also get a small
     self-contained NEXT banner so even the standalone tools are marked;
  4. verifies the production tree is byte-identical to the root commit apart from the
     one injected meta line + build.json (a self-check on every deploy).
A Next failure never blocks Production: on any problem resolving or reading the
candidate, the placeholder is served at /next/ and the reason goes in build.json.

Pure standard library; runs on macOS, Linux and Windows.
"""

from __future__ import annotations

import argparse
import html
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import tierlib as T  # noqa: E402

META_NAME = 'wdt-build'
META_RE = re.compile(r'\n<meta name="wdt-build" content="[^"]*">')
HEAD_RE = re.compile(r'<head(\s[^>]*)?>', re.IGNORECASE)
BODY_END_RE = re.compile(r'</body\s*>', re.IGNORECASE)
BANNER_START = '<!-- wdt-next-banner -->'
BANNER_END = '<!-- /wdt-next-banner -->'
BANNER_RE = re.compile(r'\n' + re.escape(BANNER_START) + r'.*?' + re.escape(BANNER_END), re.DOTALL)
RESERVED_TOP = 'next'
ROS_TOP = 'ros'  # the ROS Studio side tier (LAB-303 Plan B spike); reserved like next/
G6_TOP = 'g6'  # the G6 development line (branch g6-studio); reserved like next/
G6_BRANCH = T.G6_BRANCH
G6_COLOR = '#64ffda'
G6_MAX_BYTES = 300 * 1024 * 1024  # a Pages site is limited to 1 GB, and all tiers share it
SIDE_TOPS = (ROS_TOP, G6_TOP)  # side tiers: never part of the Production tree check
TIER_TOPS = (RESERVED_TOP,) + SIDE_TOPS  # every top-level path a tier owns


# ── ref resolution ───────────────────────────────────────────────────────────
def resolve_commit(ref: str, cwd=None) -> str:
    return T.git('rev-parse', '--verify', f'{ref}^{{commit}}', cwd=cwd)


def ref_exists(ref: str, cwd=None) -> bool:
    return bool(T.git('rev-parse', '--verify', '--quiet', f'{ref}^{{commit}}', cwd=cwd, check=False))


def resolve_next(spec: str, cwd=None, allow_any=False):
    """Return (sha or None, note). spec: 'auto' | 'none' | a commit-ish."""
    spec = (spec or 'auto').strip()
    if spec == 'none':
        return None, 'no candidate requested'
    if spec == 'auto':
        for ref in ('origin/next', 'next'):
            if ref_exists(ref, cwd):
                return resolve_commit(ref, cwd), f'{ref} branch'
        return None, 'no next branch'
    sha = resolve_commit(spec, cwd)
    if not allow_any:
        # A candidate must live on the next pointer or a release/* branch — never an
        # arbitrary commit dispatched by hand.
        holders = T.git('branch', '-a', '--contains', sha, cwd=cwd, check=False)
        if not re.search(r'(^|\s)(remotes/origin/)?(next|release/\S+)\s*$', holders, re.MULTILINE):
            raise T.ToolError(f'{spec} ({sha[:10]}) is not on the next branch or a release/* branch')
    return sha, 'requested'


def candidate_manifest(sha: str, cwd=None):
    """The release manifest a candidate commit names in its Release-Manifest trailer."""
    msg = T.git('log', '-1', '--format=%B', sha, cwd=cwd)
    path = T.trailer_manifest(msg)
    if not path:
        return None
    try:
        return json.loads(T.git('show', f'{sha}:{path}', cwd=cwd))
    except (T.ToolError, json.JSONDecodeError):
        return None


def exact_ref(ref: str, cwd=None) -> str:
    """The commit a FULL ref name points at, or ''. Unlike rev-parse, show-ref never falls back
    to a tag or another ref whose name merely ends the same."""
    return T.git('show-ref', '--verify', '--hash', ref, cwd=cwd, check=False)


def _is_ancestor(sha: str, ref: str, cwd=None) -> bool:
    """True when `sha` is `ref` or one of its ancestors."""
    try:
        return subprocess.run(['git', 'merge-base', '--is-ancestor', sha, ref], cwd=cwd,
                              capture_output=True).returncode == 0
    except OSError:
        return False


def resolve_g6(spec: str, cwd=None, allow_any=False):
    """Return (sha or None, note) for the /g6/ side tier. spec: 'auto' | 'none' | a commit-ish.

    'auto' (or the branch's own name) is the tip of the g6-studio branch, origin's first; no such
    branch is not an error (None + a note). Full ref names, so a tag cannot pass for the branch.
    A named commit must be on that branch's history, so a hand-started deploy cannot serve an
    arbitrary commit on the shared origin (`allow_any` lifts this for a local preview)."""
    spec = (spec or 'auto').strip()
    if spec == 'none':
        return None, 'not requested'
    branch_ref = next((r for r in (T.G6_REMOTE_REF, T.G6_LOCAL_REF) if exact_ref(r, cwd)), None)
    if spec in ('auto', G6_BRANCH):
        if not branch_ref:
            return None, f'no {G6_BRANCH} branch'
        where = 'origin' if branch_ref == T.G6_REMOTE_REF else 'local'
        return exact_ref(branch_ref, cwd), f'tip of {G6_BRANCH} ({where})'
    sha = resolve_commit(spec, cwd)
    if not allow_any:
        if not branch_ref or not _is_ancestor(sha, exact_ref(branch_ref, cwd), cwd):
            raise T.ToolError(f'{spec} ({sha[:10]}) is not on the {G6_BRANCH} branch')
    return sha, 'requested'


# ── archive + stamp ──────────────────────────────────────────────────────────
def archive_to(sha: str, dest: Path, cwd=None) -> None:
    dest.mkdir(parents=True, exist_ok=True)
    data = T.git_bytes('archive', '--format=tar', sha, cwd=cwd)
    with tarfile.open(fileobj=io.BytesIO(data)) as tf:
        if hasattr(tarfile, 'data_filter'):
            tf.extractall(dest, filter='data')
        else:  # Python < 3.10.12 / 3.11.4
            tf.extractall(dest)


def html_files(root: Path, skip_top=None):
    """`skip_top`: a top-level directory name, or a set of them, to leave out (the tiers)."""
    skip = {skip_top} if isinstance(skip_top, str) else set(skip_top or ())
    for p in sorted(root.rglob('*.html')):
        rel = p.relative_to(root)
        if skip and rel.parts and rel.parts[0] in skip:
            continue
        yield p, rel


def meta_line(build: dict) -> str:
    compact = json.dumps(build, separators=(',', ':'), sort_keys=True)
    return f'\n<meta name="{META_NAME}" content="{html.escape(compact, quote=True)}">'


def inject_meta(text: str, build: dict):
    """Insert (or replace) the build meta right after <head>. Returns None if no <head>."""
    text = META_RE.sub('', text)
    m = HEAD_RE.search(text)
    if not m:
        return None
    return text[: m.end()] + meta_line(build) + text[m.end():]


def banner_html(build: dict, prod_href: str, link_title: str = 'Open this page on Production') -> str:
    if build.get('channel') == 'g6':
        branch = build.get('branch') or G6_BRANCH
        sha7 = (build.get('sha') or '')[:7]
        title = (f'G6 development line: branch {branch} at {sha7}, built {build.get("built_at_et", "")}'
                 ' · not a release tier, not for routine experiments')
        color, text = G6_COLOR, f'G6 · {branch} · {sha7}'
    elif build.get('channel') == 'ros':
        label = build.get('label') or 'ROS Studio'
        title = f'{label} — the ROS 2 bridge spike (LAB-303) · for lab validation only, not for routine experiments'
        color, text = '#d500f9', f'ROS STUDIO · {short_ref(build)}'
    else:
        cand = build.get('candidate') or {}
        label = cand.get('label') or 'testing build'
        prs = ' '.join(f"#{p['number']}" for p in cand.get('prs', []))
        title = f'NEXT — {label}' + (f' · {prs}' if prs else '') + ' · not for routine experiments'
        color, text = '#ff9100', f'NEXT · {label}'
    return (
        '\n' + BANNER_START
        + '<div id="wdt-next-banner" role="status" title="' + html.escape(title, quote=True) + '" '
        'style="position:fixed;left:50%;top:0;transform:translateX(-50%);z-index:2147483000;'
        f'background:{color};color:#0f1419;font:600 11px/1.7 \'JetBrains Mono\',ui-monospace,monospace;'
        'padding:0 10px;border-radius:0 0 6px 6px;box-shadow:0 1px 4px rgba(0,0,0,.45);white-space:nowrap">'
        + html.escape(text)
        + ' · <a href="' + html.escape(prod_href, quote=True) + '" '
        'style="color:#0f1419;text-decoration:underline" title="' + html.escape(link_title, quote=True) + '">'
        'Production ↗</a></div>' + BANNER_END
    )


def short_ref(build: dict) -> str:
    """A branch name when the ref is one; the short SHA when it is HEAD or a SHA."""
    ref = build.get('ref') or ''
    if ref and ref != 'HEAD' and not re.fullmatch(r'[0-9a-f]{7,40}', ref):
        return ref[:40]
    return (build.get('sha') or '')[:7]


def inject_banner(text: str, build: dict, prod_href: str,
                  link_title: str = 'Open this page on Production') -> str:
    text = BANNER_RE.sub('', text)
    m = None
    for m in BODY_END_RE.finditer(text):
        pass  # last </body>
    snippet = banner_html(build, prod_href, link_title)
    if m is None:
        return text + snippet
    return text[: m.start()] + snippet + '\n' + text[m.start():]


def prod_href_for(rel: Path) -> str:
    """From <tier>/next/<rel> back to the same page on Production: ../ × (depth+1)."""
    return '../' * len(rel.parts) + rel.as_posix()


def prod_link_for(rel: Path, prod_root: Path | None):
    """(href, title) of a banner's Production link. A side tier can hold pages Production does
    not have (g6_studio.html): with `prod_root` given, such a page links to the Production
    index instead of to a 404."""
    if prod_root is not None and not (prod_root / rel).is_file():
        return '../' * len(rel.parts), 'Open the Production index (this page is not on Production)'
    return prod_href_for(rel), 'Open this page on Production'


def stamp_tree(root: Path, build: dict, next_banner: bool, skip_top=None, prod_root: Path | None = None) -> int:
    n = 0
    for p, rel in html_files(root, skip_top=skip_top):
        try:
            text = p.read_bytes().decode('utf-8')
        except UnicodeDecodeError:
            print(f'  skip (not UTF-8): {rel}', file=sys.stderr)
            continue
        out = inject_meta(text, build)
        if out is None:
            continue  # a fragment without <head> — leave it alone
        if next_banner:
            out = inject_banner(out, build, *prod_link_for(rel, prod_root))
        p.write_bytes(out.encode('utf-8'))
        n += 1
    return n


PLACEHOLDER = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Next — no candidate right now</title>
<style>
  body{{margin:0;min-height:100vh;display:flex;align-items:center;justify-content:center;
    background:#0f1419;color:#e6edf3;font:14px/1.6 'IBM Plex Mono',ui-monospace,monospace}}
  .box{{max-width:560px;padding:28px 32px;border:1px solid #2d3640;border-radius:8px;background:#1a1f26}}
  h1{{font:600 16px 'JetBrains Mono',ui-monospace,monospace;margin:0 0 10px;color:#ff9100}}
  a{{color:#00e676}} p{{margin:8px 0}} .dim{{color:#8b949e;font-size:12px}}
</style>
</head>
<body>
<div class="box">
  <h1>NEXT · no candidate is live right now</h1>
  <p>The Next tier shows a release candidate while one is being tested. None is up at the moment{reason}.</p>
  <p><a href="{prod}" title="Open this page on Production">Open this page on Production ↗</a></p>
  <p class="dim">How candidates work: docs/development/release-process.md</p>
</div>
</body>
</html>
"""


def write_placeholder(site: Path, next_dir: Path, build: dict, reason: str) -> int:
    """A stub under /next/ for every production HTML page, so /next/ bookmarks still land."""
    n = 0
    for _, rel in html_files(site, skip_top=RESERVED_TOP):
        dst = next_dir / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        txt = PLACEHOLDER.format(prod=html.escape(prod_href_for(rel), quote=True),
                                 reason=html.escape(f' ({reason})' if reason else ''))
        T.write_text_exact(dst, inject_meta(txt, build))
        n += 1
    return n


# ── verification ─────────────────────────────────────────────────────────────
def _tree_files(root: Path, skip_top=None):
    out = {}
    for p in root.rglob('*'):
        if p.is_file():
            rel = p.relative_to(root)
            if skip_top and rel.parts and rel.parts[0] == skip_top:
                continue
            out[rel.as_posix()] = p
    return out


def verify_root(site: Path, root_sha: str, cwd=None) -> list:
    """Production files must equal the root commit's tree, minus only the injected meta
    line and the generated build.json. Returns a list of problems (empty = OK)."""
    problems = []
    with tempfile.TemporaryDirectory() as tmp:
        ref = Path(tmp) / 'ref'
        archive_to(root_sha, ref, cwd=cwd)
        want = _tree_files(ref)
        have = _tree_files(site, skip_top=RESERVED_TOP)
        have = {k: v for k, v in have.items() if k.split('/', 1)[0] not in SIDE_TOPS}
        have.pop('build.json', None)
        for k in sorted(set(want) - set(have)):
            problems.append(f'missing from site: {k}')
        for k in sorted(set(have) - set(want)):
            problems.append(f'extra in site: {k}')
        for k in sorted(set(want) & set(have)):
            a, b = want[k].read_bytes(), have[k].read_bytes()
            if a == b:
                continue
            if k.endswith('.html'):
                try:
                    if META_RE.sub('', b.decode('utf-8'), count=1) == a.decode('utf-8'):
                        continue
                except UnicodeDecodeError:
                    pass
            problems.append(f'differs from {root_sha[:10]}: {k}')
    return problems


# ── build ────────────────────────────────────────────────────────────────────
def build_ros_tier(out: Path, ros_spec: str, common: dict, cwd=None) -> dict:
    """The /ros/ side tier: ROS Studio = this branch's Studio tree, stamped channel "ros".
    Any problem → no /ros/ at all (the other tiers never depend on it)."""
    ros_dir = out / ROS_TOP
    info = {'channel': 'ros', 'sha': None, 'ref': ros_spec, 'label': 'ROS Studio', **common}
    try:
        sha = resolve_commit(ros_spec, cwd)
        info['sha'] = sha
        archive_to(sha, ros_dir, cwd=cwd)
        n = stamp_tree(ros_dir, info, next_banner=True)
        T.write_text_exact(ros_dir / 'build.json', json.dumps(info, indent=2) + '\n')
        return {'sha': sha, 'pages': n, 'note': f'{ros_spec} ({sha[:10]})'}
    except T.ToolError as e:
        print(f'WARNING: ROS tier skipped ({e})', file=sys.stderr)
        shutil.rmtree(ros_dir, ignore_errors=True)
        return {'sha': None, 'pages': 0, 'note': f'skipped: {e}'}


def check_g6_tree(sha: str, cwd=None) -> None:
    """Refuse, before anything is extracted, what would fail LATER, when the whole site is packed
    and uploaded and a G6 problem can no longer be skipped: a symlink (the upload follows links)
    or a huge tree."""
    size = 0
    for entry in T.git_bytes('ls-tree', '-r', '-l', '-z', sha, cwd=cwd).split(b'\0'):
        if not entry:
            continue
        meta, name = entry.split(b'\t', 1)
        mode, _, _, nbytes = meta.split()
        if mode == b'120000':
            raise T.ToolError(f'symlink in the tree: {name.decode("utf-8", "replace")}')
        size += int(nbytes) if nbytes.isdigit() else 0
    if size > G6_MAX_BYTES:
        raise T.ToolError(f'the tree is {size // 2**20} MB, the limit is {G6_MAX_BYTES // 2**20} MB')


def build_g6_tier(out: Path, g6_spec: str, common: dict, cwd=None, allow_any=False) -> dict:
    """The /g6/ side tier: the whole tree of the g6-studio branch, stamped channel "g6".

    Call it after the root commit is archived into `out` and BEFORE Production is stamped: the
    banner's Production link is decided by which pages the root tree has. Any problem at all
    (no branch, a ref off the branch, an archive or stamp error) → no /g6/ in this deploy and a
    warning. Production and Next never depend on it, so nothing here may raise. The tree is
    assembled beside the site and moved in when it is complete, so a half-built /g6/ is never served."""
    info = {'channel': 'g6', 'sha': None, 'ref': g6_spec, 'branch': G6_BRANCH, 'label': 'G6', **common}
    try:
        sha, note = resolve_g6(g6_spec, cwd, allow_any=allow_any)
        if not sha:
            return {'sha': None, 'pages': 0, 'note': note}
        info['sha'] = sha
        with tempfile.TemporaryDirectory(prefix='.g6-build-', dir=out.parent, ignore_cleanup_errors=True) as tmp:
            stage = Path(tmp) / G6_TOP
            check_g6_tree(sha, cwd=cwd)
            archive_to(sha, stage, cwd=cwd)
            n = stamp_tree(stage, info, next_banner=True, prod_root=out)
            T.write_text_exact(stage / 'build.json', json.dumps(info, indent=2) + '\n')
            stage.rename(out / G6_TOP)
        return {'sha': sha, 'pages': n, 'note': f'{note} ({sha[:10]})'}
    except Exception as e:  # noqa: BLE001 - a side tier never fails the deploy
        print(f'WARNING: G6 tier skipped ({e})', file=sys.stderr)
        return {'sha': None, 'pages': 0, 'note': f'skipped: {e}'}


def build_site(out: Path, root_ref: str, next_spec: str, cwd=None, allow_any_next=False,
               run_url: str | None = None, ros_spec: str = 'none', g6_spec: str = 'auto',
               allow_any_g6: bool = False) -> dict:
    root_sha = resolve_commit(root_ref, cwd)
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    archive_to(root_sha, out, cwd=cwd)
    for reserved in TIER_TOPS:
        if (out / reserved).exists():
            raise T.ToolError(
                f'the root commit has a top-level "{reserved}/" — that path is reserved for a tier'
            )

    built_utc = T.now_utc()
    common = {'built_at': T.iso_utc(built_utc), 'built_at_et': T.et_stamp(built_utc)}
    if run_url:
        common['run'] = run_url
    prod = {'channel': 'production', 'sha': root_sha, **common}
    rollback_tag = None if root_ref in ('HEAD', 'main', 'origin/main') else root_ref
    if rollback_tag and not re.fullmatch(r'[0-9a-f]{7,40}', root_ref):
        prod['ref'] = root_ref  # e.g. a release-… tag during an emergency rollback

    next_dir = out / RESERVED_TOP
    next_sha, note = None, ''
    try:
        next_sha, note = resolve_next(next_spec, cwd, allow_any=allow_any_next)
    except T.ToolError as e:
        note = f'could not resolve Next ({e})'
        print(f'WARNING: {note}; serving the placeholder at /next/', file=sys.stderr)

    nxt = {'channel': 'next', 'sha': next_sha, **common}
    if next_sha:
        man = candidate_manifest(next_sha, cwd)
        if man:
            nxt['candidate'] = {
                'name': man.get('name'),
                'rc': man.get('rc'),
                'kind': man.get('kind'),
                'label': f"candidate {man.get('name')}-rc{man.get('rc')}",
                'main_sha': man.get('main_sha'),
                'versions': {k: v.get('to') for k, v in (man.get('versions') or {}).items()},
                'prs': [{'number': p['number'], 'title': p.get('title', '')} for p in man.get('prs', [])],
            }
        try:
            archive_to(next_sha, next_dir, cwd=cwd)
            n_next = stamp_tree(next_dir, nxt, next_banner=True)
        except T.ToolError as e:
            print(f'WARNING: Next archive failed ({e}); serving the placeholder', file=sys.stderr)
            shutil.rmtree(next_dir, ignore_errors=True)
            next_sha, note, nxt = None, f'archive failed: {e}', {'channel': 'next', 'sha': None, **common}
    if not next_sha:
        nxt['candidate'] = None
        nxt['note'] = note
        n_next = write_placeholder(out, next_dir, nxt, note)

    T.write_text_exact((next_dir / 'build.json'), json.dumps(nxt, indent=2) + '\n')
    ros = {'sha': None, 'pages': 0, 'note': 'not requested'}
    if ros_spec and ros_spec != 'none':
        ros = build_ros_tier(out, ros_spec, common, cwd=cwd)
    g6 = build_g6_tier(out, g6_spec, common, cwd=cwd, allow_any=allow_any_g6)
    n_prod = stamp_tree(out, prod, next_banner=False, skip_top=set(TIER_TOPS))
    T.write_text_exact((out / 'build.json'), json.dumps(prod, indent=2) + '\n')

    problems = verify_root(out, root_sha, cwd=cwd)
    if problems:
        raise T.ToolError('production tree check failed:\n  ' + '\n  '.join(problems[:20]))
    return {'root_sha': root_sha, 'next_sha': next_sha, 'next_note': note,
            'prod_pages': n_prod, 'next_pages': n_next, 'next': nxt, 'ros': ros, 'g6': g6}


def _summary(res: dict) -> str:
    lines = ['### Pages deploy', '',
             f"- **Production** `/` ← `{res['root_sha'][:10]}` ({res['prod_pages']} pages stamped; "
             'tree verified identical to the commit apart from the build stamp)']
    if res['next_sha']:
        c = res['next'].get('candidate') or {}
        prs = ', '.join(f"#{p['number']}" for p in c.get('prs', [])) or '—'
        lines.append(f"- **Next** `/next/` ← `{res['next_sha'][:10]}` · {c.get('label', 'no manifest')} · {prs}")
    else:
        lines.append(f"- **Next** `/next/` ← placeholder ({res['next_note']})")
    ros = res.get('ros') or {}
    if ros.get('sha'):
        lines.append(f"- **ROS Studio** `/ros/` ← `{ros['sha'][:10]}` ({ros['pages']} pages; LAB-303 spike, validation only)")
    elif ros.get('note') and ros['note'] != 'not requested':
        lines.append(f"- **ROS Studio** `/ros/` ← none ({ros['note']})")
    g6 = res.get('g6') or {}
    if g6.get('sha'):
        lines.append(f"- **G6** `/g6/` ← `{g6['sha'][:10]}` ({g6['pages']} pages; branch {G6_BRANCH}, "
                     'a side tier, not a release tier)')
    elif g6.get('note') and g6['note'] != 'not requested':
        lines.append(f"- **G6** `/g6/` ← none ({g6['note']})")
    return '\n'.join(lines) + '\n'


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest='cmd', required=True)
    b = sub.add_parser('build', help='assemble both tiers (used by the deploy workflow)')
    b.add_argument('--out', default='_site')
    b.add_argument('--root-ref', default='HEAD')
    b.add_argument('--next', default='auto', help="'auto' (the next branch), 'none', or a commit-ish")
    b.add_argument('--allow-any-next', action='store_true', help='skip the next/release-branch check')
    b.add_argument('--ros', default='none', help="ROS Studio side tier at /ros/: 'none' (default) or a commit-ish of the LAB-303 spike branch")
    b.add_argument('--g6', default='auto', help=f"G6 side tier at /g6/: 'auto' (default: the tip of {G6_BRANCH}), 'none', or a commit on that branch")
    p = sub.add_parser('preview', help='build _site locally from your refs (then serve it)')
    p.add_argument('--out', default='_site')
    p.add_argument('--root-ref', default='origin/main')
    p.add_argument('--next', default='auto')
    p.add_argument('--ros', default='none', help="also assemble /ros/ from this ref (e.g. HEAD on the spike branch)")
    p.add_argument('--g6', default='auto', help=f"/g6/ from this ref: 'auto' (the {G6_BRANCH} branch), 'none', or any commit-ish (e.g. HEAD)")
    v = sub.add_parser('verify', help='check a built site against its root commit')
    v.add_argument('--site', default='_site')
    v.add_argument('--root-ref', required=True)
    a = ap.parse_args(argv)
    try:
        if a.cmd == 'verify':
            probs = verify_root(Path(a.site), resolve_commit(a.root_ref))
            print('\n'.join(probs) if probs else 'OK: production tree matches its commit')
            return 1 if probs else 0
        run_url = None
        if os.environ.get('GITHUB_RUN_ID'):
            run_url = f"{os.environ.get('GITHUB_SERVER_URL', 'https://github.com')}/" \
                      f"{os.environ.get('GITHUB_REPOSITORY', '')}/actions/runs/{os.environ['GITHUB_RUN_ID']}"
        res = build_site(Path(a.out), a.root_ref, a.next,
                         allow_any_next=getattr(a, 'allow_any_next', False) or a.cmd == 'preview',
                         run_url=run_url, ros_spec=getattr(a, 'ros', 'none'),
                         g6_spec=getattr(a, 'g6', 'auto'), allow_any_g6=a.cmd == 'preview')
        summ = _summary(res)
        print(summ)
        if os.environ.get('GITHUB_STEP_SUMMARY'):
            with open(os.environ['GITHUB_STEP_SUMMARY'], 'a', encoding='utf-8') as f:
                f.write(summ)
        if a.cmd == 'preview':
            print(f'Serve it:  python -m http.server -d {a.out} 8080   then open '
                  'http://localhost:8080/arena_studio.html and http://localhost:8080/next/arena_studio.html'
                  + (' and http://localhost:8080/ros/arena_studio.html' if (res.get('ros') or {}).get('sha') else '')
                  + (' and http://localhost:8080/g6/' if (res.get('g6') or {}).get('sha') else ''))
        return 0
    except T.ToolError as e:
        print(f'ERROR: {e}', file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())
