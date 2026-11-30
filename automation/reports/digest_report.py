"""Render the daily founder digest as a self-contained HTML page.

Input contract `nix.show-me.digest/v1` (JSON object; every field except `schema` is optional and
unknown or malformed values render as "unavailable" rather than failing):

    schema        "nix.show-me.digest/v1"
    generated_at  ISO 8601 timestamp of the digest
    window_start  ISO 8601 start of the 24 h activity window
    previous_at   ISO 8601 time of the previous snapshot, or null
    ventures[]    id, lifecycle,
                  metrics[] {key, label, group: "outcomes"|"operations", value, previous, history[]}
                  crm {status: "ok"|"disabled"|"unavailable", stages{NAME: n},
                       timings[] {stage, median_minutes, samples}}
    decisions[]   venture, age_hours, revenue_blocking, step, task
    health        incidents, previous, flags[], notes[] (informational lines, e.g. code drift), revision
    factory       optional "how is the factory doing" block (the ledger report maps onto it):
                  title, window, series[] {label, values[], unit}, bars[] {label, value, unit}

skills/company-ops/scripts/digest.py emits everything except `factory`; the session/outcome
ledger report is adapted into `factory` by whoever calls the renderer (see automation/reports/README.md).
"""

from .common import chip, clip, esc, fmt, hbar, is_num, page, pair_bar, signed, sparkline, when, worst

SCHEMA = 'nix.show-me.digest/v1'
# Metrics where any positive value deserves a look.
WATCH = {'blocked': 'warn', 'stalled': 'warn', 'incidents': 'bad', 'declined': 'warn'}
OLDEST_HOURS_WARN = 24


def _obj(value):
    return value if isinstance(value, dict) else {}


def _list(value):
    return value if isinstance(value, list) else []


def _num(value):
    return value if is_num(value) else None


def _count(value):
    """A non-negative count, else None (shown as unavailable, never as a healthy zero)."""
    return value if is_num(value) and value >= 0 else None


def metric_state(metric):
    """ok/warn/bad/unknown for one metric; unavailable values are 'unknown', never 'ok'."""
    key, value = metric.get('key'), _num(metric.get('value'))
    key = key if isinstance(key, str) else None  # an unhashable key must not reach the dict lookup
    if value is None:
        return 'unknown'
    if key in WATCH and value > 0:
        return WATCH[key]
    if key == 'oldest_hours' and value > OLDEST_HOURS_WARN:
        return 'warn'
    return 'ok'


def _delta(value, previous):
    if value is None or previous is None:
        return '<span class="td">no comparison</span>'
    diff = round(value - previous, 2)
    arrow = '▲' if diff > 0 else '▼' if diff < 0 else '•'
    note = 'no change' if diff == 0 else signed(diff)
    return f'<span class="td"><span aria-hidden="true">{arrow}</span> {esc(note)} vs {esc(fmt(previous))}</span>'


def _tile(metric):
    label = clip(metric.get('label') or metric.get('key') or 'Metric', 60)
    value, previous = _num(metric.get('value')), _num(metric.get('previous'))
    state = metric_state(metric)
    flag = f' {state}' if state in ('warn', 'bad') else ''
    shown = (f'<div class="tv">{esc(fmt(value))}</div>' if value is not None
             else '<div class="tv na">unavailable</div>')
    history = _list(metric.get('history'))
    if len([point for point in history if is_num(point)]) >= 3:
        viz = sparkline(history, label)
    elif value is not None and previous is not None:
        viz = pair_bar(value, previous, label)
    else:
        viz = ''
    status = chip(state) if state in ('warn', 'bad') else ''
    return (f'<div class="tile{flag}"><div class="tl">{esc(label)}</div>{shown}'
            f'{_delta(value, previous)}{viz}{status}</div>')


def _grid(metrics):
    return '<div class="grid">' + ''.join(_tile(metric) for metric in metrics) + '</div>' if metrics else ''


def _crm(crm):
    crm = _obj(crm)
    status = crm.get('status')
    if status == 'disabled':
        return f'<p class="small">{chip("pending", "CRM disabled")}</p>'
    if status != 'ok':
        return f'<p class="small">{chip("warn", "CRM unavailable")}</p>'
    stages = _obj(crm.get('stages'))
    names = [name for name in stages if is_num(stages[name])]
    top = max((stages[name] for name in names), default=0)
    rows = ''.join(f'<div class="kv"><span class="k">{esc(clip(name, 24))}</span>'
                   f'<span class="viz">{hbar(stages[name], top, f"{name}: {fmt(stages[name])}")}</span>'
                   f'<span class="v">{esc(fmt(stages[name]))}</span></div>' for name in names)
    timings = []
    for row in _list(crm.get('timings')):
        row = _obj(row)
        timings.append(f'{esc(clip(row.get("stage"), 24))} {esc(fmt(row.get("median_minutes")))} min '
                       f'({esc(fmt(row.get("samples")))})')
    return (f'<h3>CRM {chip("ok", "connected")}</h3>{rows}'
            f'<p class="small muted">Qualification timings · {", ".join(timings) or "unavailable"}</p>')


def _venture(venture):
    venture = _obj(venture)
    metrics = [_obj(metric) for metric in _list(venture.get('metrics'))]
    outcomes = [metric for metric in metrics if metric.get('group') != 'operations']
    operations = [metric for metric in metrics if metric.get('group') == 'operations']
    state = worst([metric_state(metric) for metric in metrics] or ['unknown'])
    if _obj(venture.get('crm')).get('status') not in ('ok', 'disabled'):
        state = worst([state, 'warn'])
    lifecycle = clip(venture.get('lifecycle') or 'unavailable', 24)
    return (f'<section class="card"><div class="row between"><h2>{esc(clip(venture.get("id") or "venture", 64))}'
            f' <span class="muted small">· {esc(lifecycle)}</span></h2>{chip(state)}</div>'
            f'<h3>Outcomes</h3>{_grid(outcomes)}<h3 style="margin-top:12px">Operations</h3>{_grid(operations)}'
            f'<div style="margin-top:12px">{_crm(venture.get("crm"))}</div></section>')


def _attention(report):
    """Everything a human should look at first: (state, text) pairs, worst first."""
    items = []
    for decision in _list(report.get('decisions')):
        decision = _obj(decision)
        age = _num(decision.get('age_hours'))
        age_text = f'{fmt(age)} h' if age is not None else 'age unavailable'
        revenue = decision.get('revenue_blocking') is True
        text = f'{clip(decision.get("venture"), 48)} · {age_text} · {clip(decision.get("step"), 60)}'
        items.append(('bad' if revenue else 'warn', text, 'Revenue blocker' if revenue else 'Decision'))
    health = _obj(report.get('health'))
    incidents = _count(health.get('incidents'))
    if incidents and incidents > 0:
        items.append(('bad', f'Company health incidents = {fmt(incidents)}', 'Health'))
    for flag in _list(health.get('flags')):
        items.append(('bad', clip(flag, 120), 'Health'))
    for venture in map(_obj, _list(report.get('ventures'))):
        for metric in map(_obj, _list(venture.get('metrics'))):
            state = metric_state(metric)
            if state in ('warn', 'bad'):
                items.append((state, f'{clip(venture.get("id"), 48)} · {clip(metric.get("label"), 40)} = '
                              f'{fmt(metric.get("value"))}', 'Metric'))
    return sorted(items, key=lambda item: (item[0] != 'bad',))


def _decisions(report):
    rows = []
    decisions = [_obj(row) for row in _list(report.get('decisions'))]
    top = max((_num(row.get('age_hours')) or 0 for row in decisions), default=0)
    for row in decisions:
        age = _num(row.get('age_hours'))
        tags = chip('bad', 'Revenue blocker') if row.get('revenue_blocking') is True else ''
        task = f' · task <code>{esc(clip(row.get("task"), 64))}</code>' if row.get('task') else ''
        rows.append(f'<li><div class="row between"><span>{esc(clip(row.get("venture"), 48))} · '
                    f'{esc(clip(row.get("step"), 60))}{task}</span>{tags}</div>'
                    f'{hbar(age, top, f"Pending for {fmt(age)} h")}'
                    f'<span class="small muted">{esc(fmt(age))} h pending</span></li>')
    if not rows:
        return ''
    return f'<section class="card"><h2>Pending decisions</h2><ul class="plain">{"".join(rows)}</ul></section>'


def _health(report):
    health = _obj(report.get('health'))
    incidents = _count(health.get('incidents'))
    flagged = bool(_list(health.get('flags'))) or bool(incidents)
    state = 'bad' if flagged else 'ok' if incidents == 0 else 'unknown'
    tile = _tile({'key': 'incidents', 'label': 'Health incidents', 'value': incidents,
                  'previous': health.get('previous')})
    flags = ''.join(f'<li>{chip("bad", "Flag")} {esc(clip(flag, 160))}</li>' for flag in _list(health.get('flags')))
    notes = ''.join(f'<li class="small muted">{esc(clip(note, 240))}</li>' for note in _list(health.get('notes')))
    revision = clip(health.get('revision'), 40) or 'unavailable'
    return (f'<section class="card"><div class="row between"><h2>Company health</h2>{chip(state)}</div>'
            f'<div class="grid">{tile}</div>' + (f'<ul class="plain">{flags}{notes}</ul>' if flags or notes else '') +
            f'<p class="small muted">Last verified deployed revision · <code>{esc(revision)}</code></p></section>')


def _factory(report):
    factory = _obj(report.get('factory'))
    if not factory:
        return ''
    rows = []
    for series in map(_obj, _list(factory.get('series'))):
        values = [value for value in _list(series.get('values')) if is_num(value)]
        unit = clip(series.get('unit'), 12)
        latest = f'{fmt(values[-1])} {unit}'.strip() if values else 'unavailable'
        spark = sparkline(values, clip(series.get('label'), 60)) or '<span class="small muted">too few points</span>'
        rows.append(f'<div class="kv"><span class="k">{esc(clip(series.get("label"), 60))}</span>'
                    f'<span class="viz">{spark}</span><span class="v">{esc(latest)}</span></div>')
    bars = [_obj(bar) for bar in _list(factory.get('bars'))]
    top = max((_num(bar.get('value')) or 0 for bar in bars), default=0)
    for bar in bars:
        value = _num(bar.get('value'))
        label = clip(bar.get('label'), 60)
        rows.append(f'<div class="kv"><span class="k">{esc(label)}</span>'
                    f'<span class="viz">{hbar(value, top, f"{label}: {fmt(value)}")}</span>'
                    f'<span class="v">{esc(fmt(value))} {esc(clip(bar.get("unit"), 12))}</span></div>')
    window = f' <span class="muted small">· {esc(clip(factory.get("window"), 16))}</span>' if factory.get('window') else ''
    return (f'<section class="card"><h2>{esc(clip(factory.get("title") or "Factory activity", 60))}{window}</h2>'
            f'{"".join(rows) or "<p class=muted>No ledger data.</p>"}</section>')


def render_digest(report):
    """Pure function: digest report dict -> complete HTML document string."""
    report = _obj(report)
    if report.get('schema') != SCHEMA:
        raise ValueError(f'expected schema {SCHEMA}')
    attention = _attention(report)
    state = worst([item[0] for item in attention])
    if attention:
        rows = ''.join(f'<li><div class="row between"><span>{esc(text)}</span>{chip(item_state, label)}</div></li>'
                       for item_state, text, label in attention)
        summary = (f'<section class="card"><div class="row between"><h2>Needs attention · {len(attention)}</h2>'
                   f'{chip(state)}</div><ul class="plain">{rows}</ul></section>')
    else:
        # "All clear" needs a verified company health reading; otherwise say the data is missing.
        verified = _count(_obj(report.get('health')).get('incidents')) is not None
        verdict = chip('ok', 'All clear') if verified else chip('unknown', 'Not enough data to say')
        summary = f'<section class="card"><div class="row between"><h2>Needs attention</h2>{verdict}</div></section>'
    ventures = [_venture(venture) for venture in _list(report.get('ventures'))]
    previous = (f' · previous snapshot {esc(when(report.get("previous_at")))}' if report.get('previous_at') else '')
    subtitle = (f'{esc(when(report.get("generated_at")))} · window since {esc(when(report.get("window_start")))}'
                f'{previous}') if report.get('generated_at') else ''
    body = summary + ''.join(ventures or ['<section class="card"><p class="muted">No venture manifests found.</p></section>'])
    body += _decisions(report) + _health(report) + _factory(report)
    return page('Founder scorecard', body, subtitle=subtitle)
