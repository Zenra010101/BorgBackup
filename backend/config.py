"""Configuration, paths, and runtime flags for BorgWeb."""
import os
import re
import secrets as pysecrets
import shutil

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB_PATH = os.environ.get("BORGWEB_DB", os.path.join(BASE_DIR, "data", "app.db"))
LOG_DIR = os.environ.get("BORGWEB_LOG", os.path.join(BASE_DIR, "logs"))
MANIFEST_DIR = os.environ.get("BORGWEB_MANIFEST", os.path.join(BASE_DIR, "manifests"))
SECRETS_DIR = os.environ.get("BORGWEB_SECRET", os.path.join(BASE_DIR, "secrets"))
# Restore tests always extract here (never to a production path the caller picks)
RESTORE_ROOT = os.environ.get("BORGWEB_RESTORE_ROOT", os.path.join(BASE_DIR, "restores"))

for _d in (LOG_DIR, MANIFEST_DIR, SECRETS_DIR, RESTORE_ROOT, os.path.dirname(DB_PATH)):
    os.makedirs(_d, exist_ok=True)

_keyfile = os.path.join(SECRETS_DIR, "flask.key")
if not os.path.exists(_keyfile):
    with open(_keyfile, "w") as _fh:
        _fh.write(pysecrets.token_hex(32))
SECRET_KEY = open(_keyfile).read().strip()

_WSL = os.name == "nt" and shutil.which("wsl") and not shutil.which("borg")
_WIN_PATH = re.compile(r"^[A-Za-z]:[\\/]")
