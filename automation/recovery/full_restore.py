#!/usr/bin/env python3
"""Validate a full native OS snapshot and restore only into an empty destination."""

import argparse
from contextlib import closing
import fcntl
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import sqlite3
import stat
import sys
import tarfile
import tempfile
import time

INERT = {'postmaster.pid', '.backup.lock'}  # machine-local process markers must never revive on another host
HINDSIGHT_DATA = 'hindsight/.pg0/instances/hindsight/data'
# The Twenty CRM is stopped since 2026-12-19. Its database and Redis are captured as plain files. Older
# images hold its database as a base backup and only Redis's RDB dump, and still restore.
TWENTY_DATA = 'twenty/db'
REDIS_DATA = 'twenty/redis'
REDIS_DUMP = REDIS_DATA + '/dump.rdb'
REDIS_AOF = REDIS_DATA + '/appendonlydir'
SQLITE_HEADER = b'SQLite format 3\x00'
SQLITE_SIDECARS = ('-wal', '-shm', '-journal')
# SQLite's POSIX VFS locks these database bytes, including in WAL mode.
SQLITE_LOCK_START = 0x40000000
SQLITE_LOCK_LENGTH = 512


class Refusal(ValueError):
    pass


def digest(path):
    with open(path, 'rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def check_database(path):
    # SQLite accepts a zero-byte file and can snapshot it into a valid empty DB. Reject truncation first.
    with path.open('rb') as stream:
        header = stream.read(100)
    if len(header) < 100 or not header.startswith(SQLITE_HEADER):
        raise Refusal('Database integrity failed: empty or truncated header')
    try:
        with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)) as conn:
            if conn.execute('PRAGMA integrity_check').fetchall() != [('ok',)]:
                raise Refusal('Database integrity check failed')
    except sqlite3.DatabaseError:
        raise Refusal('Database integrity check failed') from None


def safe_name(name):
    path = PurePosixPath(name)
    if not name or path.is_absolute() or '\\' in name or any(p in ('', '.', '..') for p in name.split('/')):
        raise Refusal('Unsafe snapshot path')
    return path


def safe_link(name, target):
    path = safe_name(name)
    link = PurePosixPath(target)
    if '\\' in target or '..' in link.parts and link.is_absolute():
        raise Refusal('Unsafe snapshot link')
    if link.is_absolute():
        raise Refusal('External state link is outside the captured state')
    parts = list(path.parent.parts)
    for part in link.parts:
        if part == '..':
            if not parts:
                raise Refusal('Snapshot link escapes state')
            parts.pop()
        elif part != '.':
            parts.append(part)


# Rebuildable content kept out of recovery images: T3 repositories/worktrees come back from
# GitHub, and caches are regenerated. The directories themselves are preserved (empty).
REBUILDABLE = ('t3/work/', 't3/home/.t3/worktrees/', 't3/home/.t3/caches/', 't3/home/.cache/', 't3/home/.npm/',
               't3/home/.codex/tmp/', 't3/home/.codex/.tmp/',
               # Hindsight's separate Codex login home: the runtime's arg0 helper links point into the image.
               'hindsight/codex/tmp/', 'hindsight/codex/.tmp/')


# Never captured: the account-wide Todoist token, and the state of the retired reviewer App and of
# Hermes. Hermes state is deleted after 2026-12-19; its final copies are in the images of 2026-12-17
# and 2026-12-19, which restore with their own embedded code.
EXCLUDED = ('todoist/token', 'reviewer', 'hermes')


def durable_paths(root, skip=(), hot=False):
    """Keep durable state, excluding rebuildable content and EXCLUDED.

    Hot capture (services running) skips SQLite sidecars. A cold capture after a clean stop keeps
    every file, exactly as before.
    """
    found = []
    for directory, dirnames, filenames in os.walk(root, followlinks=False):
        base = Path(directory)
        keep = []
        for name in dirnames:
            rel = (base / name).relative_to(root).as_posix() + '/'
            if rel[:-1] in EXCLUDED or rel[:-1] in skip:
                continue
            found.append(base / name)
            if not rel.startswith(REBUILDABLE) and not (base / name).is_symlink():
                keep.append(name)
        dirnames[:] = keep
        for name in filenames:
            path = base / name
            rel = path.relative_to(root).as_posix()
            if rel not in skip and rel not in EXCLUDED and not (hot and sqlite_sidecar(path)):
                found.append(path)
    return sorted(p for p in found if not p.relative_to(root).as_posix().startswith(REBUILDABLE))


WAL_MAGIC = (b'\x37\x7f\x06\x82', b'\x37\x7f\x06\x83')
JOURNAL_MAGIC = b'\xd9\xd5\x05\xf9\x20\xa1\x63\xd7'


def _head(path, size):
    """First bytes of a regular, non-symlink file; None for anything else (never blocks on a FIFO)."""
    try:
        if not stat.S_ISREG(path.lstat().st_mode):
            return None
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return None
    with os.fdopen(fd, 'rb') as handle:
        return handle.read(size)


def sqlite_sidecar(path):
    """A -wal/-shm/-journal file that belongs to a SQLite database; other files keep their names."""
    for suffix in SQLITE_SIDECARS:
        if path.name.endswith(suffix) and len(path.name) > len(suffix):
            base = _head(path.with_name(path.name[:-len(suffix)]), len(SQLITE_HEADER))
            if base is None:
                return False
            if base == SQLITE_HEADER:
                return True
            if base == b'':  # an empty base is SQLite only if the sidecar itself proves it
                own = _head(path, 8) or b''
                return (suffix == '-wal' and own[:4] in WAL_MAGIC) or (suffix == '-journal' and own == JOURNAL_MAGIC)
            return False
    return False


def file_stats(root, hot=True):
    for path in durable_paths(root, hot=hot):
        try:
            yield path.lstat()
        except FileNotFoundError:
            continue  # a live runtime can remove scratch files or rotate logs


def sqlite_backup(path, original, target, check_space):
    """Read through SQLite's locking protocol, even for a closed WAL database."""
    wal, shm = (path.with_name(path.name + suffix) for suffix in SQLITE_SIDECARS[:2])
    deadline = time.monotonic() + 30

    def copy(uri):
        def progress(*_):
            if time.monotonic() > deadline:
                raise Refusal('SQLite online backup exceeded its time limit')

        with closing(sqlite3.connect(uri, uri=True, timeout=1)) as source:
            source.execute('BEGIN')
            page_count = source.execute('PRAGMA page_count').fetchone()[0]  # pin the read snapshot
            page_size = source.execute('PRAGMA page_size').fetchone()[0]
            check_space(2 * page_count * page_size)
            with closing(sqlite3.connect(target)) as output:
                source.backup(output, pages=256, progress=progress)
                if output.execute('PRAGMA journal_mode=DELETE').fetchone() != ('delete',):
                    raise Refusal('SQLite backup could not be made standalone')
        check_database(target)

    for attempt in range(3):
        try:
            # Prevent the last writer from taking the exclusive lock to unlink WAL
            # sidecars between our check and the read-only SQLite open.
            fcntl.lockf(original, fcntl.LOCK_SH | fcntl.LOCK_NB, SQLITE_LOCK_LENGTH - 2, SQLITE_LOCK_START + 2)
            uri = path.as_uri() + '?mode=ro'
            original.seek(18)
            if original.read(2) == b'\x02\x02' and not (wal.is_file() and shm.is_file()):
                # A checkpointed WAL DB may have neither sidecar. Only skip WAL
                # lookup under an exclusive SQLite lock, with both still absent.
                with os.fdopen(os.open(path, os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb') as locked:
                    if not os.path.samestat(os.fstat(original.fileno()), os.fstat(locked.fileno())):
                        raise Refusal('SQLite database was replaced during capture')
                    fcntl.lockf(locked, fcntl.LOCK_EX | fcntl.LOCK_NB, SQLITE_LOCK_LENGTH, SQLITE_LOCK_START)
                    if os.path.lexists(wal) or os.path.lexists(shm):
                        raise sqlite3.OperationalError('WAL sidecars changed during capture')
                    copy(uri + '&immutable=1')
            else:
                if wal.is_symlink() or shm.is_symlink():
                    raise Refusal('SQLite sidecars must be plain files')
                copy(uri)
            if not os.path.samestat(os.fstat(original.fileno()), path.lstat()):
                raise Refusal('SQLite database was replaced during capture')
            return
        except (sqlite3.DatabaseError, BlockingIOError, PermissionError, FileNotFoundError):
            target.unlink(missing_ok=True)
            if attempt < 2:
                time.sleep(0.25)
        finally:
            fcntl.lockf(original, fcntl.LOCK_UN, SQLITE_LOCK_LENGTH, SQLITE_LOCK_START)
    raise Refusal('SQLite read-only online backup failed after retries; private path suppressed')


class HashingReader:
    def __init__(self, stream):
        self.stream = stream
        self.sha = hashlib.sha256()

    def read(self, length):
        data = self.stream.read(length)
        self.sha.update(data)
        return data


def snapshot(root, archive, *, pg_copies=None, check_space=lambda extra: None):
    root = Path(root).resolve()
    hot = pg_copies is not None  # the cold creator passes no copies and captures stopped services as before
    pg_copies = pg_copies or {}
    if hot and HINDSIGHT_DATA not in pg_copies and os.path.lexists(root / HINDSIGHT_DATA):
        raise Refusal('Live PostgreSQL data requires a staged base backup')
    entries = [(path, path.relative_to(root).as_posix(), 'file')
               for path in durable_paths(root, skip=pg_copies, hot=hot)]
    for rel, copy in pg_copies.items():
        entries.append((copy, rel, 'pg-basebackup'))
        entries.extend((p, rel + '/' + p.relative_to(copy).as_posix(), 'pg-basebackup')
                       for p in durable_paths(copy))
    # Budget uncompressed bytes before the gzip write, and recheck during large scans.
    size = 0
    for path, _, _ in entries:
        try:
            info = path.lstat()
        except FileNotFoundError:
            continue
        size += (info.st_size if stat.S_ISREG(info.st_mode) else 0) + 1024
    check_space(size)
    inventory = {}
    with tempfile.TemporaryDirectory(prefix='sqlite-', dir=archive.parent) as scratch, \
            tarfile.open(archive, 'w:gz', format=tarfile.PAX_FORMAT, dereference=False) as tf:
        db_copy = Path(scratch) / 'backup.sqlite'
        for index, (path, rel, method) in enumerate(entries):
            if index % 1024 == 0:
                check_space(0)
            try:
                info = path.lstat()
                if path.name in INERT or stat.S_ISSOCK(info.st_mode):
                    continue
                safe_name(rel)
                member = tf.gettarinfo(str(path), arcname=rel)
                if member is None:
                    raise Refusal('Unsupported special file in durable state')
                if member.isfile() or member.islnk():
                    member.type, member.linkname = tarfile.REGTYPE, ''
                    source = os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb')
            except FileNotFoundError:
                if method != 'file':
                    raise
                continue
            member.uname = member.gname = ''
            if member.issym():
                safe_link(rel, member.linkname)
                record = {'type': 'link', 'target': member.linkname}
                tf.addfile(member)
            elif member.isdir():
                record = {'type': 'directory'}
                tf.addfile(member)
            elif member.isfile():
                with source:
                    info = os.fstat(source.fileno())
                    if not stat.S_ISREG(info.st_mode):
                        raise Refusal('Durable file changed type during capture')
                    member.mtime = info.st_mtime
                    member.mode, member.uid, member.gid = stat.S_IMODE(info.st_mode), info.st_uid, info.st_gid
                    if hot and method == 'file' and source.read(len(SQLITE_HEADER)) == SQLITE_HEADER:
                        sqlite_backup(path, source, db_copy, check_space)
                        with db_copy.open('rb') as staged:
                            member.size = os.fstat(staged.fileno()).st_size
                            record = archive_file(tf, member, staged)
                        db_copy.unlink()
                        method = 'sqlite-backup'
                    else:
                        member.size = info.st_size
                        source.seek(0)
                        record = archive_file(tf, member, source)
            else:
                raise Refusal('Unsupported special file in durable state')
            # fstat reflects the inode actually archived, even after an atomic replace.
            inventory[rel] = dict(record, capture_method=method,
                                  mode=member.mode & 0o777, uid=member.uid, gid=member.gid)
    require_state(inventory)
    require_redis_dump(inventory)
    return inventory


def archive_file(tf, member, stream):
    # Hash the bytes we archive, even when a writer changes the original file.
    reader = HashingReader(stream)
    tf.addfile(member, reader)
    return {'type': 'file', 'size': member.size, 'sha256': reader.sha.hexdigest()}


def require_state(inventory):
    # T3's home holds the running system's threads, settings and logins; the deploy creates it.
    if inventory.get('t3/home', {}).get('type') != 'directory':
        raise Refusal('Snapshot lacks required native state')
    # Archived Paperclip state (retired 2026-11-23) must stay complete wherever it exists.
    if inventory.get('paperclip/instances/default/db/PG_VERSION', {}).get('type') == 'file' and not any(
            name.startswith('paperclip/instances/default/secrets/') and row.get('size', 0) > 0
            for name, row in inventory.items()):
        raise Refusal('Snapshot lacks Paperclip encryption keys')
    # Optional CRM (Twenty): the enable flag, database and its credentials travel together. Any
    # partial set would restore a CRM that boots empty, stays disabled although it has data, or
    # cannot read its own secrets. To retire the CRM, move twenty/ out of the root with its flag.
    twenty = [inventory.get(name, {}) for name in
              ('twenty/ENABLED', 'twenty/db/PG_VERSION', 'twenty/db.env', 'twenty/server.env')]
    if any(twenty) and (any(row.get('type') != 'file' for row in twenty)
                        or any(row.get('size', 0) <= 0 for row in twenty[2:])):
        raise Refusal('Snapshot lacks Twenty enable flag, database or credentials')
    for name in inventory:
        for parent in PurePosixPath(name).parents:
            if str(parent) != '.' and inventory.get(str(parent), {}).get('type') != 'directory':
                raise Refusal('Snapshot has a missing or non-directory ancestor')


def require_redis_dump(inventory):
    """A CRM snapshot carries Redis as its append-only directory, or as an RDB dump (older images)."""
    dump = inventory.get(REDIS_DUMP, {})
    if ('twenty/ENABLED' in inventory and inventory.get(REDIS_AOF, {}).get('type') != 'directory'
            and (dump.get('type') != 'file' or not dump.get('size'))):
        raise Refusal('Snapshot lacks the Twenty Redis data')


def restore(archive, manifest, destination, *, preserve_owner=True):
    destination = Path(destination)
    if destination.is_symlink() or (destination.exists() and (not destination.is_dir() or any(destination.iterdir()))):
        raise Refusal('Restore destination must be empty')
    if digest(archive) != manifest['archive_sha256']:
        raise Refusal('Snapshot archive digest mismatch')
    version = manifest.get('schema_version', 1)
    if version not in (1, 2):
        raise Refusal('Unsupported recovery manifest version')
    inventory = manifest['files']
    require_state(inventory)
    if version == 2:
        require_redis_dump(inventory)
        for name, row in inventory.items():
            method = row.get('capture_method')
            is_pg = name == HINDSIGHT_DATA or name.startswith(HINDSIGHT_DATA + '/')
            is_twenty = name == TWENTY_DATA or name.startswith(TWENTY_DATA + '/')
            if ((is_pg and method != 'pg-basebackup')
                    or (is_twenty and method not in ('pg-basebackup', 'file'))
                    or (not is_pg and not is_twenty and method not in ('file', 'sqlite-backup'))
                    or (method == 'sqlite-backup' and row['type'] != 'file')):
                raise Refusal('Invalid snapshot capture method')
    with tarfile.open(archive, 'r:gz') as tf:
        members = tf.getmembers()
        if len({m.name for m in members}) != len(members) or {m.name for m in members} != set(inventory):
            raise Refusal('Snapshot coverage differs from manifest')
        for member in members:
            safe_name(member.name)
            row = inventory[member.name]
            expected_type = 'directory' if member.isdir() else 'file' if member.isfile() else 'link' if member.issym() else None
            if row.get('type') != expected_type or expected_type is None:
                raise Refusal('Unsupported or inconsistent snapshot member')
            if member.issym():
                safe_link(member.name, member.linkname)
                if row.get('target') != member.linkname:
                    raise Refusal('Snapshot link differs from manifest')
            if (member.mode & 0o777, member.uid, member.gid) != (row['mode'], row['uid'], row['gid']):
                raise Refusal('Snapshot ownership or permissions differ')
        destination.mkdir(mode=0o700, parents=True, exist_ok=True)
        for member in members:
            row = inventory[member.name]
            target = destination / member.name
            if member.isdir():
                target.mkdir(mode=0o700, parents=True, exist_ok=True)
            elif member.issym():
                target.symlink_to(member.linkname)
            else:
                with tf.extractfile(member) as data, target.open('xb') as output:
                    shutil.copyfileobj(data, output)
                if target.stat().st_size != row['size'] or digest(target) != row['sha256']:
                    raise Refusal('Restored file integrity failed')
        # Apply directory permissions last, so restrictive original owners cannot block extraction.
        for name in sorted(inventory, key=lambda n: len(PurePosixPath(n).parts), reverse=True):
            row, target = inventory[name], destination / name
            if preserve_owner:
                os.chown(target, row['uid'], row['gid'], follow_symlinks=False)
            if row['type'] != 'link':
                target.chmod(row['mode'])
        for name, row in inventory.items():
            if row['type'] == 'file' and (row.get('capture_method') == 'sqlite-backup'
                                          or Path(name).suffix in ('.db', '.sqlite', '.sqlite3')):
                # Paperclip's permanent advisory lock has no schema and may be zero bytes.
                # Preserve it exactly; this exception never applies to application databases.
                if row['size'] == 0 and re.fullmatch(
                        r'paperclip/instances/default/locks/directory-merge/[0-9a-f]{64}\.lock\.sqlite', name):
                    continue
                # T3's ownership lock: an exclusive transaction on a file that "never holds data"
                # (pingdotgg/t3code v0.1.11 apps/server/src/serverOwnership.ts). Preserved exactly.
                if row['size'] == 0 and name == 't3/home/.t3/userdata/server-owner.sqlite':
                    continue
                check_database((destination / name).resolve())
    return len(inventory)


def seed_redis_aof(dump):
    aof = dump.parent / 'appendonlydir'
    aof.mkdir(mode=0o700)
    base = aof / 'appendonly.aof.1.base.rdb'
    os.link(dump, base)
    manifest = aof / 'appendonly.aof.manifest'
    with manifest.open('x') as output:
        output.write(f'file {base.name} seq 1 type b\n')
    owner = dump.stat()
    os.chown(manifest, owner.st_uid, owner.st_gid)
    manifest.chmod(0o600)
    os.chown(aof, owner.st_uid, owner.st_gid)


def restore_bundle(payload, destination):
    manifest = json.loads((payload / 'manifest.json').read_text())
    if digest(payload / 'deployment.json') != manifest['deployment_sha256']:
        raise Refusal('Deployment metadata digest mismatch')
    if destination.is_symlink() or (destination.exists() and any(destination.iterdir())):
        raise Refusal('Restore destination must be empty')
    destination.mkdir(mode=0o700, parents=True, exist_ok=True)
    count = restore(payload / 'snapshot.tar.gz', manifest, destination / 'state')
    if 'approvals' in manifest['files']:
        # Outside all agent bind mounts. A restored queue stays inert until the
        # operator reconciles requests against the founder and remote history.
        hold = destination / 'state/APPROVAL-RESTORE-HOLD'
        if not os.path.lexists(hold):
            with hold.open('x') as handle:
                handle.write('Reconcile restored approvals before enabling the worker.\n')
    if (manifest.get('schema_version') == 2 and 'twenty/ENABLED' in manifest['files']
            and not os.path.lexists(destination / 'state' / REDIS_AOF)):
        seed_redis_aof(destination / 'state' / REDIS_DUMP)  # older hot captures carry only the RDB
    model = json.loads((payload / 'deployment.json').read_text())
    for service in model['services'].values():
        # A locally built image (T3) cannot be rebuilt from the old host's release path. The
        # restored compose names the exact image tag; rebuild it from the OS repository at
        # manifest['os_revision'] (deploy/t3) before starting.
        if service.pop('build', None) is not None:
            service['pull_policy'] = 'never'
        for volume in service.get('volumes', []):
            if volume.get('type') != 'bind':
                raise Refusal('Unexpected deployment volume')
            source = Path(volume['source'])
            try:
                rel = source.relative_to(manifest['state_root'])
            except ValueError:
                raise Refusal('Deployment bind is outside captured state') from None
            # Compose resolves this relative to the exported file on the NEW host, not the
            # recovery container's /restore mount point.
            volume['source'] = './state/' + rel.as_posix()
    (destination / 'compose.json').write_text(json.dumps(model, indent=2) + '\n')
    (destination / 'compose.json').chmod(0o600)
    (destination / 'manifest.json').write_text(json.dumps(manifest, indent=2) + '\n')
    (destination / 'manifest.json').chmod(0o600)
    return count


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=['verify', 'restore'], nargs='?', default='verify')
    parser.add_argument('--payload', type=Path, default=Path('/opt/nix-recovery'))
    parser.add_argument('--destination', type=Path, default=Path('/restore'))
    args = parser.parse_args()
    try:
        if args.command == 'verify':
            with tempfile.TemporaryDirectory(prefix='nixos-restore-') as td:
                count = restore_bundle(args.payload, Path(td) / 'restored')
        else:
            count = restore_bundle(args.payload, args.destination)
        print(f'Full OS {args.command} passed: {count} entries; no services started.')
        return 0
    except (OSError, ValueError, KeyError, tarfile.TarError, RuntimeError):
        print('Full OS recovery failed; private diagnostics suppressed.', file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
