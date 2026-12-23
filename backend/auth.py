"""Password hashing, token helpers, CSRF protection, and strict role-based access helpers."""

import hashlib
import hmac
import re
import secrets
from functools import wraps

from backend.config import Config

try:
    from flask import abort, flash, g, redirect, request, session, url_for
except ImportError:
    abort = flash = g = redirect = request = session = url_for = None

EMAIL_FORMAT_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def is_allowed_student_email(email: str) -> bool:
    """Return True strictly for syntactically valid @cambridge.edu.in addresses."""
    cleaned = (email or "").strip().lower()
    if not cleaned or not EMAIL_FORMAT_RE.match(cleaned):
        return False
    local, _, domain = cleaned.rpartition("@")
    expected_domain = Config.ALLOWED_STUDENT_DOMAIN.lstrip("@").lower()
    return bool(local) and domain == expected_domain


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
    """Verify a password against PBKDF2, scrypt, or Werkzeug hashes."""
    if not stored_hash or password is None or password == "":
        return False
    cleaned = stored_hash.strip()
    if not cleaned or cleaned.startswith("!"):
        return False
    if cleaned.startswith("pbkdf2:"):
        try:
            header, salt, expected_hex = cleaned.split("$", 2)
            parts = header.split(":")
            if len(parts) < 2:
                return False
            algo = parts[1]
            iterations = int(parts[2]) if len(parts) >= 3 and parts[2] else 600000
            dk = hashlib.pbkdf2_hmac(algo, password.encode("utf-8"), salt.encode("utf-8"), iterations)
            return hmac.compare_digest(dk.hex(), expected_hex.lower())
        except (ValueError, IndexError, TypeError):
            return False
    if cleaned.startswith("scrypt:"):
        try:
            header, salt, expected_hex = cleaned.split("$", 2)
            parts = header.split(":")
            if len(parts) == 4 and hasattr(hashlib, "scrypt"):
                n, r, p = int(parts[1]), int(parts[2]), int(parts[3])
                dk = hashlib.scrypt(
                    password.encode("utf-8"),
                    salt=salt.encode("utf-8"),
                    n=n,
                    r=r,
                    p=p,
                    maxmem=max(64 * 1024 * 1024, 256 * n * r),
                    dklen=len(bytes.fromhex(expected_hex)),
                )
                return hmac.compare_digest(dk.hex(), expected_hex.lower())
        except (ValueError, IndexError, TypeError, OSError):
            pass
    try:
        from werkzeug.security import check_password_hash
        return check_password_hash(cleaned, password)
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
            return redirect(url_for("student_login", next=request.path))
        return view(*args, **kwargs)
    return wrapped


def student_required(view):
    """Allow strictly authenticated student accounts (role == 'user'); block librarians."""
    @wraps(view)
    def wrapped(*args, **kwargs):
        user = getattr(g, "user", None)
        if not user:
            flash("Please sign in with your Cambridge student account to access this page.", "warning")
            return redirect(url_for("student_login", next=request.path))
        if user["role"] != "user":
            abort(403, description="This page is reserved for students. Please log out of the librarian account to switch to a student account.")
        if not is_allowed_student_email(user["email"]):
            abort(403, description=Config.ACCESS_RESTRICTED_MESSAGE)
        return view(*args, **kwargs)
    return wrapped


def admin_required(view):
    """Allow strictly authenticated librarian account (role == 'admin'); block students."""
    @wraps(view)
    def wrapped(*args, **kwargs):
        user = getattr(g, "user", None)
        if not user:
            flash("Please sign in with the librarian account.", "warning")
            return redirect(url_for("librarian_login", next=request.path))
        if user["role"] != "admin":
            abort(403, description="You do not have permission to access this librarian resource.")
        return view(*args, **kwargs)
    return wrapped
