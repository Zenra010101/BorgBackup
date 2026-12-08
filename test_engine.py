"""Self-check: SHA-256 manifest engine + DB schema. Run with the venv python."""
import hashlib
import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from app import build_manifest, sha256_file, DB_PATH, SCHEMA  # noqa: E402

# 1. manifest is deterministic and catches tampering
with tempfile.TemporaryDirectory() as src:
    with open(os.path.join(src, "a.txt"), "w") as f:
        f.write("hello borg")
    os.makedirs(os.path.join(src, "sub"))
    with open(os.path.join(src, "sub", "b.bin"), "wb") as f:
        f.write(b"\x00\x01\x02")

    d1, e1 = build_manifest(src)
    d2, e2 = build_manifest(src)
    assert d1 == d2, "manifest must be deterministic"
    assert len(e1) == 2, e1
    assert e1[0]["sha256"] == hashlib.sha256(b"hello borg").hexdigest()
    assert e1[1]["path"] == "sub/b.bin"

    # tamper -> digest must change
    with open(os.path.join(src, "a.txt"), "w") as f:
        f.write("hello borg!")
    d3, _ = build_manifest(src)
    assert d3 != d1, "manifest must change when content changes"

# 2. sha256_file matches stdlib
with tempfile.NamedTemporaryFile(delete=False) as t:
    t.write(b"payload")
    p = t.name
assert sha256_file(p) == hashlib.sha256(b"payload").hexdigest()
os.unlink(p)

# 3. DB schema is valid SQLite
conn = __import__("sqlite3").connect(":memory:")
conn.executescript(SCHEMA)
conn.execute("INSERT INTO repos(name,path,created_at) VALUES('t','/tmp/t','now')")
conn.execute("INSERT INTO jobs(name,repo_id,source_path,created_at) VALUES('j',1,'/tmp','now')")
assert conn.execute("SELECT COUNT(*) FROM repos").fetchone()[0] == 1
conn.close()

print("OK: manifest engine + schema self-check passed")
