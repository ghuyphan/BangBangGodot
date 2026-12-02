"""SQLite persistence. Legacy files are import sources, never runtime fallbacks."""
from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
from contextlib import contextmanager
from contextvars import ContextVar
from functools import lru_cache
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DATABASE = ROOT / 'data' / 'bangbang.sqlite3'
PROFILE_ID = 30000791  # Existing single-character TCP sandbox, not web account auth.
_profile = ContextVar('bangbang_profile', default=PROFILE_ID)
# Old keys remain valid for Vua36; other characters get independent records.
PERSONAL_SETTINGS = frozenset(('inventory', 'cosmetic_shop_profile', 'crystal_profile',
                               'pk_bot_setup', 'guild_skills', 'booster_profile', 'pve_progress',
                               'pve_stamina', 'awards', 'achievements', 'quests', 'vip_card',
                               'challenge'))


def profile_id():
    return _profile.get()


def compact_json(value):
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'))


@contextmanager
def for_profile(ident):
    token = _profile.set(int(ident))
    try:
        yield
    finally:
        _profile.reset(token)


def setting_key(name, ident=None):
    ident = profile_id() if ident is None else int(ident)
    if name in PERSONAL_SETTINGS and ident != PROFILE_ID:
        return f'profile:{ident}:{name}'
    return name
SCHEMA_VERSION = 1
# All 91 native tanks now have checked resources, combat handlers and AI.
# Keep the shared gate for future incomplete entries; saved ownership is unchanged.
DEFERRED_TANKS = frozenset()


@lru_cache(maxsize=16)
def _resolved_database(path, base):
    return (Path(base) / path).resolve()


def database_path():
    path = os.environ.get('BB_DATABASE', str(DEFAULT_DATABASE))
    # Buff/stat cache hits must not perform Windows filesystem IO. Keep env/CWD
    # in the key so private test databases and relative paths remain isolated.
    return _resolved_database(path, '' if os.path.isabs(path) else os.getcwd())


_thread_local = threading.local()


def _pooled_db(target: Path):
    st = target.stat()
    key = (str(target), st.st_dev, st.st_ino)
    pool = getattr(_thread_local, 'conns', None)
    if pool is None:
        pool = {}
        _thread_local.conns = pool
    db = pool.get(key)
    if db is not None:
        try:
            # Verify connection is still open without rolling back an active caller transaction.
            _ = db.total_changes
            return db
        except sqlite3.Error:
            try:
                db.close()
            except sqlite3.Error:
                pass
            pool.pop(key, None)
    db = sqlite3.connect(target.as_uri() + '?mode=rw', uri=True, timeout=10, isolation_level=None)
    db.row_factory = sqlite3.Row
    db.execute('PRAGMA foreign_keys=ON')
    db.execute('PRAGMA synchronous=NORMAL')
    db.execute('PRAGMA busy_timeout=10000')
    db.execute('PRAGMA cache_size=-16384')
    db.execute('PRAGMA temp_store=MEMORY')
    if db.execute('PRAGMA user_version').fetchone()[0] != SCHEMA_VERSION:
        db.close()
        raise RuntimeError('Unsupported SQLite schema; run tools/migrate_sqlite.py first')
    # Close any stale pooled handles on this thread if DB path/inode changed.
    for old_key, old_db in list(pool.items()):
        try:
            old_db.close()
        except sqlite3.Error:
            pass
        pool.pop(old_key, None)
    pool[key] = db
    return db


@contextmanager
def connection(path=None, *, write=False):
    target = Path(path).resolve() if path is not None else database_path()
    db = _pooled_db(target)
    started = False
    try:
        if write:
            if db.in_transaction:
                raise sqlite3.OperationalError('Nested write transaction on pooled connection')
            db.execute('BEGIN IMMEDIATE')
            started = True
        yield db
        if started:
            db.commit()
    except BaseException:
        if started and db.in_transaction:
            db.rollback()
        raise


def quote(name):
    return '"' + name.replace('"', '""') + '"'


@lru_cache(maxsize=64)
def _template_rows_cached(filename, target_str, dev, ino):
    with connection(target_str) as db:
        rec = db.execute('SELECT sql_table FROM template_sources WHERE filename=?', (filename,)).fetchone()
        if rec is None:
            raise ValueError(f'Missing template source {filename}')
        return tuple({k: row[k] for k in row.keys() if k != '_ordinal' and row[k] is not None}
                     for row in db.execute(f'SELECT * FROM {quote(rec[0])} ORDER BY _ordinal'))


def template_rows(filename):
    target = database_path()
    st = target.stat()
    return _template_rows_cached(filename, str(target), st.st_dev, st.st_ino)


def read_setting(db, name, ident=None):
    """Return the raw stored value for a profile setting, or None if missing."""
    row = db.execute('SELECT value FROM settings WHERE name=?', (setting_key(name, ident),)).fetchone()
    return row[0] if row is not None else None


def save_setting(db, name, value, ident=None):
    """Save compact JSON within the caller's transaction."""
    db.execute(
        'INSERT INTO settings(name,value) VALUES(?,?) '
        'ON CONFLICT(name) DO UPDATE SET value=excluded.value',
        (setting_key(name, ident), compact_json(value)),
    )


def setting(name):
    with connection() as db:
        raw = read_setting(db, name)
        if raw is None:
            raise ValueError(f'Missing setting {name}')
        return json.loads(raw)


def capture_payload(name):
    with connection() as db:
        rec = db.execute('SELECT payload FROM http_bootstrap WHERE name=?', (name,)).fetchone()
        return bytes(rec[0]) if rec else None


def lobby_frames():
    with connection() as db:
        return [bytes(r[0]) for r in db.execute('SELECT frame FROM lobby_frames ORDER BY ordinal')]


def garage():
    with connection() as db:
        return [json.loads(data) for tank_id,data in db.execute(
            'SELECT tank_id,data FROM garage WHERE profile_id=? ORDER BY ordinal', (profile_id(),))
                if tank_id not in DEFERRED_TANKS]


def load_world():
    with connection() as db:
        row = db.execute('SELECT state,arena FROM worlds WHERE profile_id=?', (profile_id(),)).fetchone()
        if row is None:
            raise RuntimeError('Missing local character state')
        return json.loads(row[0]), row[1]


def save_world(state, arena_snapshot, *, db=None, before_write=None):
    if db is None:
        with connection() as opened:
            return save_world(state, arena_snapshot, db=opened, before_write=before_write)
    clean = {k: v for k, v in state.items() if k != 'battle'}
    battle = state.get('battle')
    clean['battle'] = {k: v for k, v in battle.items() if k != 'actions'} if battle else None
    # The GATE thread reuses one connection, but each snapshot is still its own
    # durable transaction. No async queue, reduced synchronous mode or save gap.
    try:
        db.execute('BEGIN IMMEDIATE')
        result = before_write(db) if before_write else None
        updated = db.execute('UPDATE worlds SET state=?,arena=?,updated_ms=? WHERE profile_id=?',
                             (compact_json(clean), arena_snapshot, time.time_ns() // 1_000_000, profile_id()))
        if updated.rowcount != 1:
            raise RuntimeError('Cannot save a missing world')
        db.commit()
        return result
    except BaseException:
        db.rollback()
        raise


def backup(destination):
    """SQLite backup API includes committed WAL pages; copying only .sqlite3 does not."""
    destination = Path(destination).resolve()
    if destination.exists():
        raise FileExistsError(destination)
    with connection() as source:
        target = sqlite3.connect(destination)
        try:
            source.backup(target)
        finally:
            target.close()
