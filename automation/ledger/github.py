"""GitHub adapter: pure parsers for PRs, check runs, review verdicts, reverts and deploys, plus a thin
read-only REST client. The client only issues GET requests."""
from __future__ import annotations

from datetime import timedelta
import json
import re
import urllib.error
import urllib.request

from automation.ledger import common, store

REVIEW_CHECK = 'independent-review'
VERDICT_TITLE = re.compile(r'^(APPROVE|REQUEST_CHANGES) by ([A-Za-z0-9_-]{1,40})$')
REPO_BINDING = re.compile(r':repo:([^:]+):ref:([^:]+):pr:(\d+)$')
PR_BINDING = re.compile(r':pr:(\d+)$')
REVERTS_BODY = re.compile(r'^\s*Reverts\s+(?:([\w.-]+/[\w.-]+))?#(\d+)\b', re.M)
SQUASH_SUFFIX = re.compile(r'\(#(\d+)\)\s*$')
REVERTS_COMMIT = re.compile(r'This reverts commit ([0-9a-f]{40})')
FOLLOW_UP = re.compile(r'^\s*fixes-pr:\s*(?:([\w.-]+/[\w.-]+))?#(\d+)\b', re.I | re.M)
CARD = re.compile(r'^\s*(?:card|kanban(?:[- ]card)?):\s*(?:[\w-]+/)?(t_[0-9a-f]{6,32})\b', re.I | re.M)
DEPLOY_ENVIRONMENT = 'vps'


def _lines(text):
    return text.splitlines() if isinstance(text, str) else []


def builder_of(body):
    """Provider(s) declared on `Builder:` lines of the PR body, joined with '+'; None when undeclared."""
    names = set()
    for line in _lines(body):
        if re.match(r'^\s*builder:', line, re.I):
            names.update(common.providers_in(line))
    return '+'.join(sorted(names)) or None


def _same_repo(found, repo):
    return found is None or found.lower() == repo.lower()


def revert_target(title, body, repo):
    """The PR number a revert PR or commit undoes, from GitHub's `Reverts o/r#N` body or a squash title."""
    for match in REVERTS_BODY.finditer(body or ''):
        if _same_repo(match.group(1), repo):
            return int(match.group(2))
    match = common.REVERT_TITLE.match((title or '').strip())
    if match:
        inner = SQUASH_SUFFIX.search(match.group(1))
        if inner:
            return int(inner.group(1))
    return None


def follow_up_target(body, repo):
    for match in FOLLOW_UP.finditer(body or ''):
        if _same_repo(match.group(1), repo):
            return int(match.group(2))
    return None


def card_of(body):
    match = CARD.search(body or '')
    return match.group(1) if match else None


def parse_pr(pr, repo):
    """A `prs` row from a REST pull request object. Title is kept for revert matching; the body is not stored."""
    number = common.positive_int(pr.get('number'))
    if number is None:
        raise ValueError('pull request without a number')
    body, title = pr.get('body') or '', pr.get('title') or ''
    target = revert_target(title, body, repo)
    head = (pr.get('head') or {}).get('sha')
    return {
        'repo': repo, 'number': number, 'title': title[:300],
        'author': ((pr.get('user') or {}).get('login') or None),
        'builder': builder_of(body), 'state': 'merged' if pr.get('merged_at') else pr.get('state'),
        'draft': int(bool(pr.get('draft'))), 'base_ref': (pr.get('base') or {}).get('ref'),
        'head_sha': head if isinstance(head, str) and common.SHA.fullmatch(head) else None,
        'merge_commit_sha': pr.get('merge_commit_sha') if pr.get('merged_at') else None,
        'created_at': common.iso(pr.get('created_at')), 'merged_at': common.iso(pr.get('merged_at')),
        'closed_at': common.iso(pr.get('closed_at')), 'updated_at': common.iso(pr.get('updated_at')),
        'card_id': card_of(body), 'reverts_pr': target if target != number else None,
        'follow_up_to': follow_up_target(body, repo),
    }


def check_run_pr(run, repo):
    """The PR a check run belongs to: the reviewer's external_id binding first, then GitHub's association."""
    external = run.get('external_id') or ''
    bound = REPO_BINDING.search(external)
    if bound:
        return int(bound.group(3)) if bound.group(1).lower() == repo.lower() else None
    bound = PR_BINDING.search(external)
    if bound:
        return int(bound.group(1))
    numbers = {p.get('number') for p in run.get('pull_requests') or [] if isinstance(p, dict)}
    numbers.discard(None)
    return numbers.pop() if len(numbers) == 1 else None


def parse_check_run(run, repo):
    """(ci_runs row, review_rounds row or None). Only `<VERDICT> by <provider>` titles are review rounds;
    retries (No reviewer available, Base/Head moved, Re-review requested, Not reviewable) are not."""
    run_id = common.positive_int(run.get('id'))
    head = run.get('head_sha')
    if run_id is None or not (isinstance(head, str) and common.SHA.fullmatch(head)):
        raise ValueError('check run without id or head sha')
    output = run.get('output') or {}
    title = output.get('title') if isinstance(output.get('title'), str) else None
    app = (run.get('app') or {}).get('slug') or None
    row = {
        'check_run_id': run_id, 'repo': repo, 'pr_number': check_run_pr(run, repo), 'head_sha': head,
        'name': str(run.get('name') or '')[:100], 'app': app, 'status': run.get('status'),
        'conclusion': run.get('conclusion'), 'title': title[:200] if title else None,
        'started_at': common.iso(run.get('started_at')), 'completed_at': common.iso(run.get('completed_at')),
    }
    review = None
    match = VERDICT_TITLE.match(title or '')
    if row['name'] == REVIEW_CHECK and row['status'] == 'completed' and match:
        review = {
            'check_run_id': run_id, 'repo': repo, 'pr_number': row['pr_number'], 'head_sha': head,
            'reviewer': common.provider(match.group(2)) or match.group(2).lower(), 'verdict': match.group(1),
            'conclusion': row['conclusion'], 'title': title, 'completed_at': row['completed_at'],
        }
    return row, review


def reverted_shas(message):
    return REVERTS_COMMIT.findall(message or '')


def parse_deployment(deployment, statuses, repo):
    """A `deploys` row; `statuses` is GitHub's newest-first list for that deployment."""
    deploy_id = common.positive_int(deployment.get('id'))
    sha = deployment.get('sha')
    if deploy_id is None or not (isinstance(sha, str) and common.SHA.fullmatch(sha)):
        raise ValueError('deployment without id or sha')
    latest = statuses[0] if statuses else {}
    state = latest.get('state') or 'pending'
    terminal = state in ('success', 'failure', 'error', 'inactive')
    return {'deploy_id': deploy_id, 'repo': repo, 'sha': sha, 'environment': deployment.get('environment'),
            'state': state, 'created_at': common.iso(deployment.get('created_at')),
            'completed_at': common.iso(latest.get('created_at')) if terminal else None}


class Client:
    """Minimal read-only GitHub REST client. The token is optional and never logged."""

    def __init__(self, token=None, api='https://api.github.com', timeout=30, max_requests=400):
        self.token, self.api, self.timeout = token, api.rstrip('/'), timeout
        self.remaining = max_requests

    def get(self, path, **params):
        if self.remaining <= 0:
            raise RateLimited('GitHub request budget for this run is exhausted')
        self.remaining -= 1
        query = '&'.join(f'{k}={urllib.request.quote(str(v))}' for k, v in params.items() if v is not None)
        request = urllib.request.Request(f'{self.api}{path}' + (f'?{query}' if query else ''), headers={
            'Accept': 'application/vnd.github+json', 'X-GitHub-Api-Version': '2022-11-28',
            'User-Agent': 'nix-ledger'})
        if self.token:
            request.add_header('Authorization', f'Bearer {self.token}')
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                return json.loads(response.read().decode('utf-8'))
        except urllib.error.HTTPError as exc:
            if exc.code in (403, 429):
                raise RateLimited(f'GitHub GET {path} was rate limited (HTTP {exc.code})') from None
            raise RuntimeError(f'GitHub GET {path} failed with HTTP {exc.code}') from None


class RateLimited(RuntimeError):
    """The run stops cleanly; work already committed is kept and the next run resumes."""


def _sync_pr(conn, client, repo, pr, now, counts, max_heads):
    """One PR with every head the ledger has seen for it, so verdicts on force-pushed-away heads stay
    counted once seen and late verdicts on open PRs are picked up on the next run."""
    row = parse_pr(pr, repo)
    store.upsert_pr(conn, row, now)
    heads = [row['head_sha']] if row['head_sha'] else []
    commits = client.get(f'/repos/{repo}/pulls/{row["number"]}/commits', per_page=100)
    heads += [c.get('sha') for c in commits[-max_heads:] if isinstance(c, dict)]
    heads += store.known_heads(conn, repo, row['number'])
    for sha in dict.fromkeys(h for h in heads if isinstance(h, str) and common.SHA.fullmatch(h)):
        runs = client.get(f'/repos/{repo}/commits/{sha}/check-runs', filter='all', per_page=100)
        seen = False
        for run in runs.get('check_runs') or []:
            ci, review = parse_check_run(run, repo)
            if ci['pr_number'] not in (None, row['number']):
                continue  # the same head can carry runs bound to another PR
            ci['pr_number'] = row['number']
            store.upsert_ci_run(conn, ci)
            counts['check_runs'] += 1
            seen = True
            if review:
                review['pr_number'] = row['number']
                store.upsert_review(conn, review)
                counts['review_rounds'] += 1
        if seen or sha == row['head_sha']:
            store.add_head(conn, repo, row['number'], sha, now)
    counts['prs'] += 1


def _issue_checkpoint(conn, key, start):
    saved = store.get_state(conn, key)
    if saved and saved.startswith('['):
        return tuple(json.loads(saved))
    # Older ledgers used separate timestamp and page keys. Replay the boundary
    # on page one, since the old offset cannot independently identify its query.
    return saved or start, 1


def _sync_prs(conn, client, repo, key, start, settled, now, counts, done, max_pages, max_heads):
    """Scan the repository issue feed (PRs included) in ascending update order."""
    cursor, page = _issue_checkpoint(conn, key, start)
    for _ in range(max_pages):
        page_cursor = cursor
        # REST since is exclusive. Include every PR in the boundary second, even across pages.
        since = common.iso(common.to_dt(page_cursor) - timedelta(seconds=1))
        items = client.get(f'/repos/{repo}/issues', state='all', since=since, sort='updated',
                           direction='asc', per_page=50, page=page)
        for item in items:
            stamp = common.iso(item['updated_at'])
            if stamp > settled:
                break
            if 'pull_request' in item and stamp >= cursor:
                _sync_changed_pr(conn, client, repo, item, now, counts, done, max_heads)
            if stamp > cursor:
                # A new lower bound always starts a new query at page one.
                cursor, page = stamp, 1
                store.set_state(conn, key, json.dumps([cursor, page]))
            conn.commit()
        if len(items) < 50 or stamp > settled:
            # A completed scan must not reuse an offset against a reordered issue feed.
            store.set_state(conn, key, json.dumps([cursor, 1]))
            conn.commit()
            return True
        if cursor == page_cursor:
            # Only pages belonging to the exact same query may share an offset.
            page += 1
            store.set_state(conn, key, json.dumps([cursor, page]))
            conn.commit()
    return False


def _sync_changed_pr(conn, client, repo, item, now, counts, done, max_heads):
    known = conn.execute('SELECT updated_at FROM prs WHERE repo = ? AND number = ?',
                         (repo, item['number'])).fetchone()
    if known and known[0] and known[0] >= common.iso(item['updated_at']):
        return
    _sync_pr(conn, client, repo, client.get(f'/repos/{repo}/pulls/{item["number"]}'), now, counts, max_heads)
    done.add(item['number'])


def _sync_revert_commits(conn, client, repo, key, start, settled, counts, max_pages):
    """Pin the scanned main tip, time range and next page across bounded runs."""
    since = store.get_state(conn, key) or start
    if since >= settled:
        return True
    checkpoint = json.loads(store.get_state(conn, key + ':scan') or 'null')
    if checkpoint is None:
        ref = client.get(f'/repos/{repo}/git/ref/heads/main')
        checkpoint = (ref['object']['sha'], settled, 1, since)
    tip, until, page, since = checkpoint
    for _ in range(max_pages):
        commits = client.get(f'/repos/{repo}/commits', sha=tip, since=since, until=until, per_page=100, page=page)
        for commit in commits:
            detail = commit.get('commit') or {}
            for sha in reverted_shas(detail.get('message') or ''):
                when = (detail.get('committer') or {}).get('date')
                counts['revert_commits'] += store.record_revert_commit(conn, repo, commit.get('sha'), sha, when)
        if len(commits) < 100:
            store.set_state(conn, key, until)
            store.set_state(conn, key + ':scan', 'null')
            conn.commit()
            return True
        page += 1
        store.set_state(conn, key + ':scan', json.dumps([tip, until, page, since]))
        conn.commit()
    return False


def _sync_deploys(conn, client, repo, counts):
    for deployment in client.get(f'/repos/{repo}/deployments', environment=DEPLOY_ENVIRONMENT, per_page=30):
        if store.deploy_is_final(conn, deployment.get('id')):
            continue
        statuses = client.get(f'/repos/{repo}/deployments/{deployment.get("id")}/statuses', per_page=1)
        store.upsert_deploy(conn, parse_deployment(deployment, statuses, repo))
        counts['deploys'] += 1
        conn.commit()


def _refresh_open_prs(conn, client, repo, now, counts, done, max_heads):
    key = f'github:{repo}:open_refresh_after'
    after = int(store.get_state(conn, key) or 0)
    for number in store.open_prs(conn, repo):
        if number <= after or number in done:
            continue
        _sync_pr(conn, client, repo, client.get(f'/repos/{repo}/pulls/{number}'), now, counts, max_heads)
        # Commit the cursor with the review data. An interrupted PR is retried in full.
        store.set_state(conn, key, str(number))
        conn.commit()
    store.set_state(conn, key, '0')
    conn.commit()


def sync(conn, client, repo, now, lookback_days=14, max_pages=10, max_heads=20):
    """Incrementally ingest one repository, resumable under rate limits.

    The repository issues feed lists PRs updated since the cursor, oldest first, so a
    backlog never hides older PRs. Each PR is committed on its own and the cursor advances with it
    (never past the last 10 minutes, to let GitHub updates settle), so a run stopped by a rate
    limit resumes where it left off. Open-PR refresh resumes after the last committed PR. `partial` marks an early stop.
    """
    if not common.repo_name(repo):
        raise ValueError('invalid repository name')
    start = common.iso(now - timedelta(days=lookback_days))
    settled = common.iso(now - timedelta(minutes=10))
    counts = {'prs': 0, 'check_runs': 0, 'review_rounds': 0, 'deploys': 0, 'revert_commits': 0}
    done, complete = set(), False
    try:
        complete = _sync_prs(conn, client, repo, f'github:{repo}:cursor', start, settled, now, counts, done,
                             max_pages, max_heads)
        store.derive_outcomes(conn, repo)  # revert PRs known before their squash commits are read
        if complete:
            complete = _sync_revert_commits(conn, client, repo, f'github:{repo}:commits_cursor', start, settled,
                                         counts, max_pages)
        _sync_deploys(conn, client, repo, counts)
        _refresh_open_prs(conn, client, repo, now, counts, done, max_heads)
    except RateLimited:
        conn.rollback()  # only the item in flight; everything finished is already committed
        complete = False
    store.derive_outcomes(conn, repo)
    conn.commit()
    counts['partial'] = not complete
    return counts
