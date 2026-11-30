"""Ledger SQLite schema with ordered, append-only migrations tracked in PRAGMA user_version."""
from __future__ import annotations

import os
from pathlib import Path
import sqlite3

REPO_ROOT = Path(__file__).resolve().parents[2]

# Append new migrations; never edit a released one. Index i upgrades user_version i -> i+1.
MIGRATIONS = (
    """
    CREATE TABLE cards (
      board TEXT NOT NULL, card_id TEXT NOT NULL, status TEXT, assignee TEXT,
      created_at TEXT, started_at TEXT, completed_at TEXT, synced_at TEXT NOT NULL,
      PRIMARY KEY (board, card_id));
    CREATE TABLE sessions (
      session_id TEXT PRIMARY KEY, source TEXT NOT NULL, provider TEXT, model TEXT,
      started_at TEXT, ended_at TEXT, runs INTEGER,
      input_tokens INTEGER, output_tokens INTEGER, cached_input_tokens INTEGER, cost_usd REAL,
      parent_session_id TEXT, card_id TEXT, synced_at TEXT NOT NULL);
    CREATE TABLE session_prs (
      session_id TEXT NOT NULL REFERENCES sessions(session_id) ON DELETE CASCADE,
      repo TEXT NOT NULL, number INTEGER NOT NULL, PRIMARY KEY (session_id, repo, number));
    CREATE TABLE prs (
      repo TEXT NOT NULL, number INTEGER NOT NULL, title TEXT, author TEXT, builder TEXT,
      state TEXT, draft INTEGER, base_ref TEXT, head_sha TEXT, merge_commit_sha TEXT,
      created_at TEXT, merged_at TEXT, closed_at TEXT, updated_at TEXT, card_id TEXT,
      reverts_pr INTEGER, follow_up_to INTEGER, synced_at TEXT NOT NULL,
      PRIMARY KEY (repo, number));
    CREATE INDEX prs_merge_commit ON prs(merge_commit_sha);
    CREATE TABLE pr_heads (
      repo TEXT NOT NULL, number INTEGER NOT NULL, sha TEXT NOT NULL, first_seen TEXT,
      PRIMARY KEY (repo, number, sha));
    CREATE TABLE ci_runs (
      check_run_id INTEGER PRIMARY KEY, repo TEXT NOT NULL, pr_number INTEGER, head_sha TEXT NOT NULL,
      name TEXT NOT NULL, app TEXT, status TEXT, conclusion TEXT, title TEXT,
      started_at TEXT, completed_at TEXT);
    CREATE INDEX ci_runs_head ON ci_runs(repo, head_sha);
    CREATE TABLE review_rounds (
      check_run_id INTEGER PRIMARY KEY, repo TEXT NOT NULL, pr_number INTEGER, head_sha TEXT NOT NULL,
      reviewer TEXT, verdict TEXT NOT NULL, conclusion TEXT, title TEXT NOT NULL, completed_at TEXT);
    CREATE INDEX review_rounds_pr ON review_rounds(repo, pr_number);
    CREATE TABLE deploys (
      deploy_id INTEGER PRIMARY KEY, repo TEXT NOT NULL, sha TEXT NOT NULL, environment TEXT,
      state TEXT, created_at TEXT, completed_at TEXT, pr_number INTEGER);
    CREATE TABLE outcomes (
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      kind TEXT NOT NULL CHECK (kind IN ('revert', 'incident', 'follow_up_fix')),
      repo TEXT NOT NULL, pr_number INTEGER NOT NULL, source TEXT NOT NULL, source_ref TEXT NOT NULL,
      occurred_at TEXT, note TEXT,
      UNIQUE (kind, repo, pr_number, source, source_ref));
    CREATE TABLE sync_state (key TEXT PRIMARY KEY, value TEXT NOT NULL);
    """,
)


def resolve_db_path(explicit=None):
    """DB path from --db or NIX_LEDGER_DB. Refuses paths inside the repository checkout."""
    raw = explicit or os.environ.get('NIX_LEDGER_DB')
    if not raw:
        raise ValueError('set NIX_LEDGER_DB (a host state path, e.g. /var/lib/nix-ledger/ledger.sqlite3) or pass --db')
    path = Path(raw).expanduser().resolve()
    if path == REPO_ROOT or REPO_ROOT in path.parents:
        raise ValueError('the ledger database must live outside the repository checkout')
    return path


def connect(path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    conn = sqlite3.connect(str(path), timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute('PRAGMA foreign_keys = ON')
    migrate(conn)
    return conn


def migrate(conn):
    version = conn.execute('PRAGMA user_version').fetchone()[0]
    if version > len(MIGRATIONS):
        raise RuntimeError(f'ledger schema v{version} is newer than this code (v{len(MIGRATIONS)})')
    for index in range(version, len(MIGRATIONS)):
        try:  # one transaction per migration, including its version bump
            conn.executescript(f'BEGIN; {MIGRATIONS[index]}; PRAGMA user_version = {index + 1}; COMMIT;')
        except sqlite3.Error:
            if conn.in_transaction:
                conn.rollback()
            raise
    return len(MIGRATIONS)
