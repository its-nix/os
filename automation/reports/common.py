"""Shared HTML, SVG and escaping helpers for the Show Me reports.

Everything here is a pure function of its inputs: no clock, no network, no randomness,
so the output is stable enough for snapshot tests. Every piece of text that reaches the
page goes through `esc()`; URLs only become links when they are plain https GitHub URLs.
"""

from datetime import datetime, UTC
from fractions import Fraction
from html import escape
import os
from pathlib import Path
import re
import stat
import sys
import tempfile

# C0/C1 controls (except tab/newline) and bidi overrides/isolates that can spoof visible text.
_INVISIBLE = re.compile(r'[\x00-\x08\x0b-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069\u200b-\u200f\ud800-\udfff]')

MARKER = 'nix-show-me-report'  # marks a Show Me page, so a writer can recognise its own earlier output
_GITHUB_URL = re.compile(r'https://github\.com/[A-Za-z0-9_./#?=&%:-]{1,300}')

# state -> (glyph, label); glyphs and labels travel with the colour, never colour alone
STATES = {'ok': ('✓', 'OK'), 'warn': ('!', 'Attention'), 'bad': ('✕', 'Action needed'),
          'unknown': ('?', 'Unknown'), 'pending': ('…', 'Pending')}
RANK = {'bad': 3, 'warn': 2, 'pending': 1, 'unknown': 1, 'ok': 0}

CSS = """
:root{color-scheme:light dark;--bg:#f9f9f9;--surface:#fff;--ink:#191919;--ink2:#666;--line:#e7e7e7;
--s1:#257de0;--add:#008a17;--del:#ec4647;--ok:#0aac23;--warn:#fbb315;--bad:#dc3c3d;--unknown:#8a8a8a;--pending:#8a8a8a}
@media (prefers-color-scheme:dark){:root{--bg:#0b0b0b;--surface:#191919;--ink:#efefef;--ink2:#9c9c9c;
--line:#303030;--s1:#338ced;--add:#0aac23;--del:#eb6263;--unknown:#9c9c9c;--pending:#9c9c9c}}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--ink);font:15px/1.45 system-ui,-apple-system,"Segoe UI",sans-serif}
main{max-width:960px;margin:0 auto;padding:16px}
h1{font-size:1.35rem;margin:0 0 4px}h2{font-size:1.1rem;margin:0 0 10px}h3{font-size:1rem;margin:0}
p{margin:4px 0}.muted{color:var(--ink2)}.small{font-size:.85rem}
header.top{margin-bottom:12px}
.card{background:var(--surface);border:1px solid var(--line);border-radius:10px;padding:14px;margin:0 0 14px}
.row{display:flex;flex-wrap:wrap;gap:8px;align-items:center}.between{justify-content:space-between}
.chip{display:inline-flex;gap:5px;align-items:center;border:1px solid var(--line);border-left:4px solid var(--unknown);
border-radius:6px;padding:1px 10px 1px 6px;font-size:.8rem;white-space:nowrap}
.chip i{font-style:normal;font-weight:700}
.chip.ok{border-left-color:var(--ok)}.chip.warn{border-left-color:var(--warn)}
.chip.bad{border-left-color:var(--bad)}.chip.pending{border-left-color:var(--pending)}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(150px,1fr));gap:10px}
.tile{border:1px solid var(--line);border-radius:8px;padding:8px 10px;min-width:0}
.tile.warn{border-left:4px solid var(--warn)}.tile.bad{border-left:4px solid var(--bad)}
.tl{font-size:.8rem;color:var(--ink2);overflow-wrap:anywhere}.tv{font-size:1.5rem;font-weight:650}
.tv.na{font-size:1rem;font-weight:400;color:var(--ink2)}.td{font-size:.8rem;color:var(--ink2)}
ul.plain{list-style:none;margin:0;padding:0}ul.plain li{padding:6px 0;border-top:1px solid var(--line)}
ul.plain li:first-child{border-top:0}
.kv{display:grid;grid-template-columns:minmax(90px,1fr) minmax(60px,2fr) auto;gap:8px;align-items:center;padding:3px 0}
.kv .k{overflow-wrap:anywhere;font-size:.9rem}.kv .v{font-size:.85rem;white-space:nowrap;text-align:right}
svg{display:block;max-width:100%}svg.bar{width:100%;height:10px}svg.spark{width:120px;height:28px}
svg .track{fill:var(--line)}svg .fill{fill:var(--s1)}svg .add{fill:var(--add)}svg .del{fill:var(--del)}
svg .fill2{fill:var(--ink2);opacity:.55}
svg .line{fill:none;stroke:var(--s1);stroke-width:2;stroke-linecap:round;stroke-linejoin:round}
svg .dot{fill:var(--s1);stroke:var(--surface);stroke-width:2}
.pos{color:var(--add)}.neg{color:var(--del)}.add{color:var(--add)}.del{color:var(--del)}
code{font:.85em ui-monospace,SFMono-Regular,Menlo,monospace;overflow-wrap:anywhere}
details{border-top:1px solid var(--line);padding:6px 0}summary{cursor:pointer}summary svg{margin-top:4px}
.files .kv{grid-template-columns:minmax(0,3fr) minmax(40px,1fr) auto}
a{color:var(--s1)}
footer{margin:18px 0 8px;font-size:.8rem;color:var(--ink2)}
@media (max-width:480px){main{padding:12px}.kv{grid-template-columns:1fr auto}.kv .viz{grid-column:1/-1;order:3}
.files .kv{grid-template-columns:1fr auto}}
"""


def clean(value):
    """Strip invisible/spoofing characters from untrusted text."""
    return _INVISIBLE.sub('', value if isinstance(value, str) else '' if value is None else str(value))


def esc(value):
    """HTML-escape any value for text or attribute context."""
    return escape(clean(value), quote=True)


def clip(value, limit):
    text = clean(value)
    return text if len(text) <= limit else text[:limit - 1].rstrip() + '…'


def is_num(value):
    # Keep metric arithmetic representable, including differences between signed extrema.
    return type(value) in (int, float) and abs(value) <= sys.float_info.max / 2


def fmt(value):
    if not is_num(value):
        return 'unavailable'
    if isinstance(value, float):
        if value.is_integer():
            return str(int(value))
        return f'{value:.2f}'.rstrip('0').rstrip('.')
    return str(value)


def signed(value):
    text = fmt(value)
    return '+' + text if is_num(value) and value > 0 else text.replace('-', '−')


def when(value):
    """Render an ISO timestamp as `YYYY-MM-DD HH:MM UTC`; anything else is shown clipped."""
    text = clean(value)
    try:
        stamp = datetime.fromisoformat(text.replace('Z', '+00:00'))
        if stamp.tzinfo is not None:
            stamp = stamp.astimezone(UTC)
    except (ValueError, OverflowError):  # unparsable, or outside the range UTC conversion supports
        return clip(text, 40)
    return f'{stamp:%Y-%m-%d %H:%M} UTC'


def link(url, text):
    """An anchor only for plain https GitHub URLs; otherwise inert escaped text."""
    if isinstance(url, str) and _GITHUB_URL.fullmatch(url):
        return f'<a href="{esc(url)}" rel="noopener noreferrer">{esc(text)}</a>'
    return esc(text)


def worst(states):
    return max(states, key=lambda state: RANK.get(state, 1), default='ok')


def chip(state, label=None):
    state = state if state in STATES else 'unknown'
    glyph, name = STATES[state]
    return f'<span class="chip {state}"><i aria-hidden="true">{glyph}</i>{esc(label or name)}</span>'


def _n(value):
    return f'{value:.1f}'.rstrip('0').rstrip('.')


def hbar(value, maximum, label, *, cls='fill'):
    """One horizontal bar scaled against `maximum` (zero/unknown renders an empty track)."""
    share = 0.0
    if is_num(value) and is_num(maximum) and maximum > 0 and value > 0:
        share = max(1.5, min(100.0, value / maximum * 100))
    return (f'<svg class="bar" viewBox="0 0 100 8" preserveAspectRatio="none" role="img" '
            f'aria-label="{esc(label)}">'
            f'<rect class="track" width="100" height="8" rx="2"/>'
            + (f'<rect class="{cls}" width="{_n(share)}" height="8" rx="2"/>' if share else '') + '</svg>')


def pair_bar(value, previous, label):
    """Now (solid) over previous (muted), both scaled to the larger of the two."""
    top = max(value, previous)

    def rect(number, cls, y):
        width = _n(number / top * 100) if top > 0 and number > 0 else '0'
        return f'<rect class="{cls}" y="{y}" width="{width}" height="5" rx="2"/>' if width != '0' else ''
    return (f'<svg class="bar" viewBox="0 0 100 11" preserveAspectRatio="none" role="img" '
            f'aria-label="{esc(label)}: now {fmt(value)}, previous {fmt(previous)}">'
            f'<rect class="track" width="100" height="11" rx="2"/>{rect(value, "fill", 0)}{rect(previous, "fill2", 6)}</svg>')


def split_bar(adds, dels, maximum, label):
    """Additions (green) then deletions (red), both scaled against the largest change in the set."""
    scale = 100.0 / maximum if maximum > 0 else 0.0
    wa = adds * scale if adds else 0.0
    wd = dels * scale if dels else 0.0
    if adds and wa < 1.5:
        wa = 1.5
    if dels and wd < 1.5:
        wd = 1.5
    if wa + wd > 100:
        wa, wd = wa * 100 / (wa + wd), wd * 100 / (wa + wd)
    body = '<rect class="track" width="100" height="8" rx="2"/>'
    if wa:
        body += f'<rect class="add" width="{_n(wa)}" height="8" rx="2"/>'
    if wd:
        body += f'<rect class="del" x="{_n(wa)}" width="{_n(wd)}" height="8" rx="2"/>'
    return (f'<svg class="bar" viewBox="0 0 100 8" preserveAspectRatio="none" role="img" '
            f'aria-label="{esc(label)}">{body}</svg>')


def sparkline(values, label):
    """A 2px line with a ringed end marker; empty string when fewer than two usable points."""
    points = [value for value in values if is_num(value)] if isinstance(values, list) else []
    if len(points) < 2:
        return ''
    width, height, pad = 120, 28, 4
    # Preserve differences between adjacent integers when another sample is a float.
    low, high = Fraction(min(points)), Fraction(max(points))
    step = (width - 2 * pad) / (len(points) - 1)
    coords = []
    for index, value in enumerate(points):
        y = height / 2 if high == low else height - pad - float((Fraction(value) - low) / (high - low)) * (height - 2 * pad)
        coords.append((pad + index * step, y))
    text = f'{label}: {len(points)} points, from {fmt(points[0])} to {fmt(points[-1])}'
    path = ' '.join(f'{_n(x)},{_n(y)}' for x, y in coords)
    return (f'<svg class="spark" viewBox="0 0 {width} {height}" role="img" aria-label="{esc(text)}">'
            f'<polyline class="line" points="{path}"/>'
            f'<circle class="dot" cx="{_n(coords[-1][0])}" cy="{_n(coords[-1][1])}" r="3"/></svg>')


REPORT_HEADER = (
    '<!doctype html>\n<html lang="en">\n<head>\n<meta charset="utf-8">\n'
    '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
    '<meta name="color-scheme" content="light dark">\n'
    '<meta name="robots" content="noindex, nofollow">\n'
    f'<meta name="generator" content="{MARKER}">\n'
)


def page(title, body, *, subtitle=''):
    """A complete self-contained document: inline CSS only, no scripts, locked down by CSP."""
    return (
        REPORT_HEADER +
        '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; '
        'style-src \'unsafe-inline\'; img-src data:; base-uri \'none\'; form-action \'none\'">\n'
        f'<title>{esc(title)}</title>\n<style>{CSS}</style>\n</head>\n<body>\n<main>\n'
        f'<header class="top"><h1>{esc(title)}</h1>'
        + (f'<p class="muted small">{subtitle}</p>' if subtitle else '') + '</header>\n'
        f'{body}\n<footer>Static report. Contains no scripts and loads nothing external.</footer>\n'
        '</main>\n</body>\n</html>\n')


def read_json_file(path, limit=8_000_000):
    """Load a JSON input file; the error never echoes file contents."""
    import json
    with open(path, 'rb') as source:
        data = source.read(limit + 1)  # never allocate more than the limit plus one byte
    if len(data) > limit:
        raise ValueError(f'{path}: input exceeds {limit} bytes')
    try:
        return json.loads(data)
    except (ValueError, RecursionError):
        raise ValueError(f'{path}: not valid JSON') from None


def existing_report(path):
    """Return the identity of an existing report, or None for a new destination."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    except FileNotFoundError:
        return None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise ValueError('--html must be a regular file path')
        header = REPORT_HEADER.encode('ascii')
        if os.read(fd, len(header)) != header:
            raise ValueError('--html would overwrite a file that is not a Show Me report')
        return info
    finally:
        os.close(fd)


def write_atomic(path, text, *, expected=...):
    """Write a report atomically with private (0600) permissions; `-` means stdout.

    Reports carry founder decisions and revenue figures, so the file is never widened here: the
    publishing job reads it as the same user or chooses its own mode when it copies the file out.
    """
    if str(path) == '-':
        sys.stdout.write(text)
        return
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile('w', encoding='utf-8', dir=target.parent, prefix='.report-',
                                     delete=False) as temp:
        temporary = Path(temp.name)
        try:
            temp.write(text)
            temp.flush()
            if expected is None:
                # Atomic no-clobber even if another writer created the file during rendering.
                os.link(temporary, target)
            else:
                if expected is not ...:
                    current = existing_report(target)
                    if current is None or not os.path.samestat(current, expected):
                        raise ValueError('--html destination changed during report generation')
                os.replace(temporary, target)
        finally:
            temporary.unlink(missing_ok=True)
