"""BorgWeb — Flask management UI for BorgBackup with SHA-256 integrity manifests.

Backend: Flask + SQLite (`backend/`).  Frontend: templates & static (`frontend/`).
Run:  venv/Scripts/python.exe app.py   (then open http://127.0.0.1:5000)
"""
from flask import Flask

from backend.auth import auth_bp, gate
from backend.borg_engine import (  # noqa: F401 (re-exported for seed_data / tests)
    borg, borg_source, build_manifest, confined_restore_target, repo_passphrase,
    run_backup, to_borg_path, walk_hash,
)
from backend.config import (  # noqa: F401
    BASE_DIR, DB_PATH, LOG_DIR, MANIFEST_DIR, RESTORE_ROOT, SECRET_KEY,
    SECRETS_DIR, _WIN_PATH, _WSL,
)
from backend.db import SCHEMA, close_db, db, init_db, now, sha256_file  # noqa: F401
from backend.routes import main_bp
from backend.verification import (  # noqa: F401
    backup_age_status, generate_warnings, measure_restore, save_issue_log,
)

app = Flask(
    __name__,
    template_folder="frontend/templates",
    static_folder="frontend/static",
    static_url_path="/static",
)
app.config["JSON_SORT_KEYS"] = False
app.secret_key = SECRET_KEY

app.teardown_appcontext(close_db)
app.before_request(gate)
app.register_blueprint(auth_bp)
app.register_blueprint(main_bp)


@app.template_filter("dt")
def fmt_dt(s):
    return s or "—"


# seed tables on import so wsgi/imported instances also get schema
init_db()

if __name__ == "__main__":
    app.run(host="127.0.0.1", port=5000, threaded=True)
