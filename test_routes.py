"""Route-level RBAC and regression tests for BorgWeb Flask endpoints.

Run: venv/Scripts/python.exe -m unittest test_routes.py -v
"""
import os
import sqlite3
import tempfile
import unittest
from unittest.mock import MagicMock, patch

# Isolate all app storage before importing app
_TMP = tempfile.TemporaryDirectory()
os.environ["BORGWEB_DB"] = os.path.join(_TMP.name, "test.db")
os.environ["BORGWEB_LOG"] = os.path.join(_TMP.name, "logs")
os.environ["BORGWEB_MANIFEST"] = os.path.join(_TMP.name, "manifests")
os.environ["BORGWEB_SECRET"] = os.path.join(_TMP.name, "secrets")
os.environ["BORGWEB_RESTORE_ROOT"] = os.path.join(_TMP.name, "restores")

import app as borgweb  # noqa: E402
from backend import borg_engine, routes as borg_routes, verification as borg_verification  # noqa: E402


class BaseRouteTest(unittest.TestCase):
    def setUp(self):
        # Reset DB cleanly for each test
        if os.path.exists(borgweb.DB_PATH):
            os.remove(borgweb.DB_PATH)
        borgweb.init_db()
        borgweb.app.config["TESTING"] = True
        self.client = borgweb.app.test_client()

    def login(self, username, password):
        return self.client.post("/api/login", json={"username": username, "password": password})

    def logout(self):
        return self.client.post("/api/logout")

    def seed_repo_job_backup(self):
        conn = sqlite3.connect(borgweb.DB_PATH)
        conn.execute("INSERT INTO repos(name,path,created_at) VALUES('r1','/tmp/r1','2026-01-01 00:00:00')")
        rid = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
        conn.execute(
            "INSERT INTO jobs(name,repo_id,source_path,created_at) VALUES('j1',?,'/tmp/src','2026-01-01 00:00:00')",
            (rid,),
        )
        jid = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
        conn.execute(
            "INSERT INTO backups(job_id,archive,started_at,finished_at,status,sha256) "
            "VALUES(?,'j1-20260101','2026-01-01 00:00:00','2026-01-01 00:01:00','success','abc')",
            (jid,),
        )
        bid = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
        conn.execute(
            "INSERT INTO warnings(level,category,message,related_id,created_at) "
            "VALUES('warning','age','old backup',?, '2026-01-01 00:00:00')",
            (bid,),
        )
        wid = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
        conn.commit()
        conn.close()
        return rid, jid, bid, wid


class TestAuthAndRBAC(BaseRouteTest):
    def test_public_and_unauthenticated(self):
        self.assertEqual(self.client.get("/login").status_code, 200)
        r = self.client.get("/")
        self.assertEqual(r.status_code, 302)
        self.assertTrue(r.headers["Location"].endswith("/login"))

        # Every protected endpoint must return 401 when unauthenticated
        protected = [
            ("GET", "/api/me"),
            ("GET", "/api/users"),
            ("POST", "/api/users"),
            ("PATCH", "/api/users/1"),
            ("DELETE", "/api/users/1"),
            ("GET", "/api/settings"),
            ("PATCH", "/api/settings"),
            ("GET", "/api/warnings"),
            ("POST", "/api/warnings/generate"),
            ("PATCH", "/api/warnings/1/ack"),
            ("GET", "/api/reports/history"),
            ("GET", "/api/reports/stats"),
            ("GET", "/api/reports/restore-tests"),
            ("POST", "/api/restore-tests"),
            ("POST", "/api/backups/1/verify"),
            ("GET", "/api/stats"),
            ("GET", "/api/paths"),
            ("POST", "/api/upload"),
            ("GET", "/api/repos"),
            ("POST", "/api/repos"),
            ("POST", "/api/repos/1/check"),
            ("DELETE", "/api/repos/1"),
            ("GET", "/api/jobs"),
            ("POST", "/api/jobs"),
            ("DELETE", "/api/jobs/1"),
            ("POST", "/api/jobs/1/run"),
            ("GET", "/api/backups"),
            ("GET", "/api/backups/1/log"),
            ("GET", "/api/jobs/1/archives"),
            ("POST", "/api/restore"),
            ("GET", "/api/backups/1/download"),
            ("GET", "/api/logs"),
            ("GET", "/api/logs/nonexistent.log"),
            ("GET", "/api/verification/dashboard"),
            ("GET", "/api/verification/audit-logs"),
        ]
        for method, path in protected:
            resp = self.client.open(path, method=method)
            self.assertEqual(resp.status_code, 401, f"{method} {path} should be 401")

    def test_login_logout_flow(self):
        bad = self.login("admin", "wrong")
        self.assertEqual(bad.status_code, 401)
        ok = self.login("viewer", "viewer")
        self.assertEqual(ok.status_code, 200)
        self.assertEqual(self.client.get("/api/me").get_json()["role"], "viewer")
        paths = self.client.get("/api/paths")
        self.assertEqual(paths.status_code, 200)
        self.assertIn("repo_paths", paths.get_json())
        self.assertIn("source_paths", paths.get_json())
        self.assertEqual(self.client.get("/").status_code, 200)
        self.logout()
        self.assertEqual(self.client.get("/api/me").status_code, 401)

    def test_viewer_rbac(self):
        rid, jid, bid, wid = self.seed_repo_job_backup()
        self.login("viewer", "viewer")

        # Read-only endpoints allowed for viewer
        for path in [
            "/api/me",
            "/api/stats",
            "/api/repos",
            "/api/jobs",
            "/api/backups",
            "/api/warnings",
            "/api/reports/history",
            "/api/reports/stats",
            "/api/reports/restore-tests",
            "/api/verification/dashboard",
            "/api/verification/audit-logs",
        ]:
            self.assertEqual(self.client.get(path).status_code, 200, f"viewer GET {path}")

        # Staff and admin endpoints forbidden (403) for viewer
        forbidden = [
            ("GET", "/api/users"),
            ("POST", "/api/users"),
            ("PATCH", "/api/users/1"),
            ("DELETE", "/api/users/2"),
            ("GET", "/api/settings"),
            ("PATCH", "/api/settings"),
            ("POST", "/api/warnings/generate"),
            ("PATCH", f"/api/warnings/{wid}/ack"),
            ("POST", "/api/restore-tests"),
            ("POST", f"/api/backups/{bid}/verify"),
            ("POST", "/api/repos"),
            ("POST", f"/api/repos/{rid}/check"),
            ("DELETE", f"/api/repos/{rid}"),
            ("POST", "/api/jobs"),
            ("DELETE", f"/api/jobs/{jid}"),
            ("POST", f"/api/jobs/{jid}/run"),
            ("GET", f"/api/backups/{bid}/log"),
            ("GET", f"/api/jobs/{jid}/archives"),
            ("POST", "/api/restore"),
            ("GET", "/api/backups/1/download"),
            ("GET", "/api/logs"),
            ("GET", "/api/logs/foo.log"),
        ]
        for method, path in forbidden:
            resp = self.client.open(path, method=method, json={})
            self.assertEqual(resp.status_code, 403, f"viewer {method} {path} should be 403")

    def test_staff_rbac(self):
        rid, jid, bid, wid = self.seed_repo_job_backup()
        self.login("staff", "staff")

        # Admin-only endpoints forbidden (403) for staff
        admin_only = [
            ("GET", "/api/users"),
            ("POST", "/api/users"),
            ("PATCH", "/api/users/1"),
            ("DELETE", "/api/users/3"),
            ("GET", "/api/settings"),
            ("PATCH", "/api/settings"),
            ("POST", "/api/repos"),
            ("DELETE", f"/api/repos/{rid}"),
        ]
        for method, path in admin_only:
            resp = self.client.open(path, method=method, json={})
            self.assertEqual(resp.status_code, 403, f"staff {method} {path} should be 403")

        # Staff endpoints allowed
        self.assertEqual(self.client.post("/api/warnings/generate").status_code, 200)
        self.assertEqual(self.client.patch(f"/api/warnings/{wid}/ack").status_code, 200)
        self.assertEqual(self.client.get(f"/api/backups/{bid}/log").status_code, 200)
        self.assertEqual(self.client.get("/api/logs").status_code, 200)
        self.assertEqual(self.client.get("/api/logs/missing.log").status_code, 404)
        self.assertEqual(self.client.post(f"/api/backups/{bid}/verify").status_code, 200)
        self.assertEqual(
            self.client.post("/api/jobs", json={"name": "j2", "repo_id": rid, "source_path": "/tmp"}).status_code,
            201,
        )
        with patch.object(borg_engine, "borg", return_value=(0, '{"archives": []}', "")):
            self.assertEqual(self.client.post(f"/api/repos/{rid}/check").status_code, 200)
            self.assertEqual(self.client.get(f"/api/jobs/{jid}/archives").status_code, 200)
        with patch.object(borg_routes.threading, "Thread") as mock_thread:
            mock_thread.return_value = MagicMock()
            self.assertEqual(self.client.post(f"/api/jobs/{jid}/run").status_code, 200)
        with patch.object(borg_verification, "measure_restore", return_value={"rc": 0, "verified": 1}):
            self.assertEqual(self.client.post("/api/restore-tests", json={"backup_id": bid}).status_code, 200)
        with patch("backend.routes.BASE_DIR", _TMP.name):
            import io
            up = self.client.post(
                "/api/upload",
                data={"file": (io.BytesIO(b"hello"), "sample.txt")},
                content_type="multipart/form-data",
            )
            self.assertEqual(up.status_code, 201)
            self.assertTrue(up.get_json()["path"].endswith("/jobs/sample.txt"))
        with patch.object(borg_engine, "borg", return_value=(0, "", "")), \
             patch.object(borg_routes.subprocess, "run", return_value=MagicMock(returncode=0, stdout="", stderr="")):
            unverified = self.client.post("/api/restore", json={"job_id": jid, "archive": "j1-20260101"})
            self.assertEqual(unverified.status_code, 400)
            self.assertEqual(self.client.get(f"/api/backups/{bid}/download").status_code, 400)
            conn = sqlite3.connect(borgweb.DB_PATH)
            conn.execute("UPDATE backups SET status='verified' WHERE id=?", (bid,))
            conn.commit()
            conn.close()
            r = self.client.post("/api/restore", json={"job_id": jid, "archive": "j1-20260101"})
            self.assertEqual(r.status_code, 200)
            # Item 6: verified defaults to dict even without manifest
            self.assertEqual(r.get_json()["verified"], {"checked": 0, "matched": 0})
            dl = self.client.get(f"/api/backups/{bid}/download")
            self.assertEqual(dl.status_code, 200)
            self.assertEqual(dl.mimetype, "application/zip")
        self.assertEqual(self.client.delete(f"/api/jobs/{jid}").status_code, 200)

    def test_admin_rbac(self):
        rid, jid, bid, wid = self.seed_repo_job_backup()
        self.login("admin", "admin")

        self.assertEqual(self.client.get("/api/users").status_code, 200)
        self.assertEqual(
            self.client.post("/api/users", json={"username": "u2", "password": "pw", "role": "viewer"}).status_code,
            201,
        )
        users = self.client.get("/api/users").get_json()
        u2_id = [u["id"] for u in users if u["username"] == "u2"][0]
        self.assertEqual(self.client.patch(f"/api/users/{u2_id}", json={"role": "staff"}).status_code, 200)
        self.assertEqual(self.client.delete(f"/api/users/{u2_id}").status_code, 200)
        self.assertEqual(self.client.get("/api/settings").status_code, 200)
        with patch.object(borg_engine, "borg", return_value=(0, "", "")):
            r = self.client.post("/api/repos", json={"name": "r2", "path": "/tmp/r2", "encryption": "none"})
            self.assertEqual(r.status_code, 201)
            rid = r.get_json()["id"]
            repos = self.client.get("/api/repos").get_json()
            self.assertEqual(repos[-1]["encryption"], "none")
        self.assertEqual(self.client.delete(f"/api/repos/{rid}").status_code, 200)


class TestBugFixes(BaseRouteTest):
    def test_generate_warnings_no_keyerror(self):
        self.seed_repo_job_backup()
        summary = borgweb.generate_warnings()
        self.assertIsInstance(summary, dict)
        self.assertGreaterEqual(summary.get("warning-age", 0), 1)

    def test_repo_create_no_orphan_on_borg_failure(self):
        self.login("admin", "admin")
        with patch.object(borg_engine, "borg", return_value=(2, "", "init error")):
            r = self.client.post("/api/repos", json={"name": "badrepo", "path": "/tmp/badrepo", "passphrase": "secret"})
            self.assertEqual(r.status_code, 400)
        repos = self.client.get("/api/repos").get_json()
        self.assertEqual(len(repos), 0)

    def test_api_archives_malformed_json(self):
        _, jid, _, _ = self.seed_repo_job_backup()
        self.login("staff", "staff")
        with patch.object(borg_engine, "borg", return_value=(0, "not-valid-json{", "")):
            r = self.client.get(f"/api/jobs/{jid}/archives")
            self.assertEqual(r.status_code, 200)
            self.assertEqual(r.get_json()["archives"], [])

    def test_settings_update_preserves_other_fields(self):
        self.login("admin", "admin")
        self.assertEqual(self.client.patch("/api/settings", json={"warn_age_days": 14}).status_code, 200)
        self.assertEqual(self.client.patch("/api/settings", json={"session_ttl_hours": 48}).status_code, 200)
        s = self.client.get("/api/settings").get_json()
        self.assertEqual(s["warn_age_days"], 14)
        self.assertEqual(s["session_ttl_hours"], 48)
        self.assertEqual(s["warn_missing_jobs"], 1)

    def test_confined_restore_target_rejects_traversal(self):
        with self.assertRaises(ValueError):
            borgweb.confined_restore_target("../../etc", "arch")
        p = borgweb.confined_restore_target("sub1", "arch")
        self.assertTrue(os.path.realpath(p).startswith(os.path.realpath(borgweb.RESTORE_ROOT)))


if __name__ == "__main__":
    unittest.main()
