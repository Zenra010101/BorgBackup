import os, sys, tempfile
proj = "D:/python_project/it23project"
tmp = tempfile.mkdtemp()
for k, v in {
    "BORGWEB_DB": os.path.join(tmp, "app.db"),
    "BORGWEB_LOG": os.path.join(tmp, "logs"),
    "BORGWEB_MANIFEST": os.path.join(tmp, "manifests"),
    "BORGWEB_SECRET": os.path.join(tmp, "secrets"),
    "BORGWEB_RESTORE_ROOT": os.path.join(tmp, "restores"),
}.items():
    os.environ[k] = v
sys.path.insert(0, proj)
import app
c = app.app.test_client()
c.post("/api/login", json={"username": "admin", "password": "admin"})

def show(name, fn):
    try:
        r = fn()
        body = r.get_json() if r.is_json else r.data[:300]
        print(name, r.status_code, str(body)[:300])
    except Exception as e:
        print(name, "EXCEPTION", repr(e))

show("login bad", lambda: c.post("/api/login", json={"username": "admin", "password": "nope"}))
show("PATCH settings ok", lambda: c.patch("/api/settings", json={"warn_age_days": 3}))
show("PATCH settings bad", lambda: c.patch("/api/settings", json={"warn_age_days": "x"}))
show("generate warnings", lambda: c.post("/api/warnings/generate"))
show("create repo (borg missing)", lambda: c.post("/api/repos", json={"path": "/tmp/xx", "name": "xx"}))
show("restore target escape", lambda: c.post("/api/restore", json={"archive": "a", "job_id": 1, "target": "../../etc"}))
show("restore no target", lambda: c.post("/api/restore", json={"archive": "a", "job_id": 1}))
show("job archives none", lambda: c.get("/api/jobs/1/archives"))
show("verify backup none", lambda: c.post("/api/backups/1/verify"))
show("restore-tests none", lambda: c.post("/api/restore-tests", json={"backup_id": 1}))
show("users admin", lambda: c.get("/api/users"))