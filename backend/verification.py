"""Verification, warning generation, audit logging, and RTO/RPO restore testing."""
import json
import os
import shlex
import sqlite3
import subprocess
import time as ttime
from datetime import datetime, timezone

from .borg_engine import borg, repo_passphrase, to_borg_path, walk_hash
from .config import DB_PATH, MANIFEST_DIR, RESTORE_ROOT, _WSL


def generate_warnings():
    """Detect stale, missing jobs, integrity issues. Returns summary count by level/category."""
    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    now_ts = ttime.time()
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    # 1. age warnings
    row = conn.execute("SELECT warn_age_days FROM settings WHERE id=1").fetchone()
    age_days = row["warn_age_days"] if row else 7
    age_thresh = age_days * 24 * 3600
    old_backups = conn.execute(
        "SELECT id, started_at FROM backups WHERE status='success'",
    ).fetchall()
    for b in old_backups:
        btime = datetime.fromisoformat(b["started_at"].replace(" ", "T")).timestamp()
        age = now_ts - btime
        if age < age_thresh:
            continue
        recent = conn.execute(
            "SELECT id FROM warnings WHERE related_id=? AND category='age' AND acknowledged=0 ORDER BY id DESC LIMIT 1",
            (b["id"],)).fetchone()
        if not recent:
            level = "warning" if age < age_thresh * 1.2 else "critical"
            conn.execute(
                "INSERT INTO warnings(level, category, message, related_id, created_at)"
                " VALUES(?,?,?,?,?)",
                (level, "age", f"Backup {b['id']} is {int(age/3600)}h old (threshold {age_days}d)",
                 b["id"], now_iso))
    # 2. missing jobs
    row = conn.execute("SELECT warn_missing_jobs FROM settings WHERE id=1").fetchone()
    miss_days = row["warn_missing_jobs"] if row else 1
    miss_thresh = miss_days * 24 * 3600
    jobs = conn.execute("SELECT id, name FROM jobs").fetchall()
    for j in jobs:
        latest = conn.execute(
            "SELECT started_at FROM backups WHERE job_id=? AND status='success' ORDER BY started_at DESC LIMIT 1",
            (j["id"],)).fetchone()
        if not latest:
            recent = conn.execute(
                "SELECT id FROM warnings WHERE related_id=? AND category='missing' AND acknowledged=0 ORDER BY id DESC LIMIT 1",
                (j["id"],)).fetchone()
            if not recent:
                conn.execute(
                    "INSERT INTO warnings(level, category, message, related_id, created_at)"
                    " VALUES(?,?,?,?,?)",
                    ("critical", "missing", f"Job {j['name']} has no successful backup in {miss_days}d",
                     j["id"], now_iso))
        else:
            delta = now_ts - datetime.fromisoformat(latest["started_at"].replace(" ", "T")).timestamp()
            if delta > miss_thresh:
                recent = conn.execute(
                    "SELECT id FROM warnings WHERE related_id=? AND category='missing' AND acknowledged=0 ORDER BY id DESC LIMIT 1",
                    (j["id"],)).fetchone()
                if not recent:
                    conn.execute(
                        "INSERT INTO warnings(level, category, message, related_id, created_at)"
                        " VALUES(?,?,?,?,?)",
                        ("warning", "missing", f"Job {j['name']} last backup {int(delta/3600)}h ago",
                         j["id"], now_iso))
    # 3. integrity warnings
    mismatches = conn.execute(
        "SELECT b.id FROM backups b"
        " LEFT JOIN (SELECT backup_id, MAX(ok) ok FROM verifications GROUP BY backup_id) v ON v.backup_id=b.id"
        " WHERE b.sha256 IS NOT NULL AND (v.ok IS NULL OR v.ok=0)",
    ).fetchall()
    for b in mismatches:
        recent = conn.execute(
            "SELECT id FROM warnings WHERE related_id=? AND category='integrity' AND acknowledged=0 ORDER BY id DESC LIMIT 1",
            (b["id"],)).fetchone()
        if not recent:
            conn.execute(
                "INSERT INTO warnings(level, category, message, related_id, created_at)"
                " VALUES(?,?,?,?,?)",
                ("critical", "integrity", f"Backup {b['id']} missing verification or mismatch",
                 b["id"], now_iso))
    conn.commit()
    summary = {}
    for row in conn.execute("SELECT level, category, COUNT(*) AS cnt FROM warnings WHERE acknowledged=0 GROUP BY level, category"):
        summary[f"{row['level']}-{row['category']}"] = row["cnt"]
    conn.close()
    return summary


def save_issue_log(backup_id, status, checked_at, category="integrity", details="", conn=None):
    """Persist a verification result to audit_logs."""
    _close = conn is None
    if _close:
        conn = sqlite3.connect(DB_PATH)
    conn.execute(
        "INSERT INTO audit_logs(backup_id, status, category, checked_at, details)"
        " VALUES(?,?,?,?,?)",
        (backup_id, status, category, checked_at, details))
    conn.commit()
    if _close:
        conn.close()


def backup_age_status(started_at, backup_status, age_limit_days):
    """Return (status_str, age_days) for the Backup Age & Completion check."""
    if not started_at:
        return "MISSING", None
    if backup_status == "running":
        return "INCOMPLETE", None
    try:
        btime = datetime.fromisoformat(started_at.replace(" ", "T"))
        if btime.tzinfo is None:
            btime = btime.replace(tzinfo=timezone.utc)
        age_days = (datetime.now(timezone.utc) - btime).total_seconds() / 86400
        status = "OUTDATED" if age_days > age_limit_days else "CURRENT"
        return status, round(age_days, 1)
    except Exception:
        return "UNKNOWN", None


def measure_restore(backup_id, target_path, user_id=None):
    """Perform restore into an isolated directory and measure RTO/RPO."""
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    backup = conn.execute("SELECT * FROM backups WHERE id=?", (backup_id,)).fetchone()
    if not backup:
        conn.close()
        return {"rc": -1, "error": "backup not found"}
    job = conn.execute(
        "SELECT j.*, r.path AS repo_path FROM jobs j JOIN repos r ON r.id=j.repo_id WHERE j.id=?",
        (backup["job_id"],),
    ).fetchone()
    if not job:
        conn.close()
        return {"rc": -1, "error": "job or repository not found"}
    iso_target = os.path.join(RESTORE_ROOT, f"test_{backup_id}_{int(ttime.time())}")
    os.makedirs(iso_target, exist_ok=True)
    start = ttime.time()
    started_at = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    try:
        if _WSL:
            wsl_target = to_borg_path(iso_target)
            inner = (f"mkdir -p {shlex.quote(wsl_target)} && cd {shlex.quote(wsl_target)} && "
                     f"borg extract {shlex.quote(to_borg_path(job['repo_path']))}::"
                     f"{shlex.quote(backup['archive'])}")
            proc = subprocess.run(["wsl", "bash", "-c", inner], capture_output=True,
                                  text=True, timeout=3600,
                                  env={**os.environ,
                                       "BORG_PASSPHRASE": repo_passphrase(job["repo_id"]),
                                       "BORG_UNKNOWN_UNENCRYPTED_REPO_ACCESS_IS_OK": "yes"})
            rc, out, err = proc.returncode, proc.stdout, proc.stderr
        else:
            os.makedirs(iso_target, exist_ok=True)
            rc, out, err = borg("extract", f"{to_borg_path(job['repo_path'])}::{backup['archive']}",
                                passphrase=repo_passphrase(job["repo_id"]), cwd=iso_target)
        finished_at = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
        duration = ttime.time() - start
        mpath = os.path.join(MANIFEST_DIR, f"{backup['archive']}.json")
        verified = checked = matched = 0
        if os.path.exists(mpath):
            stored = json.load(open(mpath))
            want = {e["path"].rsplit("/", 1)[-1]: e["sha256"] for e in stored["files"]}
            try:
                got = {e["path"].rsplit("/", 1)[-1]: e["sha256"] for e in walk_hash(iso_target)}
            except Exception:
                got = {}
            for name, digest in want.items():
                checked += 1
                if got.get(name) == digest:
                    matched += 1
            verified = 1 if matched == checked else 0
        btime = datetime.fromisoformat(backup["started_at"].replace(" ", "T")).replace(tzinfo=timezone.utc)
        rpo_seconds = (datetime.now(timezone.utc) - btime).total_seconds()
        conn.execute(
            "INSERT INTO restore_tests(backup_id, target_path, started_at, finished_at,"
            " duration_s, rc, verified, checked, matched, rpo_seconds, user_id, notes, rto_seconds)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (backup_id, iso_target, started_at, finished_at, duration, rc, verified, checked,
             matched, rpo_seconds, user_id,
             f"rc={rc} out={out[:200] if out else ''}", duration))
        conn.commit()
        restore_status = ("SUCCESS" if (rc == 0 and verified) else
                          "RESTORED" if rc == 0 else "FAILED")
        conn.execute(
            "INSERT INTO audit_logs(backup_id, status, category, checked_at, details)"
            " VALUES(?,?,?,?,?)",
            (backup_id, restore_status, "restore", finished_at,
             f"rto={duration:.1f}s rpo={rpo_seconds:.0f}s checked={checked} matched={matched}"))
        conn.commit()
        if restore_status == "FAILED":
            conn.execute(
                "INSERT INTO warnings(level, category, message, related_id, created_at)"
                " VALUES(?,?,?,?,?)",
                ("critical", "recovery", f"Restore test failed for backup {backup_id}",
                 backup_id, finished_at))
            conn.commit()
        if rc != 0:
            conn.execute(
                "INSERT INTO warnings(level, category, message, related_id, created_at)"
                " VALUES(?,?,?,?,?)",
                ("critical", "recovery", f"Restore of backup {backup_id} failed", backup_id, started_at))
            conn.commit()
        conn.close()
        return {"rc": rc, "verified": verified, "checked": checked, "matched": matched,
                "rto_seconds": duration, "rpo_seconds": rpo_seconds, "notes": f"rc={rc}"}
    except Exception as exc:
        conn.close()
        return {"rc": -1, "error": str(exc)}
