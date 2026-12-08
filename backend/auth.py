"""Authentication, RBAC helpers, and user/settings routes."""
import sqlite3
from functools import wraps

from flask import Blueprint, jsonify, redirect, render_template, request, session
from werkzeug.security import check_password_hash, generate_password_hash

from .db import db, log_audit, now

auth_bp = Blueprint("auth", __name__)

PUBLIC = {"/", "/login", "/api/login", "/api/logout"}
ROLE_RANK = {"viewer": 0, "staff": 1, "admin": 2}


def role_of():
    return session.get("role")


def forbid(*roles):
    """Return a JSON 403 response if the session role is not allowed, else None."""
    if role_of() not in roles:
        return jsonify(error="forbidden"), 403
    return None


def gate():
    if request.path in PUBLIC or request.path.startswith("/static/"):
        return None
    if "user_id" not in session:
        return jsonify(error="login required"), 401
    return None


def login_required(f):
    @wraps(f)
    def wrapper(*a, **k):
        if "user_id" not in session:
            return redirect("/login")
        return f(*a, **k)
    return wrapper


def _require(role):
    """Require a session role of at least `role` (admin > staff > viewer)."""
    if ROLE_RANK.get(session.get("role"), -1) < ROLE_RANK[role]:
        return jsonify(error="forbidden"), 403
    return None


@auth_bp.get("/login")
def login_page():
    return render_template("login.html")


@auth_bp.post("/api/login")
def api_login():
    d = request.json
    username = (d.get("username") or "").strip()
    password = d.get("password") or ""
    u = db().execute("SELECT * FROM users WHERE username=?", (username,)).fetchone()
    if not u or not check_password_hash(u["password_hash"], password):
        log_audit("auth", "FAILED", f"login failed for '{username}'")
        return jsonify(ok=False, error="invalid credentials"), 401
    session.clear()
    session["user_id"] = u["id"]
    session["username"] = u["username"]
    session["role"] = u["role"]
    db().execute("UPDATE users SET last_login=? WHERE id=?", (now(), u["id"]))
    db().commit()
    log_audit("auth", "LOGIN", f"user '{u['username']}' ({u['role']}) signed in")
    return jsonify(ok=True, role=u["role"])


@auth_bp.post("/api/logout")
def api_logout():
    uname = session.get("username")
    session.clear()
    if uname:
        log_audit("auth", "LOGOUT", f"user '{uname}' signed out")
    return jsonify(ok=True)


@auth_bp.get("/api/me")
def api_me():
    if "user_id" not in session:
        return jsonify(ok=False), 401
    return jsonify(ok=True, user_id=session["user_id"], username=session.get("username"),
                   role=session.get("role"))


# -------------------------------------------------------- users (admin only)
@auth_bp.get("/api/users")
def api_users():
    err = _require("admin")
    if err:
        return err
    rows = db().execute("SELECT id, username, role, created_at, last_login FROM users ORDER BY id").fetchall()
    return jsonify([dict(r) for r in rows])


@auth_bp.post("/api/users")
def api_user_create():
    err = _require("admin")
    if err:
        return err
    d = request.json
    username = (d.get("username") or "").strip()
    password = d.get("password") or ""
    role = d.get("role", "viewer")
    if role not in ("admin", "staff", "viewer"):
        return jsonify(error="invalid role"), 400
    if not username or not password:
        return jsonify(error="username and password required"), 400
    try:
        db().execute("INSERT INTO users(username, password_hash, role, created_at) VALUES(?,?,?,?)",
                     (username, generate_password_hash(password), role, now()))
        db().commit()
    except sqlite3.IntegrityError:
        return jsonify(error="user already exists"), 400
    log_audit("user", "CREATED", f"[{session.get('username')}] created user '{username}' ({role})")
    return jsonify(ok=True), 201


@auth_bp.patch("/api/users/<int:uid>")
def api_user_update(uid):
    err = _require("admin")
    if err:
        return err
    d = request.json
    fields, vals = [], []
    if "role" in d:
        if d["role"] not in ("admin", "staff", "viewer"):
            return jsonify(error="invalid role"), 400
        if uid == session.get("user_id") and d["role"] != "admin":
            return jsonify(error="cannot change your own role"), 400
        fields.append("role=?"); vals.append(d["role"])
    if "password" in d and d["password"]:
        fields.append("password_hash=?"); vals.append(generate_password_hash(d["password"]))
    if not fields:
        return jsonify(error="nothing to update"), 400
    vals.append(uid)
    db().execute(f"UPDATE users SET {','.join(fields)} WHERE id=?", vals)
    db().commit()
    log_audit("user", "UPDATED", f"[{session.get('username')}] updated user #{uid}")
    return jsonify(ok=True)


@auth_bp.delete("/api/users/<int:uid>")
def api_user_delete(uid):
    err = _require("admin")
    if err:
        return err
    if uid == session.get("user_id"):
        return jsonify(error="cannot delete yourself"), 400
    db().execute("DELETE FROM users WHERE id=?", (uid,))
    db().commit()
    log_audit("user", "DELETED", f"[{session.get('username')}] deleted user #{uid}")
    return jsonify(ok=True)


# -------------------------------------------------------- settings (admin only)
@auth_bp.get("/api/settings")
def api_settings():
    err = _require("admin")
    if err:
        return err
    row = db().execute("SELECT warn_age_days, warn_missing_jobs, session_ttl_hours FROM settings WHERE id=1").fetchone()
    return jsonify(dict(row)) if row else (jsonify(error="no settings"), 404)


@auth_bp.patch("/api/settings")
def api_settings_update():
    err = _require("admin")
    if err:
        return err
    d = request.json
    fields, vals = [], []
    for k in ("warn_age_days", "warn_missing_jobs", "session_ttl_hours"):
        if k in d:
            try:
                int(d[k])
            except (TypeError, ValueError):
                return jsonify(error=f"{k} must be an integer"), 400
            fields.append(f"{k}=?"); vals.append(int(d[k]))
    if not fields:
        return jsonify(error="nothing to update"), 400
    vals.append(now())
    fields.append("updated_at=?")
    conn = db()
    conn.execute(f"UPDATE settings SET {','.join(fields)} WHERE id=1", vals)
    conn.commit()
    log_audit("settings", "UPDATED", f"[{session.get('username')}] updated system settings")
    return jsonify(ok=True)
