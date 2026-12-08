# BorgWeb — BorgBackup management UI

A small web system for managing BorgBackup repositories, jobs, archives and
integrity verification, built with:

- **Backend**: Python + Flask (`app.py`)
- **Database**: SQLite (`data/app.db`) — repos, jobs, backups
- **Backup engine**: BorgBackup CLI + per-backup **SHA-256 manifest**
- **Frontend**: HTML + JavaScript + CSS3 + Bootstrap 5 (`templates/index.html`)

## Setup

```bash
# 1. Python deps (Flask).  BorgBackup must be installed separately.
venv/Scripts/python.exe -m pip install -r requirements.txt

# 2. BorgBackup — required by the backup engine
#    Windows has no official Borg build.  On Windows the app shells out to
#    `wsl borg`, so install Borg inside WSL:
#      wsl -e bash -c "sudo apt-get install -y borgbackup"
#    On Linux/macOS just install borg normally and it is used directly.

# 3. Run
venv/Scripts/python.exe app.py
# open http://127.0.0.1:5000
```

## How it works

- **Repositories**: `borg init` with selectable encryption; passphrases are
  stored in `secrets/` files, never in the DB.
- **Jobs**: name + repo + source path + excludes + compression.  Running a job
  starts a background thread that calls `borg create --json`.
- **SHA-256 manifest**: before each backup the engine walks the source tree and
  records `path, size, sha256` for every file; the SHA-256 of the whole entry
  list is stored on the backup row.  This is the integrity anchor.
- **Verify**: recomputes the manifest and compares digests against the stored
  one; any changed/missing file is listed as a diff.
- **Restore**: `borg extract` into a target dir, then re-hashes the restored
  files and compares against the stored manifest (matched/checked counts).

## Layout

```
app.py                Flask app + borg engine + manifest code
templates/index.html  Bootstrap 5 UI (repos, jobs, backups, logs tabs)
data/app.db           SQLite database (created on first run)
logs/                 borg stdout/stderr per backup
manifests/            SHA-256 manifests (JSON) per archive
secrets/              repo passphrases (keep private)
test_engine.py        self-check for the manifest engine + schema
```

## Notes / limits

- On Windows the app expects borg inside WSL and translates `C:\...` paths to
  `/mnt/c/...` automatically.  Sources under `C:\` are hashed by the Windows
  side; WSL-side sources are hashed inside WSL (untrusted command output is
  parsed as JSON only).
- Borg stores absolute source paths in archives, so restores extract the full
  tree under the target directory (standard borg behaviour).
- Flask dev server; for production put it behind a WSGI server.
