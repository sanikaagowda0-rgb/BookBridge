import os
import secrets

BASE_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))


class Config:
    SECRET_KEY = os.environ.get("SECRET_KEY") or secrets.token_hex(32)
    DATABASE_PATH = os.path.join(BASE_DIR, "database", "library.db")
    UPLOAD_FOLDER = os.path.join(BASE_DIR, "uploads")
    MAX_CONTENT_LENGTH = 5 * 1024 * 1024  # 5 MB max upload
    ALLOWED_EXTENSIONS = {"png", "jpg", "jpeg", "webp"}
    LOAN_DURATION_DAYS = 14

    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = "Lax"
    SESSION_COOKIE_SECURE = os.environ.get("FLASK_ENV") == "production"

    # Exclusive Computer Science and Engineering categories
    CATEGORIES = [
        "Programming Languages",
        "Data Structures and Algorithms",
        "Database Management Systems",
        "Operating Systems",
        "Computer Networks",
        "Software Engineering",
        "Web Development",
        "Artificial Intelligence",
        "Machine Learning",
        "Computer Organization and Architecture",
        "Cybersecurity",
        "Cloud Computing",
        "Computer Science Mathematics",
    ]

    BOOK_CONDITIONS = ("Like New", "Good", "Acceptable")
    AVAILABILITY_STATUSES = ("Available", "Partially Available", "Borrowed", "Unavailable")
    BORROW_STATUSES = ("Pending", "Approved", "Issued", "Returned", "Rejected")
    ACTIVE_BORROW_STATUSES = ("Pending", "Approved", "Issued", "Borrowed")
    EXCHANGE_STATUSES = ("Pending", "Accepted", "Rejected", "Completed")
    USER_ROLES = ("user", "admin")
