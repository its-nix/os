"""Idempotent upserts into the ledger and derivation of outcome links."""
from __future__ import annotations

from automation.ledger import common

PR_FIELDS = ('repo', 'number', 'title', 'author', 'builder', 'state', 'draft', 'base_ref', 'head_sha',
             'merge_commit_sha', 'created_at', 'merged_at', 'closed_at', 'updated_at', 'card_id',
             'reverts_pr', 'follow_up_to')
CI_FIELDS = ('check_run_id', 'repo', 'pr_number', 'head_sha', 'name', 'app', 'status', 'conclusion', 'title',
             'started_at', 'completed_at')
REVIEW_FIELDS = ('check_run_id', 'repo', 'pr_number', 'head_sha', 'reviewer', 'verdict', 'conclusion', 'title',
                 'completed_at')
DEPLOY_FIELDS = ('deploy_id', 'repo', 'sha', 'environment', 'state', 'created_at', 'completed_at')
SESSION_FIELDS = ('session_id', 'source', 'provider', 'model', 'started_at', 'ended_at', 'runs', 'input_tokens',
                  'output_tokens', 'cached_input_tokens', 'cost_usd', 'parent_session_id', 'card_id')
CARD_FIELDS = ('board', 'card_id', 'status', 'assignee', 'created_at', 'started_at', 'completed_at')
OUTCOME_KINDS = ('revert', 'incident', 'follow_up_fix')


def _upsert(conn, table, fields, row, keys, extra=None):
    values = dict({f: row.get(f) for f in fields}, **(extra or {}))
    columns = list(values)
    updates = ', '.join(f'{c} = excluded.{c}' for c in columns if c not in keys)
    conn.execute(f'INSERT INTO {table} ({", ".join(columns)}) VALUES ({", ".join("?" for _ in columns)}) '
                 f'ON CONFLICT ({", ".join(keys)}) DO UPDATE SET {updates}', [values[c] for c in columns])


def get_state(conn, key):
    row = conn.execute('SELECT value FROM sync_state WHERE key = ?', (key,)).fetchone()
    return row[0] if row else None


def set_state(conn, key, value):
    conn.execute('INSERT INTO sync_state (key, value) VALUES (?, ?) '
                 'ON CONFLICT (key) DO UPDATE SET value = excluded.value', (key, value))


def upsert_pr(conn, row, now):
    _upsert(conn, 'prs', PR_FIELDS, row, ('repo', 'number'), {'synced_at': common.iso(now)})


def add_head(conn, repo, number, sha, now):
    conn.execute('INSERT OR IGNORE INTO pr_heads (repo, number, sha, first_seen) VALUES (?, ?, ?, ?)',
                 (repo, number, sha, common.iso(now)))


def known_heads(conn, repo, number):
    return [r[0] for r in conn.execute('SELECT sha FROM pr_heads WHERE repo = ? AND number = ? ORDER BY first_seen',
                                       (repo, number))]


def open_prs(conn, repo):
    return [r[0] for r in conn.execute("SELECT number FROM prs WHERE repo = ? AND state = 'open' ORDER BY number",
                                       (repo,))]


def upsert_ci_run(conn, row):
    _upsert(conn, 'ci_runs', CI_FIELDS, row, ('check_run_id',))


def upsert_review(conn, row):
    _upsert(conn, 'review_rounds', REVIEW_FIELDS, row, ('check_run_id',))


def deploy_is_final(conn, deploy_id):
    row = conn.execute('SELECT state FROM deploys WHERE deploy_id = ?', (deploy_id,)).fetchone()
    return bool(row) and row[0] in ('success', 'failure', 'error', 'inactive')


def upsert_deploy(conn, row):
    _upsert(conn, 'deploys', DEPLOY_FIELDS, row, ('deploy_id',))


def upsert_session(conn, row, prs, now):
    _upsert(conn, 'sessions', SESSION_FIELDS, row, ('session_id',), {'synced_at': common.iso(now)})
    conn.execute('DELETE FROM session_prs WHERE session_id = ?', (row['session_id'],))
    conn.executemany('INSERT OR IGNORE INTO session_prs (session_id, repo, number) VALUES (?, ?, ?)',
                     [(row['session_id'], repo, number) for repo, number in prs])


def upsert_card(conn, row, now):
    _upsert(conn, 'cards', CARD_FIELDS, row, ('board', 'card_id'), {'synced_at': common.iso(now)})


def add_outcome(conn, kind, repo, pr_number, source, source_ref, occurred_at=None, note=None):
    if kind not in OUTCOME_KINDS:
        raise ValueError(f'outcome kind must be one of {", ".join(OUTCOME_KINDS)}')
    if not common.repo_name(repo) or common.positive_int(pr_number) is None:
        raise ValueError('outcome needs a repository and PR number')
    cursor = conn.execute(
        'INSERT OR IGNORE INTO outcomes (kind, repo, pr_number, source, source_ref, occurred_at, note) '
        'VALUES (?, ?, ?, ?, ?, ?, ?)', (kind, repo, pr_number, source, source_ref, common.iso(occurred_at),
                                         (note or '')[:200] or None))
    return cursor.rowcount


def record_revert_commit(conn, repo, revert_sha, reverted_sha, when):
    """A `This reverts commit X` commit on main: link X to the PR whose squash merge produced it."""
    target = conn.execute('SELECT number FROM prs WHERE repo = ? AND merge_commit_sha = ?',
                          (repo, reverted_sha)).fetchone()
    if not target or not isinstance(revert_sha, str):
        return 0
    if conn.execute('SELECT 1 FROM prs WHERE repo = ? AND merge_commit_sha = ? AND reverts_pr IS NOT NULL',
                    (repo, revert_sha)).fetchone():
        return 0  # the squash commit of a revert PR, already recorded as github-revert-pr
    return add_outcome(conn, 'revert', repo, target[0], 'github-revert-commit', revert_sha, when)


def derive_outcomes(conn, repo):
    """Revert and follow-up links from PR metadata, plus deploy -> PR by merge commit. Idempotent."""
    rows = conn.execute('SELECT number, title, reverts_pr, follow_up_to, created_at, merged_at, merge_commit_sha FROM prs '
                        'WHERE repo = ?', (repo,)).fetchall()
    merged_titles = {}
    for row in conn.execute('SELECT number, title FROM prs WHERE repo = ? AND merged_at IS NOT NULL', (repo,)):
        merged_titles.setdefault(row['title'], row['number'])
    for row in rows:
        target = row['reverts_pr']
        if target is None and common.is_revert_title(row['title']):
            inner = common.REVERT_TITLE.match(row['title'].strip())
            target = merged_titles.get(inner.group(1)) if inner else None
            if target and target != row['number']:  # remembered, so its squash commit is recognized
                conn.execute('UPDATE prs SET reverts_pr = ? WHERE repo = ? AND number = ?', (target, repo, row['number']))
        if target and row['merged_at'] and target != row['number']:
            add_outcome(conn, 'revert', repo, target, 'github-revert-pr', f'#{row["number"]}', row['merged_at'])
            # A squash commit read before its revert PR was known is the same revert, not a second one.
            conn.execute("DELETE FROM outcomes WHERE kind = 'revert' AND repo = ? AND source = 'github-revert-commit' "
                         "AND source_ref = ?", (repo, row['merge_commit_sha'] or ''))
        if row['follow_up_to'] and row['follow_up_to'] != row['number']:
            add_outcome(conn, 'follow_up_fix', repo, row['follow_up_to'], 'github-follow-up',
                        f'#{row["number"]}', row['created_at'])
    conn.execute('UPDATE deploys SET pr_number = (SELECT number FROM prs WHERE prs.repo = deploys.repo '
                 'AND prs.merge_commit_sha = deploys.sha) WHERE repo = ?', (repo,))
