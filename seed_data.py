#!/usr/bin/env python3
"""Seed BorgWeb database with realistic test data for WSL borg.

Run: venv/Scripts/python.exe seed_data.py
"""
import os
import posixpath
import sys
import sqlite3
import json
import time
import subprocess

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from app import (
    DB_PATH, now, build_manifest, sha256_file,
    _WSL, to_borg_path, borg, borg_source, repo_passphrase,
    LOG_DIR, MANIFEST_DIR, SECRETS_DIR, RESTORE_ROOT, _WIN_PATH,
)


def wsl(cmd):
    """Run a command inside WSL."""
    return subprocess.run(["wsl", "bash", "-c", cmd],
                          capture_output=True, text=True, timeout=300)


def wsl_mkdir(path):
    proc = wsl(f"mkdir -p {path}")
    if proc.returncode:
        raise RuntimeError(f"WSL mkdir failed for {path}: {proc.stderr.strip()}")


def wsl_write(path, content):
    # base64-encode to avoid shell quoting issues
    import base64
    b64 = base64.b64encode(content.encode()).decode()
    proc = wsl(f"echo {b64} | base64 -d > {path}")
    if proc.returncode:
        raise RuntimeError(f"WSL write failed for {path}: {proc.stderr.strip()}")


def wsl_append(path, content):
    import base64
    b64 = base64.b64encode(content.encode()).decode()
    proc = wsl(f"echo {b64} | base64 -d >> {path}")
    if proc.returncode:
        raise RuntimeError(f"WSL append failed for {path}: {proc.stderr.strip()}")


def seed():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row

    src_dir = "/home/zenra/borgweb_demo_src"
    repo_path = "/home/zenra/borgweb_demo_repo_seed"

    # Create source directory inside WSL
    wsl_mkdir(src_dir)
    wsl_mkdir(posixpath.join(src_dir, "subdir"))

    wsl_write(posixpath.join(src_dir, "readme.txt"),
              "BorgWeb demo backup\nCreated for testing\n")
    wsl_write(posixpath.join(src_dir, "data.json"),
              json.dumps({"project": "BorgWeb", "version": "1.0",
                          "items": list(range(100))}, indent=2))
    wsl_write(posixpath.join(src_dir, "subdir", "notes.md"),
              "# Notes\n\nTest file for backup verification.\n")
    # Binary file: generate random bytes inside WSL
    proc = wsl(f"head -c 1024 /dev/urandom > {posixpath.join(src_dir, 'subdir', 'payload.bin')}")
    if proc.returncode:
        raise RuntimeError(f"WSL payload generation failed: {proc.stderr.strip()}")
    print(f"Created source at {src_dir} (inside WSL)")

    # Build manifest (runs inside WSL via wsl python3)
    manifest_digest, entries = build_manifest(src_dir)
    print(f"Manifest: {manifest_digest} ({len(entries)} files)")

    # Get or create repo
    repo = conn.execute("SELECT * FROM repos WHERE name='demo'").fetchone()
    if not repo:
        passphrase = "demopass123"
        rc, out, err = borg("init", "--encryption=repokey-blake2",
                            to_borg_path(repo_path), passphrase=passphrase)
        if rc != 0:
            print(f"borg init failed: {err}")
            return
        conn.execute(
            "INSERT INTO repos(name,path,encryption,created_at,last_check) VALUES(?,?,?,?,?)",
            ("demo", repo_path, "repokey-blake2", now(), now()))
        rid = conn.execute("SELECT id FROM repos WHERE name='demo'").fetchone()["id"]
        with open(os.path.join(SECRETS_DIR, f"repo_{rid}.key"), "w") as fh:
            fh.write(passphrase)
        conn.commit()
        print(f"Created repo 'demo' (id={rid}) at {repo_path}")
    else:
        rid = repo["id"]
        repo_path = repo["path"]
        print(f"Using existing repo 'demo' (id={rid}) at {repo_path}")

    # Get or create job
    job = conn.execute("SELECT * FROM jobs WHERE name='demo_job'").fetchone()
    if not job:
        conn.execute(
            "INSERT INTO jobs(name,repo_id,source_path,exclude,compression,created_at) VALUES(?,?,?,?,?,?)",
            ("demo_job", rid, src_dir, "", "lz4", now()))
        jid = conn.execute("SELECT id FROM jobs WHERE name='demo_job'").fetchone()["id"]
        conn.commit()
        print(f"Created job 'demo_job' (id={jid})")
    else:
        jid = job["id"]
        print(f"Using existing job 'demo_job' (id={jid})")

    # Run backup
    archive = f"demo_job-{time.strftime('%Y%m%d-%H%M%S')}"
    log_path = os.path.join(LOG_DIR, f"backup_{archive}.log")
    started = now()

    conn.execute("UPDATE jobs SET last_status='running' WHERE id=?", (jid,))
    conn.execute(
        "INSERT INTO backups(job_id,archive,started_at,status,log_file) VALUES(?,?,?,'running',?)",
        (jid, archive, started, os.path.basename(log_path)))
    conn.commit()

    with open(log_path, "w") as log:
        def write(msg):
            log.write(msg + "\n")
            log.flush()
        write(f"# backup job=demo_job archive={archive} started {started}")
        manifest, entries = None, []
        try:
            manifest, entries = build_manifest(src_dir)
            mpath = os.path.join(MANIFEST_DIR, f"{archive}.json")
            with open(mpath, "w") as mf:
                json.dump({"archive": archive, "source": src_dir,
                           "started_at": started, "files": entries}, mf, indent=1)
            write(f"# manifest sha256={manifest} files={len(entries)}")
        except Exception as exc:
            write(f"# MANIFEST ERROR: {exc}")

        rc, out, err = borg("create", "--compression=lz4", "--stats", "--json",
                            f"{to_borg_path(repo_path)}::{archive}",
                            borg_source(src_dir),
                            passphrase=repo_passphrase(rid))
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
            "UPDATE backups SET status=?, finished_at=?, duration_s=?, size_bytes=?, files_count=? WHERE archive=? AND job_id=?",
            ("success" if ok else "failed", now(),
             stats.get("archive", {}).get("duration"),
             astats.get("original_size") or astats.get("deduplicated_size"),
             astats.get("nfiles") or len(entries),
             archive, jid))
        conn.execute("UPDATE jobs SET last_run=?, last_status=? WHERE id=?",
                     (now(), "success" if ok else "failed", jid))
        if manifest:
            conn.execute("UPDATE backups SET sha256=? WHERE archive=? AND job_id=?",
                         (manifest, archive, jid))
        conn.commit()

    bid = conn.execute("SELECT id FROM backups WHERE archive=?", (archive,)).fetchone()["id"]
    print(f"Backup {archive} (id={bid}) completed: {'OK' if ok else 'FAILED'}")

    # Verification
    row = conn.execute(
        "SELECT b.*, j.source_path FROM backups b JOIN jobs j ON j.id=b.job_id WHERE b.id=?",
        (bid,)).fetchone()
    archive = row["archive"]
    mpath = os.path.join(MANIFEST_DIR, f"{archive}.json")
    if os.path.exists(mpath):
        stored = json.load(open(mpath))
        digest, entries = build_manifest(row["source_path"])
        by_path = {e["path"]: e["sha256"] for e in entries}
        checked = matched = 0
        diffs = []
        for e in stored["files"]:
            checked += 1
            cur = by_path.get(e["path"])
            if cur is None:
                diffs.append(f"missing: {e['path']}")
            elif cur != e["sha256"]:
                diffs.append(f"changed: {e['path']}")
            else:
                matched += 1
        ok_verify = digest == row["sha256"] and not diffs
        conn.execute("UPDATE backups SET status=? WHERE id=?",
                     ("verified" if ok_verify else "mismatch", bid))
        conn.execute("INSERT INTO verifications(backup_id, run_at, ok, digest, stored_digest, checked, matched, diffs, user_id)"
                     " VALUES(?,?,?,?,?,?,?,?,?)",
                     (bid, now(), 1 if ok_verify else 0, digest, row["sha256"], checked, matched, json.dumps(diffs), 1))
        conn.commit()
        print(f"Verification: {'OK' if ok_verify else 'MISMATCH'} (checked={checked}, matched={matched})")

    # Restore test
    iso_target = os.path.join(RESTORE_ROOT, f"test_{bid}_{int(time.time())}")
    os.makedirs(iso_target, exist_ok=True)
    rc, out, err = borg("extract", f"{to_borg_path(repo_path)}::{archive}",
                        passphrase=repo_passphrase(rid), cwd=iso_target)

    verified = checked = matched = 0
    if os.path.exists(mpath):
        stored = json.load(open(mpath))
        want = {e["path"].rsplit("/", 1)[-1]: e["sha256"] for e in stored["files"]}
        got = {}
        if _WSL and not _WIN_PATH.match(iso_target):
            script = (
                "import hashlib,json,os,sys\n"
                "o={}\n"
                "for r,_d,fs in os.walk(sys.argv[1]):\n"
                " for f in fs:\n"
                "  p=os.path.join(r,f)\n"
                "  h=hashlib.sha256()\n"
                "  with open(p,'rb') as fh:\n"
                "   for b in iter(lambda:fh.read(1048576),b''): h.update(b)\n"
                "  o[os.path.basename(p)]=h.hexdigest()\n"
                "print(json.dumps(o))\n"
            )
            proc = subprocess.run(["wsl", "python3", "-I", "-c", script, iso_target],
                                  capture_output=True, text=True, timeout=3600)
            if proc.returncode == 0:
                got = json.loads(proc.stdout)
        else:
            for root, _d, files in os.walk(iso_target):
                for fn in files:
                    got[fn] = sha256_file(os.path.join(root, fn))
        for name, digest in want.items():
            checked += 1
            if got.get(name) == digest:
                matched += 1
        verified = 1 if matched == checked else 0

    conn.execute(
        "INSERT INTO restore_tests(backup_id, target_path, started_at, finished_at, duration_s, rc, verified, checked, matched, rpo_seconds, user_id, notes)"
        " VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
        (bid, iso_target, now(), now(), 0, rc, verified, checked, matched, 0, 1, f"rc={rc}"))
    conn.commit()
    print(f"Restore test: rc={rc}, verified={verified}, checked={checked}, matched={matched}")

    # Generate warnings
    from app import generate_warnings
    summary = generate_warnings()
    print(f"Warnings generated: {summary}")

    conn.close()
    print("\nSeed complete. Login at http://127.0.0.1:5000 as admin/admin")


if __name__ == "__main__":
    seed()
