"""BorgBackup CLI wrapper, manifest builder, and background backup runner."""
import hashlib
import json
import os
import re
import sqlite3
import subprocess
import time
from datetime import datetime, timezone

from .config import (DB_PATH, LOG_DIR, MANIFEST_DIR, RESTORE_ROOT, SECRETS_DIR,
                     _WIN_PATH, _WSL)
from .db import log_audit, now, sha256_file

_SAFE_NAME = re.compile(r"[^A-Za-z0-9._-]+")


def to_borg_path(p):
    """Translate a Windows path for borg running inside WSL, else pass through."""
    if not _WSL:
        return p
    m = _WIN_PATH.match(p)
    if m:
        drive, rest = p[0].lower(), p[2:].replace("\\", "/")
        return "/mnt/" + drive + rest
    return p.replace("\\", "/")


def borg_source(p):
    """Source path for borg create (WSL needs an absolute path)."""
    return to_borg_path(p)


def borg(*args, passphrase=None, cwd=None, timeout=3600):
    cmd = (["wsl", "borg"] if _WSL else ["borg"]) + list(args)
    env = dict(os.environ)
    if passphrase:
        env["BORG_PASSPHRASE"] = passphrase
    env.setdefault("BORG_UNKNOWN_UNENCRYPTED_REPO_ACCESS_IS_OK", "yes")
    proc = subprocess.run(cmd, capture_output=True, text=True, env=env,
                          cwd=cwd, timeout=timeout)
    return proc.returncode, proc.stdout, proc.stderr


def repo_passphrase(repo_id):
    """Passphrases live in files outside the DB, never in plaintext in SQLite."""
    pf = os.path.join(SECRETS_DIR, f"repo_{repo_id}.key")
    return open(pf).read().strip() if os.path.exists(pf) else ""


def confined_restore_target(target, archive):
    """Return a restore directory guaranteed to sit inside RESTORE_ROOT."""
    root = os.path.realpath(RESTORE_ROOT)
    if not target:
        stem = _SAFE_NAME.sub("_", archive).strip("._") or "archive"
        return os.path.join(root, f"restore_{stem}_{int(time.time())}")
    cand = os.path.realpath(target if os.path.isabs(target)
                            else os.path.join(root, target))
    try:
        inside = os.path.commonpath([root, cand]) == root
    except ValueError:  # different drives on Windows
        inside = False
    if not inside:
        raise ValueError(f"restore target must be inside {RESTORE_ROOT}")
    return cand


def walk_hash(source):
    """Walk `source` and return a sorted list of {path, size, sha256} dicts."""
    if _WSL and not _WIN_PATH.match(source):
        script = (
            "import hashlib,json,os,sys\n"
            "e=[]\n"
            "for r,_d,fs in os.walk(sys.argv[1]):\n"
            " for f in sorted(fs):\n"
            "  p=os.path.join(r,f)\n"
            "  if os.path.islink(p): continue\n"
            "  h=hashlib.sha256()\n"
            "  with open(p,'rb') as fh:\n"
            "   for b in iter(lambda:fh.read(1048576),b''): h.update(b)\n"
            "  e.append({'path':os.path.relpath(p,sys.argv[1]),'size':os.path.getsize(p),'sha256':h.hexdigest()})\n"
            "e.sort(key=lambda x:x['path'])\n"
            "print(json.dumps(e))\n"
        )
        proc = subprocess.run(["wsl", "python3", "-I", "-c", script, source],
                              capture_output=True, text=True, timeout=3600)
        if proc.returncode == 0:
            return json.loads(proc.stdout)
        raise RuntimeError("WSL walk_hash failed: " + proc.stderr[:500])

    if os.path.isfile(source):
        return [{
            "path": os.path.basename(source),
            "size": os.path.getsize(source),
            "sha256": sha256_file(source),
        }]

    entries = []
    for root, _dirs, files in os.walk(source):
        for fn in sorted(files):
            full = os.path.join(root, fn)
            if os.path.islink(full):
                continue
            rel = os.path.relpath(full, source).replace("\\", "/")
            entries.append({"path": rel, "size": os.path.getsize(full),
                            "sha256": sha256_file(full)})
    entries.sort(key=lambda e: e["path"])
    return entries


def build_manifest(source):
    """SHA-256 manifest: every file's relative path, size and content hash."""
    entries = walk_hash(source)
    digest = hashlib.sha256(
        json.dumps(entries, sort_keys=True).encode()).hexdigest()
    return digest, entries


def run_backup(job_id):
    """Background worker: borg create + SHA-256 manifest + status/log updates."""
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    try:
        _run_backup(conn, job_id)
    except Exception as exc:
        try:
            conn.execute("UPDATE jobs SET last_status='failed' WHERE id=?", (job_id,))
            conn.execute(
                "UPDATE backups SET status='failed' WHERE job_id=? AND status='running'",
                (job_id,))
            conn.commit()
            log_audit("backup", "FAILED", f"job #{job_id} failed: {exc}", conn=conn)
        except Exception:
            pass
        with open(os.path.join(LOG_DIR, f"error_{job_id}.log"), "a") as fh:
            fh.write(f"{now()} {exc!r}\n")
    finally:
        conn.close()


def _run_backup(conn, job_id):
    dbrow = conn.execute(
        "SELECT j.*, r.path repo_path FROM jobs j JOIN repos r ON r.id=j.repo_id"
        " WHERE j.id=?", (job_id,)).fetchone()
    if not dbrow:
        return
    archive = f"{dbrow['name']}-{datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S')}"
    log_path = os.path.join(LOG_DIR, f"backup_{archive}.log")
    started = now()
    conn.execute("UPDATE jobs SET last_status='running' WHERE id=?", (job_id,))
    cur = conn.execute(
        "INSERT INTO backups(job_id,archive,started_at,status,log_file)"
        " VALUES(?,?,?,'running',?)",
        (job_id, archive, started, os.path.basename(log_path)))
    backup_id = cur.lastrowid
    conn.commit()
    with open(log_path, "w") as log:
        def write(msg):
            log.write(msg + "\n")
            log.flush()

        write(f"# backup job={dbrow['name']} archive={archive} started {started}")
        try:
            manifest, entries = build_manifest(dbrow["source_path"])
            mpath = os.path.join(MANIFEST_DIR, f"{archive}.json")
            with open(mpath, "w") as mf:
                json.dump({"archive": archive, "source": dbrow["source_path"],
                           "started_at": started, "files": entries}, mf, indent=1)
            write(f"# manifest sha256={manifest} files={len(entries)}")
        except Exception as exc:
            write(f"# MANIFEST ERROR: {exc}")
            manifest, entries = None, []

        rc, out, err = borg("create",
                            f"--compression={dbrow['compression']}",
                            "--stats", "--json",
                            f"{to_borg_path(dbrow['repo_path'])}::{archive}",
                            borg_source(dbrow["source_path"]),
                            passphrase=repo_passphrase(dbrow["repo_id"]))
        write(out)
        write(err)
        stats = {}
        try:
            stats = json.loads(out or "{}")
        except ValueError:
            pass
        ok = rc == 0
        astats = stats.get("archive", {}).get("stats", {})
        conn.execute(
            "UPDATE backups SET status=?, finished_at=?, duration_s=?, "
            "size_bytes=?, files_count=? WHERE archive=? AND job_id=?",
            ("success" if ok else "failed", now(),
             stats.get("archive", {}).get("duration"),
             astats.get("original_size") or astats.get("deduplicated_size"),
             astats.get("nfiles") or len(entries),
             archive, job_id))
        conn.execute("UPDATE jobs SET last_run=?, last_status=? WHERE id=?",
                     (now(), "success" if ok else "failed", jid := job_id))
        if manifest:
            conn.execute("UPDATE backups SET sha256=? WHERE archive=? AND job_id=?",
                         (manifest, archive, jid))
        conn.commit()
        nfiles = astats.get("nfiles") or len(entries)
        log_audit("backup", "SUCCESS" if ok else "FAILED",
                  f"job '{dbrow['name']}' archive '{archive}' (files={nfiles}, rc={rc})",
                  backup_id=backup_id, conn=conn)
