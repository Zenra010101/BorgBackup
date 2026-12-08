"""Application API routes for repos, jobs, backups, restores, warnings, reports, and verification."""
import io
import json
import os
import shlex
import subprocess
import tempfile
import threading
import zipfile
from datetime import datetime, timezone

from flask import Blueprint, jsonify, redirect, render_template, request, send_file, session
from werkzeug.utils import secure_filename

from . import borg_engine, verification
from .auth import _require
from .config import BASE_DIR, LOG_DIR, MANIFEST_DIR, SECRETS_DIR, _WSL
from .db import db, log_audit, now

main_bp = Blueprint("main", __name__)


@main_bp.route("/")
def index():
    if "user_id" not in session:
        return redirect("/login")
    return render_template("index.html")


# -------------------------------------------------------- warnings (any role)
@main_bp.get("/api/warnings")
def api_warnings():
    if "user_id" not in session:
        return jsonify(ok=False), 401
    rows = db().execute("SELECT * FROM warnings ORDER BY id DESC").fetchall()
    return jsonify([dict(r) for r in rows])


@main_bp.post("/api/warnings/generate")
def api_generate_warnings():
    err = _require("staff")
    if err:
        return err
    summary = verification.generate_warnings()
    log_audit("warning", "GENERATED", f"[{session.get('username')}] generated warnings: {summary}")
    return jsonify(ok=True, summary=summary)


@main_bp.patch("/api/warnings/<int:wid>/ack")
def api_warn_ack(wid):
    err = _require("staff")
    if err:
        return err
    conn = db()
    conn.execute("UPDATE warnings SET acknowledged=1, acknowledged_by=?, acknowledged_at=? WHERE id=?",
                 (session["user_id"], now(), wid))
    conn.commit()
    log_audit("warning", "ACKNOWLEDGED", f"[{session.get('username')}] acknowledged warning #{wid}")
    return jsonify(ok=True)


# -------------------------------------------------------- reports (any role)
@main_bp.get("/api/reports/history")
def api_report_history():
    if "user_id" not in session:
        return jsonify(ok=False), 401
    rows = db().execute(
        "SELECT b.id, b.archive, b.job_id, j.name job_name, b.started_at, b.finished_at, b.status, b.sha256, v.ok verified_ok, v.checked, v.matched, v.diffs"
        " FROM backups b JOIN jobs j ON j.id=b.job_id LEFT JOIN verifications v ON v.backup_id=b.id AND v.id = (SELECT MAX(id) FROM verifications WHERE backup_id=b.id)"
        " ORDER BY b.id DESC LIMIT 500").fetchall()
    return jsonify([dict(r) for r in rows])


@main_bp.get("/api/reports/stats")
def api_report_stats():
    if "user_id" not in session:
        return jsonify(ok=False), 401
    c = db().execute
    return jsonify({
        "backups": c("SELECT COUNT(*) FROM backups").fetchone()[0],
        "verified": c("SELECT COUNT(*) FROM verifications WHERE ok=1").fetchone()[0],
        "mismatches": c("SELECT COUNT(*) FROM verifications WHERE ok=0").fetchone()[0],
        "restore_tests": c("SELECT COUNT(*) FROM restore_tests").fetchone()[0],
        "restore_ok": c("SELECT COUNT(*) FROM restore_tests WHERE verified=1").fetchone()[0],
        "avg_rto": c("SELECT COALESCE(AVG(rto_seconds),0) FROM restore_tests WHERE rto_seconds IS NOT NULL").fetchone()[0],
        "avg_rpo": c("SELECT COALESCE(AVG(rpo_seconds),0) FROM restore_tests WHERE rpo_seconds IS NOT NULL").fetchone()[0],
        "open_warnings": c("SELECT COUNT(*) FROM warnings WHERE acknowledged=0").fetchone()[0],
    })


@main_bp.get("/api/reports/restore-tests")
def api_report_restore_tests():
    if "user_id" not in session:
        return jsonify(ok=False), 401
    rows = db().execute(
        "SELECT rt.*, b.archive, j.name job_name FROM restore_tests rt JOIN backups b ON b.id=rt.backup_id JOIN jobs j ON j.id=b.job_id ORDER BY rt.id DESC").fetchall()
    return jsonify([dict(r) for r in rows])


# -------------------------------------------------------- restore test run (staff/admin only)
@main_bp.post("/api/restore-tests")
def api_restore_test_create():
    err = _require("staff")
    if err:
        return err
    d = request.json
    backup_id = d.get("backup_id")
    if not backup_id:
        return jsonify(error="backup_id required"), 400
    res = verification.measure_restore(int(backup_id), None, session["user_id"])
    if res.get("rc", -1) < 0:
        return jsonify(ok=False, error=res.get("error", "restore failed")), 400
    return jsonify(ok=True, **res)


@main_bp.post("/api/backups/<int:bid>/verify")
def api_backup_verify(bid):
    """Recompute the source manifest and compare SHA-256 digests."""
    err = _require("staff")
    if err:
        return err
    row = db().execute(
        "SELECT b.*, j.source_path, j.name job_name FROM backups b"
        " JOIN jobs j ON j.id=b.job_id WHERE b.id=?", (bid,)).fetchone()
    if not row:
        return jsonify(error="not found"), 404
    archive = row["archive"]
    mpath = os.path.join(MANIFEST_DIR, f"{archive}.json")
    if not os.path.exists(mpath):
        return jsonify(ok=False, reason="no manifest stored for this backup")
    stored = json.load(open(mpath))
    try:
        digest, entries = borg_engine.build_manifest(row["source_path"])
    except Exception as exc:
        return jsonify(ok=False, reason=f"manifest rebuild failed: {exc}")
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
    ok = digest == row["sha256"] and not diffs
    db().execute("UPDATE backups SET status=? WHERE id=?",
                 ("verified" if ok else "mismatch", bid))
    db().execute("INSERT INTO verifications(backup_id, run_at, ok, digest, stored_digest, checked, matched, diffs, user_id)"
                 " VALUES(?,?,?,?,?,?,?,?,?)",
                 (bid, datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
                  1 if ok else 0, digest, row["sha256"], checked, matched, json.dumps(diffs), session.get("user_id")))
    integrity_status = "VERIFIED" if ok else "INCONSISTENT"
    verification.save_issue_log(
        bid, integrity_status, now(), "integrity",
        f"checked={checked} matched={matched} diffs={len(diffs)}", conn=db())
    if integrity_status == "INCONSISTENT":
        db().execute(
            "INSERT INTO warnings(level, category, message, related_id, created_at)"
            " VALUES(?,?,?,?,?)",
            ("critical", "integrity",
             f"Backup {bid} SHA-256 mismatch: {len(diffs)} diff(s)", bid, now()))
        db().commit()
    return jsonify(ok=ok, digest=digest, stored=row["sha256"],
                   checked=checked, matched=matched, diffs=diffs[:50])


# -------------------------------------------------------- stats / repos / jobs / backups
@main_bp.get("/api/stats")
def api_stats():
    c = db()
    q = lambda s: c.execute(s).fetchone()[0]
    return jsonify({
        "repos": q("SELECT COUNT(*) FROM repos"),
        "jobs": q("SELECT COUNT(*) FROM jobs j JOIN repos r ON r.id=j.repo_id"),
        "backups": q("SELECT COUNT(*) FROM backups b JOIN jobs j ON j.id=b.job_id JOIN repos r ON r.id=j.repo_id"),
        "ok": q("SELECT COUNT(*) FROM backups b JOIN jobs j ON j.id=b.job_id JOIN repos r ON r.id=j.repo_id WHERE b.status='success'"),
        "size_bytes": q("SELECT COALESCE(SUM(b.size_bytes),0) FROM backups b JOIN jobs j ON j.id=b.job_id JOIN repos r ON r.id=j.repo_id"),
        "last": q("SELECT MAX(b.finished_at) FROM backups b JOIN jobs j ON j.id=b.job_id JOIN repos r ON r.id=j.repo_id"),
    })


def _list_subdirs(root):
    """Return sorted immediate non-hidden subdirectories of `root` if it exists."""
    if not os.path.isdir(root):
        return []
    try:
        return [
            os.path.join(root, d).replace("\\", "/")
            for d in sorted(os.listdir(root))
            if os.path.isdir(os.path.join(root, d)) and not d.startswith(".")
        ]
    except OSError:
        return []


@main_bp.get("/api/paths")
def api_paths():
    """Return suggested repository and source directory paths for UI dropdowns."""
    existing_repos = {r["path"] for r in db().execute("SELECT path FROM repos").fetchall()}
    repo_candidates = []
    backups_dir = os.path.join(BASE_DIR, "backups").replace("\\", "/")
    os.makedirs(backups_dir, exist_ok=True)
    for base in ("/backups", backups_dir):
        if os.path.isdir(base):
            for i in range(1, 6):
                cand = f"{base}/repo-{i}"
                if cand not in existing_repos and cand not in repo_candidates:
                    repo_candidates.append(cand)
            for sub in _list_subdirs(base):
                if sub not in existing_repos and sub not in repo_candidates:
                    repo_candidates.append(sub)

    source_candidates = []
    jobs_dir = os.path.join(BASE_DIR, "jobs").replace("\\", "/")
    os.makedirs(jobs_dir, exist_ok=True)
    for base in ("/source", BASE_DIR.replace("\\", "/")):
        if os.path.isdir(base):
            if base not in source_candidates:
                source_candidates.append(base)
            for sub in _list_subdirs(base):
                if sub not in source_candidates:
                    source_candidates.append(sub)
    for mnt in _list_subdirs("/mnt"):
        if mnt not in source_candidates:
            source_candidates.append(mnt)
    for row in db().execute("SELECT DISTINCT source_path FROM jobs").fetchall():
        sp = row["source_path"]
        if sp and os.path.isdir(sp) and sp not in source_candidates:
            source_candidates.append(sp)

    return jsonify(repo_paths=repo_candidates, source_paths=source_candidates)


@main_bp.post("/api/upload")
def api_upload_source():
    """Upload a specific file from the browser file picker into BASE_DIR/jobs."""
    err = _require("staff")
    if err:
        return err
    f = request.files.get("file")
    if not f or not f.filename:
        return jsonify(error="no file selected"), 400
    fname = secure_filename(f.filename)
    if not fname:
        return jsonify(error="invalid filename"), 400
    jobs_dir = os.path.join(BASE_DIR, "jobs")
    os.makedirs(jobs_dir, exist_ok=True)
    dest = os.path.join(jobs_dir, fname).replace("\\", "/")
    f.save(dest)
    log_audit("job", "UPLOADED", f"[{session.get('username')}] uploaded '{fname}' -> {dest}")
    return jsonify(ok=True, path=dest, name=fname), 201


@main_bp.get("/api/repos")
def api_repos():
    rows = db().execute(
        "SELECT r.*, (SELECT COUNT(*) FROM jobs j WHERE j.repo_id=r.id) jobs"
        " FROM repos r ORDER BY r.id").fetchall()
    return jsonify([dict(r) for r in rows])


@main_bp.post("/api/repos")
def api_repo_create():
    err = _require("admin")
    if err:
        return err
    d = request.json
    path = d.get("path", "").strip()
    name = d.get("name", "").strip() or os.path.basename(path.rstrip("/\\"))
    if not path:
        return jsonify(error="path required"), 400
    if db().execute("SELECT id FROM repos WHERE name=? OR path=?", (name, path)).fetchone():
        return jsonify(error="repository name or path already exists"), 400
    if os.name != "nt" and not _WSL:
        parent = os.path.dirname(path.rstrip("/"))
        if parent:
            try:
                os.makedirs(parent, exist_ok=True)
            except OSError as exc:
                return jsonify(id=None, rc=1, ok=False, out="", err=str(exc)), 400
    enc = d.get("encryption", "repokey-blake2")
    if enc not in ("repokey-blake2", "repokey", "keyfile-blake2", "keyfile", "none"):
        return jsonify(error="invalid encryption mode", err="invalid encryption mode"), 400
    passphrase = d.get("passphrase", "")
    if enc != "none" and not passphrase:
        return jsonify(error="passphrase required for encrypted repository",
                       err="passphrase required for encrypted repository"), 400
    rc, out, err = borg_engine.borg(
        "init", "--encryption=" + enc,
        borg_engine.to_borg_path(path), passphrase=passphrase)
    if rc != 0:
        return jsonify(id=None, rc=rc, ok=False, out=out, err=err), 400
    db().execute("INSERT INTO repos(name,path,encryption,created_at,last_check) VALUES(?,?,?,?,?)",
                 (name, path, enc, now(), now()))
    rid = db().execute("SELECT id FROM repos WHERE path=?", (path,)).fetchone()["id"]
    if d.get("passphrase"):
        with open(os.path.join(SECRETS_DIR, f"repo_{rid}.key"), "w") as fh:
            fh.write(d["passphrase"])
    db().commit()
    log_audit("repo", "CREATED", f"[{session.get('username')}] created repo '{name}' at {path} ({enc})")
    return jsonify(id=rid, rc=rc, ok=True, out=out, err=err), 201


@main_bp.post("/api/repos/<int:rid>/check")
def api_repo_check(rid):
    err = _require("staff")
    if err:
        return err
    repo = db().execute("SELECT * FROM repos WHERE id=?", (rid,)).fetchone()
    if not repo:
        return jsonify(error="not found"), 404
    rc, out, err = borg_engine.borg(
        "check", borg_engine.to_borg_path(repo["path"]),
        passphrase=borg_engine.repo_passphrase(rid))
    db().execute("UPDATE repos SET last_check=? WHERE id=?", (now(), rid))
    db().commit()
    log_audit("repo", "SUCCESS" if rc == 0 else "FAILED",
              f"[{session.get('username')}] checked repo '{repo['name']}' (rc={rc})")
    return jsonify(ok=rc == 0, rc=rc, out=out, err=err)


@main_bp.delete("/api/repos/<int:rid>")
def api_repo_delete(rid):
    err = _require("admin")
    if err:
        return err
    db().execute("DELETE FROM repos WHERE id=?", (rid,))
    db().commit()
    log_audit("repo", "DELETED", f"[{session.get('username')}] deleted repo #{rid}")
    return jsonify(ok=True)


@main_bp.get("/api/jobs")
def api_jobs():
    rows = db().execute(
        "SELECT j.*, r.path repo_path FROM jobs j JOIN repos r ON r.id=j.repo_id"
        " ORDER BY j.id").fetchall()
    return jsonify([dict(r) for r in rows])


@main_bp.post("/api/jobs")
def api_job_create():
    err = _require("staff")
    if err:
        return err
    d = request.json
    for k in ("name", "repo_id", "source_path"):
        if not d.get(k):
            return jsonify(error=f"{k} required"), 400
    db().execute(
        "INSERT INTO jobs(name,repo_id,source_path,exclude,compression,created_at)"
        " VALUES(?,?,?,?,?,?)",
        (d["name"], d["repo_id"], d["source_path"], d.get("exclude", ""),
         d.get("compression", "lz4"), now()))
    db().commit()
    log_audit("job", "CREATED", f"[{session.get('username')}] created job '{d['name']}' (repo #{d['repo_id']}, source={d['source_path']})")
    return jsonify(ok=True), 201


@main_bp.delete("/api/jobs/<int:jid>")
def api_job_delete(jid):
    err = _require("staff")
    if err:
        return err
    db().execute("DELETE FROM jobs WHERE id=?", (jid,))
    db().commit()
    log_audit("job", "DELETED", f"[{session.get('username')}] deleted job #{jid}")
    return jsonify(ok=True)


@main_bp.post("/api/jobs/<int:jid>/run")
def api_job_run(jid):
    err = _require("staff")
    if err:
        return err
    db().execute("UPDATE jobs SET last_status='running' WHERE id=?", (jid,))
    db().commit()
    log_audit("backup", "STARTED", f"[{session.get('username')}] started backup job #{jid}")
    threading.Thread(target=borg_engine.run_backup, args=(jid,), daemon=True).start()
    return jsonify(ok=True, started=True)


@main_bp.get("/api/backups")
def api_backups():
    rows = db().execute(
        "SELECT b.*, j.name job_name FROM backups b JOIN jobs j ON j.id=b.job_id"
        " ORDER BY b.id DESC LIMIT 200").fetchall()
    return jsonify([dict(r) for r in rows])


@main_bp.get("/api/backups/<int:bid>/log")
def api_backup_log(bid):
    err = _require("staff")
    if err:
        return err
    row = db().execute("SELECT log_file FROM backups WHERE id=?", (bid,)).fetchone()
    if not row or not row["log_file"]:
        return jsonify(log="(no log)")
    p = os.path.join(LOG_DIR, row["log_file"])
    return jsonify(log=open(p).read() if os.path.exists(p) else "(log missing)")


@main_bp.get("/api/jobs/<int:jid>/archives")
def api_archives(jid):
    err = _require("staff")
    if err:
        return err
    job = db().execute(
        "SELECT j.*, r.path repo_path FROM jobs j JOIN repos r ON r.id=j.repo_id"
        " WHERE j.id=?", (jid,)).fetchone()
    if not job:
        return jsonify(error="not found"), 404
    rc, out, err = borg_engine.borg(
        "list", "--json", borg_engine.to_borg_path(job["repo_path"]),
        passphrase=borg_engine.repo_passphrase(job["repo_id"]))
    archives = []
    if rc == 0:
        try:
            archives = json.loads(out or "{}").get("archives", [])
        except (ValueError, TypeError):
            archives = []
    return jsonify(archives=archives, ok=rc == 0, err=err)


@main_bp.post("/api/restore")
def api_restore():
    err = _require("staff")
    if err:
        return err
    d = request.json
    archive = (d.get("archive") or "").strip()
    if not archive:
        return jsonify(error="archive required"), 400
    job = db().execute(
        "SELECT j.*, r.path repo_path FROM jobs j JOIN repos r ON r.id=j.repo_id"
        " WHERE j.id=?", (d.get("job_id"),)).fetchone()
    if not job:
        return jsonify(error="job not found"), 404
    brow = db().execute(
        "SELECT id, status FROM backups WHERE job_id=? AND archive=?",
        (job["id"], archive),
    ).fetchone()
    if not brow or brow["status"] != "verified":
        return jsonify(error="backup must be SHA-256 verified before restoring"), 400
    try:
        target = borg_engine.confined_restore_target((d.get("target") or "").strip(), archive)
    except ValueError as exc:
        return jsonify(error=str(exc)), 400
    if _WSL:
        wsl_target = borg_engine.to_borg_path(target)
        inner = (f"mkdir -p {shlex.quote(wsl_target)} && cd {shlex.quote(wsl_target)} && "
                 f"borg extract {shlex.quote(borg_engine.to_borg_path(job['repo_path']))}::"
                 f"{shlex.quote(archive)}")
        proc = subprocess.run(["wsl", "bash", "-c", inner], capture_output=True,
                              text=True, timeout=3600,
                              env={**os.environ,
                                   "BORG_PASSPHRASE": borg_engine.repo_passphrase(job["repo_id"]),
                                   "BORG_UNKNOWN_UNENCRYPTED_REPO_ACCESS_IS_OK": "yes"})
        rc, out, err = proc.returncode, proc.stdout, proc.stderr
    else:
        os.makedirs(target, exist_ok=True)
        rc, out, err = borg_engine.borg(
            "extract", f"{borg_engine.to_borg_path(job['repo_path'])}::{archive}",
            passphrase=borg_engine.repo_passphrase(job["repo_id"]), cwd=target)
    mpath = os.path.join(MANIFEST_DIR, f"{archive}.json")
    verified = {"checked": 0, "matched": 0}
    if os.path.exists(mpath):
        stored = json.load(open(mpath))
        want = {e["path"].rsplit("/", 1)[-1]: e["sha256"] for e in stored["files"]}
        try:
            got = {e["path"].rsplit("/", 1)[-1]: e["sha256"] for e in borg_engine.walk_hash(target)}
        except Exception:
            got = {}
        checked = matched = 0
        for name, digest in want.items():
            checked += 1
            if got.get(name) == digest:
                matched += 1
        verified = {"checked": checked, "matched": matched}
    brow = db().execute("SELECT id FROM backups WHERE archive=?", (archive,)).fetchone()
    log_audit("restore", "SUCCESS" if rc == 0 else "FAILED",
              f"[{session.get('username')}] restored '{archive}' to {target} (verified {verified['matched']}/{verified['checked']})",
              backup_id=brow["id"] if brow else None)
    return jsonify(ok=rc == 0, rc=rc, out=out, err=err, verified=verified,
                   target=target)


@main_bp.get("/api/backups/<int:bid>/download")
def api_backup_download(bid):
    """Extract a verified backup into a temp dir and stream it as a ZIP download."""
    err = _require("staff")
    if err:
        return err
    row = db().execute(
        "SELECT b.*, j.repo_id, r.path AS repo_path FROM backups b"
        " JOIN jobs j ON j.id=b.job_id JOIN repos r ON r.id=j.repo_id WHERE b.id=?",
        (bid,),
    ).fetchone()
    if not row:
        return jsonify(error="backup not found"), 404
    if row["status"] != "verified":
        return jsonify(error="backup must be SHA-256 verified before downloading"), 400
    archive = row["archive"]
    with tempfile.TemporaryDirectory() as tmpdir:
        if _WSL:
            wsl_target = borg_engine.to_borg_path(tmpdir)
            inner = (
                f"cd {shlex.quote(wsl_target)} && "
                f"borg extract {shlex.quote(borg_engine.to_borg_path(row['repo_path']))}::"
                f"{shlex.quote(archive)}"
            )
            proc = subprocess.run(
                ["wsl", "bash", "-c", inner],
                capture_output=True, text=True, timeout=3600,
                env={**os.environ,
                     "BORG_PASSPHRASE": borg_engine.repo_passphrase(row["repo_id"]),
                     "BORG_UNKNOWN_UNENCRYPTED_REPO_ACCESS_IS_OK": "yes"},
            )
            rc, out, berr = proc.returncode, proc.stdout, proc.stderr
        else:
            rc, out, berr = borg_engine.borg(
                "extract", f"{borg_engine.to_borg_path(row['repo_path'])}::{archive}",
                passphrase=borg_engine.repo_passphrase(row["repo_id"]), cwd=tmpdir,
            )
        if rc != 0:
            log_audit("restore", "FAILED",
                      f"[{session.get('username')}] ZIP download failed for '{archive}' (rc={rc})",
                      backup_id=bid)
            return jsonify(error=berr or out or f"extract failed (rc={rc})"), 400
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            for root, _dirs, files in os.walk(tmpdir):
                for fn in sorted(files):
                    full = os.path.join(root, fn)
                    rel = os.path.relpath(full, tmpdir).replace("\\", "/")
                    zf.write(full, arcname=rel)
        buf.seek(0)
    log_audit("restore", "DOWNLOADED",
              f"[{session.get('username')}] downloaded '{archive}.zip'",
              backup_id=bid)
    return send_file(buf, mimetype="application/zip", as_attachment=True,
                     download_name=f"{archive}.zip")


@main_bp.get("/api/logs")
def api_logs():
    err = _require("staff")
    if err:
        return err
    files = sorted((os.path.join(LOG_DIR, f) for f in os.listdir(LOG_DIR)),
                   key=os.path.getmtime, reverse=True)[:20]
    return jsonify([{"name": os.path.basename(f),
                     "mtime": datetime.fromtimestamp(os.path.getmtime(f)).isoformat(),
                     "size": os.path.getsize(f)} for f in files])


@main_bp.get("/api/logs/<name>")
def api_log_file(name):
    err = _require("staff")
    if err:
        return err
    p = os.path.join(LOG_DIR, name)
    if not os.path.exists(p):
        return jsonify(error="not found"), 404
    return jsonify(name=name, content=open(p, errors="replace").read())


# -------------------------------------------------------- verification dashboard
@main_bp.get("/api/verification/dashboard")
def api_verification_dashboard():
    """Unified dashboard combining all 5 verification techniques per backup."""
    if "user_id" not in session:
        return jsonify(ok=False), 401
    settings = db().execute("SELECT warn_age_days FROM settings WHERE id=1").fetchone()
    age_limit_days = settings["warn_age_days"] if settings else 7

    rows = db().execute("""
        SELECT
            b.id, b.archive, b.started_at, b.finished_at, b.status backup_status,
            b.size_bytes, b.sha256, b.files_count,
            j.name job_name,
            v.ok verified_ok, v.run_at verified_at,
            v.checked v_checked, v.matched v_matched,
            rt.rc restore_rc, rt.verified restore_verified,
            rt.rto_seconds, rt.rpo_seconds, rt.finished_at restore_at,
            rt.checked rt_checked, rt.matched rt_matched
        FROM backups b
        JOIN jobs j ON j.id = b.job_id
        LEFT JOIN verifications v
            ON v.id = (SELECT MAX(id) FROM verifications WHERE backup_id = b.id)
        LEFT JOIN restore_tests rt
            ON rt.id = (SELECT MAX(id) FROM restore_tests WHERE backup_id = b.id)
        ORDER BY b.id DESC LIMIT 200
    """).fetchall()

    result = []
    for r in rows:
        row = dict(r)
        if row["verified_ok"] is None:
            row["integrity_status"] = "PENDING"
        elif row["verified_ok"] == 1:
            row["integrity_status"] = "VERIFIED"
        else:
            row["integrity_status"] = "INCONSISTENT"

        age_st, age_days = verification.backup_age_status(
            row["started_at"], row["backup_status"], age_limit_days)
        row["age_status"] = age_st
        row["age_days"] = age_days

        if row["restore_rc"] is None:
            row["restore_status"] = "UNTESTED"
        elif row["restore_rc"] == 0 and row["restore_verified"]:
            row["restore_status"] = "SUCCESS"
        elif row["restore_rc"] == 0:
            row["restore_status"] = "RESTORED"
        else:
            row["restore_status"] = "FAILED"

        result.append(row)

    return jsonify(result)


@main_bp.get("/api/verification/audit-logs")
def api_verification_audit_logs():
    """Return the full audit / issue-flag log."""
    if "user_id" not in session:
        return jsonify(ok=False), 401
    rows = db().execute(
        "SELECT a.*, b.archive FROM audit_logs a"
        " LEFT JOIN backups b ON b.id = a.backup_id"
        " ORDER BY a.id DESC LIMIT 300"
    ).fetchall()
    return jsonify([dict(r) for r in rows])
