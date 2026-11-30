"""Per-PR "change map": what a pull request touches, how risky it looks, and whether it is green.

Inputs are the raw JSON that `gh` already prints, so nothing needs a token at render time:

    compare   gh api repos/OWNER/REPO/compare/BASE...HEAD          (files[], commits[], html_url)
    checks    gh api 'repos/OWNER/REPO/commits/HEAD/check-runs?filter=latest'   (check_runs[])
    pr        optional: gh api repos/OWNER/REPO/pulls/NUMBER       (title, labels, body, user, base, head)

The compare API caps `files` at 300; the page says so when it reaches that cap. Everything from
the inputs (titles, bodies, file names, check output) is untrusted and escaped on the way out.
"""

import re

from .common import (chip, clip, esc, fmt, is_num, link, page, split_bar, worst)

REQUIRED_CHECKS = ('verify', 'independent-review')
COMPARE_FILE_CAP = 300
FILES_PER_AREA = 40
CONTAINERS = {'skills', 'automation', 'deploy', 'profiles', 'config', 'scripts'}
CODE_EXT = {'.py', '.js', '.mjs', '.cjs', '.ts', '.tsx', '.jsx', '.sh', '.bash', '.nix', '.go', '.rs',
            '.java', '.rb', '.sql', '.css', '.html'}
DOC_EXT = {'.md', '.rst', '.txt'}
TEST_NAME = re.compile(r'(^test_.*\.py$|_test\.[a-z]+$|\.(test|spec)\.[a-z]+$)', re.I)
RISK_LABEL = re.compile(r'^(?:risk|tier)[\s:/_-]+(?:tier[\s:/_-]+)?(.{1,24})$', re.I)
RISK_BODY = re.compile(r'^[ \t]*risk(?:[ _-]tier)?[ \t]*:[ \t]*(\S[^\r\n]{0,23})[ \t]*\r?$', re.I | re.M)
BAD_CONCLUSIONS = {'failure', 'timed_out', 'cancelled', 'action_required', 'startup_failure', 'stale'}
QUIET_CONCLUSIONS = {'neutral', 'skipped'}


def _obj(value):
    return value if isinstance(value, dict) else {}


def _list(value):
    return value if isinstance(value, list) else []


def kind_of(path):
    """tests | docs | code | config for one repository path."""
    parts = path.lower().split('/')
    name = parts[-1]
    ext = '.' + name.rsplit('.', 1)[-1] if '.' in name else ''
    if any(part in ('tests', 'test', '__tests__', 'fixtures') for part in parts[:-1]) or TEST_NAME.search(name):
        return 'tests'
    if parts[0] == 'docs' or ext in DOC_EXT:
        return 'docs'
    return 'code' if ext in CODE_EXT else 'config'


def area_of(path):
    """Group by top-level directory, two levels under the containers that hold many components."""
    parts = path.split('/')
    if len(parts) == 1:
        return '(repo root)'
    if parts[0] in CONTAINERS and len(parts) > 2:
        return '/'.join(parts[:2])
    return parts[0] if parts[0] != '.github' or len(parts) < 3 else '.github/' + parts[1]


def plural(count, noun):
    return f'{count} {noun}' + ('' if count == 1 else 's')


def _count(value):
    return value if type(value) is int and value >= 0 else 0


def _files(compare):
    files = []
    for row in map(_obj, _list(_obj(compare).get('files'))):
        name = row.get('filename')
        if not isinstance(name, str) or not name:
            continue
        previous = row.get('previous_filename') if isinstance(row.get('previous_filename'), str) else None
        files.append({'path': name, 'previous': previous, 'status': str(row.get('status') or 'modified'),
                      'add': _count(row.get('additions')), 'del': _count(row.get('deletions')), 'kind': kind_of(name)})
    return files


def risk_tier(pr, override=None):
    """Explicit override, else a `risk:<tier>` label, else a `Risk tier: <x>` line in the body."""
    if override:
        return clip(override, 24)
    pr = _obj(pr)
    for label in _list(pr.get('labels')):
        name = label.get('name') if isinstance(label, dict) else label
        match = RISK_LABEL.match(name.strip()) if isinstance(name, str) else None
        if match:
            return clip(match.group(1).strip(), 24)
    body = pr.get('body')
    match = RISK_BODY.search(body) if isinstance(body, str) else None
    return clip(match.group(1).strip(), 24) if match else None


def risk_state(tier):
    text = (tier or '').lower()
    if not text:
        return 'unknown'
    if re.search(r'high|crit|sev|(?<![a-z])(t|tier\s*)?[34]$', text):
        return 'bad'
    if re.search(r'med|moder|(?<![a-z])(t|tier\s*)?2$', text):
        return 'warn'
    if re.search(r'low|none|minimal|(?<![a-z])(t|tier\s*)?[01]$', text):
        return 'ok'
    return 'unknown'


def check_state(run):
    if run.get('status') != 'completed':
        return 'pending'
    conclusion = run.get('conclusion')
    if not isinstance(conclusion, str):
        return 'bad'
    if conclusion == 'success':
        return 'ok'
    if conclusion in QUIET_CONCLUSIONS:
        return 'unknown'
    return 'bad' if conclusion in BAD_CONCLUSIONS else 'warn'


def _checks(checks, required):
    runs = checks.get('check_runs') if isinstance(checks, dict) else checks
    latest = {}
    for run in map(_obj, _list(runs)):
        name = run.get('name')
        if not isinstance(name, str):
            continue
        # Duplicate names (re-runs): keep the highest id, i.e. the most recent run.
        if name not in latest or (run.get('id') if is_num(run.get('id')) else 0) >= (
                latest[name].get('id') if is_num(latest[name].get('id')) else 0):
            latest[name] = run
    rows = []
    for name in sorted(latest, key=lambda item: (item not in required, item)):
        run = latest[name]
        output = _obj(run.get('output'))
        rows.append({'name': name, 'state': check_state(run), 'required': name in required,
                     'status': str(run.get('status') or ''), 'conclusion': str(run.get('conclusion') or ''),
                     'title': clip(output.get('title'), 140), 'summary': clip(output.get('summary'), 300)})
    missing = [name for name in required if name not in latest]
    return rows, missing


def summarize(compare, checks, pr=None, *, risk=None, required=REQUIRED_CHECKS):
    """Reduce the three inputs to a plain model (also handy for tests and later adapters)."""
    compare, pr = _obj(compare), _obj(pr)
    files = _files(compare)
    areas = {}
    mix = {kind: {'files': 0, 'add': 0, 'del': 0} for kind in ('code', 'config', 'tests', 'docs')}
    for item in files:
        area = areas.setdefault(area_of(item['path']), {'name': area_of(item['path']), 'files': [], 'add': 0, 'del': 0})
        area['files'].append(item)
        area['add'] += item['add']
        area['del'] += item['del']
        bucket = mix[item['kind']]
        bucket['files'] += 1
        bucket['add'] += item['add']
        bucket['del'] += item['del']
    for area in areas.values():
        area['files'].sort(key=lambda item: (-(item['add'] + item['del']), item['path']))
    ordered = sorted(areas.values(), key=lambda area: (-(area['add'] + area['del']), area['name']))
    source = sum(mix[kind]['add'] + mix[kind]['del'] for kind in ('code', 'config'))
    tests = mix['tests']['add'] + mix['tests']['del']
    if source == 0:
        verdict = ('unknown', 'No source changes')
    elif tests == 0:
        verdict = ('warn', 'Source changed, no tests touched')
    else:
        verdict = ('ok', f'Tests are {round(100 * tests / (tests + source))}% of changed source+test lines')
    rows, missing = _checks(checks, tuple(required))
    tier = risk_tier(pr, risk)
    author = _obj(pr.get('user') or pr.get('author')).get('login')
    return {
        'title': clip(pr.get('title'), 200), 'number': pr.get('number') if is_num(pr.get('number')) else None,
        'url': pr.get('html_url') or pr.get('url'), 'author': clip(author, 40),
        'base': clip(_obj(pr.get('base')).get('ref') or pr.get('baseRefName'), 60),
        'head': clip(_obj(pr.get('head')).get('ref') or pr.get('headRefName'), 60),
        'sha': clip(_obj(pr.get('head')).get('sha') or pr.get('headRefOid') or '', 12),
        'labels': [clip(label.get('name') if isinstance(label, dict) else label, 40) for label in _list(pr.get('labels'))],
        'commits': len(_list(compare.get('commits'))), 'compare_url': compare.get('html_url'),
        'files': len(files), 'add': sum(item['add'] for item in files), 'del': sum(item['del'] for item in files),
        'truncated': len(files) >= COMPARE_FILE_CAP, 'areas': ordered, 'mix': mix, 'tests': verdict,
        'risk': {'tier': tier, 'state': risk_state(tier)}, 'checks': rows, 'missing_checks': missing,
    }


def _check_section(model):
    states = [row['state'] for row in model['checks'] if row['required']] + ['bad'] * len(model['missing_checks'])
    overall = worst(states or ['unknown'])
    rows = []
    for row in model['checks']:
        detail = ' · '.join(part for part in (row['title'], row['summary']) if part)
        tag = ' <span class="small muted">required</span>' if row['required'] else ''
        rows.append(f'<li><div class="row between"><span><b>{esc(row["name"])}</b>{tag}</span>{chip(row["state"])}</div>'
                    + (f'<p class="small muted">{esc(detail)}</p>' if detail else '') + '</li>')
    for name in model['missing_checks']:
        rows.append(f'<li><div class="row between"><span><b>{esc(name)}</b> <span class="small muted">required</span>'
                    f'</span>{chip("bad", "Not reported")}</div></li>')
    body = f'<ul class="plain">{"".join(rows)}</ul>' if rows else '<p class="muted">No check runs supplied.</p>'
    label = {'ok': 'Required checks green', 'bad': 'Required checks not green'}.get(overall, 'Required checks pending')
    return (f'<section class="card"><div class="row between"><h2>CI and review</h2>{chip(overall, label)}</div>'
            f'{body}</section>')


def _mix_section(model):
    mix = model['mix']
    maximum = max((bucket['add'] + bucket['del'] for bucket in mix.values()), default=0)
    rows = ''
    for kind, label in (('code', 'Code'), ('config', 'Config and data'), ('tests', 'Tests'), ('docs', 'Docs')):
        count, added, removed = mix[kind]['files'], mix[kind]['add'], mix[kind]['del']
        bar = split_bar(added, removed, maximum, f'{label}: +{added} −{removed}')
        rows += (f'<div class="kv"><span class="k">{label} · {plural(count, "file")}</span><span class="viz">{bar}</span>'
                 f'<span class="v"><span class="add">+{added}</span> <span class="del">−{removed}</span></span></div>')
    state, text = model['tests']
    return (f'<section class="card"><div class="row between"><h2>Tests vs. code</h2>{chip(state, text)}</div>{rows}</section>')


def _area_section(model):
    maximum = max((item['add'] + item['del'] for area in model['areas'] for item in area['files']), default=0)
    top = max((area['add'] + area['del'] for area in model['areas']), default=0)
    out = []
    for area in model['areas']:
        files = ''
        for item in area['files'][:FILES_PER_AREA]:
            name = item['path'] if not item['previous'] else f'{item["previous"]} → {item["path"]}'
            status = '' if item['status'] == 'modified' else f' <span class="small muted">{esc(item["status"])}</span>'
            added, removed = item['add'], item['del']
            bar = split_bar(added, removed, maximum, f'{item["path"]}: +{added} −{removed}')
            files += (f'<div class="kv"><span class="k"><code>{esc(clip(name, 200))}</code>{status}'
                      f' <span class="small muted">{item["kind"]}</span></span><span class="viz">{bar}</span>'
                      f'<span class="v"><span class="add">+{added}</span> <span class="del">−{removed}</span></span></div>')
        extra = len(area['files']) - FILES_PER_AREA
        if extra > 0:
            files += f'<p class="small muted">+ {extra} more files in this area</p>'
        bar = split_bar(area['add'], area['del'], top, f'{area["name"]}: +{area["add"]} −{area["del"]}')
        out.append(
            f'<details class="files"><summary><div class="row between"><b>{esc(clip(area["name"], 80))}</b>'
            f'<span class="small muted">{plural(len(area["files"]), "file")} · <span class="add">+{area["add"]}</span> '
            f'<span class="del">−{area["del"]}</span></span></div>{bar}</summary>{files}</details>')
    note = (f'<p class="small muted">GitHub lists at most {COMPARE_FILE_CAP} files per comparison; this page may be incomplete.</p>'
            if model['truncated'] else '')
    body = ''.join(out) or '<p class="muted">No changed files supplied.</p>'
    return f'<section class="card"><h2>Change map · by area</h2>{note}{body}</section>'


def render_change_map(model):
    """Pure function: summary model -> complete HTML document string."""
    title = model['title'] or 'Pull request'
    number = f'#{model["number"]} ' if model['number'] is not None else ''
    head = (f'{link(model["url"], number + title) if model["url"] else esc(number + title)}')
    meta = [f'{esc(model["base"])} ← {esc(model["head"])}' if model['head'] else '',
            f'by {esc(model["author"])}' if model['author'] else '',
            f'{model["commits"]} commits' if model['commits'] else '',
            f'head <code>{esc(model["sha"])}</code>' if model['sha'] else '']
    labels = ''.join(f'<span class="chip">{esc(label)}</span> ' for label in model['labels'])
    tier = model['risk']
    risk = (chip(tier['state'], f'Risk tier: {tier["tier"]}') if tier['tier'] else chip('unknown', 'Risk tier: not set'))
    totals = (f'<div class="grid"><div class="tile"><div class="tl">Files</div><div class="tv">{fmt(model["files"])}</div></div>'
              f'<div class="tile"><div class="tl">Added</div><div class="tv add">+{model["add"]}</div></div>'
              f'<div class="tile"><div class="tl">Removed</div><div class="tv del">−{model["del"]}</div></div></div>')
    summary = (f'<section class="card"><div class="row between"><h2>{head}</h2>{risk}</div>'
               f'<p class="small muted">{" · ".join(part for part in meta if part)}</p>'
               + (f'<p>{labels}</p>' if labels else '') + totals + '</section>')
    body = summary + _check_section(model) + _mix_section(model) + _area_section(model)
    return page('Change map', body)


def build_change_map(compare, checks, pr=None, *, risk=None, required=REQUIRED_CHECKS):
    return render_change_map(summarize(compare, checks, pr, risk=risk, required=required))
