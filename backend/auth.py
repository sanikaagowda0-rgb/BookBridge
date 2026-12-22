"""Password hashing, CSRF protection, and role-based access helpers."""

import hashlib
import hmac
import secrets
from functools import wraps

try:
    from flask import abort, flash, g, redirect, request, session, url_for
except ImportError:
    abort = flash = g = redirect = request = session = url_for = None


def hash_password(password: str) -> str:
    """Hash passwords with Werkzeug when installed, or PBKDF2-SHA256 in Werkzeug format."""
    try:
        from werkzeug.security import generate_password_hash
        return generate_password_hash(password, method="pbkdf2:sha256:600000")
    except ImportError:
        salt = secrets.token_hex(16)
        iterations = 600000
        dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), iterations)
        return f"pbkdf2:sha256:{iterations}${salt}${dk.hex()}"


def verify_password(stored_hash: str, password: str) -> bool:
    """Verify a password against a stored Werkzeug or PBKDF2-SHA256 hash."""
    if not stored_hash or not password or stored_hash.startswith("!"):
        return False
    if stored_hash.startswith("pbkdf2:sha256:"):
        try:
            header, salt, expected_hex = stored_hash.split("$", 2)
            iterations = int(header.split(":")[2])
            dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), iterations)
            return hmac.compare_digest(dk.hex(), expected_hex)
        except (ValueError, IndexError):
            return False
    try:
        from werkzeug.security import check_password_hash
        return check_password_hash(stored_hash, password)
    except ImportError:
        return False


def generate_csrf_token() -> str:
    if "csrf_token" not in session:
        session["csrf_token"] = secrets.token_urlsafe(32)
    return session["csrf_token"]


def verify_csrf_token() -> bool:
    sent = request.form.get("csrf_token") or request.headers.get("X-CSRF-Token", "")
    expected = session.get("csrf_token", "")
    return bool(expected and sent and secrets.compare_digest(sent, expected))


def login_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if not getattr(g, "user", None):
            flash("Please sign in to access this page.", "warning")
            return redirect(url_for("login", next=request.path))
        return view(*args, **kwargs)
    return wrapped


def admin_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        user = getattr(g, "user", None)
        if not user:
            flash("Please sign in with an administrator account.", "warning")
            return redirect(url_for("login", next=request.path))
        if user["role"] != "admin":
            abort(403)
        return view(*args, **kwargs)
    return wrapped
