"""Shared SQLite bootstrap used by all settings-store roles."""
from contextlib import contextmanager
import os
from pathlib import Path
import sqlite3
import stat

from phase3.product_config import require

COMPONENTS = ('api', 'send', 'receive')
CORE_SCHEMA = {
    'product_revisions': '''CREATE TABLE IF NOT EXISTS product_revisions (
        revision INTEGER PRIMARY KEY, snapshot BLOB NOT NULL)''',
    'product_head': '''CREATE TABLE IF NOT EXISTS product_head (
        singleton INTEGER PRIMARY KEY CHECK(singleton=1), saved INTEGER NOT NULL,
        requested INTEGER NOT NULL)''',
    'product_consumers': '''CREATE TABLE IF NOT EXISTS product_consumers (
        component TEXT PRIMARY KEY, applied INTEGER NOT NULL DEFAULT 0,
        attempted INTEGER, error TEXT)''',
    'product_job_bindings': '''CREATE TABLE IF NOT EXISTS product_job_bindings (
        operation TEXT PRIMARY KEY, revision INTEGER NOT NULL
            REFERENCES product_revisions(revision), binding TEXT NOT NULL)''',
}
OPTIONAL_TABLES = {'product_receive_migrations', 'product_receive_init_requests', 'legacy_settings_import'}


@contextmanager
def write_transaction(db):
    db.execute('BEGIN IMMEDIATE')
    try:
        yield
        db.execute('COMMIT')
    finally:
        if db.in_transaction:
            db.execute('ROLLBACK')


def core_ready(db):
    tables = {row[0] for row in db.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")}
    require(not (tables - CORE_SCHEMA.keys() - OPTIONAL_TABLES), 'SETTINGS_DATABASE_NOT_DEDICATED')
    return CORE_SCHEMA.keys() <= tables and set(COMPONENTS) <= {
        row[0] for row in db.execute('SELECT component FROM product_consumers')}


def open_settings(path):
    path = Path(path).absolute()
    require(path.parent.is_dir() and all(not p.is_symlink() for p in (path, *path.parents)),
            'SETTINGS_PATH_UNSAFE')
    if os.name == 'posix':
        parent = path.parent.stat()
        require(parent.st_uid == os.getuid() and not parent.st_mode & 0o077, 'SETTINGS_PATH_UNSAFE')
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        info = path.lstat()
        require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1, 'SETTINGS_PATH_UNSAFE')
        if os.name == 'posix':
            require(info.st_uid == os.getuid() and not info.st_mode & 0o077, 'SETTINGS_PATH_UNSAFE')
    else:
        os.close(fd)
    db = sqlite3.connect(path, timeout=5, isolation_level=None)
    try:
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA foreign_keys=ON')
        # Completed stores are read-only on open. An incomplete schema is
        # checked again under the writer reservation, and published in one commit.
        if not core_ready(db):
            with write_transaction(db):
                if not core_ready(db):
                    for statement in CORE_SCHEMA.values():
                        db.execute(statement)
                    db.executemany('INSERT OR IGNORE INTO product_consumers(component) VALUES(?)',
                                   [(component,) for component in COMPONENTS])
    except BaseException:
        db.close()
        raise
    return db
