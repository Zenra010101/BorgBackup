"""SQLite schema, connection helpers, and common utilities."""
import hashlib
import os
import sqlite3
from datetime import datetime, timezone

from flask import g
from werkzeug.security import generate_password_hash

from .config import DB_PATH

SCHEMA = """
-- Users & RBAC
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    role TEXT NOT NULL DEFAULT 'viewer',  -- admin, staff, viewer
    created_at TEXT NOT NULL,
    last_login TEXT
);
-- System settings (single row)
CREATE TABLE IF NOT EXISTS settings (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    warn_age_days INTEGER NOT NULL DEFAULT 7,
    warn_missing_jobs INTEGER NOT NULL DEFAULT 1,
    session_ttl_hours INTEGER NOT NULL DEFAULT 24,
    updated_at TEXT NOT NULL
);
-- Repositories
CREATE TABLE IF NOT EXISTS repos (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    path TEXT NOT NULL UNIQUE,
    encryption TEXT NOT NULL DEFAULT 'repokey-blake2',
    created_at TEXT NOT NULL,
    last_check TEXT
);
-- Jobs
CREATE TABLE IF NOT EXISTS jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    repo_id INTEGER NOT NULL REFERENCES repos(id) ON DELETE CASCADE,
    source_path TEXT NOT NULL,
    exclude TEXT NOT NULL DEFAULT '',
    compression TEXT NOT NULL DEFAULT 'lz4',
    created_at TEXT NOT NULL,
    last_run TEXT,
    last_status TEXT DEFAULT 'idle'
);
-- Backups (archives created by jobs)
CREATE TABLE IF NOT EXISTS backups (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
    archive TEXT NOT NULL,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    duration_s REAL,
    size_bytes INTEGER,
    files_count INTEGER,
    sha256 TEXT,
    status TEXT NOT NULL DEFAULT 'running',
    log_file TEXT
);
-- Verification history (every verify run)
CREATE TABLE IF NOT EXISTS verifications (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    backup_id INTEGER NOT NULL REFERENCES backups(id) ON DELETE CASCADE,
    run_at TEXT NOT NULL,
    ok INTEGER NOT NULL DEFAULT 0,
    digest TEXT,
    stored_digest TEXT,
    checked INTEGER,
    matched INTEGER,
    diffs TEXT,
    user_id INTEGER REFERENCES users(id)
);
-- Restore tests (isolated, for RTO/RPO measurement)
CREATE TABLE IF NOT EXISTS restore_tests (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    backup_id INTEGER NOT NULL REFERENCES backups(id) ON DELETE CASCADE,
    target_path TEXT NOT NULL,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    duration_s REAL,
    rc INTEGER,
    verified INTEGER DEFAULT 0,
    checked INTEGER,
    matched INTEGER,
    rto_seconds REAL,  -- Recovery Time Objective actual
    rpo_seconds REAL,  -- Recovery Point Objective actual (backup age at restore time)
    user_id INTEGER REFERENCES users(id),
    notes TEXT
);
-- Warnings / alerts (stale, missing, tampered, ransomware indicators)
CREATE TABLE IF NOT EXISTS warnings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    level TEXT NOT NULL,  -- info, warning, critical
    category TEXT NOT NULL,  -- age, missing, integrity, ransomware, recovery
    message TEXT NOT NULL,
    related_id INTEGER,  -- job_id or backup_id
    created_at TEXT NOT NULL,
    acknowledged INTEGER DEFAULT 0,
    acknowledged_by INTEGER REFERENCES users(id),
    acknowledged_at TEXT
);
-- Audit logs: saves every verification result, restore-test outcome, and issue flag
CREATE TABLE IF NOT EXISTS audit_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    backup_id INTEGER REFERENCES backups(id) ON DELETE CASCADE,
    status TEXT NOT NULL,  -- VERIFIED, INCONSISTENT, CURRENT, OUTDATED, MISSING, INCOMPLETE, SUCCESS, FAILED
    category TEXT NOT NULL,  -- integrity, age, restore, rto_rpo
    checked_at TEXT NOT NULL,
    details TEXT
);
"""


def now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def sha256_file(path, chunk=1 << 20):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(chunk), b""):
            h.update(block)
    return h.hexdigest()


def db():
    if "db" not in g:
        g.db = sqlite3.connect(DB_PATH)
        g.db.row_factory = sqlite3.Row
        g.db.execute("PRAGMA foreign_keys = ON")
    return g.db


def close_db(_exc):
    conn = g.pop("db", None)
    if conn:
        conn.close()


def log_audit(category, status, details="", backup_id=None, conn=None):
    """Persist a transaction or verification event to audit_logs."""
    c = conn or db()
    c.execute(
        "INSERT INTO audit_logs(backup_id, status, category, checked_at, details)"
        " VALUES(?,?,?,?,?)",
        (backup_id, status, category, now(), details),
    )
    c.commit()


def init_db():
    conn = sqlite3.connect(DB_PATH)
    conn.executescript(SCHEMA)
    conn.commit()
    u = conn.execute("SELECT id FROM users").fetchone()
    if not u:
        pw_admin = os.environ.get("BORGWEB_ADMIN_PASSWORD", "admin")
        pw_staff = os.environ.get("BORGWEB_STAFF_PASSWORD", "staff")
        pw_view = os.environ.get("BORGWEB_VIEWER_PASSWORD", "viewer")
        conn.execute("INSERT INTO users(username,password_hash,role,created_at) VALUES(?,?,?,?)",
                     ("admin", generate_password_hash(pw_admin), "admin", now()))
        conn.execute("INSERT INTO users(username,password_hash,role,created_at) VALUES(?,?,?,?)",
                     ("staff", generate_password_hash(pw_staff), "staff", now()))
        conn.execute("INSERT INTO users(username,password_hash,role,created_at) VALUES(?,?,?,?)",
                     ("viewer", generate_password_hash(pw_view), "viewer", now()))
    conn.execute(
        "INSERT OR IGNORE INTO settings(id,warn_age_days,warn_missing_jobs,session_ttl_hours,updated_at) "
        "VALUES(1,7,1,24,?)",
        (now(),),
    )
    conn.commit()
    conn.close()
